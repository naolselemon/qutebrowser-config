"""Register Veto's isolated, document-creation program; never replay it on a live DOM."""
from functools import cache, wraps
import json
from pathlib import Path

from qutebrowser.qt.core import QUrl
from qutebrowser.qt.webenginecore import QWebEngineScript
from qutebrowser.utils import objreg

from .rollout import ENABLED, has_site_settings
from .sites import paused_sites
from .scriptlets import library_source


_WORLD = 150  # Distinct from the website, qutebrowser userscripts, and the theme's world 149.
_ORIGIN = (QUrl.UrlFormattingOption.RemoveUserInfo | QUrl.UrlFormattingOption.RemovePath |
           QUrl.UrlFormattingOption.RemoveQuery | QUrl.UrlFormattingOption.RemoveFragment |
           QUrl.ComponentFormattingOption.FullyEncoded)


@cache
def _runtime():
    return Path(__file__).with_name('page_runtime.js').read_text(encoding='utf-8')


class PageBundle:
    """Build before publishing a candidate. Navigation never reads files or parses rules."""

    def __init__(self, pages):
        index = pages.payload()
        catalog = ''
        if any(not excepted and not isinstance(action, str)
               for bucket in index.values() for _, excepted, action in bucket):
            catalog = ('function runScriptlets(calls) {\n' + library_source() +
                       '\nfor (const call of calls) invokeVetoScriptlet(call);\n}\n')
        self.program = (', byHost = ' + json.dumps(index, ensure_ascii=True, separators=(',', ':')) +
                        ';\n' + _runtime() + '\n' + catalog + '})();')

    def script(self, top_origin, paused=()):
        script = QWebEngineScript()
        script.setName('veto-page-filters')
        script.setWorldId(_WORLD)
        script.setRunsOnSubFrames(True)
        script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        script.setSourceCode('(() => { const topSite = ' + json.dumps(top_origin) +
                             ', pausedHosts = ' + json.dumps(tuple(paused)) + self.program)
        return script


def _profile_program(profile, slot, bundle):
    """Profile scripts, unlike page scripts, reach fresh cross-site renderers."""
    old = getattr(profile, '_veto_profile_program', None)
    paused = frozenset(paused_sites(profile)) if bundle is not None else None
    if old is not None:
        if bundle is not None and old[0] is slot.generation and old[1] == paused:
            return
        profile.scripts().remove(old[2])
        del profile._veto_profile_program
    if bundle is not None:
        script = bundle.script(None, paused)
        profile.scripts().insert(script)
        profile._veto_profile_program = (slot.generation, paused, script)


def prepare(page, url, slot):
    old = getattr(page, '_veto_page_program', None)
    # Explicit stock URL patterns are evaluated by qutebrowser in Python, not
    # approximated in JS. Only those profiles need a page-specific program.
    bundle = slot.page_bundle if slot.scoped_blocking and slot.handler is not None else None
    if bundle is not None and (url.scheme() not in ('http', 'https') or
                               not slot.page_enabled(page, url)):
        bundle = None
    if bundle is None and old is None:
        return
    origin = url.toString(_ORIGIN) if bundle is not None else None
    if old is not None:
        if bundle is not None and old[0] is slot.generation and old[1] == origin:
            return
        page.scripts().remove(old[2])
        del page._veto_page_program
    if bundle is not None:
        script = bundle.script(origin)
        page.scripts().insert(script)
        page._veto_page_program = (slot.generation, origin, script)


def _tabs():
    for window in objreg.window_registry.values():
        yield from window.tabbed_browser.widgets()
        glance = getattr(window, '_zen_glance', None)
        if glance is not None and glance.page is not None:
            yield glance.page.tab


def refresh(slot):
    if not getattr(slot, 'page_hooks', False):
        if slot.page_bundle is None or slot.handler is None or slot.observer is not None:
            return
        # Also cover the first restored document before the first tab exists.
        from qutebrowser.browser.webengine.webview import WebEnginePage
        _install(WebEnginePage, slot)
    from qutebrowser.api import config
    from qutebrowser.browser.webengine import webenginesettings
    bundle = (slot.page_bundle if slot.handler is not None and slot.observer is None
              and not slot.scoped_blocking and not config.get(ENABLED) else None)
    for profile in (webenginesettings.default_profile, webenginesettings.private_profile):
        if profile is not None:
            _profile_program(profile, slot, bundle)
    for tab in _tabs():
        page = tab._widget.page()
        # New subframes may be created without a top-level navigation. Update the
        # collection, not the current DOM; only an actual reload undoes scriptlets.
        prepare(page, page.requestedUrl() if page.isLoading() else page.url(), slot)


def _install(page_class, slot):
    from qutebrowser.browser.webengine.webenginetab import WebEngineTab
    from qutebrowser.config import config as runtime_config

    accept = page_class.acceptNavigationRequest
    load = WebEngineTab._load_url_prepare
    slot.scoped_blocking = has_site_settings()

    @wraps(load)
    def before_load(tab, url):
        load(tab, url)  # Validate, then stage scripts before Qt snapshots them for a new renderer.
        slot.prepare_page(tab._widget.page(), url, slot)

    @wraps(accept)
    def on_navigation(page, url, kind, main_frame):
        accepted = accept(page, url, kind, main_frame)
        if accepted and main_frame:
            slot.prepare_page(page, url, slot)
        return accepted

    def config_changed(name):
        if name == ENABLED:
            slot.scoped_blocking = has_site_settings()
            slot.refresh_pages(slot)

    page_class.acceptNavigationRequest = on_navigation
    WebEngineTab._load_url_prepare = before_load
    runtime_config.instance.changed.connect(config_changed)
    slot.page_hooks = True
