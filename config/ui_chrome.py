"""Pinned shelf, tab rail, tab peek, and input-transparent chrome shadows.

Source before centered_command.py: its single MainWindow initialization hook
calls _zen_chrome_install. Existing windows are refreshed here on config-source.
Each 10px shadow only repaints its own mouse-transparent strip; no idle timer or
WebEngine graphics effect is installed. ui_motion binds the bar's fade effect.
"""

from qutebrowser.api import config as qconfig
from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt import sip
from qutebrowser.qt.core import (
    QEasingCurve, QEvent, QObject, QPoint, QPointF, QRect, QRectF, QTimer, QUrl,
    QVariantAnimation, Qt,
)
from qutebrowser.qt.gui import (
    QColor, QCursor, QFont, QGuiApplication, QLinearGradient, QPaintEvent, QPainter,
    QPainterPath, QPen, QRegion,
    QTextLayout, QTextOption,
)
from qutebrowser.qt.widgets import QStyle, QStyleOptionTab, QTabBar, QTabWidget, QToolButton, QWidget
from qutebrowser.utils import objreg


_VERTICAL_TAB_SHAPES = (
    QTabBar.Shape.RoundedWest, QTabBar.Shape.RoundedEast,
    QTabBar.Shape.TriangularWest, QTabBar.Shape.TriangularEast,
)


# Only the shape changes; qutebrowser still measures and paints titles and favicons.
def _draw_tab_control(style, element, option, painter, widget=None):
    if element != QStyle.ControlElement.CE_TabBarTabShape:
        return _draw_tab_control._rounded_original(style, element, option, painter, widget)
    layouts = style._tab_layout(option)
    if layouts is None:
        return _draw_tab_control._rounded_original(style, element, option, painter, widget)
    if option.shape in _VERTICAL_TAB_SHAPES:
        _draw_tab_rail(option, layouts, painter)
        return
    background = option.palette.window()
    if background.color().alpha():
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawRoundedRect(QRectF(option.rect).adjusted(4, 3, -4, -3), 8, 8)
        painter.restore()
    style._draw_indicator(layouts, option, painter)


def _draw_tab_face(painter, row, notch, accent, foreground, *, selected, hovered):
    left, top, right, bottom = row.left(), row.top(), row.right(), row.bottom()
    mid = row.center().y()
    cut = min(12.0, row.height() * 0.42)
    lip = 4
    face = QPainterPath(QPointF(left + lip, top))
    face.lineTo(right - cut - 2, top)
    face.quadTo(right - cut, top, right - cut + 1, top + 1)
    face.lineTo(right - 1, top + cut - 1)
    face.quadTo(right, top + cut, right, top + cut + 2)
    face.lineTo(right, bottom - lip)
    face.quadTo(right, bottom, right - lip, bottom)
    face.lineTo(left + lip, bottom)
    face.quadTo(left, bottom, left, bottom - lip)
    if notch:
        # The left edge cups the rail node without covering the favicon.
        face.cubicTo(left, bottom - 8, left + notch, mid + 6, left + notch, mid)
        face.cubicTo(left + notch, mid - 6, left, top + 8, left, top + lip)
    else:
        face.lineTo(left, top + lip)
    face.quadTo(left, top, left + lip, top)
    face.closeSubpath()

    if selected:
        enamel = QLinearGradient(row.topLeft(), row.bottomRight())
        enamel.setColorAt(0, _tint(accent, 0.31))
        enamel.setColorAt(0.68, _tint(accent, 0.18))
        enamel.setColorAt(1, _tint(accent, 0.09))
        painter.setBrush(enamel)
        rim = QLinearGradient(row.topLeft(), row.bottomRight())
        rim.setColorAt(0, _tint(accent, 0.72))
        rim.setColorAt(1, _tint(accent, 0.28))
        painter.setPen(QPen(rim, 1))
    else:
        tint = accent if hovered else foreground
        painter.setBrush(_tint(tint, 0.14 if hovered else 0.058))
        painter.setPen(QPen(_tint(tint, 0.37 if hovered else 0.15)))
    painter.drawPath(face)

    if selected:
        # A short inset edge reveals the upper corner's bevel.
        painter.setPen(QPen(_tint(accent, 0.42)))
        painter.drawLine(QPointF(right - cut - 2, top + 3),
                         QPointF(right - 4, top + cut + 1))


def _rail_well(layouts):
    return layouts.icon if layouts.icon.isValid() else layouts.indicator


def _rail_node_at(bar, index):
    option = QStyleOptionTab()
    bar.initStyleOption(option, index)
    layouts = bar._our_style._tab_layout(option)
    if layouts is not None:
        well = _rail_well(layouts)
        if well.isValid():
            return QRectF(well).center()
    return None


def _tab_is_sleeping(tab):
    return getattr(tab, '_zen_discarded', False) or hasattr(tab, '_pinned_restore')


def _rail_trail_root(tab):
    if tab is not None and not tab.data.pinned:
        return getattr(tab, '_zen_trail_root', None)
    return None


def _backtrack_tab(bar):
    marker = getattr(bar, '_zen_backtrack_mark', None)
    return marker.tab if marker is not None else None


