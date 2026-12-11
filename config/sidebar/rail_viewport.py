"""Scroll the painted rail, not QTabBar's selection or its native layout."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from html import escape
from math import copysign, exp, inf
from time import monotonic
from weakref import ref

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt import sip
from qutebrowser.qt.core import (
    QElapsedTimer, QEvent, QObject, QRectF, QSignalBlocker, QSize, QTimer, Qt, QVariantAnimation,
)
from qutebrowser.qt.gui import QColor, QInputDevice, QPainter
from qutebrowser.qt.widgets import (
    QApplication, QLabel, QScrollBar, QStyle, QStyleOptionSlider, QTabWidget, QToolButton, QWidget,
)


_LOOSE_TOP, _SHELF_TAIL, _PIN_GAP, _PIN_HEIGHT, _SPACES_HEADER, _FOLDER_HEADER = (
    MainWindow._zen_rail_metrics
) = (6, 17, 9, 41, 60, 31)
_PIN_PITCH = _PIN_HEIGHT + _PIN_GAP
_TITLE_END = _SPACES_HEADER - 5  # Leave a paper gutter before the first scrolling heading.
_PAGER_HEIGHT = 22
_WHEEL_GAIN, _TOUCHPAD_GAIN = 21.6, 15.
_SPRING_RATE = 1 / 34.  # Per millisecond.
_COAST_MS = 105.  # Release tail of a wheel burst; touchpads supply their own inertia.


@dataclass
class _RailBookmark:
    position: float
    loose_start: int
    follow: bool
    anchor: tuple | None  # Just one painted row/heading and its gap to the seam.
    folder: str | None  # If that tab disappears, return to the containing folder.

    def rekey(self, renamed):
        if self.anchor and isinstance(self.anchor[0], str):
            path, gap = self.anchor
            self.anchor = renamed.get(path, path), gap
        self.folder = renamed.get(self.folder, self.folder)


class _PinPager(QWidget):
    """Two real, accessible controls in a dedicated strip outside the grid."""

    def __init__(self, view):
        super().__init__(view.bar)
        self._palette = None
        self.buttons = []
        for step, glyph, name in ((-1, '‹', 'Previous'), (1, '›', 'Next')):
            button = QToolButton(self)
            button.setText(glyph)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            name += ' loose pin page'
            button.setAccessibleName(name)
            button.setToolTip(name)
            button.clicked.connect(lambda _checked, n=step: view.turn_page(n))
            button.installEventFilter(view)
            self.buttons.append(button)
        self.label = QLabel(self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.installEventFilter(view)

    def place(self, y, page, pages):
        theme = MainWindow._zen_theme_palette
        if self._palette is not theme:
            self._palette = theme
            self.setStyleSheet(f'''
                QLabel {{ color: {theme['foreground']}; font-size: 10px; background: transparent; }}
                QToolButton {{ color: {theme['accent']}; font-size: 16px; border: 0;
                               background: transparent; border-radius: 4px; }}
                QToolButton:hover {{ background: {theme['selection']}; }}
                QToolButton:disabled {{ color: {theme['muted']}; }}''')
        width = self.parentWidget().width()
        self.setGeometry(0, y, width, _PAGER_HEIGHT)
        prev, nxt = self.buttons
        prev.setEnabled(page > 0)
        nxt.setEnabled(page + 1 < pages)
        text = f'{page + 1}/{pages}'
        self.label.setText(text)
        label = self.label.fontMetrics().horizontalAdvance(text) + 8
        button = min(26, width // 2)
        if label > width - 2 * button:
            label = 0
        self.label.setVisible(bool(label))
        x = (width - 2 * button - label) // 2
        prev.setGeometry(x, 0, button, _PAGER_HEIGHT)
        self.label.setGeometry(x + button, 0, label, _PAGER_HEIGHT)
        nxt.setGeometry(x + button + label, 0, button, _PAGER_HEIGHT)
        self.show()


class _TabCompass(QToolButton):
    """An edge button, not a row: wheel events still belong to the rail."""

    def __init__(self, view):
        super().__init__(view.bar)
        self._theme = None
        self._inset = 0
        self.setAccessibleName('Return to current tab')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.clicked.connect(view._return_to_current)
        self.installEventFilter(view)

    def place(self, glyph, boundary, folder):
        bar = self.parentWidget()
        theme = MainWindow._zen_theme_palette
        width = min(52, bar.width() - 14)
        inset = max(0, (width - 38) // 2)
        if self._theme is not theme or self._inset != inset:
            self._theme, self._inset = theme, inset
            self.setStyleSheet(f'''
                QToolButton {{ background: {theme['lighter_background']}; color: {theme['foreground']};
                              border: 1px solid #58{theme['foreground'][1:]}; border-radius: 11px;
                              padding: 0 0 0 {inset}px; font-size: 14px; font-weight: 600; }}
                QToolButton:hover {{ background: {theme['selection']}; border-color: {theme['accent']}; }}
                QToolButton:pressed {{ background: {theme['background']}; color: {theme['accent']}; }}''')
        index = bar.currentIndex()
        title = bar.page_title(index) or 'Current tab'
        description = f'Return to {title} (tab {index + 1})'
        if folder:
            description += f' at the closed folder {folder}'
        self.setAccessibleDescription(description)
        self.setToolTip(f'<qt>{escape(description)}</qt>')
        # Use the icon already delivered to the tab bar, never WebEngine's
        # favicon driver. A sleeping page keeps the same mark as its rail tile.
        tab = bar._tab_widget().widget(index)
        self.setIcon(MainWindow._zen_tab_logo(tab, bar.tabIcon(index)))
        self.setText(glyph)
        height = min(26, bar.height() - boundary)
        size = 16 if width >= 40 else 12
        self.setIconSize(QSize(size, size))
        pad = min(5, bar.height() - boundary - height)
        # Center the landmark like the reference. In a very narrow rail,
        # keep the adjacent scrollbar gutter unobstructed on either side.
        center = (bar.width() - width) // 2
        west = bar._tab_widget().tabPosition() == QTabWidget.TabPosition.West
        x = min(center, bar.width() - width - 14) if west else max(center, 14)
        y = bar.height() - height - pad if glyph == '↓' else boundary + pad
        self.setGeometry(x, y, width, height)
        self.show()
        self.raise_()


class _RailHandle(QScrollBar):
    """Native slider interaction in a narrow overlay; only its thumb is painted."""

    def __init__(self, view):
        super().__init__(Qt.Orientation.Vertical, view.bar)
        self.view = view
        self.setAccessibleName('Scroll sidebar tabs')
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.setStyleSheet('''
            QScrollBar:vertical { background: transparent; border: none; margin: 0; }
            QScrollBar::handle:vertical { background: transparent; min-height: 26px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
        ''')
        self._opacity = 0.0
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(700)
        self._delay.timeout.connect(self._dim)
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(160)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.valueChanged.connect(self._ink)
        self.valueChanged.connect(self._seek)
        self.sliderPressed.connect(self._hold)
        self.sliderReleased.connect(self.flash)
        self.installEventFilter(view)  # Wheel over the thumb uses the same viewport physics.

    def place(self, boundary, body, limit):
        bar = self.view.bar
        width = 12
        left = bar._tab_widget().tabPosition() == QTabWidget.TabPosition.West
        self.setGeometry(bar.width() - width if left else 0, boundary + 3, width, body - 6)
        with QSignalBlocker(self):
            self.setPageStep(body)
            self.setRange(0, limit)
            self.setValue(self.view.offset)
        self.show()

    def _seek(self, value):
        if value != self.view.offset:  # Ignore updates from wheel, selection and folder anchors.
            self.view._follow_current = False
            self.view._jump(value)

    def _hold(self):
        self.view._follow_current = False
        self.view._jump(self.view.offset)  # Catch a moving thumb exactly where it was pressed.
        self.flash()

    def _ink(self, opacity):
        if opacity != self._opacity:
            self._opacity = opacity
            self.update()

    def flash(self):
        self._fade.stop()
        self._ink(1.0)
        if self.underMouse() or self.isSliderDown():
            self._delay.stop()
        else:
            self._delay.start()

    def _dim(self):
        if self.view._preference and self.view._preference.enabled:
            self._fade.start()
        else:
            self._ink(0.0)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.flash()
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if not self.isSliderDown():
            self._delay.start()
        self.update()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._delay.stop()
        self._fade.stop()
        self._ink(0.0)

    def paintEvent(self, _event):
        if not self._opacity:
            return
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        thumb = self.style().subControlRect(QStyle.ComplexControl.CC_ScrollBar, option,
                                            QStyle.SubControl.SC_ScrollBarSlider, self)
        active = self.underMouse() or self.isSliderDown()
        width = 5 if active else 3
        color = QColor(MainWindow._zen_theme_palette['accent' if active else 'foreground'])
        color.setAlphaF(self._opacity * (.90 if active else .50))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF((self.width() - width) / 2, thumb.y(), width, thumb.height()),
                                width / 2, width / 2)
        painter.end()


class _RailViewport(QObject):
    def __init__(self, bar, preference):
        super().__init__(bar)
        self.bar = bar
        self._preference = preference
        self.offset = self._limit = self._removed = 0
        self._cabinet = self._boundary = 0
        self.route = ''  # Canonical path at the seam; labels alone are not identities.
        self.stations = None
        self.stack_depth = 0.0
        self._seam_start = self._seam_stop = self._tail = 0
        self._indexed_before = None
        self._header_offsets = {}
        self._start = self._capacity = self._rows = 0
        self._pager = None
        self._handle = None
        self._compass = self._direction = None
        self._active_band = self._active_page = self._active_folder = None
        self._folder_anchor = None
        self._full_rail = None
        self._follow_current = True  # Explicit scrolling/paging wins until selection changes.
        self._target = self._position = 0.0
        # Logical position/target never leave the scroll range. Only the body
        # gets the resisted edge extension, including its paint and hit geometry.
        self._pull = self._pull_target = self._velocity = 0.
        self._edge_cap = 0.
        self._cancel_coast()
        self._drawn = 0
        self._touching = False
        self._release = QTimer(self)
        self._release.setSingleShot(True)
        self._release.setInterval(110)  # Wheels without an explicit ScrollEnd.
        self._release.timeout.connect(self._release_edge)
        self._clock = QElapsedTimer()
        self._motion = QTimer(self)
        self._motion.setTimerType(Qt.TimerType.PreciseTimer)
        self._motion.setInterval(16)
        self._motion.timeout.connect(self._advance)
        self.inlet_activity = 0.
        self._inlet_hold = QTimer(self)
        self._inlet_hold.setSingleShot(True)
        self._inlet_hold.setInterval(100)  # Bridge the gaps between wheel or trackpad samples.
        self._inlet_close = QVariantAnimation(self)
        self._inlet_close.setStartValue(1.)
        self._inlet_close.setEndValue(0.)
        self._inlet_close.setDuration(120)
        self._inlet_close.valueChanged.connect(self._settle_inlet)
        self._inlet_hold.timeout.connect(self._inlet_close.start)
        self._layout = QTimer(self)
        self._layout.setSingleShot(True)
        self._layout.timeout.connect(self.refresh_layout)
        bar._zen_rail_viewport = self
        bar.installEventFilter(self)
        bar.currentChanged.connect(self._selected)
        if preference is not None:
            preference.changed.connect(self._motion_changed)
        self.refresh_layout()

    def band(self, index):
        """Native band in content coordinates; Qt may move its origin on any selection."""
        rect = self.bar.tabRect(index)
        visible = getattr(getattr(self.bar, '_zen_spaces', None), 'visible_indices', ())
        if visible:
            rect.translate(0, -self.bar.tabRect(visible[0]).top())
        return rect

    def cabinet_top(self):
        return self._cabinet

    def boundary(self):
        return self._boundary

    def fold_top(self):
        return max(0, self._boundary - 13)

    def body_shift(self):
        return self._removed + self._drawn

    def loose_shift(self):
        return self._start * _PIN_PITCH

    def loose_range(self):
        return self._start, min(self._start + self._capacity, self._rows)

    def loose_visible(self, index):
        spaces = self.bar._zen_spaces
        first, stop = self.loose_range()
        return (first < stop and spaces.paint_rows[first][0][0] <= index <= spaces.paint_rows[stop - 1][0][-1]
                and index in spaces.grid)

    def begin_folder_focus(self):
        """Bookmark the full rail before projection, never the previous focus."""
        self._cancel_edge()
        if self._full_rail is None:
            anchor = self.bar._zen_first_body_item() if self.bar.vertical and self.offset else None
            folder = None
            if anchor and not isinstance(anchor[0], str):
                tab, gap = anchor
                folder = self.bar._zen_spaces.members.get(tab)
                anchor = ref(tab), gap  # A closed page need not live for the duration of focus.
            self._full_rail = _RailBookmark(self._position, self._start, self._follow_current, anchor, folder)
        self._folder_anchor = None
        self._follow_current = False
        self._start = 0
        self._jump(0)

    def end_folder_focus(self):
        """Called after full-rail geometry has been rebuilt, without selecting a tab."""
        mark, self._full_rail = self._full_rail, None
        if mark is None:
            return
        self._follow_current = mark.follow
        if self._capacity:
            self._start = min(mark.loose_start, self._rows - 1) // self._capacity * self._capacity
        self._jump(mark.position)
        if mark.anchor is not None and self.bar.vertical and self.bar._zen_spaces.visible_indices:
            self._restore_folder_place(mark.anchor, mark.folder)
        self._place_pager()
        self._sync_compass(force=True)
        self.bar.update()

    def remember_folder_place(self, renamed=None):
        # Folder edits alone take a snapshot. No bookkeeping on wheel or paint.
        self._cancel_edge()
        if self._full_rail is not None and renamed is not None:
            self._full_rail.rekey(renamed)
        if self.bar.vertical and self.offset:
            self._folder_anchor = self.bar._zen_first_body_item()
            if renamed is not None and self._folder_anchor is not None:
                item, gap = self._folder_anchor
                if isinstance(item, str):
                    self._folder_anchor = renamed.get(item, item), gap

    def heading_strip_top(self, index, band):
        """First heading in a native band; None denotes the trailing empty folders."""
        spaces = self.bar._zen_spaces
        if index is None:
            return band.bottom() + 1 - _SHELF_TAIL - _FOLDER_HEADER * len(spaces.after)
        return band.top() + (_SPACES_HEADER if index == spaces.header_anchors[0] else 0)

    def _index_strips(self, spaces):
        # Spaces publishes a fresh `before` map whenever the grid or headings
        # change. Resizes and selection reveals generally reuse the same index.
        if self._indexed_before is spaces.before:
            return
        self._indexed_before = spaces.before
        self._header_offsets.clear()
        headings = 0
        for index in spaces.header_anchors:
            row = bisect_left(spaces.paint_rows, index, spaces.loose_rows, key=lambda entry: entry[0][0])
            self._header_offsets[index] = headings + row - spaces.loose_rows, row
            headings += len(spaces.before[index])

    def _row_interval(self, y, start, stop, rank, first, last, index_at, path):
        """Find the one painted row (or the gap between two), without materializing rectangles."""
        shift = self.body_shift()
        seam = y - shift
        rect = self.bar._zen_rail_rect
        n = first + bisect_left(range(first, last), seam, key=lambda i: rect(index_at(i)).bottom())
        rank += n - first
        if n < last:
            row = rect(index_at(n))
            if row.top() <= seam:
                return row.top() + shift, row.bottom() + 1 + shift, rank, True, path
            stop = row.top() + shift
        if n > first:
            start = rect(index_at(n - 1)).bottom() + 1 + shift
        return start, stop, rank, False, path

    def _seam_interval(self, spaces, y):
        """Return [start, stop), completed item count, crossing-item flag and canonical folder."""
        anchors, rows = spaces.header_anchors, spaces.paint_rows
        if y >= self._tail:
            # Trailing empty headings and the shelf tail can share the last
            # pin's native band. With no pins, the first ordinary band hosts them.
            start, entries = self._tail, spaces.after
            rank = len(spaces.heading_slots) + len(rows) - spaces.loose_rows - len(entries)
            end = start + len(entries) * _FOLDER_HEADER
            if y >= end:
                if getattr(spaces, 'focus_root', None) is not None:
                    # Even an ordinary padding host is not an ordinary row here.
                    return end, float('inf'), rank + len(entries), False, ''
                visible = spaces.visible_indices
                first = bisect_left(visible, spaces.pin_total)
                stop = len(visible)
                if visible[-1] >= self.bar.count():  # A close can precede the queued regroup.
                    stop = bisect_left(visible, self.bar.count(), first)
                return self._row_interval(y, end, float('inf'), rank + len(entries),
                                          first, stop, visible.__getitem__, '')
        else:
            def strip_top(index):
                return self.heading_strip_top(index, self.band(index))

            n = bisect_right(anchors, y, key=strip_top)
            stop = strip_top(anchors[n]) if n < len(anchors) else self._tail
            if not n:
                return 0, stop, 0, False, ''
            index = anchors[n - 1]
            start, entries = strip_top(index), spaces.before[index]
            rank, first = self._header_offsets[index]
            end = start + len(entries) * _FOLDER_HEADER
            if y >= end:
                last = self._header_offsets[anchors[n]][1] if n < len(anchors) else len(rows)
                path, count = entries[-1]
                return self._row_interval(y, end, stop, rank + len(entries), first, last,
                                          lambda i: rows[i][0][0],
                                          path if count and not spaces.is_folded(path) else '')
        slot = (y - start) // _FOLDER_HEADER
        start += slot * _FOLDER_HEADER
        return start, start + _FOLDER_HEADER, rank + slot, True, entries[slot][0].rpartition('/')[0]

    def _sync_header(self, spaces, *, layout=False):
        previous = self.route
        if not self.bar.vertical or not getattr(spaces, 'visible_indices', ()):
            changed = bool(self.route or self.stack_depth)
            self.route, self.stack_depth = '', 0.0
            if self.stations is not None and (layout or previous):
                self.stations.place()
            return changed
        y = self._boundary + self.body_shift()
        if not self._seam_start <= y < self._seam_stop:
            (self._seam_start, self._seam_stop, self._rank, self._crossing,
             self.route) = self._seam_interval(spaces, y)
        changed = previous != self.route
        if self.stations is not None and (layout or changed):
            self.stations.place()
        depth = float(self._rank)
        if self._crossing and self._preference and self._preference.enabled:
            depth += (y - self._seam_start) / (self._seam_stop - self._seam_start)
        changed |= depth != self.stack_depth
        self.stack_depth = depth
        return changed

    def _heading_top(self, path):
        """Painted heading top at zero offset, including loose-pager compression."""
        spaces = self.bar._zen_spaces
        anchor, slot = spaces.heading_slots[path]
        band = self.band(spaces.last if anchor is None else anchor)
        return self.heading_strip_top(anchor, band) + slot * _FOLDER_HEADER - self._removed

    def scroll_to_station(self, path):
        if path and path not in self.bar._zen_spaces.heading_slots:
            return
        self._follow_current = False
        self._glide_to(self._heading_top(path) - self._boundary if path else 0)

    def _restore_folder_place(self, anchor, fallback=None):
        item, gap = anchor
        bar = self.bar
        spaces = bar._zen_spaces
        if not isinstance(item, str):
            if isinstance(item, ref):
                item = item()
            index = -1 if item is None or sip.isdeleted(item) else spaces.tabs.indexOf(item)
            if (index >= spaces.loose_total and bar.isTabVisible(index)
                    and not (getattr(spaces, 'focus_root', None) is not None and spaces.outside_focus(index))):
                if index not in spaces.folded_rows:
                    top = bar._zen_rail_rect(index).top()
                    self._shift_scroll(top - self._boundary - gap)
                    return
                fallback = spaces.members[item]
            item, gap = fallback, max(0, gap)
        if item and getattr(spaces, 'section_collapsed', False):
            self._jump(0)  # A vanished folder's nearest visible ancestor is the fixed title.
            return
        path = item
        while path and path not in spaces.visible_owner:
            path = path.rpartition('/')[0]
        owner = spaces.visible_owner.get(path)
        if owner in spaces.heading_slots:
            top = self._heading_top(owner) - self.offset
            self._shift_scroll(top - self._boundary - (gap if owner == item else max(0, gap)))

    def _shift_scroll(self, delta):
        # Translate both ends of an in-flight glide, not its speed or timer.
        self._target = max(0, min(self._target + delta, self._limit))
        self._move(max(0, min(self._position + delta, self._limit)))

    def refresh_layout(self):
        bar = self.bar
        anchor, self._folder_anchor = self._folder_anchor, None
        spaces = getattr(bar, '_zen_spaces', None)
        sound = getattr(bar, '_zen_sound', None)
        if sound is not None:
            sound.sync_folders()
        visible = getattr(spaces, 'visible_indices', ())
        self._seam_start = self._seam_stop = 0
        if not bar.vertical or not visible:
            self._indexed_before = None
            self._header_offsets.clear()
            if self._pager is not None:
                self._pager.hide()
            self._start = self._capacity = self._rows = 0
            self._cabinet = self._boundary = self._removed = self._limit = 0
            self._edge_cap = 0.
            self._active_band = self._active_page = self._active_folder = None
            self._sync_compass()
            self._jump(0)
            self._sync_header(spaces, layout=True)
            bar.update()  # Clear the previous header even when offset was already zero.
            if self._handle is not None:
                self._handle.hide()
            return

        # Headings can borrow the first normal band's top or the last loose
        # band's bottom. Neither band's entire height belongs to the fixed area.
        end = self.band(visible[-1]).bottom() + 1
        old_boundary, old_limit = self._boundary, self._limit
        old_band, old_page = self._active_band, self._active_page
        folders = bool(spaces.names)
        section_closed = getattr(spaces, 'section_collapsed', False)
        if section_closed:
            host = self.band(spaces.last)
            cabinet = host.bottom() + 1 - _SPACES_HEADER if spaces.shelf_has_pins else host.top()
        elif spaces.before:
            cabinet = self.band(spaces.header_anchors[0]).top()
        elif spaces.after and spaces.last >= 0:
            cabinet = (self.band(spaces.last).bottom() + 1 - _SHELF_TAIL
                       - _FOLDER_HEADER * len(spaces.after) - _SPACES_HEADER)
        elif spaces.last >= 0:
            cabinet = self.band(spaces.last).bottom() + 1
        else:
            cabinet = 0
        fixed = cabinet + (_TITLE_END if folders else 0)
        height = bar.height()
        rows = spaces.loose_rows
        # Leave roughly three regular rows available when there's actually that
        # much body content. Don't page a shelf that fits along with its body.
        reserve = max(0, min(end - fixed, height // 3, 120))
        capacity = rows
        if rows > 1 and fixed + reserve > height:
            free = height - reserve - (fixed - rows * _PIN_PITCH) - _PAGER_HEIGHT
            capacity = max(1, min(rows, free // _PIN_PITCH))
        self._capacity, self._rows = capacity, rows
        self._removed = (rows - capacity) * _PIN_PITCH - _PAGER_HEIGHT if capacity < rows else 0
        self._cabinet = cabinet - self._removed
        self._boundary = fixed - self._removed
        self._limit = max(0, end - self._removed - height)
        # A short list can yield without acquiring a logical scroll range.
        # Keep at least half of a lone row on screen; a fixed-only shelf stays put.
        self._edge_cap = max(0., min(32., (height - self._boundary) * .12, (end - fixed) * .5))
        self._start = min(self._start, rows - 1) // capacity * capacity if capacity else 0
        strips_changed = spaces.before is not self._indexed_before
        self._index_strips(spaces)
        if not folders:
            self._tail = fixed
        elif section_closed:
            self._tail = cabinet + _SPACES_HEADER
        elif getattr(spaces, 'shelf_has_pins', spaces.pin_total):
            self._tail = self.heading_strip_top(None, self.band(spaces.last))
        else:
            self._tail = cabinet + _SPACES_HEADER + _FOLDER_HEADER * len(spaces.before[spaces.first])
        if not self._edge_cap:
            self._jump(0)
        elif strips_changed or old_boundary != self._boundary or old_limit != self._limit or anchor is not None:
            self._cancel_edge()
        self._locate_current()
        if anchor is not None:
            self._follow_current = False
            self._restore_folder_place(anchor)
        if self._target > self._limit or self._position > self._limit:
            self._jump(min(self._target, self._limit))
        # A queued duplicate layout must not pull a restored bookmark to a
        # tab selected while focused. Follow future selections and reflows.
        if self._follow_current and (old_band != self._active_band or old_page != self._active_page
                                     or old_boundary != self._boundary or old_limit != self._limit):
            self._reveal()
        self._place_pager()
        body = height - self._boundary
        if self._limit and body > 8:
            if self._handle is None:
                self._handle = _RailHandle(self)
            self._handle.place(self._boundary, body, self._limit)
        elif self._handle is not None:
            self._handle.hide()
        self._sync_header(spaces, layout=True)
        self._sync_compass(force=True)
        bar.update()

    def _place_pager(self):
        if self._capacity >= self._rows:
            if self._pager is not None:
                self._pager.hide()
            return
        if self._pager is None:
            self._pager = _PinPager(self)
        # No cabinet: the shelf retains its native tail *after* the strip.
        tail = 0 if self.bar._zen_spaces.names else _SHELF_TAIL
        y = self._cabinet - tail - _PAGER_HEIGHT
        self._pager.place(y, self._start // self._capacity,
                          (self._rows + self._capacity - 1) // self._capacity)

    def turn_page(self, direction):
        start = self._start + direction * self._capacity
        if 0 <= start < self._rows:
            self._cancel_edge()
            self._follow_current = False
            self._start = start
            self._place_pager()
            self._sync_compass()
            self.bar.update(0, 0, self.bar.width(), self._boundary)

    def _selected(self, _index):
        self._follow_current = True
        self._active_band = self._active_page = self._active_folder = None
        self._sync_compass()
        self._jump(self.offset)
        # Native insertion and split selection can change visibility *after*
        # currentChanged; use the settled layout rather than the old row index.
        self._layout.start(0)

    def _locate_current(self):
        """Cache only the active target, in unscrolled coordinates, once per layout."""
        self._active_band = self._active_page = self._active_folder = None
        bar = self.bar
        index = bar.currentIndex()
        spaces = bar._zen_spaces
        if (not 0 <= index < bar.count() or not bar.isTabVisible(index)
                or (getattr(spaces, 'focus_root', None) is not None and spaces.outside_focus(index))):
            return
        if index < spaces.loose_total:
            if self._capacity and self._capacity < self._rows and index in spaces.grid:
                row = bisect_left(spaces.paint_rows, spaces.grid[index][0], hi=self._rows,
                                  key=lambda entry: entry[0][0])
                self._active_page = row // self._capacity * self._capacity
        elif index in spaces.folded_rows:
            if getattr(spaces, 'section_collapsed', False):
                return  # Only the cabinet is displayed; no folder heading to reveal.
            self._active_folder = spaces.visible_owner[spaces.members[spaces.tabs.widget(index)]]
            top = self._heading_top(self._active_folder)
            self._active_band = top, top + _FOLDER_HEADER
        else:
            rect = bar._zen_rail_rect(index)
            if not rect.isEmpty():
                self._active_band = rect.top() + self._drawn, rect.bottom() + 1 + self._drawn

    def _sync_compass(self, force=False):
        glyph = None
        if self.bar.width() >= 48 and self.bar.height() - self._boundary >= 21:
            if self._active_band is not None:
                top, end = self._active_band
                if end <= self.offset + self._boundary:
                    glyph = '↑'
                elif top >= self.offset + self.bar.height():
                    glyph = '↓'
            elif self._active_page is not None and self._active_page != self._start:
                glyph = '←' if self._active_page < self._start else '→'
        if self._direction == glyph and not force:
            return
        self._direction = glyph
        if glyph is not None:
            if self._compass is None:
                self._compass = _TabCompass(self)
            self._compass.place(glyph, self._boundary, self._active_folder)
        elif self._compass is not None:
            self._compass.hide()

    def _return_to_current(self):
        self._cancel_edge()
        self._locate_current()
        self._reveal(glide=True)
        self._sync_compass()

    def _reveal(self, glide=False):
        if self._active_page is not None:
            self._start = self._active_page
            if glide:
                self._place_pager()
                self.bar.update(0, 0, self.bar.width(), self._boundary)
        elif self._active_band is not None:
            top, end = self._active_band
            if top < self.offset + self._boundary:
                value = top - self._boundary
            elif end > self.offset + self.bar.height():
                value = min(top - self._boundary, end - self.bar.height())
            else:
                return
            (self._glide_to if glide else self._jump)(value)

    def _settle_inlet(self, activity):
        self.inlet_activity = activity
        top = self.fold_top()
        self.bar.update(0, top, self.bar.width(), self._boundary + 24 - top)

    def _stop_inlet(self):
        self._inlet_hold.stop()
        self._inlet_close.stop()
        self.inlet_activity = 0.

    def _move(self, value):
        self._position = max(0., min(value, self._limit))
        self._pull = value - self._position
        offset = round(self._position)
        if offset != self.offset:
            self.offset = offset
            if self._handle is not None and offset <= self._handle.maximum():
                self._handle.setValue(offset)
            self._sync_compass()
        drawn = round(value)
        if drawn != self._drawn:
            self._drawn = drawn
            spaces = getattr(self.bar, '_zen_spaces', None)
            changed = self._sync_header(spaces)
            top = self._boundary
            if spaces is not None and spaces.names:
                top = self._cabinet if changed else self.fold_top()
                # All input paths meet here, after rounding and clamping. A held
                # thumb, empty wheel phase or unchanged layout is not movement.
                if self.stack_depth % 1:
                    self._inlet_close.stop()
                    self.inlet_activity = 1.
                    self._inlet_hold.start()
                elif self.inlet_activity:
                    self._stop_inlet()
            self.bar.update(0, top, self.bar.width(), max(0, self.bar.height() - top))

    def _cancel_coast(self):
        self._carry = 0.
        self._last_notch = -inf
        self._last_notch_delta = 0.

    def _resist(self, travel, held=0.):
        cap = self._edge_cap
        return copysign(cap - (cap - held) * exp(-(abs(travel) - held) / (cap * 2.5)), travel)

    def _jump(self, value):
        self._cancel_coast()
        self._motion.stop()
        self._release.stop()
        self._touching = False
        self._pull_target = self._velocity = 0.
        self._target = max(0, min(value, self._limit))
        self._move(self._target)

    def _cancel_edge(self):
        if self._pull or self._pull_target:
            self._jump(self._position)

    def scroll_by(self, delta):
        """Drag autoscroll is a bounded seek, not an elastic wheel gesture."""
        before = self.offset
        if delta:
            self._follow_current = False
            self._jump(self._position + delta)
        return self.offset != before

    def _advance(self):
        # Exact critically damped spring over one frame. Same-direction pulses
        # preserve speed; a stalled window doesn't catch up in a single leap.
        dt = min(32, self._clock.restart())
        if self._carry:
            # Feed a decaying distance into the existing glide, not a second
            # timer or a delayed release impulse. New input can catch it immediately.
            rest = self._carry * exp(-dt / _COAST_MS)
            if abs(rest) < .5:
                rest = 0.
            value = self._target + self._carry - rest
            target = max(0., min(value, self._limit))
            if target != value:
                self._pull_target = self._resist(value - target + rest)
                rest = 0.
            self._target, self._carry = target, rest
        target = self._target + self._pull_target
        error = self._position + self._pull - target
        rate = _SPRING_RATE
        slope = self._velocity + rate * error
        decay = exp(-rate * dt)
        remaining = (error + slope * dt) * decay
        if abs(remaining) < .18 or remaining * error <= 0:
            if not self._carry:
                self._motion.stop()
            self._velocity = 0.
            self._move(target)
        else:
            self._velocity = (self._velocity - rate * slope * dt) * decay
            self._move(target + remaining)
        if self._pull and self._pull_target and not self._touching and not self._release.isActive():
            self._release.start()

    def _animate(self):
        distance = (self._target - self._position) + (self._pull_target - self._pull)
        if self._velocity * distance <= 0:
            self._velocity = 0.
        if not distance:
            self._motion.stop()
        elif not self._motion.isActive():
            self._clock.start()
            self._motion.start()

    def _release_edge(self):
        if self._pull_target:
            self._release.stop()
            self._pull_target = 0.
            self._animate()

    def _motion_changed(self, enabled):
        if not enabled:
            self._jump(self._target)
            self._stop_inlet()
            if self._handle is not None and self._handle._fade.state() == QVariantAnimation.State.Running:
                self._handle._fade.stop()
                self._handle._ink(0.0)
        spaces = getattr(self.bar, '_zen_spaces', None)
        self._sync_header(spaces)
        if spaces is not None and spaces.names:
            self.bar.update(0, self._cabinet, self.bar.width(), self.bar.height() - self._cabinet)

    def _glide_to(self, value):
        self._cancel_coast()
        self._release.stop()
        self._touching = False
        self._pull_target = 0.
        self._target = max(0, min(value, self._limit))
        if not self._preference or not self._preference.enabled:
            self._jump(self._target)
        else:
            self._animate()

    def _wheel_step(self, delta, direct, momentum, notch=0.):
        if not self._edge_cap:
            return
        self._follow_current = False
        if not self._preference or not self._preference.enabled:
            self._jump(self._position + delta)
            return
        current = self._position + self._pull
        if momentum and (current <= 0 and delta < 0 or current >= self._limit and delta > 0):
            # Native inertia has reached its stop. Don't repeatedly kick our
            # recoil with the platform's diminishing tail of outward samples.
            # ScrollMomentum releases any existing extension below.
            return
        base = current if direct else self._target + self._pull_target
        self._carry = 0.
        if direct:
            self._last_notch = -inf
        if (base - current) * delta < 0:
            base = current  # Never pay down the previous direction's queued notches.
        value = base + delta
        if not direct:
            body = self.bar.height() - self._boundary
            now = monotonic()
            gap, self._last_notch = now - self._last_notch, now
            # A fast spring can finish between detents of the same flick.
            # Detect a burst from the input direction, not unfinished travel.
            burst = gap < .12 and self._last_notch_delta * delta > 0
            self._last_notch_delta = delta
            # Always allow one full detent. Bound queued travel in detents and
            # viewport heights so a faster wheel still reverses on the next frame.
            lead = max(notch, 3 * min(notch, body))
            value = max(current - lead, min(current + lead, value))
            if burst and 0 < value < self._limit and not self._pull:
                # Project only the latest cadence; don't stack one flick per tick.
                room = max(0., 4 * body - abs(value - current))
                self._carry = copysign(min(room, 2 * notch, abs(delta) * min(2.4, .105 / max(.016, gap))), delta)
        self._target = max(0., min(value, self._limit))
        self._pull_target = value - self._target
        if self._pull_target * delta > 0:
            # Compress outward travel only; reversal stays direct.
            held = max(0., copysign(1., delta) * (base - self._target))
            self._pull_target = self._resist(self._pull_target, held)
        if direct:
            self._motion.stop()
            self._velocity = 0.
            self._move(self._target + self._pull_target)
        else:
            if not self._pull:
                # Accelerate the in-range part even if this notch will hit an
                # edge. A notch starting at the edge still stretches from rest.
                self._velocity = 1.8 * (self._target - current) * _SPRING_RATE
            self._animate()
        if self._pull_target and self._pull and not self._touching:
            self._release.start()
        else:
            self._release.stop()

    def _wheel(self, event):
        if self.stations is not None:
            self.stations.cancel_press()
        pixels, angle, phase = event.pixelDelta(), event.angleDelta().y(), event.phase()
        momentum = phase == Qt.ScrollPhase.ScrollMomentum
        if phase == Qt.ScrollPhase.ScrollBegin:
            # A new finger contact catches the presented surface. If the
            # platform reports phases, hold a stationary pull until lift.
            self._cancel_coast()
            self._touching = True
            self._release.stop()
            self._motion.stop()
            self._velocity = 0.
            self._target, self._pull_target = self._position, self._pull
        elif phase != Qt.ScrollPhase.ScrollUpdate:
            self._touching = False
        if pixels.y() or (pixels.isNull() and angle):
            if self._handle is not None and self._handle.isVisible():
                self._handle.flash()
            # Some backends send a small pixel delta alongside a full mouse
            # detent. Only the latter expresses the user's wheel-line setting.
            if pixels.y() and not (angle and phase == Qt.ScrollPhase.NoScrollPhase
                                   and event.pointingDevice().type() == QInputDevice.DeviceType.Mouse):
                self._wheel_step(-pixels.y() * _TOUCHPAD_GAIN, True, momentum)
            else:
                notch = QApplication.wheelScrollLines() * self.bar.fontMetrics().height() * _WHEEL_GAIN
                if notch and angle:
                    self._wheel_step(-angle / 120 * notch, momentum, momentum, notch)
        if momentum or phase == Qt.ScrollPhase.ScrollEnd:
            self._release_edge()
        event.accept()  # Even at an edge: never pass the gesture to native tab switching.
        return True

    def eventFilter(self, watched, event):
        kind = event.type()
        wheel = kind == QEvent.Type.Wheel
        handle_button = watched is self._handle and kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease)
        if (wheel or handle_button) and self.bar.vertical:
            peek = getattr(self.bar, '_zen_tab_peek', None)
            if peek is not None:
                peek.pause_hover(event.globalPosition().toPoint(), held=kind == QEvent.Type.MouseButtonPress)
            if wheel:
                return self._wheel(event)
        if watched is self.bar:
            if kind in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest,
                        QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
                self._layout.start(0)
            elif kind == QEvent.Type.Hide:
                self._jump(self._target)
                self._stop_inlet()
        return False

    def dispose(self):
        self._layout.stop()
        self._motion.stop()
        self._release.stop()
        self._stop_inlet()
        if self.stations is not None:
            self.stations.dispose()
        self.bar.removeEventFilter(self)
        self.bar.currentChanged.disconnect(self._selected)
        if self._preference is not None:
            self._preference.changed.disconnect(self._motion_changed)
        if self._pager is not None:
            self._pager.hide()
            self._pager.deleteLater()
        if self._handle is not None:
            self._handle.hide()
            self._handle.deleteLater()
        if self._compass is not None:
            self._compass.hide()
            self._compass.deleteLater()
        self.deleteLater()


def _install(bar, preference):
    previous = getattr(bar, '_zen_rail_viewport', None)
    if previous is not None:
        previous.dispose()
    return _RailViewport(bar, preference)


MainWindow._zen_rail_viewport_install = staticmethod(_install)
