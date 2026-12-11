"""One-time :config-source migration from the old profile-wide website overlay."""

from qutebrowser.browser.webengine import webenginesettings
from qutebrowser.config import config as qconfig
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt import sip
from qutebrowser.qt.core import QObject
from qutebrowser.qt.webenginecore import QWebEnginePage, QWebEngineScript, QWebEngineSettings
from qutebrowser.qt.widgets import QApplication
from qutebrowser.utils import objreg, urlmatch, usertypes


_DARK = 'colors.webpage.darkmode.enabled'
_STATE = QWebEnginePage.LifecycleState
_WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld.value
_HISTORY_CACHE = getattr(QWebEngineSettings.WebAttribute, 'BackForwardCacheEnabled', None)
# dispose() disconnects the controller's observers/listeners, removes its own
# style node and clears its tracked article/code markers. Don't sweep site DOM.
_DISPOSE = 'globalThis.__zenWebsiteTheme?.dispose(); delete globalThis.__zenWebSettings;'


def _dispose(page):
    if page.url().scheme() in ('http', 'https'):
        page.runJavaScript(_DISPOSE, _WORLD)


class _FinishRetirement(QObject):
    """Also retire pre-upgrade history documents when Chromium first restores them."""

    def __init__(self, page, history_cache):
        super().__init__(page)
        self.history_cache = history_cache
        page.loadFinished.connect(self.finish)
        page.lifecycleStateChanged.connect(self.finish)

    def finish(self, *_):
        page = self.parent()
        state = page.lifecycleState()
        if state == _STATE.Frozen or (state == _STATE.Active and page.isLoading()):
            return
        if not self.history_cache:
            page.loadFinished.disconnect(self.finish)
            page.lifecycleStateChanged.disconnect(self.finish)
            self.deleteLater()
        if state == _STATE.Active:
            _dispose(page)


def _retire_tab(tab):
    page = tab._widget.page()
    pending = getattr(page, '_zen_web_pending', None)
    if pending is not None:
        page.loadFinished.disconnect(pending.flush)
        page.lifecycleStateChanged.disconnect(pending.thawed)
        del page._zen_web_pending
        pending.deleteLater()

    if hasattr(QWebEngineSettings.WebAttribute, 'ForceDarkMode'):
        # Restore inheritance (UNSET) unless the user has another matching
        # qutebrowser URL setting. Changing settings does not wake a renderer.
        url = page.url()
        value = qconfig.instance.get_obj(_DARK, url=url, fallback=False) if url.isValid() else usertypes.UNSET
        tab.settings.set_attribute(_DARK, value)

    state = page.lifecycleState()
    if state == _STATE.Discarded:
        return  # No live document. The normal load will have no old scripts.
    history_cache = _HISTORY_CACHE is not None and page.settings().testAttribute(_HISTORY_CACHE)
    if history_cache or state == _STATE.Frozen or page.isLoading():
        _FinishRetirement(page, history_cache)
    if state == _STATE.Active:
        _dispose(page)


def _retire():
    # The registry includes detached Glance previews as well as both split panes.
    tabs = [tab for win_id, win in objreg.window_registry.items() if not sip.isdeleted(win)
            for tab in objreg.get('tab-registry', scope='window', window=win_id).values()
            if not sip.isdeleted(tab) and not tab.pending_removal]
    profiles = {tab._widget.page().profile() for tab in tabs}
    profiles.update((webenginesettings.default_profile, webenginesettings.private_profile))
    for profile in profiles:
        if profile is None:
            continue
        scripts = profile.scripts()
        for name in ('zen-scoped-website-theme', 'zen-scoped-website-theme-settings'):
            for script in scripts.find(name):
                scripts.remove(script)
        if hasattr(profile, '_zen_web_sources'):
            # A runJavaScript result already in flight in old _DeferredSync
            # reads this tuple *after* disconnection. Don't let it replay assets.
            profile._zen_web_sources = ('null', '', '')

    for pattern in ('http://*/*', 'https://*/*'):
        qconfig.instance.unset(_DARK, pattern=urlmatch.UrlPattern(pattern))
    qconfig.instance.unset('colors.webpage.bg')  # qute also updates live canvases
    for tab in tabs:
        _retire_tab(tab)

    if hasattr(MainWindow, '_zen_web_retheme'):
        del MainWindow._zen_web_retheme
    if hasattr(MainWindow, '_zen_theme_apply_scheme'):
        app = QApplication.instance()
        if app is not None and hasattr(app.styleHints(), 'unsetColorScheme'):
            app.styleHints().unsetColorScheme()
        del MainWindow._zen_theme_apply_scheme


_retire()
