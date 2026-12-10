"""Keep pinned tabs together and restore background tabs on demand."""

from contextlib import closing
from functools import partial
from pathlib import Path
import sqlite3

from qutebrowser.api import cmdutils
from qutebrowser.browser import browsertab
from qutebrowser.browser.browsertab import AbstractTab
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects, sessions
from qutebrowser.qt.core import QBuffer, QEvent, QIODevice, QObject, QTimer, Qt, QUrl
from qutebrowser.qt.gui import QIcon, QPixmap
from qutebrowser.qt.webenginecore import QWebEnginePage
from qutebrowser.utils import message, objreg, usertypes


IDLE_MS = 30 * 60 * 1000
_DISCARDED = QWebEnginePage.LifecycleState.Discarded
_LAYOUT_KEY = 'zen-workspace'
_LAYOUT_PARTS = ('spaces', 'splits')  # Restore folder membership before pairing.


def _saved_entry(data):
    return next((entry for entry in data['history'] if entry.get('active')), None)


def _is_plain_blank(data):
    history = data['history']
    return (len(history) == 1 and history[0]['url'] == 'about:blank'
            and not history[0].get('pinned'))


def _load_window(self, window):
    # Keep even the previously selected site unloaded. Reuse an empty tab if
    # one was saved, so launching repeatedly does not accumulate blank tabs.
    tabs = window['tabs']
    layout = tabs[0].get(_LAYOUT_KEY) if tabs else None
    original_order = tuple(tabs) if isinstance(layout, dict) and layout else ()
    if tabs:
        blank = None
        for data in tabs:
            data.pop('active', None)
            if blank is None and _is_plain_blank(data):
                blank = data
        if blank is None:
            blank = {'history': [
                {'active': True, 'title': 'Blank', 'url': 'about:blank'},
            ]}
            tabs.append(blank)
        blank['active'] = True
        # Preserve saved order within each group when upgrading an older session.
        tabs.sort(key=lambda data: not (_saved_entry(data) or {}).get('pinned'))
    # Pin sorting and lazy blank creation can change indexes during restore.
    # Match the actual native tabs to their original records, never by URL.
    self._zen_loading_tabs = loaded = {} if original_order else None
    try:
        _load_window._pinned_original(self, window)
    finally:
        del self._zen_loading_tabs
    if not original_order:
        return
    restored = [loaded[id(record)] for record in original_order]
    win = objreg.window_registry[restored[0].win_id]
    for name in _LAYOUT_PARTS:
        if name in layout:
            getattr(win, '_zen_' + name).restore(layout[name], restored)


def _cached_site_png(profile, url):
    """Read a page or its same-origin homepage's favicon from this profile only."""
    if profile.isOffTheRecord() or not profile.persistentStoragePath():
        return None
    db = Path(profile.persistentStoragePath()) / 'Favicons'
    if not db.is_file():
        return None
    page = QUrl(url)
    if page.scheme() not in ('https', 'http'):
        return None
    page.setFragment(None)
    root = page.adjusted(QUrl.UrlFormattingOption.RemoveQuery | QUrl.UrlFormattingOption.RemoveUserInfo)
    root.setPath('/')
    encoded = page.toString(QUrl.ComponentFormattingOption.FullyEncoded)
    try:
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=0)) as conn:
            row = conn.execute(
                'SELECT b.image_data FROM icon_mapping m JOIN favicon_bitmaps b USING (icon_id) '
                'WHERE m.page_url IN (?, ?) AND b.width BETWEEN 1 AND 256 AND b.height BETWEEN 1 AND 256 '
                'ORDER BY m.page_url=? DESC, abs(b.width - 32) LIMIT 1',
                (encoded, root.toString(QUrl.ComponentFormattingOption.FullyEncoded), encoded)).fetchone()
            return row[0] if row else None
    except sqlite3.OperationalError:
        # Optional Chromium-owned cache may be locked or use a different schema.
        return None


def _watch_favicon(tab, initial):
    # Qt WebEngine's icon() can dereference a missing favicon driver even on
    # an active tab. Qt already delivers the QIcon; keep it before forwarding
    # iconChanged to qute, whose listeners synchronously call tab.icon().
    data = tab.data
    data._pinned_favicon = initial
    tab.icon = partial(getattr, data, '_pinned_favicon')
    changed = tab._widget.iconChanged
    changed.disconnect(tab.icon_changed)
    changed.connect(partial(setattr, data, '_pinned_favicon'))
    changed.connect(tab.icon_changed)


def _create_tab(*args, **kwargs):
    tab = _create_tab._pinned_original(*args, **kwargs)
    if tab.backend is usertypes.Backend.QtWebEngine:
        _watch_favicon(tab, QIcon())
    return tab