def _draw_backtrack_notch(painter, row, accent):
    x, y = row.right() + 1.5, row.center().y()
    notch = QPainterPath(QPointF(x, y - 3.5))
    notch.lineTo(x - 3.5, y)
    notch.lineTo(x, y + 3.5)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(QPen(_tint(accent, 0.92), 1.35, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.drawPath(notch)


def _draw_tab_rail(option, layouts, painter):
    palette = MainWindow._zen_theme_palette
    accent = QColor(palette['accent'])
    foreground = QColor(palette['foreground'])
    selected = bool(option.state & QStyle.StateFlag.State_Selected)
    hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
    bar = option.styleObject
    tabs = bar._tab_widget() if isinstance(bar, QTabBar) else None
    tab = tabs.widget(option.tabIndex) if tabs is not None else None
    rect = QRectF(option.rect)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    row = rect.adjusted(6.5, 3.5, -5.5, -3.5)
    well = _rail_well(layouts)
    center = QRectF(well).center() if well.isValid() else None
    notch = 0
    if center is not None:
        row.setLeft(max(row.left(), center.x() - 5.5))
        notch = min(12.0, max(0, layouts.text.left() - row.left() - 4))
    _draw_tab_face(painter, row, notch, accent, foreground,
                   selected=selected, hovered=hovered)

    if center is not None:
        has_icon = not option.icon.isNull()
        radius = 3.5
        if has_icon:
            radius = min(max(well.width(), well.height()) / 2 + 2, rect.height() / 2 - 2)
        rail = _tint(foreground, 0.27)
        root = _rail_trail_root(tab)
        related = root is not None and root == _rail_trail_root(tabs.currentWidget())
        above = related and root == _rail_trail_root(tabs.widget(option.tabIndex - 1))
        below = related and root == _rail_trail_root(tabs.widget(option.tabIndex + 1))
        position = QStyleOptionTab.TabPosition
        upper = center.y() - radius - 1
        lower = center.y() + radius + 1
        if upper > rect.top() and option.position not in (position.Beginning, position.OnlyOneTab):
            w = 2 if above else 1
            painter.fillRect(QRectF(center.x() - w / 2, rect.top(), w, upper - rect.top()),
                             _tint(accent, 0.8) if above else rail)
        if lower < rect.bottom() and option.position not in (position.End, position.OnlyOneTab):
            w = 2 if below else 1
            painter.fillRect(QRectF(center.x() - w / 2, lower, w, rect.bottom() - lower),
                             _tint(accent, 0.8) if below else rail)

        # Carry the native load/error color on the rail instead of drawing a second marker.
        indicator = option.palette.base().color()
        if not layouts.indicator.isValid() or not indicator.isValid():
            indicator = accent if selected else foreground
        sleeping = _tab_is_sleeping(tab)
        if sleeping:
            pen = QPen(_tint(foreground, 0.78), 1.25)
            pen.setDashPattern([1.0, 2.4])
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        else:
            pen = QPen(_tint(indicator, 0.98 if selected else 0.48), 1.4 if selected else 1)
        painter.setPen(pen)
        painter.setBrush(accent if selected and not has_icon and not sleeping
                         else Qt.BrushStyle.NoBrush)
        painter.drawEllipse(center, radius, radius)
        if related and not selected:
            # Leave the sleep/error ring intact. A crescent still identifies
            # related tabs when unrelated rows separate them on the rail.
            outer = radius + 2.5
            painter.setPen(QPen(accent, 1.75, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawArc(QRectF(center.x() - outer, center.y() - outer,
                                   outer * 2, outer * 2), 120 * 16, 120 * 16)
    if not selected and tab is not None and _backtrack_tab(bar) is tab:
        _draw_backtrack_notch(painter, row, accent)
    painter.restore()


_SHELF_HEADER = 37
_SHELF_TAIL = 17
_PIN_ROW_TRIM = 4


def _pin_count(bar):
    count = 0
    while count < bar.count() and bar._tab_pinned(count):
        count += 1
    return count


def _pin_size(bar, index, size):
    if not bar.vertical or not 0 <= index < bar.count() or not bar._tab_pinned(index):
        return size
    height = size.height() - _PIN_ROW_TRIM
    if index == 0 or not bar._tab_pinned(index - 1):
        height += _SHELF_HEADER
    if index + 1 == bar.count() or not bar._tab_pinned(index + 1):
        height += _SHELF_TAIL
    size.setHeight(height)
    return size


def _tab_size(bar, index):
    return _pin_size(bar, index, _tab_size._rounded_original(bar, index))


def _min_tab_size(bar, index, ellipsis=True):
    return _pin_size(bar, index, _min_tab_size._rounded_original(bar, index, ellipsis))


def _pin_row(bar, index, *, last):
    return bar.tabRect(index).adjusted(
        13, 2 + (_SHELF_HEADER if index == 0 else 0),
        -13, -2 - (_SHELF_TAIL if last else 0),
    )


def _tint(color, alpha):
    tint = QColor(color)
    tint.setAlphaF(alpha)
    return tint


def _paint_tabs(bar, event):
    count = _pin_count(bar) if bar.vertical else 0
    if not count:
        _paint_tabs._rounded_original(bar, event)
        return

    bounds = bar.tabRect(0).united(bar.tabRect(count - 1))
    region = event.region()
    normal = region.subtracted(QRegion(bounds))
    if not normal.isEmpty():
        _paint_tabs._rounded_original(bar, QPaintEvent(normal))
    if not region.intersects(bounds):
        return

    palette = MainWindow._zen_theme_palette
    accent = QColor(palette['accent'])
    foreground = QColor(palette['foreground'])
    panel = QRectF(bounds).adjusted(7.5, 5.5, -7.5, -9.5)
    painter = QPainter(bar)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(palette['lighter_background']))
    painter.setPen(QPen(_tint(accent, 0.36)))
    painter.drawRoundedRect(panel, 9, 9)

    label_font = QFont(painter.font())
    small_font = QFont(label_font)
    small_font.setPixelSize(11)
    painter.setFont(small_font)
    metrics = painter.fontMetrics()
    count_text = str(count)
    digit_width = max(map(metrics.horizontalAdvance, '0123456789'))
    number_width = digit_width * max(2, len(count_text)) + 1
    badge_width = max(23, metrics.horizontalAdvance(count_text) + 12)
    badge = QRectF(panel.right() - badge_width - 10, panel.top() + 6, badge_width, 18)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(_tint(accent, 0.17))
    painter.drawRoundedRect(badge, 5, 5)
    painter.setPen(foreground)
    center = Qt.AlignmentFlag.AlignCenter
    left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
    painter.drawText(badge, int(center), count_text)
    heading_font = QFont(small_font)
    heading_font.setBold(True)
    heading_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 1.4)
    painter.setFont(heading_font)
    heading = QRectF(panel.left() + 12, badge.top(), badge.left() - panel.left() - 16, 18)
    painter.drawText(heading, int(left), 'PINNED')
    painter.fillRect(QRectF(panel.left() + 11, panel.top() + 28, panel.width() - 22, 1),
                     _tint(accent, 0.23))

    pointer = bar.mapFromGlobal(QCursor.pos()) if bar.underMouse() else None
    icons = qconfig.get('tabs.favicons.show') != 'never'
    target = _backtrack_tab(bar)
    previous_pin = bar._tab_widget().indexOf(target) if target is not None and target.data.pinned else -1
    for index in range(count):
        row = _pin_row(bar, index, last=index == count - 1)
        if not region.intersects(row):
            continue
        selected = index == bar.currentIndex()
        hovered = pointer is not None and row.contains(pointer)
        if selected or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_tint(accent, 0.22 if selected else 0.10))
            painter.drawRoundedRect(QRectF(row), 6, 6)
        if selected:
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(row.left(), row.center().y() - 6, 2, 13), 1, 1)

        title = bar.tabText(index) or 'Untitled'
        x = row.left() + 9
        if icons:
            tile = QRect(x, row.center().y() - 8, 16, 16)
            icon = bar.tabIcon(index)
            if icon.isNull():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(_tint(accent, 0.13))
                painter.drawRoundedRect(QRectF(tile), 4, 4)
                painter.setFont(small_font)
                painter.setPen(foreground)
                initial = (bar.page_title(index).strip() or '?')[0].upper()
                painter.drawText(tile, int(center), initial)
            else:
                icon.paint(painter, tile)
            x += 22

        ordinal = QRect(row.right() - number_width - 8, row.top(), number_width, row.height())
        painter.setFont(small_font)
        painter.setPen(_tint(foreground, 0.86))
        painter.drawText(ordinal, int(right), f'{index + 1:02}')
        title_rect = QRect(x, row.top(), max(0, ordinal.left() - x - 7), row.height())
        painter.setFont(label_font)
        painter.setPen(foreground)
        text = painter.fontMetrics().elidedText(
            title, bar.elideMode(), title_rect.width(), Qt.TextFlag.TextShowMnemonic,
        )
        painter.drawText(title_rect, int(left | Qt.TextFlag.TextHideMnemonic), text)
        if index == previous_pin and not selected:
            _draw_backtrack_notch(painter, row, accent)
    painter.end()


