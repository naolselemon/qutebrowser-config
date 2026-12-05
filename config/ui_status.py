"""Native status-row insert cue, compact URL, and real-load charging capsule (qutebrowser 3.7).

The native URL type still owns security/error colors. Hovered destinations stay
full-length until unhover, and both addresses have a full tooltip. Ctrl-l remains
native. Capsule opacity is painted locally, independent of ,z's chrome effect.
MainWindow._zen_status_install is called by centered_command's lifecycle owner.
"""

import html

from qutebrowser.api import config as qconfig
from qutebrowser.config import config as runtime_config
from qutebrowser.keyinput import modeman
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import (
    QAbstractAnimation, QEasingCurve, QRectF, QSize, Qt, QTimer, QUrl, QVariantAnimation,
)
from qutebrowser.qt.gui import QBrush, QColor, QPainter, QPainterPath, QPen
from qutebrowser.qt.widgets import QLabel, QProgressBar, QSizePolicy
from qutebrowser.utils import objreg, usertypes


class _InsertIndicator(QLabel):
    """An inline cue; the native status layout owns its space, never the page."""

    def __init__(self, window, manager):
        status = window.status
        super().__init__(status)
        self._status = status
        self._manager = manager
        self.setObjectName('zen-insert-indicator')
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAccessibleName('Insert mode. Escape to leave.')
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.refresh_theme()
        # Keep both the native text/command stack and configured widgets in place.
        status._hbox.insertWidget(0, self)
        self.setVisible(manager.mode == usertypes.KeyMode.insert)

    def refresh_theme(self):
        text = MainWindow._zen_theme_palette['foreground']
        self.setText(f'<b>Insert</b>&nbsp; <span style="color: {text}"><small>Esc</small></span>')

    def maybe_hide(self):
        # Only command/find moved out of the native row. In insert mode the
        # usual in-mode strategy reserves one native row (at either edge).
        if (runtime_config.val.statusbar.show == 'in-mode'
                and self._manager.mode == usertypes.KeyMode.command):
            self._status.hide()
        else:
            type(self._status).maybe_hide(self._status)

    def set_mode_text(self, name):
        if name in ('insert', 'command'):
            self._status.txt.setText('')
        else:
            type(self._status)._set_mode_text(self._status, name)

    def set_mode_active(self, mode, active):
        type(self._status).set_mode_active(self._status, mode, active)
        if mode == usertypes.KeyMode.insert:
            self.setVisible(active)
        if active and mode in (usertypes.KeyMode.insert, usertypes.KeyMode.command):
            self.maybe_hide()


def _install_mode_indicators(window, *, connected):
    status = window.status
    previous = getattr(status, '_zen_insert_indicator', None)
    if isinstance(previous, _InsertIndicator):
        return
    manager = modeman.instance(window.win_id)
    fullscreen = window.tabbed_browser.cur_fullscreen_requested
    if connected:
        fullscreen.disconnect(status.maybe_hide)

    # Windows opened before the inline cue retain Python closures as both
    # instance methods and Qt slots. Remove both references before restoring
    # native mode entry; replacing the page widget alone would still hide us.
    badge = getattr(window, '_zen_insert_badge', None)
    if badge is not None:
        manager.entered.disconnect(status.on_mode_entered)
        manager.entered.disconnect(badge.sync)
        manager.left.disconnect(badge.on_leave)
        del status.on_mode_entered
        manager.entered.connect(status.on_mode_entered)
        badge.parentWidget().removeEventFilter(badge)
        badge.hide()
        badge.deleteLater()
        del window._zen_insert_badge

    if previous is not None:
        status._hbox.removeWidget(previous)
        previous.hide()
        previous.deleteLater()

    cue = status._zen_insert_indicator = _InsertIndicator(window, manager)
    status.maybe_hide = cue.maybe_hide
    status._set_mode_text = cue.set_mode_text
    status.set_mode_active = cue.set_mode_active
    if connected:
        fullscreen.connect(cue.maybe_hide)
    if status.txt.text() in ('-- INSERT MODE --', '-- COMMAND MODE --'):
        status.txt.setText('')
    cue.maybe_hide()


_native_connect_signals = getattr(MainWindow._connect_signals, '_zen_status_original',
                                  MainWindow._connect_signals)


def _connect_signals(window):
    # The mode manager is initialized between _init_completion and this hook.
    _install_mode_indicators(window, connected=False)
    _native_connect_signals(window)


_connect_signals._zen_status_original = _native_connect_signals
MainWindow._connect_signals = _connect_signals


