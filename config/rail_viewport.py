"""Scroll the painted rail, not QTabBar's selection or its native layout."""

from bisect import bisect_left, bisect_right
from math import exp

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import (
    QElapsedTimer, QEvent, QObject, QRectF, QSignalBlocker, QTimer, Qt, QVariantAnimation,
)
from qutebrowser.qt.gui import QColor, QPainter
from qutebrowser.qt.widgets import (
    QApplication, QLabel, QScrollBar, QStyle, QStyleOptionSlider, QTabWidget, QToolButton, QWidget,
)


_LOOSE_TOP, _SHELF_TAIL, _PIN_GAP, _PIN_HEIGHT, _SPACES_HEADER, _FOLDER_HEADER = (
    MainWindow._zen_rail_metrics
) = (6, 17, 9, 41, 42, 31)
_PIN_PITCH = _PIN_HEIGHT + _PIN_GAP
_TITLE_END = 37  # Cabinet inset (5.5) + underline offset (30) + line thickness.
_PAGER_HEIGHT = 22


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
        self._start = self._capacity = self._rows = 0
        self._pager = None
        self._handle = None
        self._folder_anchor = None
        self._follow_current = True  # Explicit scrolling/paging wins until selection changes.
        self._target = self._position = 0.0
        self._clock = QElapsedTimer()
        self._motion = QTimer(self)
        self._motion.setTimerType(Qt.TimerType.PreciseTimer)
        self._motion.setInterval(16)
        self._motion.timeout.connect(self._advance)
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

    def body_shift(self):
        return self._removed + self.offset

    def loose_shift(self):
        return self._start * _PIN_PITCH

    def loose_range(self):
        return self._start, min(self._start + self._capacity, self._rows)

    def loose_visible(self, index):
        spaces = self.bar._zen_spaces
        first, stop = self.loose_range()
        return (first < stop and spaces.paint_rows[first][0][0] <= index <= spaces.paint_rows[stop - 1][0][-1]
                and index in spaces.grid)

    def remember_folder_place(self):
        # Folder edits alone take a snapshot. No bookkeeping on wheel or paint.
        if self.bar.vertical and self.offset:
            self._folder_anchor = self.bar._zen_first_body_item()

    def heading_strip_top(self, index, band):
        """First heading in a native band; None denotes the trailing empty folders."""
        spaces = self.bar._zen_spaces
        if index is None:
            return band.bottom() + 1 - _SHELF_TAIL - _FOLDER_HEADER * len(spaces.after)
        return band.top() + (_SPACES_HEADER if index == spaces.header_anchors[0] else 0)

    def _restore_folder_place(self, anchor):
        item, gap = anchor
        bar = self.bar
        spaces = bar._zen_spaces
        if not isinstance(item, str):
            index = spaces.tabs.indexOf(item)
            if index < spaces.loose_total or not bar.isTabVisible(index):
                return  # A pin moved into the stationary shelf.
            if index not in spaces.folded_rows:
                top = bar._zen_rail_rect(index).top()
                self._shift_scroll(top - self._boundary - gap)
                return
            item = spaces.members[item]
            gap = max(0, gap)
        owner = spaces.visible_owner.get(item)
        if owner is None:  # A deleted subfolder can still land on its parent.
            owner = spaces.visible_owner.get(item.rpartition('/')[0])
        if owner is not None:
            index, slot = spaces.heading_slots[owner]
            band = self.band(spaces.last if index is None else index)
            top = self.heading_strip_top(index, band) + slot * _FOLDER_HEADER - self.body_shift()
            self._shift_scroll(top - self._boundary - (gap if owner == item else max(0, gap)))

    def _shift_scroll(self, delta):
        # Translate both ends of an in-flight glide, not its speed or timer.
        self._target = max(0, min(self._target + delta, self._limit))
        self._move(max(0, min(self._position + delta, self._limit)))

    def refresh_layout(self):
        bar = self.bar
        anchor, self._folder_anchor = self._folder_anchor, None
        spaces = getattr(bar, '_zen_spaces', None)
        visible = getattr(spaces, 'visible_indices', ())
        if not bar.vertical or not visible:
            if self._pager is not None:
                self._pager.hide()
            self._start = self._capacity = self._rows = 0
            self._cabinet = self._boundary = self._removed = self._limit = 0
            self._jump(0)
            if self._handle is not None:
                self._handle.hide()
            return

        # Headings can borrow the first normal band's top or the last loose
        # band's bottom. Neither band's entire height belongs to the fixed area.
        end = self.band(visible[-1]).bottom() + 1
        folders = bool(spaces.names)
        if spaces.before:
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
        self._start = min(self._start, rows - 1) // capacity * capacity if capacity else 0
        if anchor is not None:
            self._follow_current = False
            self._restore_folder_place(anchor)
        if self._target > self._limit or self.offset > self._limit:
            self._jump(min(self._target, self._limit))
        if self._follow_current:
            self._reveal(bar.currentIndex())
        self._place_pager()
        body = height - self._boundary
        if self._limit and body > 8:
            if self._handle is None:
                self._handle = _RailHandle(self)
            self._handle.place(self._boundary, body, self._limit)
        elif self._handle is not None:
            self._handle.hide()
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
            self._follow_current = False
            self._start = start
            self._place_pager()
            self.bar.update(0, 0, self.bar.width(), self._boundary)

    def _selected(self, _index):
        self._follow_current = True
        self._jump(self.offset)
        # Native insertion and split selection can change visibility *after*
        # currentChanged; use the settled layout rather than the old row index.
        self._layout.start(0)

    def _reveal(self, index):
        bar = self.bar
        spaces = bar._zen_spaces
        if not 0 <= index < bar.count() or not bar.isTabVisible(index):
            return
        if index < spaces.loose_total:
            if self._capacity and self._capacity < self._rows and index in spaces.grid:
                row = bisect_left(spaces.paint_rows, spaces.grid[index][0], hi=self._rows,
                                  key=lambda entry: entry[0][0])
                self._start = row // self._capacity * self._capacity
            return
        if index in spaces.folded_rows:
            # All rows of a folded subtree belong to the last heading at its
            # anchor. Reveal the heading, never unhide the live tabs themselves.
            anchors = spaces.header_anchors
            anchor = anchors[bisect_right(anchors, index) - 1]
            top = (self.band(anchor).top() - self.body_shift()
                   + (_SPACES_HEADER if anchor == anchors[0] else 0)
                   + (len(spaces.before[anchor]) - 1) * _FOLDER_HEADER)
            end = top + _FOLDER_HEADER
        else:
            rect = bar._zen_rail_rect(index)
            if rect.isEmpty():
                return
            top, end = rect.top(), rect.bottom() + 1
        if top < self._boundary:
            self._jump(self.offset + top - self._boundary)
        elif end > bar.height():
            self._jump(self.offset + min(top - self._boundary, end - bar.height()))

    def _move(self, value):
        self._position = value
        offset = round(value)
        if offset != self.offset:
            self.offset = offset
            if self._handle is not None and offset <= self._handle.maximum():
                self._handle.setValue(offset)
            self.bar.update(0, self._boundary, self.bar.width(), max(0, self.bar.height() - self._boundary))

    def _jump(self, value):
        self._motion.stop()
        self._target = max(0, min(value, self._limit))
        self._move(self._target)

    def scroll_by(self, delta):
        """Drag or direct pixel input: move the body immediately, positive towards its end."""
        before = self.offset
        if delta:
            self._follow_current = False
            self._jump(self._position + delta)
        return self.offset != before

    def _advance(self):
        # Retarget without restarting an animation on every high-resolution
        # wheel pulse. Use elapsed time so a busy UI doesn't slow the gesture.
        weight = exp(-self._clock.restart() / 43)
        value = self._target + (self._position - self._target) * weight
        if abs(self._target - value) < .5:
            self._jump(self._target)
        else:
            self._move(value)

    def _motion_changed(self, enabled):
        if not enabled:
            self._jump(self._target)
            if self._handle is not None and self._handle._fade.state() == QVariantAnimation.State.Running:
                self._handle._fade.stop()
                self._handle._ink(0.0)

    def _wheel(self, event):
        pixels = event.pixelDelta()
        if self._handle is not None and self._handle.isVisible() and (pixels.y() or event.angleDelta().y()):
            self._handle.flash()
        if not pixels.isNull():
            self.scroll_by(-pixels.y())  # Trackpads already supply timed pixels/inertia.
        elif (angle := event.angleDelta().y()):
            delta = -angle / 120 * QApplication.wheelScrollLines() * self.bar.fontMetrics().height()
            self._follow_current = False
            # Accumulate notches in the same direction. A reversal cancels
            # untravelled distance without restarting the frame timer.
            base = self._target
            if (base - self._position) * delta < 0:
                base = self._position
            self._target = max(0, min(base + delta, self._limit))
            if not self._preference or not self._preference.enabled:
                self._jump(self._target)
            elif self._target != self._position and not self._motion.isActive():
                self._clock.start()
                self._motion.start()
        event.accept()  # Even at an edge: never pass the gesture to native tab switching.
        return True

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind == QEvent.Type.Wheel and self.bar.vertical:
            return self._wheel(event)
        if watched is self.bar:
            if kind in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest,
                        QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
                self._layout.start(0)
            elif kind == QEvent.Type.Hide:
                self._jump(self._target)
        return False

    def dispose(self):
        self._layout.stop()
        self._motion.stop()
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
        self.deleteLater()


def _install(bar, preference):
    previous = getattr(bar, '_zen_rail_viewport', None)
    if previous is not None:
        previous.dispose()
    return _RailViewport(bar, preference)


MainWindow._zen_rail_viewport_install = staticmethod(_install)