def _tab_removed(bar, index):
    _tab_removed._rounded_original(bar, index)
    marker = getattr(bar, '_zen_backtrack_mark', None)
    if marker is not None:
        marker.refresh()


def _install_tab_style(bar):
    # qutebrowser discards modules first imported inside config.source().
    # Patch the live tab classes, not a temporary import made during startup.
    for owner, name, method in (
        (type(bar._our_style), 'drawControl', _draw_tab_control),
        (type(bar), 'paintEvent', _paint_tabs),
        (type(bar), 'tabSizeHint', _tab_size),
        (type(bar), 'minimumTabSizeHint', _min_tab_size),
        (type(bar), 'tabRemoved', _tab_removed),
    ):
        previous = getattr(owner, name)
        if previous is not method:
            method._rounded_original = getattr(previous, '_rounded_original', previous)
            setattr(owner, name, method)


class _BacktrackMark(QObject):
    """A read-only view of the tab that native last-tab navigation will select."""

    def __init__(self, browser):
        bar = browser.widget.tab_bar()
        super().__init__(bar)
        self._browser = browser
        self._bar = bar
        self._target = None
        browser.current_tab_changed.connect(self.refresh)
        runtime_config.instance.changed.connect(self._config_changed)
        self.refresh()

    @property
    def tab(self):
        return self._target() if self._target is not None else None

    def _find_target(self):
        current = self._browser.widget.currentWidget()
        if current is None:
            return None
        history = self._browser.tab_deque
        # TabDeque.last() tries the forward stack first. Its navigation methods
        # consume entries, so inspect the same weak references without popping.
        for stack in (history._stack_deleted, history._stack):
            for ref in reversed(stack):
                tab = ref()
                if tab is not None and tab is not current and not tab.pending_removal:
                    return ref
        return None

    def refresh(self):
        if self._browser.is_shutting_down:
            return
        previous = self.tab
        self._target = self._find_target()
        target = self.tab
        if previous is not target:
            for tab in (previous, target):
                if tab is not None and not sip.isdeleted(tab):
                    index = self._browser.widget.indexOf(tab)
                    if index >= 0:
                        self._bar.update(self._bar.tabRect(index))

    def _config_changed(self, key):
        if key == 'tabs.focus_stack_size':
            self.refresh()

    def dispose(self):
        self._browser.current_tab_changed.disconnect(self.refresh)
        runtime_config.instance.changed.disconnect(self._config_changed)
        self.deleteLater()


