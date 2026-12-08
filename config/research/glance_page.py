"""A detached QtWebEngine tab which can join the window without a second load."""

from functools import wraps

from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.qt.core import Qt, QUrl
from qutebrowser.qt.webenginecore import QWebEngineSettings


def _local(url):
    return url.isLocalFile() and url.host() in ('', 'localhost')


def _guard_popups(view):
    # Qt calls this virtual even for Ctrl+click and target=_blank (not just
    # JS popups). Keep ordinary views on the native/Research Trails path.
    cls = type(view)
    original = cls.createWindow
    if getattr(original, '_zen_glance_guard', False):
        return

    @wraps(original)
    def create_window(self, window_type):
        if getattr(self, '_zen_glance_detached', False):
            return None
        return original(self, window_type)

    create_window._zen_glance_guard = True
    cls.createWindow = create_window


class _GlancePage:
    def __init__(self, window, source, panel):
        # qute removes newly imported modules after config-source. Use the
        # backend, registry, private profile and mode manager already running.
        from qutebrowser.browser import browsertab

        self.browser = window.tabbed_browser
        self.local = _local(source.url())
        self.panel = panel
        self.tab = tab = browsertab.create(win_id=window.win_id, private=window.is_private,
                                           parent=panel)
        view = tab._widget
        _guard_popups(view)
        view._zen_glance_detached = True
        self.context_policy = view.contextMenuPolicy()
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        # While detached, clicks and wheel events belong to Chromium, not the
        # selected source tab's insert-mode/gesture machinery. The installed
        # child event filter continues to follow changing render widgets.
        self.handlers = tab._tab_event_filter._handlers
        tab._tab_event_filter._handlers = {}
        page = view.page()
        page.navigation_request.connect(self._navigation)
        self._restrict_settings()
        tab.url_changed.connect(self._location)
        tab.load_finished.connect(self._loaded)
        tracker = getattr(window, '_zen_trails', None)
        self.proof = window._zen_glance_proof(tracker, source, tab) if tracker else None

    def _allowed(self, url):
        return (url.isValid() and not url.userInfo() and
                ((url.scheme() in ('http', 'https') and bool(url.host())) or
                 (self.local and _local(url))))

    def _restrict_settings(self):
        # Chromium may hand unknown schemes directly to the desktop. Reapply
        # our two preview-only restrictions AFTER qute's site-settings slot.
        settings = self.tab._widget.settings()
        settings.setUnknownUrlSchemePolicy(
            QWebEngineSettings.UnknownUrlSchemePolicy.DisallowUnknownUrlSchemes)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, False)

    def _navigation(self, request):
        url = request.url
        if not self._allowed(url):
            request.accepted = False
        if request.is_main_frame:
            self._restrict_settings()

    def _location(self, url):
        # Label the document Chromium actually shows, not a pending link
        # another origin requested while its own page is still on screen.
        if url.scheme() in ('http', 'https'):
            self.local = False
        self.panel.set_location(url)

    def _loaded(self, _ok):
        self._location(self.tab.url())

    def open(self, url):
        if not self._allowed(url):
            raise ValueError('Glance requires an HTTP(S) link or a local link from a file.')
        self._location(url)
        self.tab.load_url(url)

    def _disconnect(self):
        tab = self.tab
        tab.url_changed.disconnect(self._location)
        tab.load_finished.disconnect(self._loaded)
        tab._widget.page().navigation_request.disconnect(self._navigation)
        self.panel = None

    def discard(self):
        tab = self.tab
        if tab is None:
            return
        self._disconnect()
        if self.proof is not None:
            self.proof.discard()
            self.proof = None
        self.tab = None
        # Match native tab removal, but don't generate an undo entry or touch
        # the tab widget. shutdown aborts pending authentication/site prompts;
        # QObject destruction unregisters the native tab ID in its own window.
        tab.pending_removal = True
        tab.private_api.shutdown()
        tab.stop()
        tab.deleteLater()

    def promote(self, *, split_source=None):
        from qutebrowser.misc import sessions

        tab = self.tab
        view = tab._widget
        self._disconnect()
        del view._zen_glance_detached
        view.setContextMenuPolicy(self.context_policy)
        tab._tab_event_filter._handlers = self.handlers
        settings = view.settings()
        settings.resetUnknownUrlSchemePolicy()
        settings.resetAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled)
        url = tab.url(requested=True)
        if url.isValid():
            tab.settings.update_for_url(url)

        # Same signal/insert/select/show/announce sequence as tabopen, using
        # its hooked instance methods (including the pinned shelf and Trails).
        # There is deliberately no load_url, history deserialize, or new view.
        browser = self.browser
        browser._connect_tab_signals(tab)
        if self.proof is not None:
            self.proof.publish()
            self.proof = None
        widget = browser.widget
        title = tab.title() or tab.url().toDisplayString(QUrl.UrlFormattingOption.RemoveUserInfo)
        idx = (browser._get_new_tab_idx(related=True) if split_source is None
               else widget.indexOf(split_source) + 1)
        idx = widget.insertTab(idx, tab, title)
        widget.update_tab_favicon(tab)
        if tab.load_status().name == 'error':
            browser._on_load_finished(tab, False)
        else:
            browser._on_load_progress(tab, tab.progress())
        widget.setCurrentWidget(tab)
        if split_source is not None:
            widget.window()._zen_split_glance(split_source, tab)
            idx = widget.indexOf(tab)  # Pin placement can move it within the shelf.
        tab.show()
        browser.new_tab.emit(tab, idx)
        if sessions.session_manager is not None:
            sessions.session_manager.save_autosave()
        self.tab = None
        return tab


MainWindow._zen_glance_page = staticmethod(_GlancePage)