def _compact_address(full):
    # safe_display_string prefixes decoded IDNs with their ASCII hostname.
    # Parse the address, but always display the ASCII host rather than a brand
    # alias or a potentially confusable Unicode rendering.
    address = full
    if address.startswith('(') and ') ' in address:
        address = address.partition(') ')[2]
    url = QUrl(address)
    if not url.isValid():
        return full
    scheme = url.scheme().lower()
    host = url.host(QUrl.ComponentFormattingOption.FullyEncoded)
    if scheme == 'qute':
        return 'qute: ' + (host or url.path().strip('/') or 'internal page')
    if scheme == 'file':
        name = url.fileName() or url.path() or '/'
        return 'file: ' + ((host + '/') if host else '') + name
    if scheme in ('about', 'chrome', 'chrome-error', 'devtools'):
        return scheme + ': ' + (host or url.path() or 'internal page')
    if scheme in ('blob', 'view-source'):
        return scheme + ': ' + _compact_address(url.path())
    if host:
        if ':' in host:
            host = '[' + host + ']'
        port = url.port()
        defaults = {'http': 80, 'https': 443, 'ftp': 21, 'ws': 80, 'wss': 443}
        if port != -1 and port != defaults.get(scheme):
            host += ':' + str(port)
        return host
    if scheme:
        # Never spill data: payloads or javascript: bodies into idle chrome.
        return scheme + ': ' + {'data': 'document', 'javascript': 'script'}.get(scheme, 'resource')
    return full


def _update_compact_url(self):
    self._zen_status_native_update()
    full = self._hover_url if self._hover_url is not None else self._normal_url
    if full is None:
        full = ''
    if self._hover_url is None and full:
        self.setText(_compact_address(full))
    self.setToolTip('<qt>' + html.escape(full) + '</qt>' if full else '')
    self.setAccessibleDescription(full)