class _RailDropGuide(QWidget):
    """Guide native regular drags and use visible shelf rows for pinned drags."""

    def __init__(self, tabs):
        bar = tabs.tab_bar()
        super().__init__(bar)
        self.setObjectName('zen-rail-drop-guide')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(43, 9)
        self._bar = bar
        self._tabs = tabs
        self._tab = None
        self._dragging = False
        self._pinned_drag = False
        self._resume_hide = False
        self._scroll_buttons = bar.findChildren(
            QToolButton, options=Qt.FindChildOption.FindDirectChildrenOnly)
        self._scroll = QTimer(self)
        self._scroll.setInterval(145)
        self._scroll.timeout.connect(self._scroll_shelf)
        self._layout = QTimer(self)
        self._layout.setSingleShot(True)
        self._layout.timeout.connect(self._place)
        bar.installEventFilter(self)
        bar.tabMoved.connect(self._schedule)
        self.hide()

    def _schedule(self):
        if self._dragging and not self._layout.isActive():
            self._layout.start(0)

    def _clear(self):
        self._layout.stop()
        self._scroll.stop()
        if self._pinned_drag:
            self._bar.drag_in_progress = False
            if self._resume_hide and self._bar.isVisible() and qconfig.get('tabs.show') == 'switching':
                self._bar._auto_hide_timer.start()
        self._resume_hide = False
        self._pinned_drag = False
        self._tab = None
        self._dragging = False
        self.hide()

    def eventFilter(self, watched, event):
        kind = event.type()
        bar = self._bar
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self._clear()
            if bar.vertical and bar.isMovable() and event.button() == Qt.MouseButton.LeftButton:
                self._press_position = self._drag_position = event.position().toPoint()
                index = bar.tabAt(self._press_position)
                if index >= 0:
                    if bar._tab_pinned(index):
                        last = index + 1 == _pin_count(bar)
                        if not _pin_row(bar, index, last=last).contains(self._press_position):
                            return True
                        # Qt moves the whole tabRect, including the shelf header
                        # and tail. Use the visible row instead. A drag never
                        # selects the pin or wakes a sleeping tab.
                        self._tab = self._tabs.widget(index)
                        self._pinned_drag = True
                        self._resume_hide = bar._auto_hide_timer.isActive()
                        bar._auto_hide_timer.stop()
                        bar.drag_in_progress = True
                        peek = getattr(bar, '_zen_tab_peek', None)
                        if peek is not None:
                            peek._dismiss()
                        if kind == QEvent.Type.MouseButtonDblClick:
                            bar.tabBarDoubleClicked.emit(index)
                        return True
                    self._tab = self._tabs.widget(index)
        elif kind == QEvent.Type.MouseMove and self._tab is not None:
            pinned = self._pinned_drag
            if event.buttons() != Qt.MouseButton.LeftButton:
                self._clear()
            else:
                self._drag_position = event.position().toPoint()
                if not self._dragging:
                    distance = (self._drag_position - self._press_position).manhattanLength()
                    self._dragging = distance > QGuiApplication.styleHints().startDragDistance()
                    self._schedule()
                elif pinned:
                    self._schedule()
                if self._dragging and pinned:
                    self._update_scroll()
            return pinned
        elif kind == QEvent.Type.MouseButtonRelease and self._pinned_drag:
            if event.button() == Qt.MouseButton.LeftButton:
                self._finish_pin(event.position().toPoint())
                return True
        elif kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.UngrabMouse, QEvent.Type.Wheel):
            self._clear()
        elif kind == QEvent.Type.Hide:
            if self._pinned_drag:
                self._clear()
            else:
                self.hide()
                if self._tab is not None:
                    # Compact mode briefly hides and shows the bar on selection.
                    self._layout.start(0)
        elif kind == QEvent.Type.Resize:
            self._schedule()
        return False

    def _edge_scroll_button(self):
        bar = self._bar
        if not bar.rect().contains(self._drag_position):
            return None
        # qutebrowser gives Qt's scroll buttons zero size. Use the edges
        # as hover targets but leave the actual scrolling to those buttons.
        y = self._drag_position.y()
        if y < 18 and bar.tabRect(0).top() < 0:
            name = 'ScrollLeftButton'
        elif y >= bar.height() - 18 and bar.tabRect(_pin_count(bar) - 1).bottom() >= bar.height():
            name = 'ScrollRightButton'
        else:
            return None
        return next((button for button in self._scroll_buttons
                     if button.objectName() == name and button.isVisible() and button.isEnabled()), None)

    def _update_scroll(self):
        if self._edge_scroll_button() is None:
            self._scroll.stop()
        elif not self._scroll.isActive():
            self._scroll.start()

    def _scroll_shelf(self):
        button = self._edge_scroll_button()
        if button is None:
            self._scroll.stop()
        else:
            button.click()
            self._schedule()

    def _pin_slot(self, source, position):
        bar = self._bar
        count = _pin_count(bar)
        if not bar.rect().contains(position) or not 0 <= source < count or count < 2:
            return None
        y = position.y()
        for index in range(count):
            row = _pin_row(bar, index, last=index + 1 == count)
            center = row.center().y()
            if y < center or (y == center and index < source):
                # Removing the grabbed row shifts the later insertion slots.
                return index - (index > source), row.left() + 4, row.top() - 3
        return count - 1, row.left() + 4, row.bottom() + 3

    def _finish_pin(self, position):
        tab = self._tab
        source = self._tabs.indexOf(tab) if not sip.isdeleted(tab) else -1
        dragging = self._dragging
        slot = self._pin_slot(source, position) if dragging else None
        self._clear()
        if slot is not None and slot[0] != source:
            self._bar.moveTab(source, slot[0])
        elif not dragging and 0 <= source < _pin_count(self._bar):
            last = source + 1 == _pin_count(self._bar)
            if _pin_row(self._bar, source, last=last).contains(position):
                self._bar.tabBarClicked.emit(source)
                self._bar.setCurrentIndex(source)

    def _place(self):
        bar = self._bar
        tab = self._tab
        if tab is None or sip.isdeleted(tab) or not bar.isVisible() or not bar.vertical:
            self._clear()
            return
        if not self._dragging:
            return
        index = self._tabs.indexOf(tab)
        if index == -1:
            self._clear()
            return
        if self._pinned_drag:
            slot = self._pin_slot(index, self._drag_position)
            if slot is None:
                self.hide()
            else:
                _target, x, y = slot
                self._show_slot(x, y)
            return
        if tab.data.pinned:
            self._clear()
            return

        y = bar.tabRect(index).top()
        # Dragging through the pinned rows can temporarily split the prefix.
        # Mark the first regular slot, where pin grouping puts this tab on drop.
        after = index + 1
        while after < bar.count() and bar._tab_pinned(after):
            y = bar.tabRect(after).bottom() + 1
            after += 1
        node = _rail_node_at(bar, index)
        if node is None:
            self.hide()
            return
        self._show_slot(round(node.x() - 5), y)

    def _show_slot(self, x, y):
        if not 0 <= y < self._bar.height():
            self.hide()
            return
        self.move(x, max(0, y - self.height() // 2))
        self.show()
        self.raise_()

    def paintEvent(self, _event):
        accent = QColor(MainWindow._zen_theme_palette['accent'])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(accent, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(5, 4.5), QPointF(40, 4.5))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(QPointF(5, 4.5), 2.5, 2.5)
        painter.end()

    def dispose(self):
        self._clear()
        self._bar.removeEventFilter(self)
        self._bar.tabMoved.disconnect(self._schedule)
        self.deleteLater()


class _RailSpark(QWidget):
    """A short, input-transparent pulse that repaints only its own strip."""

    def __init__(self, tabs, preference):
        bar = tabs.tab_bar()
        super().__init__(bar)
        self.setObjectName('zen-rail-spark')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(12, 42)
        self._tabs = tabs
        self._bar = bar
        self._preference = preference
        self._previous = tabs.currentWidget()
        self._pending_source = None
        self._after_layout = QTimer(self)
        self._after_layout.setSingleShot(True)
        self._after_layout.timeout.connect(self._play_pending)
        self._motion = QVariantAnimation(self)
        self._motion.setDuration(155)
        self._motion.setStartValue(0.0)
        self._motion.setEndValue(1.0)
        self._motion.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._motion.valueChanged.connect(self._advance)
        self._motion.finished.connect(self._stop)
        bar.currentChanged.connect(self._switch)
        bar.tabMoved.connect(self._cancel)
        bar.installEventFilter(self)
        preference.changed.connect(self._preference_changed)
        self.hide()

    def _node(self, index):
        if index < 0 or self._bar._tab_pinned(index):
            return None
        point = _rail_node_at(self._bar, index)
        return point if point is not None and self._bar.rect().contains(point.toPoint()) else None

    def _switch(self, index):
        current = self._tabs.widget(index)
        previous, self._previous = self._previous, current
        if current is previous:
            return
        self._pending_source = None
        if not (self._preference.enabled and self._bar.vertical and self._bar.isVisible()
                and previous is not None and not previous.pending_removal):
            self._stop()
            return
        if self._bar.size().isEmpty():
            # Compact mode shows the bar before its first layout assigns a size.
            self._pending_source = previous
            return
        self._play(previous, index)

    def _play_pending(self):
        previous, self._pending_source = self._pending_source, None
        if previous is not None:
            self._play(previous, self._bar.currentIndex())

    def _play(self, previous, index):
        start = self._node(self._tabs.indexOf(previous))
        end = self._node(index)
        if start is None or end is None:
            self._stop()
            return
        self._start = self._point if self.isVisible() else start
        self._end = end
        self._motion.stop()
        self._advance(0.0)
        self.show()
        self.raise_()
        self._motion.start()

    def _advance(self, progress):
        self._point = self._start + (self._end - self._start) * progress
        self._opacity = min(1.0, progress * 8, (1 - progress) * 4)
        self.move(round(self._point.x() - self.width() / 2),
                  round(self._point.y() - self.height() / 2))
        self.update()

    def paintEvent(self, _event):
        accent = QColor(MainWindow._zen_theme_palette['accent'])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        center = QPointF(self.width() / 2, self.height() / 2)
        dy = self._point.y() - self._start.y()
        if dy:
            tail = center.y() - max(-16, min(16, dy))
            gradient = QLinearGradient(center.x(), tail, center.x(), center.y())
            gradient.setColorAt(0, _tint(accent, 0))
            gradient.setColorAt(1, _tint(accent, 0.70 * self._opacity))
            p.fillRect(QRectF(center.x() - 1, min(tail, center.y()), 2,
                              abs(tail - center.y())), gradient)
        for radius, opacity in ((5.5, 0.18), (3.5, 0.36), (2, 1)):
            p.setBrush(_tint(accent, opacity * self._opacity))
            p.drawEllipse(center, radius, radius)
        p.end()

    def _stop(self):
        self._motion.stop()
        self.hide()

    def _cancel(self):
        self._pending_source = None
        self._after_layout.stop()
        self._stop()

    def _preference_changed(self, enabled):
        if not enabled:
            self._cancel()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Hide:
            self._cancel()
        elif event.type() == QEvent.Type.Resize:
            self._stop()
            if self._pending_source is not None:
                self._after_layout.start(0)
        return False

    def dispose(self):
        self._cancel()
        self._bar.currentChanged.disconnect(self._switch)
        self._bar.tabMoved.disconnect(self._cancel)
        self._bar.removeEventFilter(self)
        self._preference.changed.disconnect(self._preference_changed)
        self.deleteLater()


def _tab_restore_url(tab):
    saved = getattr(tab, '_pinned_restore', None)
    if saved is None:
        return None
    # A lazily restored page does not have a live URL until it is selected.
    return QUrl(next((entry['url'] for entry in saved['history'] if entry.get('active')), ''))


def _peek_location(tab):
    url = _tab_restore_url(tab)
    if url is None:
        url = tab.url()
    if host := url.host():
        return host
    if url.isLocalFile():
        return 'Local file'
    return 'Browser page' if url.scheme() else 'No address'


class _TabPeek(QWidget):
    """Render tab metadata beside the hovered row without activating it."""

    _PAD = 14
    _TITLE_TOP = 37

    def __init__(self, window, tabs):
        super().__init__(window)
        self.setObjectName('zen-tab-peek')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._window = window
        self._tabs = tabs
        self._bar = tabs.tab_bar()
        self._target = None
        self._delay = QTimer(self)
        self._delay.setSingleShot(True)
        self._delay.setInterval(440)
        self._delay.timeout.connect(self._reveal)
        self._bar.installEventFilter(self)
        self._bar.currentChanged.connect(self._dismiss)
        self._bar.tabMoved.connect(self._dismiss)
        window.installEventFilter(self)
        self.hide()

    def _tab_at(self, pos):
        index = self._bar.tabAt(pos)
        if index < 0:
            return None
        if self._bar._tab_pinned(index):
            last = index + 1 == self._bar.count() or not self._bar._tab_pinned(index + 1)
            if not _pin_row(self._bar, index, last=last).contains(pos):
                return None
        return self._tabs.widget(index)

    def _dismiss(self):
        self._delay.stop()
        self._target = None
        self.hide()

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self._bar:
            if kind in (QEvent.Type.HoverLeave, QEvent.Type.Hide, QEvent.Type.Resize,
                        QEvent.Type.Wheel, QEvent.Type.MouseButtonPress):
                self._dismiss()
            elif not self._bar.vertical:
                return False
            elif kind in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove):
                self._pos = event.position().toPoint()
                enabled = qconfig.get('tabs.tooltips') and not self._bar.drag_in_progress
                tab = self._tab_at(self._pos) if enabled else None
                if tab is not self._target:
                    self._dismiss()
                    self._target = tab
                    if tab is not None:
                        self._delay.start()
            elif kind == QEvent.Type.ToolTip:
                # The vertical bar has one tooltip, not a second native title bubble.
                return True
            elif kind == QEvent.Type.Paint and self.isVisible():
                if self._target is not self._tab_at(self._pos):
                    self._dismiss()
                else:
                    self._sync_sleep_state()
        elif watched is self._window and kind in (QEvent.Type.WindowDeactivate,
                                                   QEvent.Type.Hide, QEvent.Type.Resize):
            self._dismiss()
        return False

    def _reveal(self):
        tab = self._target
        if (tab is None or tab.pending_removal or not self._bar.isVisible() or not self._bar.vertical
                or not qconfig.get('tabs.tooltips') or tab is not self._tab_at(self._pos)):
            self._dismiss()
            return

        index = self._tabs.indexOf(tab)
        self._location = _peek_location(tab)
        self._sleeping = _tab_is_sleeping(tab)
        title = ' '.join(self._tabs.page_title(index).split()) or 'Untitled tab'
        self.setAccessibleName(title)
        self._set_description()

        area = self._window.rect().adjusted(9, 9, -9, -9)
        bar = QRect(self._bar.mapTo(self._window, QPoint()), self._bar.size())
        on_right = self._tabs.tabPosition() == QTabWidget.TabPosition.East
        edge = bar.left() - 12 if on_right else bar.right() + 13
        room = edge - area.left() if on_right else area.right() - edge + 1
        width = min(326, room if room >= 208 else area.width())
        title_limit = area.height() - self._TITLE_TOP - 12
        if width < 100 or title_limit < 25:
            return

        font = QFont(self._bar.font())
        font.setWeight(QFont.Weight.DemiBold)
        layout = QTextLayout(title, font, self)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        y = 0
        while y < title_limit:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(width - 2 * self._PAD)
            line.setPosition(QPointF(0, y))
            y += line.height()
        layout.endLayout()
        self._title = layout

        height = round(min(y, title_limit)) + self._TITLE_TOP + 12
        x = edge - width if on_right else edge
        y = bar.top() + self._bar.tabRect(index).center().y() - height // 2
        self.setGeometry(max(area.left(), min(x, area.right() - width + 1)),
                         max(area.top(), min(y, area.bottom() - height + 1)), width, height)
        self.show()
        self.raise_()

    def _set_description(self):
        state = 'Sleeping' if self._sleeping else 'Awake'
        self.setAccessibleDescription(f'{self._location}. {state}.')

    def _sync_sleep_state(self):
        sleeping = _tab_is_sleeping(self._target)
        if sleeping != self._sleeping:
            self._sleeping = sleeping
            self._set_description()
            self.update()

    def paintEvent(self, _event):
        palette = MainWindow._zen_theme_palette
        foreground = QColor(palette['foreground'])
        accent = QColor(palette['accent'])
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(palette['lighter_background']))
        p.setPen(QPen(_tint(accent, 0.48)))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)

        font = QFont(self._bar.font())
        font.setPixelSize(11)
        p.setFont(font)
        metrics = p.fontMetrics()
        state = 'Sleeping' if self._sleeping else 'Awake'
        pill_width = metrics.horizontalAdvance(state) + 26
        pill = QRectF(self.width() - self._PAD - pill_width, 11, pill_width, 19)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(_tint(accent if self._sleeping else foreground, 0.13))
        p.drawRoundedRect(pill, 6, 6)
        p.setPen(foreground)
        p.drawText(pill.adjusted(17, 0, -6, 0), int(Qt.AlignmentFlag.AlignVCenter), state)

        pen = QPen(accent, 1.2)
        if self._sleeping:
            pen.setDashPattern([1.0, 1.8])
            p.setBrush(Qt.BrushStyle.NoBrush)
        else:
            p.setBrush(accent)
        p.setPen(pen)
        p.drawEllipse(QPointF(pill.left() + 9, pill.center().y()), 3, 3)
        p.setPen(foreground)
        domain = QRect(self._PAD, 11, int(pill.left()) - self._PAD - 9, 19)
        p.drawText(domain, int(Qt.AlignmentFlag.AlignVCenter),
                   metrics.elidedText(self._location, Qt.TextElideMode.ElideRight, domain.width()))
        p.setClipRect(QRectF(self._PAD, self._TITLE_TOP, self.width() - 2 * self._PAD,
                             self.height() - self._TITLE_TOP - 12))
        self._title.draw(p, QPointF(self._PAD, self._TITLE_TOP))
        p.end()

    def dispose(self):
        self._dismiss()
        self._bar.removeEventFilter(self)
        self._window.removeEventFilter(self)
        self._bar.currentChanged.disconnect(self._dismiss)
        self._bar.tabMoved.disconnect(self._dismiss)
        self.deleteLater()


