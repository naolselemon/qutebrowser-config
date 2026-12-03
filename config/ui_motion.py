"""Fade browser chrome with ,z; retain native tab-switching and in-mode behavior.

Uses Qt widget opacity, never the web view; ui_chrome's narrow edge shadows track
the same effect. Repeated toggles reverse in place; config reloads cancel
transitions. Omarchy's enable-animations setting controls reduced motion.
Source this file from config.py, not as a userscript.
"""

import subprocess

from qutebrowser.api import cmdutils
from qutebrowser.config import config as runtime_config
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt import sip
from qutebrowser.qt.core import (
    QEasingCurve, QObject, QParallelAnimationGroup, QProcess, QPropertyAnimation, pyqtSignal,
)
from qutebrowser.qt.widgets import QGraphicsOpacityEffect
from qutebrowser.utils import objreg


_DESKTOP_ANIMATIONS = ('org.gnome.desktop.interface', 'enable-animations')


def _read_animations():
    return subprocess.check_output(
        ['gsettings', 'get', *_DESKTOP_ANIMATIONS], stderr=subprocess.PIPE, timeout=1,
    ).strip() == b'true'


class _DesktopAnimations(QObject):
    """One change subscription for every rail in the browser."""

    changed = pyqtSignal(bool)

    def __init__(self, app):
        super().__init__(app)
        try:
            self.enabled = _read_animations()
        except (OSError, subprocess.SubprocessError):
            self.enabled = False
        self._monitor = QProcess(self)
        self._monitor.readyReadStandardOutput.connect(self._read_changes)
        self._monitor.errorOccurred.connect(lambda _error: self._set(False))
        self._monitor.finished.connect(lambda *_args: self._set(False))
        app.aboutToQuit.connect(self._monitor.close)
        self._monitor.start('gsettings', ['monitor', *_DESKTOP_ANIMATIONS])

    def _read_changes(self):
        while self._monitor.canReadLine():
            _, _, value = bytes(self._monitor.readLine()).partition(b':')
            value = value.strip()
            if value in (b'true', b'false'):
                self._set(value == b'true')

    def _set(self, enabled):
        if enabled != self.enabled:
            self.enabled = enabled
            self.changed.emit(enabled)


def _desktop_animations():
    app = objects.qapp
    if not hasattr(app, '_zen_desktop_animations'):
        app._zen_desktop_animations = _DesktopAnimations(app)
    return app._zen_desktop_animations


MainWindow._zen_desktop_animations = staticmethod(_desktop_animations)


class ChromeMotion(QObject):
    """One controller for the global tabs.show/statusbar.show settings."""

    def __init__(self):
        super().__init__(objects.qapp)
        self._group = QParallelAnimationGroup(self)
        self._group.finished.connect(self._finish)
        self._effects = []
        self._running = False
        self._updating = False
        self._expanded = False
        runtime_config.instance.changed.connect(self._config_changed)

    def _set_visibility(self, expanded):
        self._updating = True
        try:
            runtime_config.instance.set_obj('tabs.show', 'always' if expanded else 'switching')
            runtime_config.instance.set_obj('statusbar.show', 'always' if expanded else 'in-mode')
        finally:
            self._updating = False

    def _restore_effects(self):
        for effect in self._effects:
            if not sip.isdeleted(effect):
                effect.setEnabled(False)
                effect.setOpacity(1.0)
        self._effects.clear()

    def _config_changed(self, option):
        if self._updating or option not in ('tabs.show', 'statusbar.show'):
            return
        self._group.stop()
        self._group.clear()
        self._running = False
        self._restore_effects()

    def _finish(self):
        self._running = False
        self._set_visibility(self._expanded)
        self._restore_effects()
        self._group.clear()

    def toggle(self):
        # Config reloads discard imported modules; PyGObject cannot be safely
        # reimported there. The desktop CLI reads the same live preference.
        try:
            animations = _read_animations()
        except (OSError, subprocess.SubprocessError) as error:
            raise cmdutils.CommandError('Cannot read the desktop animation preference') from error

        if not self._running:
            self._expanded = (
                runtime_config.val.tabs.show == 'always'
                and runtime_config.val.statusbar.show == 'always'
            )
        self._expanded = not self._expanded
        self._group.stop()
        self._group.clear()

        if not animations:
            self._finish()
            return

        self._effects.clear()
        for win_id in list(objreg.window_registry):
            window = objreg.get('main-window', scope='window', window=win_id)
            for widget in (window.tabbed_browser.widget.tabBar(), window.status):
                effect = widget.graphicsEffect()
                if effect is None:
                    effect = QGraphicsOpacityEffect(widget)
                    effect.setEnabled(False)
                    widget.setGraphicsEffect(effect)
                shadow = getattr(widget, '_zen_edge_shadow', None)
                if shadow is not None and not sip.isdeleted(shadow):
                    shadow.bind_effect(effect)
                # Keep the current opacity when reversing a running transition.
                start = effect.opacity() if effect.isEnabled() else float(widget.isVisible())
                effect.setOpacity(start)
                effect.setEnabled(True)
                self._effects.append(effect)
                end = float(self._expanded)
                animation = QPropertyAnimation(effect, b'opacity')
                animation.setStartValue(start)
                animation.setEndValue(end)
                animation.setDuration(max(1, round(180 * abs(end - start))))
                animation.setEasingCurve(QEasingCurve.Type.OutCubic)
                self._group.addAnimation(animation)

        # Fade out before native layout collapse; show before fading in.
        self._running = True
        self._set_visibility(True)
        if self._group.animationCount():
            self._group.start()
        else:
            self._finish()


# config-source may execute this repeatedly; retain only one command/controller.
_previous_controller = objreg.get('zen-ui-motion', default=None)
if _previous_controller is not None:
    _previous_controller._config_changed('tabs.show')
    runtime_config.instance.changed.disconnect(_previous_controller._config_changed)
    objreg.delete('zen-ui-motion')
    _previous_controller.deleteLater()

objects.commands.pop('zen-toggle-ui', None)


@cmdutils.register(name='zen-toggle-ui')
def zen_toggle_ui():
    """Fade between compact browser chrome and the visible sidebar/status bar."""
    controller = objreg.get('zen-ui-motion', default=None)
    if controller is None:
        controller = ChromeMotion()
        objreg.register('zen-ui-motion', controller)
    controller.toggle()
