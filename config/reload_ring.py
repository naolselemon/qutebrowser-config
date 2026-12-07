"""Centered feedback for native reloads; no key interception or page injection."""
from math import cos, sin, tau

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt import sip
from qutebrowser.qt.core import QElapsedTimer, QEvent, QPointF, QRectF, Qt, QTimer
from qutebrowser.qt.gui import QColor, QPainter, QPen
from qutebrowser.qt.widgets import QWidget
from qutebrowser.utils import objreg


# Logical pixels; Qt handles the display's device pixel ratio.
_DOTS = tuple(QPointF(32 + 20 * sin(i * tau / 12), 32 - 20 * cos(i * tau / 12)) for i in range(12))
_MIN_VISIBLE_MS = 320


class _ReloadRing(QWidget):
    def __init__(self, window):
        self.browser = window.tabbed_browser
        super().__init__(self.browser.widget)
        self.setObjectName('zen-reload-ring')
        self.setAccessibleName('Refreshing page')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(64, 64)
        self.tab = self.page = None
        self.head = 0
        self.age = QElapsedTimer()
        self.tick = QTimer(self)
        self.tick.setInterval(75)
        self.tick.timeout.connect(self.advance)
        self.hold = QTimer(self)
        self.hold.setSingleShot(True)
        self.hold.timeout.connect(self.finish)
        self.motion = window._zen_desktop_animations()
        self.motion.changed.connect(self.sync_motion)
        self.hide()
        self.browser.current_tab_changed.connect(self.select)
        self.select(self.browser.widget.currentWidget())

    def select(self, tab):
        if tab is self.tab:
            return
        self.clear()
        if self.page is not None and not sip.isdeleted(self.page):
            self.page.navigation_request.disconnect(self.request)
            self.page.loadFinished.disconnect(self.finish)
            self.page.renderProcessTerminated.disconnect(self.clear)
        if self.tab is not None and not sip.isdeleted(self.tab):
            self.tab.removeEventFilter(self)
        self.tab, self.page = tab, tab._widget.page() if tab is not None else None
        if self.page is not None:
            tab.installEventFilter(self)
            self.page.navigation_request.connect(self.request)
            self.page.loadFinished.connect(self.finish)
            self.page.renderProcessTerminated.connect(self.clear)

    def request(self, nav):
        if not nav.is_main_frame or not nav.accepted:
            return
        if nav.navigation_type == nav.Type.reload:
            self.hold.stop()
            self.age.start()
            self.head = 0
            self.center()
            self.raise_()
            self.show()
            self.update()
        elif nav.navigation_type != nav.Type.redirect:
            self.clear()

    def finish(self):
        if self.isHidden() or self.page.isLoading():
            return
        remaining = _MIN_VISIBLE_MS - self.age.elapsed()
        if remaining > 0:
            self.hold.start(remaining)
        else:
            self.clear()

    def clear(self):
        self.hold.stop()
        self.hide()

    def center(self):
        rect = self.geometry()
        rect.moveCenter(self.tab.mapTo(self.parentWidget(), self.tab.rect().center()))
        self.move(rect.topLeft())

    def eventFilter(self, watched, event):
        if not self.isHidden() and event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
            self.center()
        return False

    def sync_motion(self):
        if self.motion.enabled and self.isVisible():
            self.tick.start()
        else:
            self.tick.stop()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync_motion()

    def hideEvent(self, event):
        self.tick.stop()
        super().hideEvent(event)

    def advance(self):
        self.head = (self.head + 1) % len(_DOTS)
        self.update()

    def paintEvent(self, event):
        palette = MainWindow._zen_theme_palette
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ground, edge = QColor(palette['background']), QColor(palette['muted'])
        ground.setAlpha(235)
        edge.setAlpha(120)
        painter.setBrush(ground)
        painter.setPen(QPen(edge, 1.0))
        painter.drawEllipse(QRectF(1.5, 1.5, 61, 61))
        painter.setPen(Qt.PenStyle.NoPen)
        ink = QColor(palette['accent'])
        for i, point in enumerate(_DOTS):
            trail = (self.head - i) % len(_DOTS)
            weight = max(0, 1 - trail / 8)
            ink.setAlpha(75 + round(180 * weight))
            painter.setBrush(ink)
            radius = 1.85 + 1.25 * weight
            painter.drawEllipse(point, radius, radius)

    def dispose(self):
        self.select(None)
        self.motion.changed.disconnect(self.sync_motion)
        self.browser.current_tab_changed.disconnect(self.select)
        self.deleteLater()


def _install(window):
    old = getattr(window, '_zen_reload_ring', None)
    if isinstance(old, _ReloadRing):
        return
    if old is not None:
        old.dispose()
    window._zen_reload_ring = _ReloadRing(window)


MainWindow._zen_reload_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