class ChromeEdgeShadow(QWidget):
    """An input-transparent gradient outside one native bar's content edge."""

    def __init__(self, window, bar, *, sidebar):
        super().__init__(window)
        self.setObjectName('zen-sidebar-shadow' if sidebar else 'zen-status-shadow')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAutoFillBackground(False)
        self._window = window
        self._bar = bar
        self._sidebar = sidebar
        self._effect = None
        self._opacity = 1.0
        self._edge = 'right'
        self._color = QColor(qconfig.get('colors.statusbar.command.bg')).darker(180)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._sync_geometry)
        self._watched = (bar, window.tabbed_browser.widget, window)
        for widget in self._watched:
            widget.installEventFilter(self)
        self.hide()
        self.bind_effect(bar.graphicsEffect())
        self._schedule()

    def _schedule(self):
        if not self._timer.isActive():
            self._timer.start(0)

    def bind_effect(self, effect):
        """Connect once, also when a running window gains its first fade."""
        if effect is not self._effect:
            if self._effect is not None and not sip.isdeleted(self._effect):
                self._effect.opacityChanged.disconnect(self._sync_opacity)
                self._effect.enabledChanged.disconnect(self._sync_opacity)
            self._effect = effect
            if effect is not None:
                effect.opacityChanged.connect(self._sync_opacity)
                effect.enabledChanged.connect(self._sync_opacity)
        self._sync_opacity()

    def _sync_opacity(self, *_args):
        effect = self._effect
        opacity = (effect.opacity() if effect is not None
                   and not sip.isdeleted(effect) and effect.isEnabled() else 1.0)
        if self._opacity != opacity:
            self._opacity = opacity
            self.update()

    def eventFilter(self, watched, event):
        kind = event.type()
        if (self._sidebar and watched is self._bar
                and kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
                and self._bar.vertical and self._bar.count() and self._bar._tab_pinned(0)):
            y = event.position().y()
            if self._bar.tabRect(0).top() <= y < self._bar.tabRect(0).top() + _SHELF_HEADER:
                return True
        if kind == QEvent.Type.Hide and watched in (self._bar, self._window):
            self.hide()
        if kind in (QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Move,
                    QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            self._schedule()
        return False

    def _sync_geometry(self):
        bar = self._bar
        if not bar.isVisible() or not self._window.isVisible():
            self.hide()
            return
        position = bar.mapTo(self._window, QPoint(0, 0))
        rect = QRect(position, bar.size())
        depth = 10
        if self._sidebar:
            edge = {
                QTabWidget.TabPosition.West: 'right',
                QTabWidget.TabPosition.East: 'left',
                QTabWidget.TabPosition.North: 'bottom',
                QTabWidget.TabPosition.South: 'top',
            }[self._window.tabbed_browser.widget.tabPosition()]
        else:
            edge = 'bottom' if qconfig.get('statusbar.position') == 'top' else 'top'
        if edge == 'right':
            geometry = QRect(rect.right() + 1, rect.top(), depth, rect.height())
        elif edge == 'left':
            geometry = QRect(rect.left() - depth, rect.top(), depth, rect.height())
        elif edge == 'bottom':
            geometry = QRect(rect.left(), rect.bottom() + 1, rect.width(), depth)
        else:
            geometry = QRect(rect.left(), rect.top() - depth, rect.width(), depth)
        if self._edge != edge:
            self._edge = edge
            self.update()
        self.setGeometry(geometry)
        self.show()
        self.raise_()
        # Keep command entry, completion, prompts, and messages above the strips.
        overlays = [item[0] for item in self._window._overlays]
        overlays.append(self._window.findChild(QWidget, 'centered-command-panel'))
        for child in self._window.children():
            if child in overlays:
                self.stackUnder(child)
                break

    def paintEvent(self, _event):
        if self._opacity <= 0:
            return
        if self._edge == 'right':
            gradient = QLinearGradient(0, 0, self.width(), 0)
        elif self._edge == 'left':
            gradient = QLinearGradient(self.width(), 0, 0, 0)
        elif self._edge == 'bottom':
            gradient = QLinearGradient(0, 0, 0, self.height())
        else:
            gradient = QLinearGradient(0, self.height(), 0, 0)
        for stop, alpha in ((0.0, 0.24), (0.25, 0.14), (0.6, 0.045), (1.0, 0.0)):
            color = QColor(self._color)
            color.setAlphaF(alpha * self._opacity)
            gradient.setColorAt(stop, color)
        painter = QPainter(self)
        painter.fillRect(self.rect(), gradient)
        painter.end()

    def dispose(self):
        self._timer.stop()
        for widget in self._watched:
            widget.removeEventFilter(self)
        self.bind_effect(None)
        self.hide()
        self.setParent(None)
        self.deleteLater()


def _install(window):
    # Relayout the shelf on config-source and clear the old container QSS.
    tabs = window.tabbed_browser.widget
    sidebar_bar = tabs.tab_bar()
    _install_tab_style(sidebar_bar)
    tabs.setStyleSheet('')
    # Ask Qt to send the events that keep its per-tab hover state current.
    sidebar_bar.setAttribute(Qt.WidgetAttribute.WA_Hover)
    sidebar_bar.refresh()
    previous_mark = getattr(sidebar_bar, '_zen_backtrack_mark', None)
    if previous_mark is not None:
        previous_mark.dispose()
    sidebar_bar._zen_backtrack_mark = _BacktrackMark(window.tabbed_browser)
    previous_peek = getattr(sidebar_bar, '_zen_tab_peek', None)
    if previous_peek is not None:
        previous_peek.dispose()
    sidebar_bar._zen_tab_peek = _TabPeek(window, tabs)
    previous_spark = getattr(sidebar_bar, '_zen_rail_spark', None)
    if previous_spark is not None:
        previous_spark.dispose()
    preference = getattr(MainWindow, '_zen_desktop_animations', None)
    if preference is not None:
        sidebar_bar._zen_rail_spark = _RailSpark(tabs, preference())
    previous_guide = getattr(sidebar_bar, '_zen_rail_drop_guide', None)
    if previous_guide is not None:
        previous_guide.dispose()
    sidebar_bar._zen_rail_drop_guide = _RailDropGuide(tabs)
    for sidebar, bar in ((True, sidebar_bar), (False, window.status)):
        previous = getattr(bar, '_zen_edge_shadow', None)
        if previous is not None and not sip.isdeleted(previous):
            previous.dispose()
        bar._zen_edge_shadow = ChromeEdgeShadow(window, bar, sidebar=sidebar)


def _retheme(window):
    bar = window.tabbed_browser.widget.tab_bar()
    bar.update()
    bar._zen_tab_peek.update()
    bar._zen_rail_drop_guide.update()
    for bar in (window.tabbed_browser.widget.tabBar(), window.status):
        shadow = bar._zen_edge_shadow
        shadow._color = QColor(qconfig.get('colors.statusbar.command.bg')).darker(180)
        shadow.update()


MainWindow._zen_chrome_retheme = staticmethod(_retheme)
MainWindow._zen_tab_restore_url = staticmethod(_tab_restore_url)
MainWindow._zen_tab_is_sleeping = staticmethod(_tab_is_sleeping)


# Do not wrap MainWindow here: centered_command owns the only lifecycle hook.
MainWindow._zen_chrome_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
