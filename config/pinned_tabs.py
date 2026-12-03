"""Keep pinned tabs together and restore background tabs on demand."""

from functools import partial

from qutebrowser.api import cmdutils
from qutebrowser.browser.browsertab import AbstractTab
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects, sessions
from qutebrowser.qt.core import QEvent, QObject, QTimer, Qt, QUrl
from qutebrowser.qt.webenginecore import QWebEnginePage
from qutebrowser.utils import message, objreg


IDLE_MS = 30 * 60 * 1000
_DISCARDED = QWebEnginePage.LifecycleState.Discarded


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
    return _load_window._pinned_original(self, window)


def _load_tab(self, tab, data):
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


def _save_tab(self, tab, active, with_history=True):
    # Unopened tabs don't have WebEngine history yet. Keep their saved URLs
    # across autosave, quit and restart, even if none have been selected.
    saved = getattr(tab, '_pinned_restore', None)
    if saved is None:
        return _save_tab._pinned_original(self, tab, active, with_history)
    entries = saved['history'] if with_history else [_saved_entry(saved)]
    result = {'history': [dict(entry, pinned=tab.data.pinned) for entry in entries]}
    if active:
        result['active'] = True
    return result


def _discard(browser, tab):
    if browser.is_shutting_down or tab.pending_removal or tab is browser.widget.currentWidget():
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
        bar.update(bar.tabRect(index))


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
    count = sum(tabs.widget(i).data.pinned for i in range(tabs.count()))
    # A new pin goes after the existing pins; an unpin leads the regular tabs.
    target = count - 1 if pinned else count
    bar = tabs.tab_bar()
    if index != target:
        bar.moveTab(index, target)
    bar.refresh()
    bar.on_current_changed()


def _insert_tab(tabs, idx, page, icon_or_text, text_or_empty=None):
    # Links opened next to a pinned tab must not split the shelf.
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

    def switch(self, tab):
        previous = self.current
        self.current = tab
        if (previous is not None and previous is not tab and not previous.pending_removal
                and not hasattr(previous, '_pinned_restore')):
            timer = getattr(previous, '_pinned_idle_timer', None)
            if timer is None:
                timer = QTimer(previous)
                timer.setSingleShot(True)
                timer.setTimerType(Qt.TimerType.PreciseTimer)
                timer.timeout.connect(partial(_discard, self.browser, previous))
                previous._pinned_idle_timer = timer
            timer.start(IDLE_MS)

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
            tab.setFocus()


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
    for index in range(tabs.count()):
        if tabs.widget(index).data.pinned:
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
