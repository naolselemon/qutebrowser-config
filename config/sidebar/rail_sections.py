"""Station navigation on the fixed Spaces title and actions on both rail headings."""

from collections import namedtuple

from qutebrowser.commands.runners import CommandRunner
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QEvent, QPoint, QPointF, QRect, QRectF, Qt
from qutebrowser.qt.gui import QColor, QFont, QFontMetrics, QGuiApplication, QPainter, QPen, QWindow
from qutebrowser.qt.widgets import QMenu, QToolButton, QWidget


_Stop = namedtuple('_Stop', 'path label x width')
_DISCLOSURE = 20
_TABS_HEADER = MainWindow._zen_tabs_header
_ALIGN = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


def _ink(role, opacity=1.):
    palette = MainWindow._zen_theme_palette
    color = QColor(palette[role])
    if role == 'foreground' and palette['mode'] == 'dark':
        color = color.lighter(132)
    color.setAlphaF(opacity)
    return color


def _heading_font(bar):
    font = bar.font()
    font.setPixelSize(17 if bar.width() >= 210 else 14 if bar.width() >= 130 else 12)
    font.setWeight(QFont.Weight.DemiBold)
    return font


def _station_layout(bar, path, headings, focus, right):
    """Keep the leaf and the fitting suffix of its ancestors, with their original paths."""
    root_font = _heading_font(bar)
    label_font = bar.font()
    label_font.setPixelSize(11)
    root_fm, fm = QFontMetrics(root_font), QFontMetrics(label_font)
    left = 18 if bar.width() >= 210 else 12 if bar.width() >= 130 else 7
    span = max(0, right - left - _DISCLOSURE - 3)
    root = '‹ Spaces' if focus else 'Spaces'
    if not path:
        root = root_fm.elidedText(root, Qt.TextElideMode.ElideRight, span)
    elif span - root_fm.horizontalAdvance(root) - 9 < min(30, fm.horizontalAdvance(headings[path][0])):
        root = '‹' if focus else ''  # The dot remains an active way home on narrow rails.
    root_width = max(9, root_fm.horizontalAdvance(root) + 1)
    stops = [_Stop('/' if focus else '', root, left, root_width)]
    room = span - root_width - 8
    if path and room >= 9:
        leaf = fm.elidedText(headings[path][0], Qt.TextElideMode.ElideMiddle, room)
        labels = [(path, leaf, max(9, fm.horizontalAdvance(leaf) + 1))]
        used = labels[0][2]
        while path != focus and (parent := path.rpartition('/')[0]):
            label = headings[parent][0]
            w = max(9, fm.horizontalAdvance(label) + 1)
            if used + 8 + w > room:
                break
            labels.append((parent, label, w))
            path = parent
            used += 8 + w
        gap = 8 + min(20, max(0, room - used) / len(labels))
        x = left + root_width + _DISCLOSURE + 3
        for path, label, w in reversed(labels):
            x += gap
            stops.append(_Stop(path, label, x, w))
            x += w
    return root_font, label_font, stops


