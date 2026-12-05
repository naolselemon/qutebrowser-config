"""In-memory navigation forks for the command deck and tab rail (QtWebEngine)."""

from dataclasses import dataclass
from functools import wraps
from itertools import count

from qutebrowser.config import config as qbconfig
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import QObject, QTimer, QUrl
from qutebrowser.qt.webenginecore import (QWebEngineLoadingInfo, QWebEngineNavigationRequest,
                                          QWebEngineUrlRequestInfo, QWebEngineUrlRequestInterceptor)
from qutebrowser.utils import objreg


_Nav = QWebEngineNavigationRequest.NavigationType
_Load = QWebEngineLoadingInfo.LoadStatus
_MAX_NODES = 512  # Per window; currently displayed nodes are always retained.


def _safe(url):
    if (not url.isValid() or url.scheme() not in ('https', 'http', 'file')
            or url.userInfo() or (not url.isLocalFile() and not url.host())):
        return ''
    # Preserve the encoded form, including escaped path separators, for replay.
    return url.toString(QUrl.ComponentFormattingOption.FullyEncoded)


class _Node:
    def __init__(self, key, parent, url, title):
        self.key = key
        self.parent = parent.key if parent else None
        self.root = parent.root if parent else key
        self.children = []
        self.url = url
        self.title = title


class _FormCheck(QWebEngineUrlRequestInterceptor):
    """Qt's hasFormData also covers GET forms. Never inspect the form body."""

    last_get = ''

    def interceptRequest(self, info):
        if info.resourceType() == QWebEngineUrlRequestInfo.ResourceType.ResourceTypeMainFrame:
            self.last_get = (_safe(info.requestUrl()).partition('#')[0]
                             if info.requestMethod() == b'GET' else '')


class _GlanceProof(_FormCheck):
    """Keep only request evidence until a detached page becomes a real tab."""

    def __init__(self, tracker, source, tab):
        super().__init__(tab)
        self.tracker = tracker
        self.tab = tab
        self.page = tab._widget.page()
        opener = tracker.tabs.get(source)
        self.parent_key = opener.key if opener is not None else None
        self.target = None
        self.blocked = False
        self.page.navigationRequested.connect(self.request)
        self.page.setUrlRequestInterceptor(self)

    def request(self, req):
        if not req.isMainFrame():
            return
        target = _safe(req.url())
        if req.navigationType() == _Nav.RedirectNavigation:
            self.blocked |= not self.last_get or not target
        else:
            self.blocked = not target
        self.target = target
        self.last_get = ''

    def interceptRequest(self, info):
        if info.resourceType() == QWebEngineUrlRequestInfo.ResourceType.ResourceTypeMainFrame:
            super().interceptRequest(info)
            # A later GET after a POST/credentialed redirect isn't proof the
            # *chain* is replayable. Never inspect request bodies or keep them.
            self.blocked |= not self.last_get
            if self.blocked:
                self.last_get = ''

    def discard(self):
        self.page.navigationRequested.disconnect(self.request)
        self.page.setUrlRequestInterceptor(None)
        self.deleteLater()

    def publish(self):
        cursor = self.tracker.tabs[self.tab]
        if self.target is None:
            # Keep was pressed before Qt reported the first request.
            cursor.first_parent = self.parent_key
            self.discard()
            return
        self.page.navigationRequested.disconnect(self.request)
        # Transfer the live interceptor too: Keep may land after the request
        # signal but BEFORE Chromium reveals the method/commits the document.
        cursor.form = self
        target = self.target
        if not self.page.isLoading():
            url = _safe(self.page.url())
            if url and url.partition('#')[0] == self.last_get:
                target = url  # An already-committed same-document hash change.
        cursor.move = _Move('new', target, self.parent_key, self.blocked)
        if not self.page.isLoading():
            if self.tab.load_status().name in ('success', 'success_https', 'warn'):
                cursor.commit()
            cursor.move = None
            cursor.check_form(False)


@dataclass
class _Move:
    kind: str
    target: str
    parent: int | None = None
    blocked: bool = False


def _source_hook(owner, name, view_of):
    original = getattr(owner, name)
    if getattr(original, '_zen_trail_source', False):
        return

    @wraps(original)
    def from_page(self, *args, **kwargs):
        cursor = getattr(view_of(self), '_zen_trail_cursor', None)
        if cursor is None:
            return original(self, *args, **kwargs)
        # createWindow may originate from a background page. Hints use the
        # element's tab, not necessarily the selected tab at callback time.
        tracker = cursor.tracker
        previous = tracker.opener
        tracker.opener = cursor
        try:
            return original(self, *args, **kwargs)
        finally:
            tracker.opener = previous

    from_page._zen_trail_source = True
    setattr(owner, name, from_page)


