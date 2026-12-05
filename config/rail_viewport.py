"""Scroll the painted rail, not QTabBar's selection or its native layout."""

from bisect import bisect_left, bisect_right
from math import exp

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import QElapsedTimer, QEvent, QObject, QTimer, Qt
from qutebrowser.qt.widgets import QApplication, QLabel, QToolButton, QWidget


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


class _RailViewport(QObject):
    def __init__(self, bar, preference):
        super().__init__(bar)
        self.bar = bar
        self._preference = preference
        self.offset = self._limit = self._removed = 0
        self._cabinet = self._boundary = 0
        self._start = self._capacity = self._rows = 0
        self._pager = None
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

    def refresh_layout(self):
        bar = self.bar
        spaces = getattr(bar, '_zen_spaces', None)
        visible = getattr(spaces, 'visible_indices', ())
        if not bar.vertical or not visible:
            if self._pager is not None:
                self._pager.hide()
            self._start = self._capacity = self._rows = 0
            self._cabinet = self._boundary = self._removed = self._limit = 0
            self._jump(0)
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
        if self._target > self._limit or self.offset > self._limit:
            self._jump(min(self._target, self._limit))
        if self._follow_current:
            self._reveal(bar.currentIndex())
        self._place_pager()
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

    def _wheel(self, event):
        pixels = event.pixelDelta()
        if not pixels.isNull():
            self.scroll_by(-pixels.y())  # Trackpads already supply timed pixels/inertia.
        elif (angle := event.angleDelta().y()):
            delta = -angle / 120 * QApplication.wheelScrollLines() * self.bar.fontMetrics().height()
            self._follow_current = False
            self._target = max(0, min(self._target + delta, self._limit))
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
        self.deleteLater()


def _install(bar, preference):
    previous = getattr(bar, '_zen_rail_viewport', None)
    if previous is not None:
        previous.dispose()
    return _RailViewport(bar, preference)


MainWindow._zen_rail_viewport_install = staticmethod(_install)
