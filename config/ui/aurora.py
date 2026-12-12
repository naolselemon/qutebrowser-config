"""Search and switch without interpreting typed, saved or suggested text as commands."""
from typing import NamedTuple

from qutebrowser.api import cmdutils
from qutebrowser.config import config as runtime_config
from qutebrowser.keyinput import modeman
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt import sip
from qutebrowser.qt.core import QEvent, QPoint, Qt, QTimer, QUrl, pyqtSignal
from qutebrowser.utils import message, objreg, urlutils, usertypes


_DESTINATIONS = {'here': 'This tab', 'tab': 'New tab', 'bg': 'Background tab',
                 'window': 'New window', 'private': 'Private window'}
_FLAGS = {'here': '', 'tab': '-t ', 'bg': '-b ', 'window': '-w '}
_ENGINES = {'duckduckgo.com': 'DuckDuckGo', 'google.com': 'Google'}
_KEY = Qt.Key
_MOD = Qt.KeyboardModifier
_EDIT = object()


class _Action(NamedTuple):
    kind: str
    title: str
    detail: str = ''


def _engine(key):
    url = QUrl(runtime_config.val.url.searchengines[key])
    host = url.host().removeprefix('www.')
    return _ENGINES.get(host, host or key), MainWindow._zen_site_logo(url)


def _address(text):
    # Match :open without performing its optional DNS lookup before Enter.
    if text in objreg.get('quickmark-manager').marks or urlutils.get_path_if_valid(text):
        return True
    settings = runtime_config.val.url
    if settings.open_base_url and text in settings.searchengines:
        return True
    if settings.auto_search == 'dns':
        return QUrl.fromUserInput(text).isValid()
    return urlutils.is_url(text)