class _Cursor(QObject):
    """One tab's native history slots -> stable node IDs, not a URL index."""

    def __init__(self, tracker, tab, parent):
        super().__init__(tab)
        self.tracker = tracker
        self.tab = tab
        self.page = tab._widget.page()
        self.history = self.page.history()
        self.slots = {}
        self.index = -1
        self.key = None
        self.first_parent = parent
        self.reopening = None
        self.move = None
        self.form = None
        tab._widget._zen_trail_cursor = self
        self.sync = QTimer(self)
        self.sync.setSingleShot(True)
        self.sync.timeout.connect(self.same_document)
        self.page.urlChanged.connect(self.url_changed)
        self.page.loadingChanged.connect(self.loading)
        # Qt emits this *after* qute's acceptNavigationRequest returned true.
        self.page.navigationRequested.connect(self.request)
        self.page.titleChanged.connect(self.title_changed)
        tab.shutting_down.connect(self.close)
        self._load_native = tab.load_url
        tab.load_url = self.load_url
        self._go_native = tab.history._go_to_item
        tab.history._go_to_item = self.go_to_item

    def go_to_item(self, item):
        # Preserve qute's explicit history intent across redirects, fragment
        # traversals, and back/forward-cache restores without a request.
        self.check_form(False)
        self.move = _Move('history', _safe(item.url()))
        return self._go_native(item)

    def load_url(self, url):
        # The native :open path is an explicit GET, even when only changing
        # a fragment (a navigation for which Qt doesn't emit a request).
        target = _safe(url)
        self.check_form(False)
        self.move = _Move('direct', target, self.first_parent, not target)
        return self._load_native(url)

    def bootstrap(self):
        # On first hot install, don't infer a GET from an arbitrary history
        # item (it might be a form result). Start with known direct/link loads.
        nav = self.tab.data.last_navigation
        if (nav is None or not nav.accepted or nav.navigation_type.name not in
                ('typed', 'link_clicked') or not _safe(nav.url)):
            return
        self.move = _Move('new', _safe(nav.url))
        if not self.page.isLoading():
            if self.tab.load_status().name in ('success', 'success_https', 'warn'):
                self.commit()
            self.move = None

    def close(self):
        self.sync.stop()
        self.tracker.tabs.pop(self.tab, None)
        self.tracker.repaint()

    def set_key(self, key):
        self.key = key
        node = self.tracker.nodes.get(key)
        root = node.root if node else None
        if getattr(self.tab, '_zen_trail_root', None) != root:
            self.tab._zen_trail_root = root
            self.tracker.repaint()

    def check_form(self, enabled):
        # qute's blocker is a *profile* interceptor; a page interceptor runs
        # afterwards. Only install one during ambiguous form navigations.
        if enabled and self.form is None:
            self.form = _FormCheck(self)
            self.page.setUrlRequestInterceptor(self.form)
        elif not enabled and self.form is not None:
            self.page.setUrlRequestInterceptor(None)
            self.form.deleteLater()
            self.form = None

    def request(self, req):
        if not req.isMainFrame():
            return
        kind = req.navigationType()
        target = _safe(req.url())
        form = req.hasFormData() or kind == _Nav.FormSubmittedNavigation
        blocked = not target
        if kind == _Nav.RedirectNavigation and self.move is not None:
            self.move.target = target
            self.move.blocked |= blocked
            if form:
                self.check_form(True)
            return
        self.check_form(form)
        if self.form:
            self.form.last_get = ''
        parent, self.first_parent = self.first_parent, None
        if self.reopening is not None:
            node = self.tracker.nodes.get(self.reopening)
            if node is None or node.url != target:
                self.reopening = None
        if kind == _Nav.BackForwardNavigation:
            action = 'history'
        elif kind == _Nav.ReloadNavigation:
            action = 'reload'
        else:
            action = 'new'
            direct = self.move and self.move.kind == 'direct' and self.move.target == target
            if not direct and parent is None and kind in (
                    _Nav.LinkClickedNavigation, _Nav.OtherNavigation, _Nav.FormSubmittedNavigation):
                parent = self.key
            # No observed start for a redirected load: its method is unknown.
            blocked |= kind == _Nav.RedirectNavigation
        self.move = _Move(action, target, parent, blocked)

    def url_changed(self, _url):
        # Hash links / pushState have no loadFinished and often no request.
        # Let Chromium finish updating its history index before reading it.
        self.sync.start(0)

    def same_document(self):
        if (self.page.isLoading() or self.tab.pending_removal
                or self.tracker.browser.is_shutting_down):
            return
        url = _safe(self.page.url())
        idx = self.history.currentItemIndex()
        item = self.history.currentItem()
        if not item.isValid() or item.url() != self.page.url():
            return
        if self.move is not None:
            old = self.tracker.nodes.get(self.key)
            direct_hash = (old and self.move.kind == 'direct' and
                           old.url.partition('#')[0] == url.partition('#')[0])
            if self.move.target == url and (direct_hash or self.move.kind == 'history'):
                self.commit()
                self.move = None
            return
        node = self.tracker.nodes.get(self.slots.get(idx))
        if node is not None and node.url == url:
            self.index = idx
            self.set_key(node.key)
        elif self.key is not None and idx >= self.index and url:
            self.remember(idx, self.tracker.visit(self.key, url, self.page.title()))
        else:
            self.index = idx
            self.set_key(None)

    def title_changed(self, title):
        node = self.tracker.nodes.get(self.key)
        if node and self.move is None and _safe(self.page.url()) == node.url:
            node.title = title or node.url

    def loading(self, info):
        if (info.status() == _Load.LoadStartedStatus or self.tab.pending_removal
                or self.tracker.browser.is_shutting_down or self.page.isLoading()):
            return
        current_url = self.page.url()
        move = self.move
        if info.url() != current_url and (move is None or _safe(info.url()) != move.target):
            return  # A late finish/stop for a superseded request.
        if (move and move.target and move.target != _safe(info.url())
                and move.target != _safe(current_url)
                and move.target != _safe(self.history.currentItem().originalUrl())):
            return
        if info.status() == _Load.LoadSucceededStatus and not info.isErrorPage():
            self.commit()
        elif self.key is not None:
            node = self.tracker.nodes.get(self.key)
            if node is not None and (info.isErrorPage() or node.url != _safe(current_url)):
                self.slots.pop(self.history.currentItemIndex(), None)
                self.set_key(None)
        self.check_form(False)
        self.move = None
        self.first_parent = None
        self.reopening = None

    def commit(self):
        item = self.history.currentItem()
        idx = self.history.currentItemIndex()
        url = _safe(self.page.url())
        if not item.isValid() or item.url() != self.page.url():
            self.set_key(None)
            return
        move = self.move
        existing = self.tracker.nodes.get(self.slots.get(idx))
        key = None
        if (not url or (move is not None and move.blocked)
                or (self.form is not None and self.form.last_get != url.partition('#')[0])):
            pass  # The old cursor must not appear on a POST/internal page.
        elif move is None or move.kind in ('history', 'reload'):
            # Includes history restoration via Chromium's back/forward cache.
            # An unseen slot cannot be assumed replayable, even on reload.
            if existing is not None and existing.url == url:
                key = existing.key
        elif move.target in (url, _safe(item.originalUrl())):
            if self.reopening in self.tracker.nodes:
                key = self.reopening
                self.tracker.nodes[key].url = url
            else:
                key = self.tracker.visit(move.parent, url, self.page.title())
            self.remember(idx, key)
            self.tracker.nodes[key].title = self.page.title() or url
            return
        self.index = idx
        if key is None:
            self.slots.pop(idx, None)
        self.set_key(key)

    def remember(self, idx, key):
        # On a new navigation Chromium truncates forward history; at its
        # history limit the oldest slot falls off the front instead.
        previous = self.tracker.nodes.get(self.key)
        if (idx == self.index and idx > 0 and previous and
                _safe(self.history.itemAt(idx - 1).url()) == previous.url and
                self.slots.get(idx - 1) != previous.key):
            self.slots = {i - 1: k for i, k in self.slots.items() if i > 0}
        for i in tuple(self.slots):
            if i > idx:
                del self.slots[i]
        self.index = idx
        self.slots[idx] = key
        self.set_key(key)
        self.tracker.trim()


