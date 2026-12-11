"""Apply a shared dark palette only to hosts the user has opted into."""
from functools import lru_cache, partial
from hashlib import sha256
import json
from pathlib import Path
from weakref import proxy

from qutebrowser.api import cmdutils
from qutebrowser.completion.models import completionmodel, listcategory
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QObject, QSettings, QUrl
from qutebrowser.qt.webenginecore import QWebEnginePage, QWebEngineScript, QWebEngineSettings
from qutebrowser.utils import message, objreg, standarddir


_WORLD = 149  # Dedicated world, separate from websites and qutebrowser's userscripts.
_THEME_DIR = Path(__file__).parent
_POLICY, _PALETTE, _EDITOR = (
    (_THEME_DIR / name).read_text(encoding='utf-8')
    for name in ('site_appearance.js', 'site_palette.js', 'editor_fixes.js')
)
_REVISION = sha256('\0'.join((_POLICY, _PALETTE, _EDITOR)).encode()).hexdigest()[:16]
_OFF = 'globalThis.__quteSiteAppearance?.disable();'
_BFCACHE = getattr(QWebEngineSettings.WebAttribute, 'BackForwardCacheEnabled', None)


def _store():
    return QSettings(str(Path(standarddir.data()) / 'site-themes.ini'), QSettings.Format.IniFormat)


def _hosts(profile):
    hosts = getattr(profile, '_zen_reader_hosts', None)
    if hosts is None:
        if profile.isOffTheRecord():
            hosts = {h for h, mode in getattr(profile, '_zen_site_modes', {}).items() if mode == 'dark'}
        else:
            store = _store()
            hosts = {h for h in store.allKeys() if store.value(h) == 'dark'}
        profile._zen_reader_hosts = hosts
    return hosts


def _host(url):
    if url.scheme() not in ('https', 'http'):
        return None
    host = url.host(QUrl.ComponentFormattingOption.FullyEncoded)
    return '[' + host + ']' if ':' in host else host


@lru_cache(maxsize=4)
def _script(host):
    # Recheck the top origin inside Chromium as well: a navigation can be
    # redirected/cancelled after a page's script collection has been prepared.
    source = ('''(() => {
        if (!['https:', 'http:', 'about:', 'blob:', 'data:'].includes(location.protocol)) return;
        const ancestors = location.ancestorOrigins;
        const topURL = ancestors.length ? ancestors[ancestors.length - 1] : location.href;
        if (!/^https?:/i.test(topURL) || new URL(topURL).hostname !== ''' + json.dumps(host) + ''') return;
        if (globalThis.__quteAppearanceRevision !== ''' + json.dumps(_REVISION) + ''') {
            // Retire only this profile's preceding controller, never a page addon.
            globalThis.__quteSiteAppearance?.disable();
            globalThis.__quteAppearanceRevision = ''' + json.dumps(_REVISION) + ''';
        }
        (''' + _POLICY + ''')((''' + _PALETTE + '''), (''' + _EDITOR + '''));
    })();''')
    script = QWebEngineScript()
    script.setName('site-appearance')
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
    script.setWorldId(_WORLD)
    # Only style frames we can also restore in place when the user toggles off.
    script.setRunsOnSubFrames(hasattr(QWebEnginePage, 'mainFrame'))
    script.setSourceCode(source)
    return script


def _run(page, source):
    if not hasattr(page, 'mainFrame'):  # Qt < 6.8 can address only the current main frame live.
        page.runJavaScript(source, _WORLD)
        return
    frames = [page.mainFrame()]
    while frames:
        frame = frames.pop()
        frame.runJavaScript(source, _WORLD)
        frames.extend(frame.children())


class _Reader(QObject):
    revision = _REVISION

    def __init__(self, page):
        super().__init__(page)
        self.hosts = _hosts(page.profile())
        self.host = None
        self.script = None
        self.used = False
        self.pending = False
        page.loadFinished.connect(self.finished)
        page.lifecycleStateChanged.connect(self.thawed)

    def prepare(self, url):
        host = _host(url) if self.hosts else None
        host = host if host in self.hosts else None
        if host == self.host:
            return False
        scripts = self.parent().scripts()
        if self.script is not None:
            scripts.remove(self.script)
        self.host = host
        self.script = _script(host) if host else None
        if self.script is not None:
            scripts.insert(self.script)
            self.used = True
        return True

    def apply(self):
        page = self.parent()
        state = page.lifecycleState()
        self.pending = state == QWebEnginePage.LifecycleState.Frozen or page.isLoading()
        if state == QWebEnginePage.LifecycleState.Active:
            _run(page, self.script.sourceCode() if self.script is not None else _OFF)

    def finished(self, ok):
        page = self.parent()
        changed = self.prepare(page.url())  # A rejected navigation can leave the old document in place.
        if changed or self.pending or (self.used and _BFCACHE and page.settings().testAttribute(_BFCACHE)):
            self.apply()

    def thawed(self, state):
        if self.pending and state == QWebEnginePage.LifecycleState.Active:
            self.prepare(self.parent().url())
            self.apply()