def _restore_tab_icon(tab):
    """Restore a site-supplied logo without waking or making a request to the site."""
    saved = getattr(tab, '_pinned_restore', None)
    if saved is None or not tab.data.should_show_icon():
        return
    win = objreg.window_registry.get(tab.win_id)
    if win is None:
        return
    tabs = win.tabbed_browser.widget
    index = tabs.indexOf(tab)
    if index < 0 or not tabs.tabIcon(index).isNull():
        return
    png = saved.get('zen-tab-png') or saved.get('zen-pin-png')  # Older saved pins.
    if not png and (entry := _saved_entry(saved)):
        png = _cached_site_png(tab._widget.page().profile(), entry['url'])
    if isinstance(png, bytes):
        image = QPixmap()
        if image.loadFromData(png, 'PNG'):
            tabs.setTabIcon(index, QIcon(image))


def _saved_tab_png(tab, tabs):
    icon = tabs.tabIcon(tabs.indexOf(tab))
    if icon.isNull():
        return None
    key = icon.cacheKey()
    cached = getattr(tab, '_zen_encoded_icon', None)
    if cached is None or cached[0] != key:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not icon.pixmap(32, 32).save(buffer, 'PNG'):
            return None
        cached = tab._zen_encoded_icon = (key, bytes(buffer.data()))
    return cached[1]


def _load_tab(self, tab, data):
    loading = getattr(self, '_zen_loading_tabs', None)
    if loading is not None:
        loading[id(data)] = tab
    # In 3.7.0 the WebEngine history workaround bypasses session.lazy_restore.
    # Keep the saved entry without issuing any navigation until selection.
    entry = _saved_entry(data)
    if entry is None or (data.get('active') and _is_plain_blank(data)):
        return _load_tab._pinned_original(self, tab, data)
    tab._pinned_restore = data
    tab.data.pinned = entry.get('pinned', False)
    # Qt may already have created an empty renderer during tab construction.
    tab._widget.hide()
    page = tab._widget.page()
    page.setVisible(False)
    page.setLifecycleState(_DISCARDED)
    tab.title_changed.emit(entry['title'])
    _restore_tab_icon(tab)


def _save_tab(self, tab, active, with_history=True):
    # Unopened tabs don't have WebEngine history yet. Keep their saved URLs
    # across autosave, quit and restart, even if none have been selected.
    saved = getattr(tab, '_pinned_restore', None)
    if saved is None:
        result = _save_tab._pinned_original(self, tab, active, with_history)
    else:
        entries = saved['history'] if with_history else [_saved_entry(saved)]
        result = {'history': [dict(entry, pinned=tab.data.pinned) for entry in entries]}
        if active:
            result['active'] = True
    # Attach metadata once per window to its first real tab. Native session
    # saving controls privacy, atomic writes, and whether the window is saved.
    win = objreg.window_registry[tab.win_id]
    browser = win.tabbed_browser
    if not win.is_private and tab.data.should_show_icon():
        if png := _saved_tab_png(tab, browser.widget):
            result['zen-tab-png'] = png
    if browser.widget.widget(0) is tab:
        tabs = browser.widgets()
        layout = {}
        for name in _LAYOUT_PARTS:
            controller = getattr(win, '_zen_' + name, None)
            if controller is not None and (data := controller.snapshot(tabs)):
                layout[name] = data
        if layout:
            result[_LAYOUT_KEY] = layout
    return result


def _visible_split(tab):
    controller = getattr(objreg.window_registry.get(tab.win_id), '_zen_splits', None)
    return controller is not None and controller.is_visible(tab)


def _discard(browser, tab):
    if (browser.is_shutting_down or tab.pending_removal
            or tab is browser.widget.currentWidget() or _visible_split(tab)):
        return False
    page = tab._widget.page()
    if not page.isVisible():
        page.setLifecycleState(_DISCARDED)
    return page.lifecycleState() == _DISCARDED


def _lifecycle_changed(browser, tab, state):
    discarded = state == _DISCARDED
    if discarded == tab._zen_discarded:
        return
    tab._zen_discarded = discarded
    if tab.pending_removal or browser.is_shutting_down:
        return
    tabs = browser.widget
    index = tabs.indexOf(tab)
    if index != -1:
        bar = tabs.tab_bar()
        bar.update(bar._zen_rail_rect(index))


