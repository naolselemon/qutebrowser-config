"""Centered feedback for the selected WebEngine document, including reloads."""
from functools import cache
from pathlib import Path

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt import sip
from qutebrowser.qt.core import QElapsedTimer, QEvent, QRect, Qt, QTimer
from qutebrowser.qt.gui import QPainter, QPixmap
from qutebrowser.qt.webenginecore import QWebEngineLoadingInfo
from qutebrowser.qt.widgets import QWidget
from qutebrowser.utils import objreg


# The loop turns in one direction. All windows share the same sheet.
_SHEET = str(Path(__file__).with_name('capillary.png'))
_TILE = 128
_LOOP_MS = 2800  # Three breaths over five 560 ms turn beats.
_CYCLE = 160
_MIN_VISIBLE_MS = 320
_Load = QWebEngineLoadingInfo.LoadStatus


@cache
def _sheet():
    return QPixmap(_SHEET)


class _ReloadRing(QWidget):
    def __init__(self, window):
        self.tabs = window.tabbed_browser.widget
        super().__init__(self.tabs)
        self.setObjectName('zen-reload-ring')
        self.setAccessibleName('Loading page')
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(64, 64)
        self.tab = self.page = None
        self.frame = 0
        self.age = QElapsedTimer()
        self.tick = QTimer(self)
        self.tick.setInterval(18)  # Paint cadence is independent of playback speed.
        self.tick.timeout.connect(self.advance)
        self.hold = QTimer(self)
        self.hold.setSingleShot(True)
        self.hold.timeout.connect(self.finish)
        self.motion = window._zen_desktop_animations()
        self.motion.changed.connect(self.sync_motion)
        self.hide()
        self.tabs.currentChanged.connect(self.select_current)
        self.select_current()

    def select_current(self):
        # The native stack also notifies when closing its last page.
        self.select(self.tabs.currentWidget())

    def select(self, tab):
        if tab is self.tab:
            return
        self.clear()
        if self.page is not None and not sip.isdeleted(self.page):
            self.page.loadingChanged.disconnect(self.loading_changed)
            self.page.renderProcessTerminated.disconnect(self.clear)
        if self.tab is not None and not sip.isdeleted(self.tab):
            self.tab.removeEventFilter(self)
        self.tab, self.page = tab, tab._widget.page() if tab is not None else None
        if self.page is not None:
            tab.installEventFilter(self)
            self.page.loadingChanged.connect(self.loading_changed)
            self.page.renderProcessTerminated.connect(self.clear)
            if self.page.isLoading():
                self.start()  # Selected, restored or installed partway through a load.

    def loading_changed(self, info):
        # WebEngine starts a load for the main frame, not anchor or iframe
        # navigation. Redirects continue that load; even cached loads get an
        # explicit start (isLoading() may already be false on delivery).
        status = info.status()
        if status == _Load.LoadStartedStatus:
            self.start()
        elif status == _Load.LoadSucceededStatus:
            self.finish()
        elif not self.page.isLoading():  # Don't clear a newer load for a late stop/error.
            self.clear()

    def start(self):
        self.hold.stop()
        if not self.isHidden():
            return  # Preserve the running loop on overlapping navigations.
        self.age.start()
        self.frame = 0
        self.center()
        self.raise_()
        self.show()
        self.update()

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
        frame = self.age.elapsed() * _CYCLE // _LOOP_MS % _CYCLE
        if frame != self.frame:
            self.frame = frame
            self.update()

    def paintEvent(self, event):
        row, col = divmod(self.frame, 8)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap(self.rect(), _sheet(), QRect(col * _TILE, row * _TILE, _TILE, _TILE))

    def dispose(self):
        self.select(None)
        self.motion.changed.disconnect(self.sync_motion)
        self.tabs.currentChanged.disconnect(self.select_current)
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
