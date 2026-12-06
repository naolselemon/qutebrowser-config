"""Lend the native switching tab bar to the pointer; never change a UI setting."""

from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt import sip
from qutebrowser.qt.core import (
    QAbstractAnimation, QCoreApplication, QEasingCurve, QEvent, QObject, Qt,
    QTimer, QVariantAnimation,
)
from qutebrowser.qt.gui import QCursor, QGuiApplication
from qutebrowser.qt.widgets import QStyle, QTabWidget
from qutebrowser.utils import objreg


_EDGE, _OUTER_RIM = 8, 16  # Logical pixels inward / outward from the rail-side border.
_ENTER_MS, _LEAVE_MS, _GLIDE_MS = 40, 140, 230
_Event = QEvent.Type
_Left = Qt.MouseButton.LeftButton
_NoButton = Qt.MouseButton.NoButton
_FrameRects = (QStyle.SubElement.SE_TabWidgetTabPane,
               QStyle.SubElement.SE_TabWidgetTabContents)


def _frame_rect(style, element, option, widget=None):
    # QTabWidget uses these two rects for its frame and native page stack,
    # separately from the tab bar's own rect. Answer *before* Qt lays out
    # either child: WebEngine never receives a narrower intermediate size.
    if element in _FrameRects and getattr(widget, '_zen_overlay_rail', False):
        return option.rect
    rect = _frame_rect._zen_native(style, element, option, widget)
    if element == QStyle.SubElement.SE_TabWidgetTabBar:
        progress = getattr(widget, '_zen_rail_progress', 1.0)
        if progress != 1.0:
            offset = round(rect.width() * (1.0 - progress))
            rect.translate(-offset if widget.tabPosition() == QTabWidget.TabPosition.West else offset, 0)
    return rect


def _install_frame_rect(bar):
    # Patch the live qutebrowser TabBarStyle shared by the two widget types,
    # not a style imported during config-source. Keep its other metrics intact.
    owner = type(bar._our_style)
    current = owner.subElementRect
    if current is not _frame_rect:
        _frame_rect._zen_native = getattr(current, '_zen_native', current)
        owner.subElementRect = _frame_rect