class _StationButton(QToolButton):
    """The bar paints shared labels and track. Only genuine clicks activate targets."""

    def __init__(self, stations, parent=None, *, glyph=None, name='', command=None):
        super().__init__(parent if parent is not None else stations.view.bar)
        self.stations = stations
        self.path = None
        self.glyph = glyph
        self.command = command
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.installEventFilter(stations.view)  # Wheel still belongs to the rail.
        self.setAccessibleName(name)
        self.setToolTip(name)
        self.clicked.connect(self._activate)
        self.hide()

    def _activate(self):
        if self.command:
            self.stations.run(self.command)
        elif self is self.stations.more:
            self.stations.open_menu()
        elif self is self.stations.disclosure:
            self.stations.view.bar._zen_spaces.toggle_section()
        elif self.path == '/':
            self.stations.view.bar._zen_spaces.leave_focus()
        else:
            self.stations.view.scroll_to_station(self.path)

    def mousePressEvent(self, event):
        self.stations.cancel_press()
        if event.button() == event.buttons() == Qt.MouseButton.LeftButton:
            self.stations.pressed = self
            self._origin = event.position().toPoint()
            self.setDown(True)
        event.accept()  # Never send a non-left press to the native tab underneath.

    def mouseDoubleClickEvent(self, event):
        self.stations.cancel_press()
        event.accept()

    def _inside_click(self, event):
        pos = event.position().toPoint()
        return (self.rect().contains(pos) and
                (pos - self._origin).manhattanLength() < QGuiApplication.styleHints().startDragDistance())

    def mouseMoveEvent(self, event):
        if self.stations.pressed is self and not self._inside_click(event):
            self.stations.cancel_press()
        event.accept()

    def mouseReleaseEvent(self, event):
        activate = (self.stations.pressed is self and event.button() == Qt.MouseButton.LeftButton
                    and self._inside_click(event))
        self.stations.cancel_press()
        event.accept()
        if activate:
            self.click()

    def event(self, event):
        if (event.type() in (QEvent.Type.UngrabMouse, QEvent.Type.WindowDeactivate, QEvent.Type.Hide)
                and self.stations.pressed is self):
            self.stations.cancel_press()
        return super().event(event)

    def paintEvent(self, _event):
        active = self.underMouse() or self.hasFocus() or self.isDown()
        if not active and not self.glyph:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if active:
            p.setBrush(_ink('accent', .20 if self.isDown() else .09))
            p.setPen(QPen(_ink('accent', .85 if self.hasFocus() else .50), 1))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 5, 5)
        if self.glyph:
            size = 12 if self.isCheckable() else 17
            rect = QRect((self.width() - size) // 2, (self.height() - size) // 2, size, size)
            color = _ink('foreground', 1. if active else .82)
            MainWindow._zen_space_icon(self.glyph, color).paint(p, rect)
            if self.glyph == 'folder-simple':
                MainWindow._zen_space_icon('plus', color).paint(p, rect.adjusted(5, 6, -5, -4))
        p.end()


class _SpaceMenu(QMenu):
    """Give the popup native navigation before qutebrowser consumes window keys."""

    def eventFilter(self, watched, event):
        if (isinstance(watched, QWindow) and objects.qapp.activePopupWidget() is self
                and watched in (self.windowHandle(), self.parentWidget().windowHandle())
                and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease)):
            objects.qapp.sendEvent(self, event)
            return True
        return super().eventFilter(watched, event)


class _TabsHeading(QWidget):
    """A clipped strip: the title and both hit targets pass behind the fixed shelf together."""

    def __init__(self, stations):
        super().__init__(stations.view.bar)
        self.stations = stations
        self.setAttribute(Qt.WidgetAttribute.WA_NoMousePropagation)
        self.installEventFilter(stations.view)
        self.search = _StationButton(stations, self, glyph='magnifying-glass', name='Search tabs',
                                     command='cmd-set-text -s :tab-select')
        self.new = _StationButton(stations, self, glyph='plus', name='New tab',
                                  command='cmd-set-text -s :open -t')
        self.create = _StationButton(stations, self, glyph='folder-simple', name='Create Space',
                                     command='cmd-set-text -s :space-create')
        self.offset = 0
        self.hide()
        self.lower()  # The current-tab compass can sit over the moving strip.

    def place(self, y):
        view, bar = self.stations.view, self.parentWidget()
        if (y is None or not bar.vertical or y + _TABS_HEADER <= view.boundary() or y >= bar.height()
                or bar.width() < 64):
            self.hide()
            return
        top = max(y, view.boundary())
        if self.stations.pressed in (self.search, self.new, self.create) and y != self.y() + self.offset:
            self.stations.cancel_press()
        self.offset = y - top
        # Stay clear of the handle on either side, even when it is transparent.
        self.setGeometry(12, top, bar.width() - 24, _TABS_HEADER + self.offset)
        # Without a Spaces strip the Tabs heading is the entry point for creating the first folder.
        first = not bar._zen_spaces.names and bar.width() >= 108
        pitch = 28 if bar.width() >= (150 if first else 116) else 20
        for i, button in enumerate((self.new, self.search, self.create), 1):
            if button is self.create and not first:
                button.hide()
                continue
            button.setGeometry(self.width() - i * pitch, self.offset + 18, pitch, 26)
            button.setVisible(self.offset + 44 > 0)
        self.show()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setPen(_ink('foreground', .15))
        p.drawLine(6, self.offset + 6, self.width() - 6, self.offset + 6)
        p.setFont(_heading_font(self.parentWidget()))
        p.setPen(_ink('foreground'))
        fm = p.fontMetrics()
        end = self.search.x() if self.create.isHidden() else self.create.x()
        title = fm.elidedText('Tabs', Qt.TextElideMode.ElideRight, max(0, end - 6))
        p.drawText(QPointF(6, self.offset + 31 + (fm.ascent() - fm.descent()) / 2), title)
        p.end()