def _set_pinned(tab, pinned):
    changed = tab.data.pinned != pinned
    _set_pinned._pinned_original(tab, pinned)
    if not changed:
        return

    browser = objreg.get('tabbed-browser', scope='window', window=tab.win_id)
    tabs = browser.widget
    index = tabs.indexOf(tab)
    if index == -1:
        return
    bar = tabs.tab_bar()
    spaces = getattr(bar, '_zen_spaces', None)
    if spaces is not None:
        spaces.pin_changed(tab)
    # A folder transaction places its pages itself and refreshes the rail once.
    if not getattr(spaces, 'changing', False):
        count = sum(tabs.widget(i).data.pinned for i in range(tabs.count()))
        target = count - 1 if pinned else count  # Last pin or first ordinary tab.
        if index != target:
            bar.moveTab(index, target)
        bar.refresh()
        bar.on_current_changed()
    _restore_tab_icon(tab)


def _insert_tab(tabs, idx, page, icon_or_text, text_or_empty=None):
    if hasattr(sessions.session_manager, '_zen_loading_tabs'):
        # SessionManager replays saved rows through ordinary tabopen().
        idx = tabs.count()
    else:
        # The pinned prefix includes folder members even when they are folded.
        while 0 <= idx < tabs.count() and tabs.widget(idx).data.pinned:
            idx += 1
    return _insert_tab._pinned_original(tabs, idx, page, icon_or_text, text_or_empty)