class _Aurora(MainWindow._zen_aurora_view):
    _edited = pyqtSignal()

    def __init__(self, window, *, tab, edit, scope):
        super().__init__(window)
        window._zen_aurora = self
        self.browser = window.tabbed_browser
        current = self.browser.widget.currentWidget()
        self.frozen = current is None or current.navigation_blocked()
        self.destination = 'tab' if tab or self.frozen else 'here'
        self._show_engine('DEFAULT')
        self.scope = scope
        self.menu = None
        self._fill = False
        self.catalog = MainWindow._zen_aurora_catalog(window)
        library = MainWindow._zen_aurora_library
        self._worker = library.worker
        self._pending = None
        self._slow = QTimer(self)
        self._slow.setSingleShot(True)
        self._slow.timeout.connect(self._populate)
        if not self.browser.is_private:
            library.history.invalidated.connect(self._history_changed)
        for marks in library.marks:
            marks.manager.changed.connect(self._marks_changed)
        self._warming = None
        self.online = MainWindow._zen_aurora_suggestions(window, self._suggested)
        self.engine_button.clicked.connect(self._choose_engine)
        self.destination_button.clicked.connect(self._choose_destination)
        self.results.clicked.connect(self._click)
        if edit and current is not None:
            url = MainWindow._zen_tab_restore_url(current) or current.url()
            self.field.setText(url.toDisplayString())
            self.field.selectAll()
        self._edited.connect(self._flush_edit, Qt.ConnectionType.QueuedConnection)
        self.field.textEdited.connect(self.refresh)
        self.browser.current_tab_changed.connect(self.dismiss)
        self.browser.shutting_down.connect(self.dismiss)
        modeman.instance(window.win_id).entered.connect(self._entered)
        runtime_config.instance.changed.connect(self._config_changed)
        self.refresh()
        self.show()
        self.raise_()
        self.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        objects.qapp.installEventFilter(self)

    def _entered(self, mode, _win_id):
        if mode not in (usertypes.KeyMode.normal, usertypes.KeyMode.insert):
            self.dismiss()

    def _config_changed(self, name):
        if name in ('url.searchengines', 'url.auto_search', 'url.open_base_url'):
            if self.menu:
                self.menu.close()
            if name == 'url.searchengines':
                self._show_engine(self.engine if self.engine in runtime_config.val.url.searchengines else 'DEFAULT')
            self.refresh(clear=True)

    def dismiss(self, *_):
        if self.host._zen_aurora is not self:
            return
        self.host._zen_aurora = None
        self._cancel()
        objects.qapp.removeEventFilter(self)
        if self.menu is not None:
            self.menu.close()
        self.online.cancel()
        self.online.deleteLater()
        if self.field.hasFocus() and not self.browser.is_shutting_down:
            current = self.browser.widget.currentWidget()
            if current is not None:
                current.setFocus(Qt.FocusReason.OtherFocusReason)
        self.hide()
        self.deleteLater()

    def _menu(self, button, options, active, apply):
        menu = self.menu = MainWindow._zen_space_menu(self.host)
        menu.setAccessibleName(button.accessibleName())
        ink = self.ink
        menu.setStyleSheet(f'''
            QMenu {{ background: {ink.top}; color: {ink.text}; border: 1px solid {ink.rim}; padding: 5px; }}
            QMenu::item {{ padding: 7px 22px 7px 30px; border-radius: 5px; }}
            QMenu::item:selected {{ background: {ink.selected}; color: {ink.accent}; }}
        ''')
        for key, name, icon in options:
            action = menu.addAction(name.replace('&', '&&'))
            if icon is not None:
                action.setIcon(icon)
            action.setData(key)
            action.setCheckable(True)
            action.setChecked(key == active)
        menu.triggered.connect(lambda a: apply(a.data()))
        menu.aboutToHide.connect(self._hide_menu)
        objects.qapp.installEventFilter(menu)
        left = 0 if button is self.engine_button else button.width() - menu.sizeHint().width()
        menu.popup(button.mapToGlobal(QPoint(left, button.height() + 5)))
        menu.setActiveAction(next(a for a in menu.actions() if a.data() == active))

    def _hide_menu(self):
        objects.qapp.removeEventFilter(self.menu)
        self.menu.deleteLater()
        self.menu = None
        self.field.setFocus(Qt.FocusReason.PopupFocusReason)

    def _choose_engine(self):
        engines = runtime_config.val.url.searchengines
        self._menu(self.engine_button, ((key, *_engine(key)) for key in engines), self.engine, self._set_engine)

    def _show_engine(self, key):
        self.engine = key
        self._engine_name, icon = _engine(key)
        self.engine_button.setIcon(icon)
        self.engine_button.setToolTip(f'{self._engine_name} (Alt+E)')
        self.engine_button.setAccessibleDescription(self._engine_name)

    def _set_engine(self, key):
        self._show_engine(key)
        self.scope = 'all'
        self.refresh(clear=True)

    def _choose_destination(self):
        options = ((key, name, None) for key, name in _DESTINATIONS.items()
                   if not (self.frozen and key == 'here') and not (self.browser.is_private and key == 'window'))
        self._menu(self.destination_button, options, self.destination, self._set_destination)

    def _set_destination(self, key):
        self.destination = key
        self.refresh(clear=True)

    def _filter(self, scope):
        if scope == 'commands':
            # Only explicit user input may cross into command mode. Never
            # promote a pasted query or suggestion into executable text.
            self.dismiss()
            self.host.status.cmd.cmd_set_text(':')
            return
        self.scope = scope
        self.refresh(clear=True)

    def _loaded(self):
        self._warming = None
        # A late startup index must not move an active selection or click.
        if (self.host._zen_aurora is self and self.destination != 'private'
                and not objects.qapp.mouseButtons() and not self.results.verticalScrollBar().value()
                and (self.selected() is None or self.scope == 'all' and self.results.currentIndex().row() == 0)):
            self.refresh()

    def _history_changed(self):
        if self.host._zen_aurora is self and self.destination != 'private':
            self.refresh(clear=True)

    def _marks_changed(self):
        if self.host._zen_aurora is self and self.scope in ('all', 'bookmarks'):
            self.refresh(clear=True)

    def _cancel(self):
        if self._pending is not None:
            self._slow.stop()
            if self._pending is not _EDIT:
                self._worker.cancel(self._pending)
            self._pending = None

    def refresh(self, edit=None, *, clear=False):
        if edit is not None:
            # Consume an engine selector while the caret is still at its
            # separator. The rest of the burst must edit the query alone.
            if self.scope == 'all' and ' ' in edit:
                token, sep, rest = edit.lstrip().partition(' ')
                if sep and token in runtime_config.val.url.searchengines:
                    self._show_engine(token)
                    self.field.setText(rest.lstrip())
            if self._pending is _EDIT:
                return
        self._cancel()
        self._moves = 0
        self._enter = False
        self._terms = ()
        self.online.cancel()
        if edit is not None and self.catalog.large(self.scope, self.destination != 'private'):
            # One wakeup per burst, before Qt's repaint. Cancel stale work
            # immediately, but classify and submit just the final field text.
            self._pending = _EDIT
            self._edited.emit()
            return
        self._search(edited=edit is not None, clear=clear)

    def _flush_edit(self):
        if self._pending is _EDIT:
            self._pending = None
            self._search(edited=True, clear=False)

    def _search(self, *, edited, clear):
        self.query = self.field.text().strip()
        destination = _DESTINATIONS[self.destination]
        if destination != self.destination_button.text():
            self.destination_button.setText(destination)
            self.destination_button.setToolTip(f'{destination} (Alt+D)')
            self.destination_button.setAccessibleDescription(destination)
        self.field.setPlaceholderText({'all': 'Search or enter an address', 'tabs': 'Find an open tab',
                                       'bookmarks': 'Find a bookmark', 'history': 'Search history'}[self.scope])
        private = self.browser.is_private or self.destination == 'private'
        history_ready = not private
        if history_ready:
            store = MainWindow._zen_aurora_library.history
            history_ready = store.prepare()
            if not history_ready and self._warming is not store:
                # Never drain a startup scan from a keystroke. Keep the web
                # action, live tabs and saved pages available in the meantime.
                self._warming = store
                store.loaded.connect(self._loaded, Qt.ConnectionType.SingleShotConnection)
        self.actions = []
        self._include_recent = False
        if self.scope == 'all':
            if not self.query:
                label = 'Open home page' if self.destination == 'here' else 'Open ' + self.destination_button.text().lower()
                self.actions.append(_Action('open', label))
            elif _address(self.query):
                self.actions.append(_Action('open', 'Open ' + self.query, 'Open '))
            else:
                prefix = f'Search {self._engine_name} for '
                self.actions.append(_Action('search', f'{prefix}“{self.query}”', prefix))
                if not private:
                    self._include_recent = history_ready
                    if edited and not self.query.startswith(':'):
                        self.online.request(self.query, self.engine)
        self.pages = []
        self._pending = self.catalog.pages(self.query, self.scope, use_history=history_ready, receive=self._publish)
        if self._pending is not None:
            if clear or not self.isVisible():
                # Scope, privacy and history changes must clear old rows now.
                self._populate()
            else:
                # Dispatch immediately, but don't collapse and expand the list
                # twice for work that completes within a single display frame.
                self._slow.start(16)

    def _publish(self, pages):
        self._pending = None
        self._slow.stop()
        self.pages = pages
        if self._include_recent:
            # Command history is Qt-owned. Don't scan it for superseded edits.
            for term in self.catalog.recent(self.query, self.engine, drain=False):
                self.actions.append(self._term('recent', term))
        self._populate(self._terms)
        for _ in range(abs(self._moves)):
            self._move(1 if self._moves > 0 else -1)
        if self._enter:
            self._accept(self.selected())

    def _term(self, kind, text):
        prefix = text[:len(self.query)] if text.casefold().startswith(self.query.casefold()) else ''
        return _Action(kind, text, prefix)

    def _suggested(self, terms):
        if self._pending is not None:
            if not self._moves and not self._enter:
                self._terms = terms
            return
        # Never retarget a pending click or move the result under the user's finger.
        if self.host._zen_aurora is not self or (terms and (
                self.results.currentIndex().row() != 0 or objects.qapp.mouseButtons()
                or self.results.verticalScrollBar().value())):
            return
        self._populate(terms)

    def _populate(self, terms=()):
        rows = self.actions.copy()
        if terms:
            seen = {self.query.casefold(), *(a.title.casefold() for a in self.actions)}
            for term in terms:
                if term.casefold() not in seen:
                    seen.add(term.casefold())
                    rows.append(self._term('suggestion', term))
                    if len(rows) == 5:
                        break
        if rows and self.pages:
            rows.append(_Action('heading', 'From your browser'))
        rows.extend(self.pages)
        if not rows:
            empty = 'No matches' if self.query else 'Nothing here yet'
            if self._pending is not None:
                empty = 'Searching…'
            if self.scope == 'history' and (self.browser.is_private or self.destination == 'private'):
                empty = 'History is unavailable in private windows'
            rows.append(_Action('empty', empty))
        self.model.replace(rows)
        self.fit()
        if self.results.verticalScrollBar().value():
            self.results.scrollToTop()
        if rows[0].kind != 'empty' and self.results.currentIndex().row() != 0:
            self.select(0)
        else:
            # The current index may survive a change from Search to Open.
            self.update_footer()

    def _move(self, delta):
        items = self.model.items
        index = self.results.currentIndex().row()
        if index < 0:
            return
        index = (index + delta) % len(items)
        if items[index].kind == 'heading':
            index = (index + delta) % len(items)
        self.select(index)

    def _click(self, index):
        if self._pending is not None:
            return
        item = self.model.items[index.row()]
        if item.kind in ('recent', 'suggestion') and self._fill:
            self.field.setText(item.title)
            self.refresh()
            return
        self._accept(item)

    def _accept(self, item):
        if item is None or item.kind in ('heading', 'empty'):
            return
        dispatch = self.host._command_dispatcher
        if item.kind == 'tab':
            target = objreg.window_registry.get(item.win_id)
            if (target is None or sip.isdeleted(item.tab) or item.tab.pending_removal or
                    (index := target.tabbed_browser.widget.indexOf(item.tab)) < 0):
                self.refresh()
                return
            self.dismiss()
            dispatch.tab_select(f'{item.win_id}/{index + 1}')
            return
        search = item.kind in ('search', 'suggestion', 'recent')
        if search:
            term = self.query if item.kind == 'search' else item.title
            # A completion is a literal search, even if it looks like a URL,
            # command separator, variable, quickmark or another engine token.
            try:
                target = urlutils.fuzzy_url(f'{self.engine} {term}', force_search=True)
            except urlutils.InvalidUrlError as exc:
                message.error(str(exc))
                return
            if (not self.browser.is_private and self.destination != 'private' and
                    not term.startswith('-') and not any(s in term for s in (';;', '{', '}', '\n', '\r'))):
                selector = '' if self.engine == 'DEFAULT' else self.engine + ' '
                self.host.status.cmd.history.append(f':open {_FLAGS[self.destination]}{selector}{term}')
        elif item.kind == 'open':
            target = self.query or None
        else:
            target = QUrl(item.url)
        self.dismiss()
        flags = {} if self.destination == 'here' else {self.destination: True}
        try:
            dispatch.openurl(target, **flags)
        except cmdutils.CommandError as exc:
            message.error(str(exc))

    def _key(self, event):
        key = event.key()
        mods = event.modifiers() & ~_MOD.KeypadModifier
        if self.scope_key(event):
            return True
        if event.text() == ':' and not self.field.text():
            self._filter('commands')
        elif key == _KEY.Key_Escape:
            self.dismiss()
        elif key in (_KEY.Key_Return, _KEY.Key_Enter):
            self._flush_edit()
            if not event.isAutoRepeat():
                if self._pending is None:
                    self._accept(self.selected())
                elif not self._moves and self.actions:
                    self._accept(self.actions[0])
                else:
                    self._enter = True
        elif key in (_KEY.Key_Tab, _KEY.Key_Backtab, _KEY.Key_Up, _KEY.Key_Down):
            step = -1 if key in (_KEY.Key_Backtab, _KEY.Key_Up) or mods & _MOD.ShiftModifier else 1
            if mods & _MOD.ControlModifier:
                scopes = tuple(self.filters)[:-1]  # cycle search sources, not modes
                self._filter(scopes[(scopes.index(self.scope) + step) % len(scopes)])
                return True
            self._flush_edit()
            if self._pending is not None:
                if not self._enter:
                    self._terms = ()
                    self._moves += step
            else:
                self._move(step)
        elif mods == _MOD.AltModifier and key == _KEY.Key_E:
            self._choose_engine()
        elif mods == _MOD.AltModifier and key == _KEY.Key_D:
            self._choose_destination()
        elif mods == _MOD.ControlModifier and key == _KEY.Key_L:
            self.field.selectAll()
        else:
            return False
        return True

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.host:
            if kind == QEvent.Type.Resize:
                self.fit()
            # Closing a Qt popup can deactivate its parent briefly, even after
            # aboutToHide. Only a real hide ends this window's editing session.
            elif kind == QEvent.Type.Hide:
                self.dismiss()
        elif kind == QEvent.Type.MouseButtonPress and watched is self.results.viewport():
            if self._pending is not None:
                return True
            self._fill = event.position().x() >= watched.width() - 55
        elif kind == QEvent.Type.KeyPress and watched is self.field:
            return self._key(event)
        elif kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            # Qutebrowser consumes QWindow keys before native child widgets.
            if watched is self.host.windowHandle() and not objects.qapp.activePopupWidget():
                objects.qapp.sendEvent(self.field, event)
                return True
        return False

    def mouseReleaseEvent(self, event):
        if not self.surface.geometry().contains(event.position().toPoint()):
            self.dismiss()


