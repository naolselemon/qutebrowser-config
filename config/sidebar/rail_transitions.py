"""Briefly animate the two painted layouts, never the native tab geometry."""

from bisect import bisect_left

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QEasingCurve, QEvent, QRect, QRectF, Qt, QTimer, QVariantAnimation
from qutebrowser.qt.gui import QPainter
from qutebrowser.qt.widgets import QWidget


_PIN_HEIGHT = MainWindow._zen_rail_metrics[3]
_HEADING = MainWindow._zen_rail_metrics[-1]
_INPUT = (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick, QEvent.Type.Wheel,
          QEvent.Type.TouchBegin, QEvent.Type.DragEnter, QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)


def _tail(bar):
    """The first ordinary row's title strip, or the end of the last card."""
    view = bar._zen_rail_viewport
    if view._tabs_top is not None:
        return view._tabs_top - view.body_shift()
    return view._tail + len(bar._zen_spaces.after) * _HEADING - view.body_shift()


def _pins(bar):
    """Only the exposed grid page and visible filed rows. Never retain a tab."""
    view, spaces = bar._zen_rail_viewport, bar._zen_spaces
    rows = spaces.paint_rows
    rect = bar._zen_rail_rect
    cells = {}
    for i in range(*view.loose_range()):
        for index in rows[i][0]:
            cells[id(spaces.tabs.widget(index))] = rect(index)
    first = bisect_left(rows, view.boundary(), spaces.loose_rows, key=lambda row: rect(row[0][0]).top())
    for i in range(first, len(rows)):
        index = rows[i][0][0]
        box = rect(index)
        if box.bottom() >= bar.height():
            break
        cells[id(spaces.tabs.widget(index))] = box.adjusted(-9, 0, 3, 0)
    pager = view._pager
    edge = pager.y() if pager is not None and pager.isVisible() else view.cabinet_top()
    return cells, edge


def _draw(painter, image, source, dest):
    # The paint device uses logical coordinates; pixmap source rectangles don't.
    scale = image.devicePixelRatio()
    painter.drawPixmap(QRectF(dest), image, QRectF(source.x() * scale, source.y() * scale,
                                                 source.width() * scale, source.height() * scale))