class _PinnedTabs(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.browser = window.tabbed_browser
        self.bar = self.browser.widget.tab_bar()
        self._order_dirty = False
        self._order_timer = QTimer(self)
        self._order_timer.setSingleShot(True)
        self._order_timer.timeout.connect(self._group)
        self.bar.tabMoved.connect(self._moved)
        self.bar.installEventFilter(self)
        self.current = self.browser.widget.currentWidget()
        self.browser.current_tab_changed.connect(self.switch)
        self.browser.new_tab.connect(self._watch_tab)
        for tab in self.browser.widgets():
            self._watch_tab(tab)
        self._group()

    def _watch_tab(self, tab, _index=None):
        if tab.backend is usertypes.Backend.QtWebEngine and not hasattr(tab.data, '_pinned_favicon'):
            # First :config-source in an already running browser: seed from
            # the displayed icon, never from WebEngine.
            tabs = self.browser.widget
            _watch_favicon(tab, tabs.tabIcon(tabs.indexOf(tab)))
        _restore_tab_icon(tab)  # Also hydrate tabs already asleep across :config-source.
        if hasattr(tab, '_zen_discarded'):
            return
        page = tab._widget.page()
        tab._zen_discarded = page.lifecycleState() == _DISCARDED
        page.lifecycleStateChanged.connect(partial(_lifecycle_changed, self.browser, tab))

    def _moved(self):
        self._order_dirty = True
        if not self.bar.drag_in_progress:
            self._order_timer.start(0)

    def eventFilter(self, watched, event):
        if self._order_dirty and event.type() == QEvent.Type.MouseButtonRelease:
            # Wait for Qt to finish the native drag before regrouping.
            self._order_timer.start(0)
        return False

    def _group(self):
        if self.browser.is_shutting_down:
            return
        next_pin = 0
        tabs = self.browser.widget
        for index in range(tabs.count()):
            if tabs.widget(index).data.pinned:
                if index != next_pin:
                    self.bar.moveTab(index, next_pin)
                next_pin += 1
        if self._order_dirty:
            self._order_dirty = False
            self._order_timer.stop()
            self.bar.refresh()
        spaces = getattr(self.bar, '_zen_spaces', None)
        if spaces is not None:
            spaces.regroup()

    def switch(self, tab):
        previous = self.current
        self.current = tab
        if previous is not None and previous is not tab:
            self.background(previous)
        if self.wake(tab):
            tab.setFocus()

    def background(self, tab):
        if tab.pending_removal or hasattr(tab, '_pinned_restore'):
            return
        timer = getattr(tab, '_pinned_idle_timer', None)
        if timer is None:
            timer = QTimer(tab)
            timer.setSingleShot(True)
            timer.setTimerType(Qt.TimerType.PreciseTimer)
            timer.timeout.connect(partial(_discard, self.browser, tab))
            tab._pinned_idle_timer = timer
        timer.start(IDLE_MS)

    def wake(self, tab):
        timer = getattr(tab, '_pinned_idle_timer', None)
        if timer is not None:
            timer.stop()
        saved = getattr(tab, '_pinned_restore', None)
        if saved is not None:
            del tab._pinned_restore
            # Loading history must not undo a pin change made while this tab
            # was unloaded or append a tab that already has a shelf position.
            for entry in saved['history']:
                entry['pinned'] = tab.data.pinned
            _load_tab._pinned_original(sessions.session_manager, tab, saved)
            tab._widget.show()
            return True
        return False


def _install(window):
    # TabWidget is imported lazily by the first window, after config sourcing.
    widget_type = type(window.tabbed_browser.widget)
    if widget_type.insertTab is not _insert_tab:
        _previous = widget_type.insertTab
        _insert_tab._pinned_original = getattr(_previous, '_pinned_original', _previous)
        widget_type.insertTab = _insert_tab
    previous = getattr(window, '_pinned_tabs', None)
    if isinstance(previous, _PinnedTabs):
        return
    if previous is not None:
        window.tabbed_browser.current_tab_changed.disconnect(previous.switch)
        previous.deleteLater()
    window._pinned_tabs = _PinnedTabs(window)


objects.commands.pop('pinned-tabs-status', None)
objects.commands.pop('pinned-tab-focus', None)
objects.commands.pop('tab-unload', None)


@cmdutils.register(name='tab-unload')
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def tab_unload(win_id, number: int = None):
    """Unload the current tab or a tab by its 1-based tab-bar position.

    The tab stays in place and reloads when selected again.
    """
    browser = objreg.get('tabbed-browser', scope='window', window=win_id)
    tabs = browser.widget
    index = tabs.currentIndex() if number is None else number - 1
    if not 0 <= index < tabs.count():
        raise cmdutils.CommandError('No current tab.' if number is None
                                    else f'No tab #{number} in this window.')
    tab = tabs.widget(index)
    if _visible_split(tab):
        raise cmdutils.CommandError('Switch away from the split before unloading either pane.')
    page = tab._widget.page()
    if hasattr(tab, '_pinned_restore') or page.lifecycleState() == _DISCARDED:
        message.info(f'Tab #{index + 1} is already unloaded.')
        return
    if page.devToolsPage() is not None or page.inspectedPage() is not None:
        raise cmdutils.CommandError('Cannot unload a tab while DevTools is attached.')

    if index == tabs.currentIndex():
        # Qt only discards hidden pages. Prefer an already-loaded tab so the
        # unload command does not wake another site.
        for offset in range(1, tabs.count()):
            other_index = (index + offset) % tabs.count()
            other = tabs.widget(other_index)
            if (not hasattr(other, '_pinned_restore')
                    and other._widget.page().lifecycleState() != _DISCARDED):
                tabs.setCurrentIndex(other_index)
                break
        else:
            browser.tabopen(QUrl('about:blank'), background=False, idx=tabs.count())

    if not _discard(browser, tab):
        raise cmdutils.CommandError(f'Could not unload tab #{index + 1}.')
    timer = getattr(tab, '_pinned_idle_timer', None)
    if timer is not None:
        timer.stop()
    message.info(f'Unloaded tab #{index + 1}.')


@cmdutils.register(name='pinned-tab-focus')
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def pinned_tab_focus(win_id, number: int):
    """Select the Nth pinned tab in this window, in tab-bar order."""
    if number < 1:
        raise cmdutils.CommandError('Pinned tab numbers start at 1.')
    tabs = objreg.get('tabbed-browser', scope='window', window=win_id).widget
    remaining = number
    bar = tabs.tab_bar()
    for index in range(tabs.count()):
        if tabs.widget(index).data.pinned and bar.isTabVisible(index):
            remaining -= 1
            if remaining == 0:
                tabs.setCurrentIndex(index)
                return
    raise cmdutils.CommandError(f'No pinned tab #{number} in this window.')


@cmdutils.register(name='pinned-tabs-status')
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def pinned_tabs_status(win_id):
    """Report the pinned tabs in this window without selecting them."""
    browser = objreg.get('tabbed-browser', scope='window', window=win_id)
    states = []
    for i, tab in enumerate(browser.widgets()):
        if not tab.data.pinned:
            continue
        if hasattr(tab, '_pinned_restore'):
            state = 'not loaded'
        elif tab._widget.page().lifecycleState() == _DISCARDED:
            state = 'discarded'
        else:
            state = 'loaded'
        title = browser.widget.page_title(i) or 'Untitled tab'
        states.append(f'{i + 1}: {title} — {state}')
    message.info('\n'.join(states) if states else 'No pinned tabs in this window.')


for _owner, _name, _method in (
    (browsertab, 'create', _create_tab),
    (sessions.SessionManager, '_load_window', _load_window),
    (sessions.SessionManager, '_load_tab', _load_tab),
    (sessions.SessionManager, '_save_tab', _save_tab),
    (AbstractTab, 'set_pinned', _set_pinned),
):
    _previous = getattr(_owner, _name)
    _method._pinned_original = getattr(_previous, '_pinned_original', _previous)
    setattr(_owner, _name, _method)

MainWindow._pinned_tabs_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