class _HoverSidebar(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.tabs = window.tabbed_browser.widget
        self.bar = self.tabs.tab_bar()
        _install_frame_rect(self.bar)
        self.handle = None
        self.side = None
        self.held = self.blocked = False
        self.point = self.press = self.target = self.released_tab = None
        self.settle = QTimer(self)
        self.settle.setSingleShot(True)
        self.settle.timeout.connect(self._settled)
        self.enter_delay = QTimer(self)
        self.enter_delay.setSingleShot(True)
        self.enter_delay.timeout.connect(self._claim)
        self.leave_delay = QTimer(self)
        self.leave_delay.setSingleShot(True)
        self.leave_delay.timeout.connect(self._dismiss)
        self.glide = QVariantAnimation(self)
        self.glide.setDuration(_GLIDE_MS)
        self.glide.setStartValue(0.0)
        self.glide.setEndValue(1.0)
        self.glide.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.glide.valueChanged.connect(self._place)
        self.glide.finished.connect(self._landed)
        self.motion = MainWindow._zen_desktop_animations()
        self.motion.changed.connect(self._motion_changed)
        self.tabs._zen_rail_progress = 1.0
        self.bar._auto_hide_timer.timeout.disconnect(self.bar.maybe_hide)
        self.bar._auto_hide_timer.timeout.connect(self._timeout)

        # TabWidget resolves this method on the live bar at each selection.
        # Its native hide/show pair would cancel a pin drag or a folder press.
        self.native_switch = self.bar.on_current_changed
        self.had_switch = 'on_current_changed' in vars(self.bar)
        self.bar.on_current_changed = self._switch
        runtime_config.instance.changed.connect(self._config_changed)
        window.tabbed_browser.cur_fullscreen_requested.connect(self._fullscreen_changed)
        window.tabbed_browser.current_tab_changed.connect(self._selected)
        window.installEventFilter(self)
        self.bar.installEventFilter(self)
        self._attach_handle()
        self._config_changed('tabs.show')
        self.blocked = False

    def _attach_handle(self):
        # Don't force creation with winId(): new windows install before Show.
        handle = self.window.windowHandle()
        if handle is self.handle:
            return
        if self.handle is not None and not sip.isdeleted(self.handle):
            self.handle.removeEventFilter(self)
        self.handle = handle
        if handle is not None:
            handle.installEventFilter(self)

    def _config_changed(self, option):
        if option not in ('tabs.show', 'tabs.position'):
            return
        side = self.tabs.tabPosition()
        self.side = (side if self.bar.vertical and runtime_config.val.tabs.show == 'switching'
                     else None)
        self.tabs._zen_overlay_rail = self.side is not None
        self._close()
        # Switching to always while already peeking may not send Show/Hide.
        QCoreApplication.sendEvent(self.tabs, QEvent(_Event.LayoutRequest))
        if self.side is not None and self.bar.isVisible():
            self.bar.raise_()
        # A ,z collapse under a stationary pointer is not a new edge entry.
        self.blocked = self.side is not None and self._in_strip(QCursor.pos(), _EDGE)

    def _in_strip(self, point, width):
        pos = self.tabs.mapFromGlobal(point)
        inward = (pos.x() if self.side == QTabWidget.TabPosition.West
                  else self.tabs.width() - 1 - pos.x())
        return 0 <= pos.y() < self.tabs.height() and -_OUTER_RIM <= inward < width

    def _inside(self, point):
        # Cold activation is edge-only. After touching it, reserve the final
        # footprint for the pointer so it can lead the moving rail to a tab.
        width = _EDGE
        if self.held or self.enter_delay.isActive():
            # The hidden bar (and a just-shown bar awaiting layout) can have
            # zero width. The native hint already knows its final width.
            rail_width = self.bar.width()
            if self.bar.isHidden() or not rail_width:
                rail_width = self.bar.tabSizeHint(self.bar.currentIndex()).width()
            width = max(width, rail_width)
        elif self.bar.isVisible():
            exposed = (self.bar.geometry().right() + 1 if self.side == QTabWidget.TabPosition.West
                       else self.tabs.width() - self.bar.x())
            width = max(width, exposed)
        return self._in_strip(point, width)

    def _fullscreen(self):
        tab = self.tabs.currentWidget()
        return tab is not None and tab.data.fullscreen

    def _fullscreen_changed(self, on):
        if on:
            self._close()
            if self.side is not None:
                self.bar._auto_hide_timer.stop()
                self.bar.hide()

    def _place(self, progress):
        # Only the real rail moves. The page stack never participates, and
        # _frame_rect gives any concurrent native relayout the same position.
        self.tabs._zen_rail_progress = progress
        if self.side is not None:
            offset = round(self.bar.width() * (1.0 - progress))
            x = (-offset if self.side == QTabWidget.TabPosition.West
                 else self.tabs.width() - self.bar.width() + offset)
            self.bar.move(x, self.bar.y())

    def _landed(self):
        if self.glide.direction() == QAbstractAnimation.Direction.Backward:
            self.bar.hide()
            self._place(1.0)  # A later dock/native show starts in its normal position.

    def _motion_changed(self, enabled):
        if not enabled and self.glide.state() != QAbstractAnimation.State.Stopped:
            self.glide.stop()
            self._landed()
            self._place(1.0)

    def _slide(self, opening):
        stopped = self.glide.state() == QAbstractAnimation.State.Stopped
        if stopped and opening == self.bar.isVisible():
            return
        direction = (QAbstractAnimation.Direction.Forward if opening
                     else QAbstractAnimation.Direction.Backward)
        self.glide.setDirection(direction)
        if not self.motion.enabled:
            self.glide.stop()
            self._place(1.0)
            self.bar.setVisible(opening)
            if opening:
                QCoreApplication.sendPostedEvents(self.tabs, _Event.LayoutRequest)
            return
        if opening and self.bar.isHidden():
            self._place(0.0)
            self.bar.show()
        if stopped:
            self.glide.start()
        elif self.glide.state() == QAbstractAnimation.State.Paused:
            self.glide.resume()

    def _claim(self):
        if (self.point is None or self.blocked or self._fullscreen() or
                QGuiApplication.mouseButtons() != _NoButton):
            return
        self.enter_delay.stop()
        self.leave_delay.stop()
        self.held = True
        self.bar._auto_hide_timer.stop()
        self._slide(True)

    def _leaving(self):
        self.enter_delay.stop()
        if self.held and not self.leave_delay.isActive():
            self.leave_delay.start(_LEAVE_MS)

    def _dismiss(self):
        self.held = False
        self.leave_delay.stop()
        self._slide(False)

    def _timeout(self):
        if self.side is None:
            self.bar.maybe_hide()
        elif not self.held:
            self._slide(False)

    def _switch(self):
        if self.side is not None and self._fullscreen():
            self._fullscreen_changed(True)
        elif self.side is None:
            self.native_switch()
        elif not self.held:
            self._slide(True)
            self.bar._auto_hide_timer.start()
        # While held, visibility belongs to the pointer. This callback isn't a
        # selection signal: folder folds and pin regrouping also call it.

    def _selected(self, tab):
        # Keyboard selection while peeking has no pointer release. A drag or
        # a click still owns its gesture until the native bar finishes it.
        if self.held and self.press is None and not self.bar.drag_in_progress:
            self.released_tab = tab
            self.settle.start(0)

    def _close(self):
        self.settle.stop()
        self.press = self.target = self.released_tab = None
        self.enter_delay.stop()
        self.leave_delay.stop()
        animated = self.glide.state() != QAbstractAnimation.State.Stopped
        self.glide.stop()
        self._place(1.0)
        if self.held or animated:
            self.held = False
            self.bar._auto_hide_timer.stop()
            self.bar.maybe_hide()  # Also correct if ,z just switched to always.

    def _pointer(self, point, buttons):
        self.point = point
        if self.press is not None:
            if (self.target is not None and (point - self.press).manhattanLength() >=
                    QGuiApplication.styleHints().startDragDistance()):
                self.target = None
            return
        inside = self._inside(point)
        if not inside:
            self.blocked = False
        if buttons != _NoButton:
            self.enter_delay.stop()
            return  # Don't open across a page selection or hide mid-drag.
        if not inside:
            self._leaving()
        else:
            self.leave_delay.stop()
            if not self.held and not self.blocked and not self._fullscreen():
                if self.bar.isVisible():
                    self._claim()  # Reverse from the current frame; no second dwell.
                elif not self.enter_delay.isActive():
                    self.enter_delay.start(_ENTER_MS)

    def _tab_at(self, pos):
        index = self.bar._zen_rail_index(pos)
        return self.tabs.widget(index) if index >= 0 else None

    def _bar_button(self, event):
        if event.button() != _Left:
            return
        point = event.globalPosition().toPoint()
        if event.type() != _Event.MouseButtonRelease:
            self._pointer(point, _NoButton)
            if self.held:
                self.press = point
                if self.glide.state() == QAbstractAnimation.State.Running:
                    self.glide.pause()  # Don't move a tab out from under a press or drag.
                # A batch mark on the current page is not a selection. Keep
                # lending the sidebar to the pointer for the next mark.
                marking = event.modifiers() in (Qt.KeyboardModifier.ControlModifier, Qt.KeyboardModifier.ShiftModifier)
                self.target = None if marking else self._tab_at(event.position().toPoint())
        elif self.press is not None:
            self._pointer(point, event.buttons())
            if self.target is not None and self._tab_at(event.position().toPoint()) is self.target:
                self.released_tab = self.target
            self.press = self.target = None
            # Pinned tiles select on release, regular tabs can select on press.
            # Let both finish, including the native mouse grab, before hiding.
            self.settle.start(0)

    def _settled(self):
        tab, self.released_tab = self.released_tab, None
        if not self.held:
            return
        if (self.point is None or not self.window.isVisible() or self._fullscreen() or
                (tab is not None and self.tabs.currentWidget() is tab)):
            self.blocked = self.point is not None and self._inside(self.point)
            self._dismiss()
        elif self.press is None:
            # Tab insert/remove and bulk title updates can hide the bar too;
            # ignore a hide/show pair but reclaim a native hide while hovered.
            if self._inside(self.point):
                self._slide(True)
            else:
                self._leaving()

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.window:
            if kind in (_Event.Show, _Event.WinIdChange):
                self._attach_handle()
            elif kind in (_Event.Hide, _Event.WindowDeactivate):
                self._close()
            return False
        if self.side is None:
            return False
        if kind in (_Event.MouseMove, _Event.NonClientAreaMouseMove, _Event.Enter):
            buttons = QGuiApplication.mouseButtons() if kind == _Event.Enter else event.buttons()
            self._pointer(event.globalPosition().toPoint(), buttons)
        elif watched is self.handle and kind == _Event.MouseButtonRelease and self.held and self.press is None:
            # Child controls (pager and scrollbar) own their grab, not the tab
            # gesture. Recheck the release point even when no further move arrives.
            self._pointer(event.globalPosition().toPoint(), event.buttons())
        elif watched is self.bar:
            if kind == _Event.Show:
                self.bar.raise_()  # Above the entire native stack, including both split pages.
            elif kind in (_Event.MouseButtonPress, _Event.MouseButtonDblClick, _Event.MouseButtonRelease):
                self._bar_button(event)
            elif kind == _Event.UngrabMouse and self.press is not None:
                self.press = self.target = None
                self.settle.start(0)
            elif kind == _Event.Hide:
                self.glide.stop()
                self.tabs._zen_rail_progress = 1.0
                if self.held:
                    self.settle.start(0)
        elif kind == _Event.Leave:
            # Leave has no coordinates. Touching the compositor's border is
            # still an edge hover, not a departure towards the page.
            point = QCursor.pos()
            if self._in_strip(point, _EDGE):
                self._pointer(point, QGuiApplication.mouseButtons())
            else:
                self.point = None
                self.blocked = False
                if self.press is None and QGuiApplication.mouseButtons() == _NoButton:
                    self._leaving()
        return False

    def dispose(self):
        self._close()
        self.motion.changed.disconnect(self._motion_changed)
        self.bar._auto_hide_timer.timeout.disconnect(self._timeout)
        self.bar._auto_hide_timer.timeout.connect(self.bar.maybe_hide)
        self.window.removeEventFilter(self)
        self.bar.removeEventFilter(self)
        if self.handle is not None and not sip.isdeleted(self.handle):
            self.handle.removeEventFilter(self)
        if self.had_switch:
            self.bar.on_current_changed = self.native_switch
        else:
            del self.bar.on_current_changed
        runtime_config.instance.changed.disconnect(self._config_changed)
        self.window.tabbed_browser.current_tab_changed.disconnect(self._selected)
        self.window.tabbed_browser.cur_fullscreen_requested.disconnect(self._fullscreen_changed)
        self.deleteLater()


def _install(window):
    previous = getattr(window, '_zen_hover_sidebar', None)
    if isinstance(previous, _HoverSidebar):
        # centered_command just reinstalled the rail's consuming drop filter.
        # Qt runs the last installed filter first; observe without swallowing.
        previous.bar.installEventFilter(previous)
        return
    if previous is not None:
        previous.dispose()
    window._zen_hover_sidebar = _HoverSidebar(window)


MainWindow._zen_hover_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