class ChargingCapsule(QProgressBar):
    """One bounded progress animation, fade animation, and single-shot hold."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName('zen-load-capsule')
        self.setAccessibleName('Page loading progress')
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setRange(0, 100)
        self.setTextVisible(False)
        self.enabled = False  # Native StatusBar._draw_widgets owns membership.
        self._phase = 'idle'
        self._display_progress = 0.0
        self._opacity = 1.0
        self._motion = MainWindow._zen_desktop_animations()
        self.refresh_theme()
        self._progress_animation = QVariantAnimation(self)
        self._progress_animation.setDuration(160)
        self._progress_animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._progress_animation.valueChanged.connect(self._paint_progress)
        self._fade_animation = QVariantAnimation(self)
        self._fade_animation.setDuration(180)
        self._fade_animation.valueChanged.connect(self._paint_opacity)
        self._fade_animation.finished.connect(self._hide_finished)
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.timeout.connect(self._fade_finished)
        self._connections = []
        self.bind(self._motion.changed, self._motion_changed)
        self.hide()

    def refresh_theme(self):
        self._track_brush = QBrush(QColor(qconfig.get('colors.completion.odd.bg')))
        self._fill_brushes = {
            phase: QBrush(QColor(qconfig.get(setting)))
            for phase, setting in (
                ('loading', 'colors.statusbar.progress.bg'),
                ('success', 'colors.statusbar.url.fg'),
                ('warn', 'colors.statusbar.url.warn.fg'),
                ('error', 'colors.statusbar.url.error.fg'),
            )
        }
        self._border_pens = {
            'normal': QPen(QColor(qconfig.get('colors.completion.category.border.bottom')), 1.0),
            'warn': QPen(self._fill_brushes['warn'].color(), 1.0),
            'error': QPen(self._fill_brushes['error'].color(), 1.0),
        }
        self.update()

    def bind(self, signal, slot):
        signal.connect(slot)
        self._connections.append((signal, slot))

    def dispose(self):
        self._cancel()
        for signal, slot in self._connections:
            signal.disconnect(slot)
        self._connections.clear()
        self.hide()
        self.deleteLater()

    def _cancel(self):
        self._progress_animation.stop()
        self._fade_animation.stop()
        self._settle_timer.stop()
        self._opacity = 1.0

    def _motion_changed(self, enabled):
        if enabled:
            return
        if self._progress_animation.state() == QAbstractAnimation.State.Running:
            self._progress_animation.stop()
            self._paint_progress(self.value())
        if self._fade_animation.state() == QAbstractAnimation.State.Running:
            self._fade_animation.stop()
            self._hide_finished()

    def _paint_progress(self, value):
        self._display_progress = float(value)
        self.update()

    def _paint_opacity(self, value):
        self._opacity = float(value)
        self.update()

    def _set_progress(self, value, *, animate=True):
        value = max(0, min(100, value))
        self.setValue(value)
        self._progress_animation.stop()
        if animate and self._motion.enabled and self.enabled and self.isVisible():
            self._progress_animation.setStartValue(self._display_progress)
            self._progress_animation.setEndValue(float(value))
            self._progress_animation.start()
        else:
            self._paint_progress(value)

    def on_load_started(self):
        self._cancel()
        self._phase = 'loading'
        self._set_progress(0, animate=False)
        self.setToolTip('Loading page')
        self.setAccessibleDescription('Loading page')
        self.setVisible(self.enabled)

    def on_load_progress(self, value):
        if self._phase not in ('loading', 'complete'):
            return
        self._set_progress(value)
        self.setToolTip('Loading page: {}%'.format(value))
        if value == 100 and self._phase == 'loading':
            # Qt sometimes emits progress(100) without loadFinished. Retire a
            # completed transfer neutrally; never manufacture a success signal.
            self._phase = 'complete'
            self.setToolTip('Transfer complete; waiting for page status')
            self._settle_timer.start(600)

    def on_load_finished(self, ok):
        self._finish('success' if ok else 'error')

    def on_load_status_changed(self, status):
        if status == usertypes.LoadStatus.warn:
            self._finish('warn')
        elif status == usertypes.LoadStatus.error:
            self._finish('error')
        elif status in (usertypes.LoadStatus.success, usertypes.LoadStatus.success_https):
            self._finish('success')

    def _finish(self, phase):
        # Qt's progress(100) workaround can publish a native warning before
        # loadFinished(True). A less severe result must not erase it. A new
        # navigation/tab resets _phase before accepting its own result.
        if (self._phase == phase or self._phase == 'error'
                or (self._phase == 'warn' and phase == 'success')):
            return
        self._fade_animation.stop()
        self._settle_timer.stop()
        self._opacity = 1.0
        self._phase = phase
        descriptions = {'success': 'Page loaded', 'error': 'Page load failed or stopped',
                        'warn': 'Page loaded with a security warning'}
        self.setToolTip(descriptions[phase])
        self.setAccessibleDescription(descriptions[phase])
        self.setVisible(self.enabled)
        self.update()
        if self.enabled:
            self._settle_timer.start(850 if phase in ('error', 'warn') else 250)
        else:
            self._cancel()

    def _fade_finished(self):
        if self._motion.enabled and self.isVisible():
            self._fade_animation.setStartValue(1.0)
            self._fade_animation.setEndValue(0.0)
            self._fade_animation.start()
        else:
            self._hide_finished()

    def _hide_finished(self):
        self.hide()
        # Keep the result to deduplicate finish and load-status notifications.
        self._progress_animation.stop()

    def on_tab_changed(self, tab):
        self._cancel()
        self._phase = 'loading' if tab.load_status() == usertypes.LoadStatus.loading else 'idle'
        self._set_progress(tab.progress(), animate=False)
        if self._phase == 'loading':
            self.setToolTip('Loading page: {}%'.format(tab.progress()))
            self.setAccessibleDescription('Loading page')
            self.setVisible(self.enabled)
            if tab.progress() == 100:
                self.on_load_progress(100)
        else:
            self.hide()

    def sizeHint(self):
        return QSize(96, self.fontMetrics().height())

    def minimumSizeHint(self):
        return self.sizeHint()

    def paintEvent(self, event):
        event.accept()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(self._opacity)
        height = min(10.0, max(2.0, self.height() - 2.0))
        rect = QRectF(1.0, (self.height() - height) / 2.0, self.width() - 2.0, height)
        radius = height / 2.0
        track = QPainterPath()
        track.addRoundedRect(rect, radius, radius)
        painter.fillPath(track, self._track_brush)
        painter.save()
        painter.setClipPath(track)
        fill = QRectF(rect)
        fill.setWidth(rect.width() * self._display_progress / 100.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._fill_brushes.get(self._phase, self._fill_brushes['loading']))
        painter.drawRoundedRect(fill, radius, radius)
        painter.restore()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(self._border_pens.get(self._phase, self._border_pens['normal']))
        painter.drawPath(track)


def _install(window):
    status = window.status
    # config-source can re-import modules; patch the live widget's actual class.
    url_type = type(status.url)
    if not hasattr(url_type, '_zen_status_native_update'):
        url_type._zen_status_native_update = url_type._update_url
    url_type._update_url = _update_compact_url
    browser = window.tabbed_browser
    old = status.prog
    if isinstance(old, ChargingCapsule):
        status.url._update_url()
        return
    # Native connections already exist for live windows, but are connected
    # after _init_completion for newly constructed ones. Transfer only those
    # which exist; the native lifecycle wires new windows exactly once.
    transferred = []
    for signal, method in ((browser.cur_progress, 'on_load_progress'),
                           (browser.cur_load_started, 'on_load_started')):
        try:
            signal.disconnect(getattr(old, method))
        except TypeError:
            continue
        transferred.append((signal, method))
    capsule = ChargingCapsule(status)
    capsule.enabled = old.enabled
    status.prog = capsule
    item = status._hbox.replaceWidget(old, capsule)
    if item is not None:
        del item
    old.hide()
    if hasattr(old, 'dispose'):
        old.dispose()
    else:
        old.deleteLater()
    for signal, method in transferred:
        signal.connect(getattr(capsule, method))
    capsule.bind(browser.cur_load_finished, capsule.on_load_finished)
    capsule.bind(browser.cur_load_status_changed, capsule.on_load_status_changed)
    window._zen_status_capsule = capsule
    status.url._update_url()
    tab = browser.widget.currentWidget()
    if tab is not None:
        capsule.on_tab_changed(tab)


def _retheme(window):
    window.status.prog.refresh_theme()
    if hasattr(window.status, '_zen_insert_indicator'):
        window.status._zen_insert_indicator.refresh_theme()


MainWindow._zen_status_retheme = staticmethod(_retheme)
MainWindow._zen_status_install = staticmethod(_install)
for _win_id in list(objreg.window_registry):
    _window = objreg.get('main-window', scope='window', window=_win_id, default=None)
    if _window is not None:
        _install(_window)
        _install_mode_indicators(_window, connected=True)
