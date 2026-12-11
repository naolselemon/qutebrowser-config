"""Pre-load decisions for QtWebEngine top-level redirects and native popup tabs."""
from functools import wraps
from weakref import ref

from qutebrowser.qt import sip
from qutebrowser.qt.core import QObject, QTimer, QUrl
from qutebrowser.utils import objreg


_SCRUB = (QUrl.UrlFormattingOption.RemoveUserInfo | QUrl.UrlFormattingOption.RemoveQuery |
          QUrl.UrlFormattingOption.RemoveFragment)


def _blank(url):
    return url.isEmpty() or (url.scheme() == 'about' and url.path() == 'blank')


def _committed(page):
    # page.url() can already show a provisional address (notably after setUrl).
    if hasattr(page, 'mainFrame'):
        return page.mainFrame().url()
    return page.history().currentItem().url()


class _Popup(QObject):
    """The native shell, only until its first real document or an explicit :open."""

    def __init__(self, tab, opener, source, previous_tab, slot):
        page = tab._widget.page()
        super().__init__(page)
        self.tab = tab
        self.opener = ref(opener)
        self.source = source.adjusted(_SCRUB)
        self.slot = slot
        self.previous_tab = ref(previous_tab) if previous_tab is not None else None
        self.separate_window = tab.win_id != opener.parent()._win_id
        self.first = True
        self.closing = False
        page._veto_popup = self
        # The user can take over a long-lived about:blank shell using :open.
        # This signal is for qute's explicit load, not Chromium's window.open.
        tab.before_load_started.connect(self.release)
        page.loadFinished.connect(self.landed)

    def release(self):
        self.tab._widget.page()._veto_popup = None
        self.closing = False
        self.deleteLater()

    def landed(self, _ok):
        if not _blank(_committed(self.tab._widget.page())):
            self.release()

    def deny(self):
        if not self.closing:
            self.closing = True
            # Never tear down a page from inside its Chromium navigation throttle.
            QTimer.singleShot(0, self.close_blocked)
        return False

    def close_blocked(self):
        tab = self.tab
        if not self.closing or self.slot.handler is None or self.slot.observer is not None or tab.pending_removal:
            return
        if not _blank(_committed(tab._widget.page())):
            self.release()
            return
        window = objreg.window_registry.get(tab.win_id)
        if window is not None:
            browser = window.tabbed_browser
            if not browser.is_shutting_down and browser.widget.indexOf(tab) >= 0:
                previous = self.previous_tab() if self.previous_tab is not None else None
                if (not self.separate_window and browser.widget.currentWidget() is tab
                        and previous is not None and not sip.isdeleted(previous)
                        and browser.widget.indexOf(previous) >= 0):
                    # A denied foreground popup must not select an unrelated
                    # neighbor via tabs.select_on_remove.
                    browser.widget.setCurrentWidget(previous)
                browser.close_tab(tab, add_undo=False, transfer=self.separate_window)


def _decide(page, destination, redirect, slot):
    popup = getattr(page, '_veto_popup', None)
    if _blank(destination):
        # Qt can report the initial about:blank separately, long before script
        # supplies a destination. It is neither a decision nor a consumed grant.
        page._veto_first_url = None
        return True
    if destination.scheme() not in ('http', 'https'):
        if popup is not None:
            popup.release()
        page._veto_first_url = None
        return True

    if popup is not None and popup.first:
        opener = popup.opener()
        if opener is None or sip.isdeleted(opener) or opener._is_shutting_down:
            # The shell still belongs to the same profile. The source snapshot
            # survives closing its opener; no other tab lends its retry grant.
            opener = page
        if slot.navigation(opener, popup.source, destination, 'popup'):
            return popup.deny()
        popup.first = False
    elif redirect:
        source = _committed(page)
        if source.scheme() not in ('http', 'https'):
            # A brand-new tab can hit multiple 3xx hops before committing any
            # document. Preserve the *first* request, not the previous hop.
            initial = getattr(page, '_veto_first_url', None)
            if initial is not None:
                source = initial
        if slot.navigation(page, source, destination, 'redirect'):
            return popup.deny() if popup is not None else False
        if popup is not None:
            popup.closing = False
        return True

    page._veto_first_url = (None if _committed(page).scheme() in ('http', 'https') else
                            destination.adjusted(_SCRUB))
    if popup is not None:
        popup.closing = False
    return True


def install(slot):
    """Install once on the live classes, shared by existing/future normal/private tabs."""
    if getattr(slot, 'navigation_installed', False):
        return
    from qutebrowser.browser.webengine.webenginetab import WebEngineTab as tab_class
    from qutebrowser.browser.webengine.webview import WebEnginePage as page_class, WebEngineView as view_class
    native_create = view_class.createWindow
    native_connect = tab_class._connect_signals
    native_accept = page_class.acceptNavigationRequest
    redirect = page_class.NavigationType.NavigationTypeRedirect
    created = None

    @wraps(native_connect)
    def connect(new_tab):
        native_connect(new_tab)
        if created is not None:
            created[new_tab._widget] = new_tab

    @wraps(native_create)
    def create(view, window_type):
        nonlocal created
        if slot.handler is None or not slot.rules.has_navigation:
            return native_create(view, window_type)
        if slot.observer is not None and view.page().profile().isOffTheRecord():
            return native_create(view, window_type)
        opener = view.page()
        source = _committed(opener)
        previous_tab = objreg.window_registry[view._win_id].tabbed_browser.widget.currentWidget()
        # Delegate through Glance, Research Trails and qute. Only a tab both
        # constructed by this call and returned by it is ours to clean up;
        # a vetoing guard or a wrapper returning an existing view stays intact.
        previous, created = created, {}
        try:
            child = native_create(view, window_type)
            new_tab = created.get(child)
        finally:
            created = previous
        if new_tab is not None:
            _Popup(new_tab, opener, source, previous_tab, slot)
        return child

    @wraps(native_accept)
    def accept(page, url, kind, is_main_frame):
        # Native denial wins, even over a one-shot. Returning False also keeps
        # Qt's subsequent accepted-navigation signal out of Research Trails.
        accepted = native_accept(page, url, kind, is_main_frame)
        if not accepted or not is_main_frame:
            return accepted
        if (slot.handler is None or not slot.rules.has_navigation
                or (slot.observer is not None and page.profile().isOffTheRecord())):
            if getattr(page, '_veto_popup', None) is not None and not _blank(url):
                page._veto_popup.release()
            return accepted
        return _decide(page, url, kind == redirect, slot)

    tab_class._connect_signals = connect
    view_class.createWindow = create
    page_class.acceptNavigationRequest = accept
    slot.navigation_installed = True