def _navigate(native, adapter, reader, url):
    native(adapter, url)
    reader.prepare(url)


def _bind(tab):
    page = tab._widget.page()
    reader = getattr(page, '_zen_reader', None)
    if reader is None or getattr(reader, 'revision', None) != _REVISION:
        old = reader
        reader = page._zen_reader = _Reader(page)
        if old is not None:
            # A live :config-source must replace handlers as well as the script
            # collection; an existing tab otherwise keeps its old renderer.
            page.loadFinished.disconnect(old.finished)
            page.lifecycleStateChanged.disconnect(old.thawed)
            if old.script is not None:
                page.scripts().remove(old.script)
            reader.used, reader.pending = old.used, old.pending or old.used
            old.deleteLater()
    adapter = tab.settings
    adapter.update_for_url = partial(_navigate, type(adapter).update_for_url, proxy(adapter), reader)
    if reader.prepare(page.url()) or reader.pending:
        reader.apply()


def _set_widget(tab, widget):
    _set_widget._zen_native(tab, widget)
    _bind(tab)


def _tabs(window):
    yield from window.tabbed_browser.widgets()
    glance = getattr(window, '_zen_glance', None)
    if glance is not None and glance.page is not None:
        yield glance.page.tab


def _install(window):
    from qutebrowser.browser.webengine.webenginetab import WebEngineTab
    previous = WebEngineTab._set_widget
    if previous is not _set_widget:
        _set_widget._zen_native = getattr(previous, '_zen_native', previous)
        WebEngineTab._set_widget = _set_widget
    for tab in _tabs(window):
        _bind(tab)


if hasattr(MainWindow, '_zen_web_state'):
    config.source('theme/retire_overlay.py')
    del MainWindow._zen_web_state
objects.commands.pop('zen-toggle-web', None)
objects.commands.pop('site-theme', None)
objects.commands.pop('theme', None)


def _restore_hosts(mode, *, info):
    if mode != 'restore':
        return None
    hosts = _hosts(info.cur_tab._widget.page().profile())
    title = 'Restore website appearance'
    model = completionmodel.CompletionModel(column_widths=(100,))
    model.add_category(listcategory.ListCategory(title, [(h,) for h in sorted(hosts)], sort=False))
    empty = 'No dark website overrides in this profile'
    model._zen_picker_labels = (title, empty, 'No matching hosts' if hosts else empty)
    return model


@cmdutils.register(name='theme', no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('mode', choices=['dark', 'list', 'restore'])
@cmdutils.argument('host', completion=_restore_hosts)
def _theme(win_id, mode: str, host: str = ''):
    """Toggle dark appearance, list enabled hosts, or restore a host's own appearance.

    Args:
        mode: Use dark to toggle this site, list to choose a host, or restore to remove an override.
        host: Exact opted-in hostname to restore.
    """
    window = objreg.window_registry[win_id]
    page = window.tabbed_browser.widget.currentWidget()._widget.page()
    if mode != 'restore' and host:
        raise cmdutils.CommandError(f':theme {mode} does not take a hostname.')
    if mode == 'list' or (mode == 'restore' and not host):
        window.status.cmd.cmd_set_text(':theme restore ')
        return
    profile = page.profile()
    hosts = _hosts(profile)
    if mode == 'dark':
        host = _host(page.url())
        if not host:
            raise cmdutils.CommandError('Site themes apply only to HTTP and HTTPS websites.')
    elif host not in hosts:
        raise cmdutils.CommandError('No dark override for that hostname in this profile.')
    enable = host not in hosts
    if not profile.isOffTheRecord():
        store = _store()
        if enable:
            store.setValue(host, 'dark')
        else:
            store.remove(host)
        store.sync()
        if store.status() != QSettings.Status.NoError:
            raise cmdutils.CommandError('Could not save the site appearance preference.')
    (hosts.add if enable else hosts.remove)(host)
    for peer in objreg.window_registry.values():
        if peer.is_private == window.is_private:
            for tab in _tabs(peer):
                other = tab._widget.page()
                if other.profile() is profile and _host(other.url()) == host:
                    other._zen_reader.prepare(other.url())
                    other._zen_reader.apply()
    message.info(f'{host}: ' + ('dark mode on' if enable else 'website appearance restored'))


MainWindow._zen_web_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