def _tile(painter, image, source, dest):
    """Resize a loose tile without stretching its favicon, number or corners."""
    w, new = source.width(), dest.width()
    if w == new or min(w, new) < 52:
        _draw(painter, image, source, dest)
        return
    # Keep the middle and two end caps at native size. Only tint in between stretches.
    old_edges = (0, 11, w // 2 - 14, w // 2 + 14, w - 11, w)
    new_edges = (0, 11, new // 2 - 14, new // 2 + 14, new - 11, new)
    for i in range(5):
        _draw(painter, image, source.adjusted(old_edges[i], 0, old_edges[i + 1] - w, 0),
              dest.adjusted(new_edges[i], 0, new_edges[i + 1] - new, 0))


class _RailTransitions(QWidget):
    def __init__(self, window, preference):
        bar = window.tabbed_browser.widget.tab_bar()
        # Sibling inside TabWidget: clipped exactly like the rail, below the
        # window's command deck and toasts. A bar.grab() still paints live state.
        super().__init__(bar.parentWidget())
        self.setObjectName('zen-rail-transitions')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()
        self._bar = bar
        self._preference = preference
        self._before = self._after = self._old_grid = self._new_grid = None
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.timeout.connect(self._play)
        self._motion = QVariantAnimation(self)
        self._motion.setDuration(160)
        self._motion.setStartValue(0.)
        self._motion.setEndValue(1.)
        self._motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._motion.valueChanged.connect(self._advance)
        self._motion.finished.connect(self.cancel)
        preference.changed.connect(self.cancel)

    def _available(self):
        bar = self._bar
        effect = bar.graphicsEffect()
        return (self._preference.enabled and bar.vertical and bar.isVisible() and not bar.size().isEmpty()
                and not (effect and effect.isEnabled()) and not bar._zen_spaces.browser.is_shutting_down)

    def begin(self, kind, target=None):
        self.cancel()
        bar = self._bar
        if not self._available() or bar._zen_spaces._layout_timer.isActive():
            return  # Never grab stale native indices in a batch of removals.
        spaces, view = bar._zen_spaces, bar._zen_rail_viewport
        self._target = id(target) if target is not None else None
        if kind == 'close':
            index = spaces.tabs.indexOf(target)
            row = bar._zen_rail_rect(index)
            if row.isEmpty() or not row.intersects(bar.rect()):
                return
            if index < spaces.loose_total:
                kind = 'pins'
            else:
                if row.bottom() < view.boundary():
                    return
                self._cut = max(row.top(), view.boundary())
                self._regular = index >= spaces.pin_total
                self._height = row.height()
        if kind == 'folder':
            if target is None:
                self._cut = view.boundary()
            elif target in spaces.heading_slots:
                # Carry the card's rounded foot along with the rows underneath.
                self._cut = max(view.boundary(), view._heading_top(target) - view._drawn + _HEADING - 12)
            else:
                return
            if self._cut >= bar.height():
                return
        if kind == 'pins':
            self._old_grid = _pins(bar)
        self._kind = kind
        self._end = _tail(bar)
        self._before = bar.grab()
        self.setGeometry(bar.geometry())
        self.show()
        self.raise_()
        objects.qapp.installEventFilter(self)
        self._settle.start(0)

    def _play(self):
        bar = self._bar
        if not self._available():
            self.cancel()
            return
        if bar._zen_spaces._layout_timer.isActive():
            # tabRemoved schedules regroup *after* begin. Wait for that same
            # layout, without forcing a relayout or spinning the event loop.
            self._settle.start(0)
            return
        if self._kind == 'pins':
            self._new_grid = _pins(bar)
            if self._new_grid == self._old_grid:
                self.cancel()
                return
            if self._target is None:
                # With no dragged tile (row resize or multi-pin undo), keep
                # the longest crossing visible over its shifting neighbors.
                old, new = self._old_grid[0], self._new_grid[0]
                self._target = max((key for key in new if key in old), default=None,
                                   key=lambda key: (new[key].center() - old[key].center()).manhattanLength())
        else:
            change = _tail(bar) - self._end
            self._opening = self._kind == 'folder' and change > 0
            if self._kind == 'close' and self._regular:
                # The Tabs title disappears together with the last ordinary tab.
                if bar._zen_spaces.first_regular < 0:
                    self._cut = max(bar._zen_rail_viewport.boundary(), self._cut - MainWindow._zen_tabs_header)
                    self._height += MainWindow._zen_tabs_header
                change -= self._height
            self._distance = min(abs(change), self.height() - self._cut)
            if self._distance <= 0:
                self.cancel()
                return
        self._after = bar.grab()
        self._motion.start()

    def _advance(self, _value):
        effect = self._bar.graphicsEffect()
        if effect and effect.isEnabled():
            self.cancel()
        else:
            self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        if self._after is None:
            p.drawPixmap(0, 0, self._before)
        elif self._kind == 'pins':
            self._paint_pins(p, self._motion.currentValue())
        else:
            self._paint_fold(p, self._motion.currentValue())
        p.end()

    def _paint_fold(self, p, t):
        # Reveal a clipped, gently translating stack under the heading. The
        # next card and all following controls travel as one undistorted strip.
        large, small = self._before, self._after
        if self._opening:
            large, small = small, large
        else:
            t = 1 - t
        exposed = round(t * self._distance)
        top = self._cut
        p.drawPixmap(0, 0, large)
        p.setClipRect(0, 0, self.width(), top)
        p.setOpacity(1 - t)
        p.drawPixmap(0, 0, small)
        p.setOpacity(1.)
        if exposed:
            band = QRect(0, top, self.width(), exposed)
            p.setClipRect(band)
            if self._kind == 'close':
                # Fade into the empty gutter, not a second copy of the
                # following tab that's already moving up underneath.
                x = 0 if self._regular else self.width() - 15
                _draw(p, large, QRect(x, top, 1, exposed), band)
                p.setOpacity(t)
                p.drawPixmap(-round(12 * (1 - t)), 0, large)
                p.setOpacity(1.)
            else:
                dy = min(self._distance - exposed, round(12 * (1 - t)))
                p.drawPixmap(0, -dy, large)
        p.setClipRect(0, top + exposed, self.width(), self.height() - top - exposed)
        p.drawPixmap(0, exposed, small)

    def _paint_pins(self, p, t):
        old, start = self._old_grid
        new, end = self._new_grid
        dy = round((start - end) * (1 - t))
        if dy < 0:
            p.drawPixmap(0, dy + end - start, self._before)
        p.drawPixmap(0, dy, self._after)
        # Sample the opaque rail's unused gutter, preserving its vertical gradient.
        edge = end + dy
        if edge > 0:
            _draw(p, self._after, QRect(0, 0, 1, edge), QRect(0, 0, self.width(), edge))
        for key, box in new.items():
            if box.height() != _PIN_HEIGHT and key in old and old[key] != box.translated(0, dy):
                # The clear gap just above the title carries its card's tint.
                _draw(p, self._after, QRect(box.x(), box.y() - 1, box.width(), 1), box.translated(0, dy))
        for key, box in old.items():
            if key not in new and box.height() == _PIN_HEIGHT:
                p.setOpacity(1 - t)
                _draw(p, self._before, box, box.translated(0, -round(8 * t)))
        for key, box in new.items():
            if key != self._target:
                self._move_cell(p, box, old.get(key), t, dy)
        if self._target in new:  # The dropped pin crosses *above* its neighbors.
            self._move_cell(p, new[self._target], old.get(self._target), t, dy)

    def _move_cell(self, p, box, previous, t, dy):
        if previous is None and box.height() != _PIN_HEIGHT:
            return  # Already present in the translated card.
        if previous is None:
            p.setOpacity(t)
            previous = box.translated(0, 8)
        elif previous == box.translated(0, dy) and box.height() != _PIN_HEIGHT:
            return
        else:
            p.setOpacity(1.)
        dest = QRect(box)
        if previous.height() == box.height():
            dest.setWidth(round(previous.width() * (1 - t) + box.width() * t))
        dest.moveCenter(previous.center() + (box.center() - previous.center()) * t)
        _tile(p, self._after, box, dest)

    def eventFilter(self, watched, event):
        kind = event.type()
        if (kind in _INPUT or (watched is self._bar and kind in (
                QEvent.Type.Hide, QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.ParentChange,
                QEvent.Type.StyleChange, QEvent.Type.PaletteChange, QEvent.Type.FontChange))
                or (kind == QEvent.Type.WindowDeactivate and watched is self.window())):
            self.cancel()
        return False

    def cancel(self):
        if self._before is not None:
            objects.qapp.removeEventFilter(self)
            self._settle.stop()
            self._motion.stop()
            self.hide()
            self._before = self._after = self._old_grid = self._new_grid = None

    def dispose(self):
        self.cancel()
        self._preference.changed.disconnect(self.cancel)
        self.deleteLater()


MainWindow._zen_rail_transitions = staticmethod(_RailTransitions)