objects.commands.pop('aurora', None)


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def aurora(win_id, tab=False, edit=False, switch=False):
    """Open Aurora for web search, addresses or open tabs."""
    _open_search(win_id, 'tabs' if switch else 'all', tab=tab, edit=edit)


def _open_search(win_id, scope, *, tab=False, edit=False):
    window = objreg.window_registry[win_id]
    if previous := getattr(window, '_zen_aurora', None):
        previous.dismiss()
    manager = modeman.instance(win_id)
    if manager.mode == usertypes.KeyMode.command:
        manager.mode_leave()
    if manager.mode not in (usertypes.KeyMode.normal, usertypes.KeyMode.insert):
        raise cmdutils.CommandError('Leave the current mode before opening Aurora.')
    _Aurora(window, tab=tab, edit=edit, scope=scope)


def _retheme(window):
    panel = getattr(window, '_zen_aurora', None)
    if panel and panel is not getattr(window, '_zen_commands', None):
        panel.retheme()
        panel._show_engine(panel.engine)
        panel.fit()


MainWindow._zen_aurora_retheme = staticmethod(_retheme)
MainWindow._zen_aurora_search = staticmethod(_open_search)
for _window in tuple(objreg.window_registry.values()):
    _panel = getattr(_window, '_zen_aurora', None)
    if _panel and _panel is not getattr(_window, '_zen_commands', None):
        _panel.dismiss()