class _StationControls:
    """Pool just the visible stops. Re-layout on route/geometry changes, not animation frames."""

    label_top = 14
    label_height = 26
    track_y = 43.5

    def __init__(self, view):
        self.view = view
        self.buttons = []
        self.pressed = self.face = self._key = self.menu = None
        self.disclosure = _StationButton(self)
        self.disclosure.setCheckable(True)
        self.create = _StationButton(self, glyph='plus', name='Create Space', command='cmd-set-text -s :space-create')
        self.more = _StationButton(self, glyph='dots-three', name='Manage Spaces')
        self.tabs = _TabsHeading(self)
        self.place()

    def run(self, command):
        CommandRunner(self.view.bar._zen_spaces.window.win_id).run_safely(command)

    def open_menu(self):
        if self.menu is not None:
            self.menu.close()
        menu = self.menu = _SpaceMenu(self.view.bar._zen_spaces.window)
        menu.setAccessibleName('Manage Spaces')
        theme = MainWindow._zen_theme_palette
        menu.setStyleSheet(f'''
            QMenu {{ background: {theme['lighter_background']}; color: {theme['foreground']};
                border: 1px solid {theme['muted']}; padding: 4px; }}
            QMenu::item {{ padding: 5px 12px; border-radius: 3px; }}
            QMenu::item:selected {{ background: {theme['selection']}; color: {theme['foreground']}; }}
        ''')
        for label, command in (('Create Space…', 'space-create'), ('Add current tab…', 'space-add'),
                               ('Focus Space…', 'space-focus'), ('Rename Space…', 'space-rename'),
                               ('Move Space…', 'space-move'), ('Delete Space…', 'space-delete')):
            menu.addAction(label).setData('cmd-set-text -s :' + command)
        menu.addSeparator()
        rows = ' '.join(map(str, self.view.bar._zen_spaces.pin_rows))
        menu.addAction('Pin rows…').setData('cmd-set-text -s :pin-rows' + (' ' + rows if rows else ''))
        menu.addAction('Undo last edit').setData('space-undo')
        menu.triggered.connect(lambda action: self.run(action.data()))
        menu.aboutToHide.connect(self._menu_hidden)
        objects.qapp.installEventFilter(menu)
        menu.popup(self.more.mapToGlobal(QPoint(0, self.more.height())))

    def _menu_hidden(self):
        objects.qapp.removeEventFilter(self.menu)
        self.menu.deleteLater()
        self.menu = None

    def cancel_press(self):
        if self.pressed is not None:
            self.pressed.setDown(False)
            self.pressed = None

    def place_tabs(self, y):
        self.tabs.place(y)

    def place(self):
        view, bar = self.view, self.view.bar
        spaces = getattr(bar, '_zen_spaces', None)
        shown = bar.vertical and spaces is not None and spaces.names and 0 <= spaces.last < bar.count()
        focus = getattr(spaces, 'focus_root', None)
        route = view.route
        if focus and route != focus and not route.startswith(focus + '/'):
            route = focus
        collapsed = getattr(spaces, 'section_collapsed', False)
        key = (bar.width(), route, bar.font(), view.cabinet_top(), focus, collapsed) if shown else None
        if key == self._key:
            return
        self._key = key
        self.cancel_press()
        if not shown:
            self.face = None
            for button in (self.disclosure, self.create, self.more, *self.buttons):
                button.hide()
            return
        width = bar.width()
        y = view.cabinet_top() + self.label_top
        # Trade the trailing actions for breadcrumb room on compact rails.
        actions = width >= (250 if route else 116)
        pitch = 28 if width >= 160 else 21
        right = width - (12 if width >= 160 else 6)
        for button in (self.more, self.create):
            if actions:
                right -= pitch
                button.setGeometry(right, y, pitch, self.label_height)
            button.setVisible(actions)
        self.face = _station_layout(bar, route, spaces.heading_info, focus, right)
        stops = self.face[2]
        self.disclosure.setGeometry(stops[0].x + stops[0].width + 3, y, _DISCLOSURE, self.label_height)
        self.disclosure.setChecked(collapsed)
        self.disclosure.glyph = 'caret-right' if collapsed else 'caret-down'
        action = 'Expand Spaces' if collapsed else 'Collapse Spaces'
        self.disclosure.setAccessibleName(action)
        self.disclosure.setToolTip(action + ' (:space-toggle)')
        self.disclosure.show()
        for i, stop in enumerate(stops):
            if i == len(self.buttons):
                self.buttons.append(_StationButton(self))
            button = self.buttons[i]
            if stop.path != button.path:
                button.path = stop.path
                exiting = stop.path == '/'
                name = ('Exit folder focus' if exiting else 'Scroll to ' +
                        (spaces.heading_info[stop.path][0] if stop.path else 'top of rail'))
                button.setAccessibleName(name)
                button.setAccessibleDescription('Restore the full sidebar' if exiting else stop.path)
                button.setToolTip('Return to all spaces (Esc)' if exiting else '')
            hit_top = self.label_top if stop.label else int(self.track_y) - 4
            end = int(self.track_y) + 5 if route else self.label_top + self.label_height
            button.setGeometry(round(stop.x) - 2, view.cabinet_top() + hit_top, stop.width + 4, end - hit_top)
            button.show()
        for button in self.buttons[len(stops):]:
            button.hide()

    def paint(self, painter):
        if self.face is None:
            return
        root_font, label_font, stops = self.face
        top = self.view.cabinet_top()
        y = top + self.track_y
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if len(stops) > 1:
            painter.setPen(QPen(_ink('accent', .68), 1.2))
            painter.drawLine(QPointF(stops[0].x + 4.5, y), QPointF(stops[-1].x + 4.5, y))
        for i, (_, label, x, w) in enumerate(stops):
            current = i == len(stops) - 1
            painter.setFont(label_font if i else root_font)
            painter.setPen(_ink('foreground', 1. if current or not i else .82))
            if label:
                painter.drawText(QRectF(x, top + self.label_top, w + 1, self.label_height), _ALIGN, label)
            if len(stops) > 1:
                painter.setPen(QPen(_ink('accent'), 1.2))
                painter.setBrush(_ink('accent' if current else 'background'))
                painter.drawEllipse(QPointF(x + 4.5, y), 2.6, 2.6)
        painter.restore()

    def dispose(self):
        self.cancel_press()
        if self.menu is not None:
            self.menu.close()
        for widget in (self.disclosure, self.create, self.more, self.tabs, *self.buttons):
            widget.hide()
            widget.deleteLater()


MainWindow._zen_space_menu = _SpaceMenu
MainWindow._zen_rail_sections = _StationControls
