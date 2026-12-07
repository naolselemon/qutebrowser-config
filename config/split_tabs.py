"""Show two real qutebrowser tabs side by side without transplanting either page."""

import re
from functools import wraps
from itertools import chain

from qutebrowser.api import cmdutils
from qutebrowser.config import config as qconfig
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects, sessions
from qutebrowser.qt.core import QEvent, QObject, QRect, Qt, QTimer, QUrl
from qutebrowser.qt.gui import QColor, QPainter
from qutebrowser.qt.widgets import QApplication, QWidget
from qutebrowser.utils import objreg


class _Pair:
    def __init__(self, left, right, active, ratio):
        self.tabs = (left, right)
        self.active = active
        self.ratio = ratio  # Left share in thousandths, independent of window size.

    def other(self, tab):
        return self.tabs[1] if tab is self.tabs[0] else self.tabs[0]


class _SplitChrome(QWidget):
    """A sibling behind the pages: only the handle and a 2px focus line show."""

    EDGE = 2
    GAP = 7

    def __init__(self, controller, stack):
        super().__init__(stack)
        self.control = controller
        self.dragging = False
        self.grab_offset = 0
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName('Split divider')
        self.setToolTip('Drag to resize · Double-click to center')

    def widths(self):
        available = max(0, self.width() - self.GAP)
        left = (available * self.control.showing.ratio + 500) // 1000
        return left, available - left

    def paintEvent(self, event):
        pair = self.control.showing
        if pair is None:
            return
        palette = MainWindow._zen_theme_palette
        left, right = self.widths()
        active_left = pair.tabs[0] is pair.active
        painter = QPainter(self)
        painter.fillRect(event.rect(), QColor(palette['lighter_background']))
        painter.fillRect(left + self.GAP // 2, 0, 1, self.height(), QColor(palette['muted']))
        painter.fillRect(0 if active_left else left + self.GAP, 0,
                         left if active_left else right, self.EDGE, QColor(palette['accent']))
        painter.end()

    def mouseMoveEvent(self, event):
        if self.control.showing is None:
            return
        x = event.position().x()
        left, _ = self.widths()
        if self.dragging:
            width = max(1, self.width() - self.GAP)
            self.control.resize_pair(round(1000 * (x - self.grab_offset) / width))
        elif left <= x < left + self.GAP:
            self.setCursor(Qt.CursorShape.SplitHCursor)
        else:
            self.unsetCursor()

    def mousePressEvent(self, event):
        pair = self.control.showing
        if pair is None or event.button() != Qt.MouseButton.LeftButton:
            return
        left, _ = self.widths()
        x = event.position().x()
        if left <= x < left + self.GAP:
            self.grab_offset = x - left
            self.dragging = True
        else:
            self.control.activate(pair.tabs[int(x >= left)])
        event.accept()

    def mouseReleaseEvent(self, event):
        if self.dragging and event.button() == Qt.MouseButton.LeftButton:
            self.dragging = False
            self.control.save()
            event.accept()

    def mouseDoubleClickEvent(self, event):
        if self.control.showing is not None and event.button() == Qt.MouseButton.LeftButton:
            self.control.resize_pair(500)
            self.control.save()
            event.accept()


class _Splits(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.browser = window.tabbed_browser
        self.tabs = self.browser.widget
        self.bar = self.tabs.tabBar()
        self.by_tab = {}
        self.showing = None
        self.chrome = None
        self._busy = self._ordering = self._activating = False
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self._layout)
        self._order_timer = QTimer(self)
        self._order_timer.setSingleShot(True)
        self._order_timer.timeout.connect(self._order)
        self.browser.current_tab_changed.connect(self._selected)
        self.browser.new_tab.connect(self._inserted)
        self.bar.tabMoved.connect(self._schedule_order)
        self.bar.installEventFilter(self)

    def partner(self, tab):
        pair = self.by_tab.get(tab)
        return None if pair is None else pair.other(tab)

    def rail_visible(self, tab):
        pair = self.by_tab.get(tab)
        return pair is None or pair.active is tab

    def is_visible(self, tab):
        # The sleep policy calls this even while the tab bar is auto-hidden.
        return (self.showing is not None and self.by_tab.get(tab) is self.showing
                and self.tabs.currentWidget() in self.showing.tabs)

    def _compatible(self, first, second):
        if first.data.pinned != second.data.pinned:
            return False
        spaces = getattr(self.window, '_zen_spaces', None)
        return not first.data.pinned or spaces is None or spaces.name_of(first) == spaces.name_of(second)

    def _refresh_rail(self):
        spaces = getattr(self.window, '_zen_spaces', None)
        if spaces is not None:
            spaces.refresh_layout()
        self.bar.update()

    def _rows(self, pair):
        active = self.tabs.indexOf(pair.active)
        other = self.tabs.indexOf(pair.other(pair.active))
        self.bar.setTabVisible(active, True)
        self.bar.setTabVisible(other, False)
        self._refresh_rail()

    def save(self):
        if not self.browser.is_shutting_down and sessions.session_manager is not None:
            sessions.session_manager.save_autosave()

    def _remember(self, left, right, active, ratio):
        pair = _Pair(left, right, active, ratio)
        for tab in pair.tabs:
            self.by_tab[tab] = pair
            tab.shutting_down.connect(self._closing)
            tab.pinned_changed.connect(self._pin_changed)
        return pair

    def split(self, number):
        tabs = self.tabs
        source = tabs.currentWidget()
        if source is None or source.pending_removal:
            raise cmdutils.CommandError('No current tab to split.')
        if source in self.by_tab:
            raise cmdutils.CommandError('This tab is already split. Use :split-separate first.')
        if number is None:
            here = tabs.currentIndex()
            after = range(here + 1, tabs.count())
            before = range(here - 1, -1, -1)
            target = next((tab for i in chain(after, before)
                           if (tab := tabs.widget(i)) not in self.by_tab
                           and not tab.pending_removal and self._compatible(source, tab)), None)
            if target is None:
                raise cmdutils.CommandError('No eligible tab: open another tab in the same pin group or space.')
        else:
            if not 1 <= number <= tabs.count():
                raise cmdutils.CommandError(f'No tab #{number} in this window.')
            target = tabs.widget(number - 1)
            if target is source or target.pending_removal or target in self.by_tab:
                raise cmdutils.CommandError('Choose another tab that is not already split.')
            if not self._compatible(source, target):
                raise cmdutils.CommandError('Split tabs must have the same pinned state and space.')
        _pair_at_source(self, source, target)
        self.save()

    def activate(self, tab):
        # Never select a hidden rail item: show the new representative BEFORE
        # changing the native index; only then can the old row be hidden safely.
        index = self.tabs.indexOf(tab)
        self._activating = True
        try:
            self.bar.setTabVisible(index, True)
            self.tabs.setCurrentIndex(index)
            tab.setFocus()
        finally:
            self._activating = False

    def _align(self, pair):
        left, right = (self.tabs.indexOf(tab) for tab in pair.tabs)
        if left < 0 or right < 0 or right == left + 1:
            return
        # Follow the representative, even when the user dragged it past its mate.
        if pair.active is pair.tabs[0]:
            self.bar.moveTab(right, left + (right > left))
        else:
            self.bar.moveTab(left, right - (left < right))

    def _schedule_order(self, *_):
        if self.by_tab and not self._ordering and not self.bar.drag_in_progress:
            self._order_timer.start(0)

    def _order(self):
        if self.browser.is_shutting_down or self.bar.drag_in_progress:
            return
        self._ordering = True
        try:
            for tab, pair in tuple(self.by_tab.items()):
                if tab is pair.tabs[0]:
                    self._align(pair)
        finally:
            self._ordering = False
        self._layout()

    def _inserted(self, tab, _index):
        if self.showing is not None and tab not in self.showing.tabs:
            # qutebrowser calls tab.show() even on background tabopen().
            tab.hide()
        self._schedule_order()

    def _closing(self):
        tab = self.sender()
        pair = self.by_tab.get(tab)
        if pair is None:
            return
        survivor = pair.other(tab)
        focus_survivor = not self.browser.is_shutting_down and self.tabs.currentWidget() is tab
        self.separate(tab, persist=False)
        if focus_survivor:
            self.activate(survivor)
        # _remove_tab hasn't actually removed its native index yet. The native
        # throttled writer will see the post-close order, never a fabricated tab.
        self.save()

    def _pin_changed(self, _pinned):
        tab = self.sender()
        pair = self.by_tab.get(tab)
        spaces = getattr(self.window, '_zen_spaces', None)
        if pair is not None and not getattr(spaces, 'changing', False) and not self._compatible(*pair.tabs):
            self.separate(tab)

    def separate(self, tab, *, persist=True):
        pair = self.by_tab.get(tab)
        if pair is None:
            return
        for member in pair.tabs:
            del self.by_tab[member]
            member.shutting_down.disconnect(self._closing)
            member.pinned_changed.disconnect(self._pin_changed)
            self.bar.setTabVisible(self.tabs.indexOf(member), True)
        if self.showing is pair:
            self._leave()
        self._refresh_rail()
        if persist:
            self.save()

    def _leave(self):
        old = self.showing
        self.showing = None
        QApplication.instance().removeEventFilter(self)
        self._layout_timer.stop()
        self.chrome.dragging = False
        self.chrome.hide()
        current = self.tabs.currentWidget()
        for tab in old.tabs:
            if tab is current:
                tab.setGeometry(tab.parentWidget().contentsRect())
            else:
                tab.hide()
                if not self.browser.is_shutting_down and not tab.pending_removal:
                    self.window._pinned_tabs.background(tab)

    def _selected(self, tab):
        if self.browser.is_shutting_down or tab.pending_removal or self._busy:
            return
        pair = self.by_tab.get(tab)
        if self.showing is None and pair is None:
            return
        self._busy = True
        try:
            if self.showing is not None and self.showing is not pair:
                self._leave()
            if pair is None:
                return
            changed = pair.active is not tab
            if changed:
                pair.active = tab
                self._rows(pair)
            if self.showing is not pair:
                self.showing = pair
                if self.chrome is None:
                    self.chrome = _SplitChrome(self, tab.parentWidget())
                QApplication.instance().installEventFilter(self)
                for member in pair.tabs:
                    self.window._pinned_tabs.wake(member)
            self._layout()
            if changed:
                self.save()
        finally:
            self._busy = False

    def _layout(self):
        pair = self.showing
        if pair is None or self.browser.is_shutting_down or self.tabs.currentWidget() not in pair.tabs:
            return
        chrome = self.chrome
        chrome.setGeometry(chrome.parentWidget().contentsRect())
        chrome.show()
        chrome.raise_()
        left, right = chrome.widths()
        h = max(0, chrome.height() - chrome.EDGE)
        # Both AbstractTabs stay in the native stack with their InspectorSplitter,
        # WebEngineView, render widget, focus proxy and registered history intact.
        for tab, x, w in ((pair.tabs[0], 0, left), (pair.tabs[1], left + chrome.GAP, right)):
            tab.setGeometry(QRect(chrome.x() + x, chrome.y() + chrome.EDGE, w, h))
            tab.show()
            tab.raise_()
        # Glance shares the page stack; keep it above both live panes.
        panel = getattr(getattr(self.window, '_zen_glance', None), 'panel', None)
        if panel is not None and panel.isVisible():
            panel.raise_()
        chrome.update()

    def resize_pair(self, ratio):
        pair = self.showing
        ratio = min(900, max(100, ratio))
        if pair.ratio != ratio:
            pair.ratio = ratio
            self._layout()

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.bar and kind == QEvent.Type.MouseButtonRelease and self.by_tab:
            # Qt finalizes the drag after this event filter returns.
            self._order_timer.start(0)
        pair = self.showing
        if pair is None:
            return False
        if kind in (QEvent.Type.Resize, QEvent.Type.Move) and (
                watched is self.chrome.parentWidget() or watched in pair.tabs):
            # QStackedLayout may resize the selected page after a rail/window
            # resize. Defer until that layout pass is finished, then fit both.
            if not self._layout_timer.isActive():
                self._layout_timer.start(0)
        elif (not self._busy and not self._activating and isinstance(watched, QWidget) and
              (kind in (QEvent.Type.MouseButtonPress, QEvent.Type.TouchBegin) or
               (kind == QEvent.Type.FocusIn and event.reason() in
                (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                 Qt.FocusReason.MouseFocusReason)))):
            current = self.tabs.currentWidget()
            if current in pair.tabs:
                other = pair.other(current)
                if other is watched or other.isAncestorOf(watched):
                    self.activate(other)
        return False

    def snapshot(self, tabs):
        if not self.by_tab:
            return []
        positions = {tab: i for i, tab in enumerate(tabs)}
        return [[positions[left], positions[pair.tabs[1]], int(pair.active is not left), pair.ratio]
                for left, pair in self.by_tab.items() if left is pair.tabs[0]
                and left in positions and pair.tabs[1] in positions]

    def restore(self, data, tabs):
        if not isinstance(data, list):
            return
        current = self.tabs.currentWidget()
        for entry in data:
            if not isinstance(entry, list) or len(entry) != 4 or any(type(v) is not int for v in entry):
                continue
            a, b, side, ratio = entry
            if not (0 <= a < len(tabs) and 0 <= b < len(tabs) and a != b
                    and side in (0, 1) and 100 <= ratio <= 900):
                continue
            left, right = tabs[a], tabs[b]
            if left in self.by_tab or right in self.by_tab or not self._compatible(left, right):
                continue
            active = current if current in (left, right) else (left, right)[side]
            pair = self._remember(left, right, active, ratio)
            self._rows(pair)
        if self.by_tab:
            self._order()
            if current is not None:
                self._selected(current)


def _pair_at_source(control, source, target):
    # Always move the right page beside the source, not the source to the
    # selected page's insertion slot. Then publish the current native selection.
    pair = control._remember(source, target, source, 500)
    control._align(pair)
    pair.active = control.tabs.currentWidget()
    control._rows(pair)
    control._selected(pair.active)


def _split_glance(window, source, preview):
    if source.data.pinned:
        spaces = window._zen_spaces
        spaces._set_group(preview, spaces.name_of(source))
    _pair_at_source(window._zen_splits, source, preview)


def _navigation(name, direction):
    command = objects.commands[name]
    original = getattr(command.handler, '_zen_split_original', command.handler)

    @wraps(original)
    def step(dispatcher, count=1):
        tabs = dispatcher._tabbed_browser.widget
        control = getattr(tabs.window(), '_zen_splits', None)
        if control is None or not control.by_tab:
            return original(dispatcher, count)
        visible = [i for i in range(tabs.count()) if control.bar.isTabVisible(i)]
        position = visible.index(tabs.currentIndex()) + direction * count
        if qconfig.val.tabs.wrap:
            position %= len(visible)
        if 0 <= position < len(visible):
            tabs.setCurrentIndex(visible[position])

    step._zen_split_original = original
    command.handler = step


def _install(window):
    if getattr(window, '_zen_splits', None) is None:
        window._zen_splits = _Splits(window)
    # Bind to the live native command registry once windows can actually exist.
    # Keeping the controller on re-source preserves the actual pages and divider.
    for name, direction in (('tab-next', 1), ('tab-prev', -1)):
        if not hasattr(objects.commands[name].handler, '_zen_split_original'):
            _navigation(name, direction)


def _retheme(window):
    control = getattr(window, '_zen_splits', None)
    if control is not None and control.showing is not None:
        control.chrome.update()


def _split_model(window, *, render):
    from qutebrowser.completion.models import completionmodel, listcategory

    control = window._zen_splits
    tabs = control.tabs
    source = tabs.currentWidget()
    rows, results = [], {}
    empty = 'No other tab in this pin group or Space'
    if source is not None and source in control.by_tab:
        empty = 'Already split · use :split-separate first'
    elif source is not None and not source.pending_removal:
        folder = window._zen_spaces.name_of(source) if source.data.pinned else None
        group = folder or ('Loose pins' if source.data.pinned else 'Unpinned tabs')
        for index in range(tabs.count()):
            tab = tabs.widget(index)
            if (tab is source or tab.pending_removal or tab in control.by_tab
                    or not control._compatible(source, tab)):
                continue
            # Read saved metadata without waking lazy tabs or querying WebEngine for an icon.
            url = window._zen_tab_restore_url(tab)
            if url is None:
                url = tab.url()
            address = url.toDisplayString(QUrl.UrlFormattingOption.RemoveUserInfo)
            title = tabs.page_title(index) or url.fileName() or url.host() or 'Untitled tab'
            key = f'@tab/{tab.tab_id}'
            rows.append((key, f'{index + 1} {title} {group} {address}'))
            if render:
                results[key] = window._zen_tab_result(
                    title, f'{group}  ·  {address}' if address else group,
                    window._zen_tab_logo(tab, tabs.tabIcon(index)), window._zen_tab_is_sleeping(tab),
                    badges=(f'#{index + 1}',))
    model = completionmodel.CompletionModel(column_widths=(100,))
    label = 'Split to the right'
    category = listcategory.ListCategory(label, rows, sort=False)
    category.setFilterKeyColumn(1)  # The action token is not searchable page metadata.
    model.add_category(category)
    if render:
        model._zen_tab_results = results
        model._zen_picker_labels = (label, empty, 'No matching split partners' if rows else empty)
    return model


def _split_completion(*, info):
    return _split_model(objreg.window_registry[info.win_id], render=True)


for _name in ('tab-split', 'split-focus', 'split-separate'):
    objects.commands.pop(_name, None)


@cmdutils.register(name='tab-split', maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('query', completion=_split_completion)
def tab_split(win_id, query=''):
    """Split with a neighbor, a numbered tab, or a tab matching a title, address or folder."""
    window = objreg.window_registry[win_id]
    control = window._zen_splits
    query = query.strip()
    if not query:
        return control.split(None)
    try:
        number = int(query)
    except ValueError:
        pass
    else:
        return control.split(number)

    # Completions insert a native tab ID, not a mutable position or page title.
    match = re.fullmatch(r'@tab/([0-9]{1,20})', query)
    if match is None:
        model = _split_model(window, render=False)
        model.set_pattern(query)
        count = model.count()
        if not count:
            if control.tabs.currentWidget() in control.by_tab:
                raise cmdutils.CommandError('This tab is already split. Use :split-separate first.')
            raise cmdutils.CommandError('No eligible tab matches that name, address or folder.')
        if count > 1:
            window.status.cmd.cmd_set_text(':tab-split ' + query)
            return
        tab_id = int(model.first_item().data().split('/')[1])
    else:
        tab_id = int(match[1])
    tab = objreg.get('tab-registry', scope='window', window=win_id).get(tab_id)
    index = control.tabs.indexOf(tab) if tab is not None else -1
    if index < 0:
        raise cmdutils.CommandError('That split partner is no longer in this window.')
    control.split(index + 1)


@cmdutils.register(name='split-focus')
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def split_focus(win_id):
    """Focus the other page in this split, including its native browser commands."""
    control = objreg.window_registry[win_id]._zen_splits
    other = control.partner(control.tabs.currentWidget())
    if other is None:
        raise cmdutils.CommandError('The current tab is not split.')
    control.activate(other)


@cmdutils.register(name='split-separate')
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def split_separate(win_id):
    """Return both live pages to individual tabs, keeping the current page selected."""
    control = objreg.window_registry[win_id]._zen_splits
    current = control.tabs.currentWidget()
    if control.partner(current) is None:
        raise cmdutils.CommandError('The current tab is not split.')
    control.separate(current)


MainWindow._zen_splits_install = staticmethod(_install)
# Existing controllers retain their pairs and signals on :config-source.
# Install the adoption entry point on the window class, not a new controller.
MainWindow._zen_split_glance = _split_glance
MainWindow._zen_splits_retheme = staticmethod(_retheme)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