class _Trails:
    def __init__(self, window):
        self.browser = browser = window.tabbed_browser
        self.nodes = {}
        self.tabs = {}
        self.opener = None
        self.next_parent = None
        # new_tab fires AFTER loading and selection. Hook the actual live
        # instance's native connection point, before insertTab/load_url.
        self._connect_native = browser._connect_tab_signals
        browser._connect_tab_signals = self.connect_tab
        self._open_native = browser.tabopen
        browser.tabopen = self.tabopen
        browser.current_tab_changed.connect(self.selected)
        for tab in browser.widgets():
            self.watch(tab).bootstrap()

    def watch(self, tab):
        # These modules/classes are loaded by the real tab, not imported at
        # config-source time (qute then removes newly imported modules).
        from qutebrowser.browser.webengine import webengineelem
        _source_hook(type(tab._widget), 'createWindow', lambda view: view)
        _source_hook(webengineelem.WebEngineElement, '_click_href', lambda elem: elem._tab._widget)
        cursor = _Cursor(self, tab, self.next_parent)
        self.tabs[tab] = cursor
        return cursor

    def connect_tab(self, tab):
        self._connect_native(tab)
        self.watch(tab)

    def tabopen(self, url=None, background=None, related=None, idx=None):
        # Native defaults related=True **for placement**, even for startup,
        # undo, and typing into a frozen pin. Only explicit related opens or
        # actual link/engine openers are evidence of a trail relationship.
        source = self.opener
        if source is None and related is True:
            source = self.tabs.get(self.browser.widget.currentWidget())
        previous = self.next_parent
        self.next_parent = source.key if source is not None and related is not False else None
        try:
            return self._open_native(url, background, True if related is None else related, idx)
        finally:
            self.next_parent = previous

    def selected(self, _tab):
        self.repaint()

    def repaint(self):
        if not self.browser.is_shutting_down:
            self.browser.widget.tab_bar().update()

    def visit(self, parent_key, url, title):
        parent = self.nodes.get(parent_key)
        if parent is not None:
            if parent.url == url:
                return parent.key
            for key in parent.children:
                if self.nodes[key].url == url:
                    return key
        key = next(MainWindow._zen_trail_ids)
        self.nodes[key] = _Node(key, parent, url, title or url)
        if parent:
            parent.children.append(key)
        return key

    def trim(self):
        if len(self.nodes) <= _MAX_NODES:
            return
        keep = {key for c in self.tabs.values() for key in
                (c.key, c.reopening, c.first_parent, c.move.parent if c.move else None)}
        # Drop the oldest inactive node. Keep root identity if it has a
        # subtree, splicing an old interior visit out of a long-running trail.
        for key, node in tuple(self.nodes.items()):
            if key in keep or (node.parent is None and node.children):
                continue
            if node.parent is not None:
                siblings = self.nodes[node.parent].children
                pos = siblings.index(key)
                siblings[pos:pos + 1] = node.children
                for child in node.children:
                    self.nodes[child].parent = node.parent
            del self.nodes[key]
            if len(self.nodes) <= _MAX_NODES:
                break

    def current(self):
        cursor = self.tabs.get(self.browser.widget.currentWidget())
        return self.nodes.get(cursor.reopening or cursor.key) if cursor else None

    def rows(self):
        current = self.current()
        if current is None:
            return
        opened = {c.reopening or c.key for c in self.tabs.values() if not c.tab.pending_removal}
        stack = [(current.root, '', '')]
        while stack:
            key, prefix, stem = stack.pop()
            node = self.nodes[key]
            state = 'Current' if key == current.key else 'Open' if key in opened else 'Reopen'
            yield key, node.title, node.url, prefix, state
            for i in range(len(node.children) - 1, -1, -1):
                last = i == len(node.children) - 1
                stack.append((node.children[i], stem + ('└─ ' if last else '├─ '),
                              (stem + ('   ' if last else '│  '))[-12:]))

    def activate(self, key):
        current = self.current()
        node = self.nodes.get(key)
        if current is None or node is None or node.root != current.root:
            return False
        if current.key == key:
            self.browser.widget.currentWidget().setFocus()
            return True
        for cursor in self.tabs.values():
            if (cursor.reopening or cursor.key) == key and not cursor.tab.pending_removal:
                self.browser.widget.setCurrentWidget(cursor.tab)
                cursor.tab.setFocus()
                return True
        if qbconfig.val.tabs.tabs_are_windows:
            return False  # Native tabopen cannot reopen in this window.
        tab = self.browser.tabopen(background=False, related=False)
        self.tabs[tab].reopening = key
        tab.load_url(QUrl(node.url))
        return True


def _install(window):
    if not window.is_private and getattr(window, '_zen_trails', None) is None:
        window._zen_trails = _Trails(window)


if not hasattr(MainWindow, '_zen_trail_ids'):
    MainWindow._zen_trail_ids = count(1)
MainWindow._zen_trails_install = staticmethod(_install)
# No tracker hooks need replacing on hot reload: publish uses the very same
# connect_tab/watch/commit contract as the already-installed native cursors.
MainWindow._zen_glance_proof = staticmethod(_GlanceProof)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
