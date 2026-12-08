"""One isolated website-theme controller per top-level document.

Qt installs the controller and its small settings seed at document creation.
Existing pages keep their controller across navigation within the document,
,s, palette changes, and config-source with unchanged assets.
"""

import hashlib
import json
from pathlib import Path

from qutebrowser.api import cmdutils, config as qconfig
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt import sip
from qutebrowser.qt.core import QObject
from qutebrowser.qt.gui import QColor
from qutebrowser.qt.webenginecore import QWebEnginePage, QWebEngineScript, QWebEngineSettings
from qutebrowser.utils import message, objreg


_DIRECTORY = Path(__file__).resolve().parent
_CSS = (_DIRECTORY / 'website.css').read_text(encoding='utf-8')
_JS = (_DIRECTORY / 'website.js').read_text(encoding='utf-8')
_SCRIPT_NAME = 'zen-scoped-website-theme'
_WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld
_BFCACHE = getattr(QWebEngineSettings.WebAttribute, 'BackForwardCacheEnabled', None)
_REVISION = json.dumps(hashlib.sha256((_JS + '\0' + _CSS).encode()).hexdigest())
_BOOTSTRAP = '(' + _JS + ')(' + _REVISION + ',' + json.dumps(_CSS) + ');\n'
_STATE = getattr(MainWindow, '_zen_web_state', {'enabled': True})
MainWindow._zen_web_state = _STATE


def _settings():
    palette = MainWindow._zen_theme_palette
    settings = {
        'bg': 'colors.webpage.bg',
        'panel': 'colors.completion.odd.bg',
        'selected': 'colors.completion.item.selected.bg',
        'selected-fg': 'colors.completion.item.selected.fg',
        'border': 'colors.completion.category.border.bottom',
        'fg': 'colors.statusbar.normal.fg',
        'muted': 'colors.tabs.odd.fg',
        'link': 'colors.completion.category.fg',
    }
    tokens = {name: QColor(qconfig.get(setting)).name() for name, setting in settings.items()}
    tokens.update({name: palette[name] for name in
                   ('red', 'yellow', 'green', 'cyan', 'blue', 'magenta')})
    tokens['scheme'] = palette['mode']
    variables = ';'.join('--zen-' + name + ':' + value for name, value in tokens.items())
    data = json.dumps({'enabled': _STATE['enabled'], 'scheme': tokens['scheme'],
                       'variables': 'html[data-zen-web]{' + variables + '}'}, separators=(',', ':'))
    # Qt does not guarantee ordering among scripts at the same injection point.
    return ('globalThis.__zenWebSettings=' + data + ';'
            'if(globalThis.__zenWebsiteTheme?.revision===' + _REVISION + ')'
            'globalThis.__zenWebsiteTheme.configure(globalThis.__zenWebSettings);')


def _replace(collection, name, source):
    for old in collection.find(name):
        collection.remove(old)
    script = QWebEngineScript()
    script.setName(name)
    script.setWorldId(_WORLD)
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setRunsOnSubFrames(False)
    script.setSourceCode(source)
    collection.insert(script)


def _pages(window):
    for tab in window.tabbed_browser.widgets():
        yield tab._widget.page()
    # A detached Link Glance preview already uses the window's native profile.
    glance = getattr(window, '_zen_glance', None)
    if glance is not None and glance.page is not None:
        yield glance.page.tab._widget.page()


class _DeferredSync(QObject):
    """Catch a settings change that arrived between documents or during a freeze."""

    def __init__(self, page, history_cache):
        super().__init__(page)
        self.page = page
        self.history_cache = history_cache
        page.loadFinished.connect(self.flush)
        page.lifecycleStateChanged.connect(self.thawed)

    def thawed(self, state):
        if state == QWebEnginePage.LifecycleState.Active and not self.page.isLoading():
            self.flush()

    def flush(self, *_):
        page = self.page
        if page.lifecycleState() != QWebEnginePage.LifecycleState.Active:
            return
        if not self.history_cache:
            page.loadFinished.disconnect(self.flush)
            page.lifecycleStateChanged.disconnect(self.thawed)
            del page._zen_web_pending
            self.deleteLater()
        if page.url().scheme() not in ('http', 'https'):
            return
        profile = page.profile()
        # An old document restored from the optional Chromium back/forward
        # cache may predate even the current controller. Send assets only then.
        rev, bootstrap, seed = profile._zen_web_sources
        def missing(needed):
            if (needed is True and not sip.isdeleted(page) and
                    page.lifecycleState() == QWebEnginePage.LifecycleState.Active):
                _, current, settings = page.profile()._zen_web_sources
                page.runJavaScript(current + settings, _WORLD.value)
        page.runJavaScript(seed + 'globalThis.__zenWebsiteTheme?.revision !== ' + rev,
                           _WORLD.value, missing)


def _sync(window):
    # qutebrowser initializes (and may recreate) its private profile itself.
    from qutebrowser.browser.webengine import webenginesettings
    profile = (webenginesettings.private_profile if window.is_private else
               webenginesettings.default_profile)
    seed = _settings()
    previous = getattr(profile, '_zen_web_sources', None)
    if previous and previous[0] == _REVISION and previous[2] == seed:
        return
    collection = profile.scripts()
    upgrade = previous is None or previous[0] != _REVISION
    if upgrade:
        _replace(collection, _SCRIPT_NAME, _BOOTSTRAP)
    _replace(collection, _SCRIPT_NAME + '-settings', seed)
    profile._zen_web_sources = (_REVISION, _BOOTSTRAP, seed)
    patch = _BOOTSTRAP + seed if upgrade else seed
    # Register once per profile, before its first tab starts loading. Only
    # already-open documents need a live patch; new ones get both seeds from Qt.
    for peer in objreg.window_registry.values():
        if peer.is_private != window.is_private:
            continue
        for page in _pages(peer):
            state = page.lifecycleState()
            if state == QWebEnginePage.LifecycleState.Discarded:
                continue
            history_cache = _BFCACHE is not None and page.settings().testAttribute(_BFCACHE)
            if ((history_cache or page.isLoading() or state == QWebEnginePage.LifecycleState.Frozen)
                    and not hasattr(page, '_zen_web_pending')):
                page._zen_web_pending = _DeferredSync(page, history_cache)
            if state == QWebEnginePage.LifecycleState.Active and page.url().scheme() in ('http', 'https'):
                page.runJavaScript(patch, _WORLD.value)


objects.commands.pop('zen-toggle-web', None)


@cmdutils.register(name='zen-toggle-web')
def zen_toggle_web():
    """Toggle the website overlay in every window without reloading pages."""
    _STATE['enabled'] = not _STATE['enabled']
    for window in objreg.window_registry.values():
        _sync(window)
    message.info('Website theme: ' + ('custom' if _STATE['enabled'] else 'original'))


MainWindow._zen_web_retheme = staticmethod(_sync)
MainWindow._zen_web_install = staticmethod(_sync)
for _window in tuple(objreg.window_registry.values()):
    _sync(_window)
