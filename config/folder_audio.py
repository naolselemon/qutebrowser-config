"""Find and mute a window's live audio sources without selecting a tab."""
from functools import partial
from itertools import chain

from qutebrowser.api import cmdutils
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt.core import QEvent, QObject, QPoint
from qutebrowser.qt.gui import QAction, QWindow
from qutebrowser.qt.widgets import QMenu
from qutebrowser.utils import message, objreg, usertypes


class _Sound(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.browser = window.tabbed_browser
        self.tabs = self.browser.widget
        self.bar = self.tabs.tab_bar()
        self._connections = {}
        self._audible = {}  # Sounding tab -> current direct folder (None for loose/ordinary).
        self._muted = set()
        self._counts = {}  # Nonempty sounding subtrees, including folded ancestors.
        self.menu = None
        self._path = None
        self._actions = {}
        self.browser.new_tab.connect(self._watch)
        self.browser.shutting_down.connect(self.dispose)
        for tab in self.browser.widgets():
            self._watch(tab)

    def _watch(self, tab, _index=None):
        if tab.pending_removal or tab.backend != usertypes.Backend.QtWebEngine:
            return
        self._connections[tab] = (
            tab.audio.recently_audible_changed.connect(partial(self._sample, tab)),
            tab.audio.muted_changed.connect(lambda muted: self._sample(tab, muted=muted)),
            tab._widget.page().lifecycleStateChanged.connect(lambda _: self._sample(tab)),
            tab.title_changed.connect(self._retitle),
            tab.shutting_down.connect(self._closing),
        )
        self._sample(tab)

    def _sample(self, tab, recent=None, *, muted=None):
        sounding = False
        if tab.pending_removal or self.window._zen_tab_is_sleeping(tab):
            muted = False
        else:
            if muted is None:
                muted = tab.audio.is_muted()
            if not muted:
                sounding = tab.audio.is_recently_audible() if recent is None else recent
        self._update(tab, sounding, muted)

    def _update(self, tab, sounding, muted):
        was_sounding = tab in self._audible
        if sounding == was_sounding and muted == (tab in self._muted):
            return
        if muted:
            self._muted.add(tab)
        else:
            self._muted.discard(tab)
        if sounding:
            folder = self._folder(tab)
            self._audible[tab] = folder
            self._count(folder, 1)
        elif was_sounding:
            self._count(self._audible.pop(tab), -1)
        if self.menu is not None:
            self._refresh_menu()

    def _folder(self, tab):
        spaces = getattr(self.bar, '_zen_spaces', None)
        return spaces.name_of(tab) if spaces is not None else None

    def _count(self, path, delta):
        repaint = False
        while path:
            count = self._counts.get(path, 0) + delta
            if count:
                self._counts[path] = count
                repaint |= count == 1 and delta == 1
            else:
                del self._counts[path]
                repaint = True
            # Literal slashes in a label are encoded by the folder controller.
            path = path.rpartition('/')[0]
        if repaint:
            self.bar.update()

    def has_sound(self, path):
        return path in self._counts

    def sync_folders(self):
        # No scan of silent pages, even after a complete layout change.
        for tab, old in self._audible.items():
            new = self._folder(tab)
            if new != old:
                self._count(old, -1)
                self._audible[tab] = new
                self._count(new, 1)
        if self.menu is not None:
            self._refresh_menu()

    @staticmethod
    def _inside(folder, path):
        return path is None or (folder is not None and (folder == path or folder.startswith(path + '/')))

    def _closing(self):
        tab = self.sender()
        for connection in self._connections.pop(tab):
            QObject.disconnect(connection)
        self._update(tab, False, False)

    def _candidates(self, path):
        if path is None:
            return chain(self._audible, self._muted)
        return (tab for tab, folder in self._audible.items() if self._inside(folder, path))

    def _label(self, tab, index):
        # Use qute's cached page title, never the renderer, address, or favicon driver.
        title = ' '.join(self.tabs.page_title(index).split()) or f'Tab {index + 1}'
        verb = 'Unmute' if tab in self._muted else 'Mute'
        return f"{verb} · {title.replace('&', '&&')}"

    def _retitle(self, _title):
        tab = self.sender()
        action = self._actions.get(tab)
        if action is not None and (index := self.tabs.indexOf(tab)) >= 0:
            action.setText(self._label(tab, index))

    def _refresh_menu(self):
        menu = self.menu
        ordered = sorted((index, tab) for tab in self._candidates(self._path)
                         if not tab.pending_removal and (index := self.tabs.indexOf(tab)) >= 0)
        if not ordered:
            menu.close()
            return
        active = menu.activeAction()
        actions = {}
        for index, tab in ordered:
            action = self._actions.pop(tab, None)
            if action is None:
                action = QAction(menu)
                action.setData(tab.tab_id)
                action._tab = tab  # Resolve the real page, not a reusable native index.
            action._muted = tab in self._muted
            action.setText(self._label(tab, index))
            actions[tab] = action
        for stale in self._actions.values():
            menu.removeAction(stale)
            stale.setEnabled(False)
            stale.deleteLater()
        self._actions = actions
        if menu.actions() != list(actions.values()):
            for action in menu.actions():
                menu.removeAction(action)
            menu.addActions(list(actions.values()))
        if active is not None and active in actions.values():
            menu.setActiveAction(active)
        else:
            menu.setActiveAction(next(iter(actions.values())))

    def _activate(self, path, action):
        # QMenu hides before it emits triggered. Check the live identity, scope,
        # and advertised operation; a closed or refiled row must never mute a neighbor.
        tab = action._tab
        if (tab not in self._connections or tab.pending_removal or self.tabs.indexOf(tab) < 0
                or self.window._zen_tab_is_sleeping(tab) or not self._inside(self._folder(tab), path)):
            return
        if action._muted:
            if path is None and tab in self._muted:
                tab.audio.set_muted(False, override=True)
        elif tab in self._audible:
            tab.audio.set_muted(True, override=True)

    def open_menu(self, path=None, global_pos=None):
        if self.menu is not None:
            self.menu.close()
        if not (self._audible or self._muted) or (path is not None and not self.has_sound(path)):
            if path is None:
                self.window._messageview.show_message(message.MessageInfo(
                    usertypes.MessageLevel.info, 'No sounding or muted tabs in this window.'))
            return
        menu = self.menu = QMenu(self.window)
        self._path = path
        menu.setObjectName('zen-sound-menu')
        menu.setAccessibleName('Sounding tabs')
        p = MainWindow._zen_theme_palette
        menu.setStyleSheet(f'''
            QMenu {{ background: {p['lighter_background']}; color: {p['foreground']};
                border: 1px solid {p['muted']}; padding: 4px; }}
            QMenu::item {{ padding: 5px 12px; border-radius: 3px; }}
            QMenu::item:selected {{ background: {p['selection']}; color: {p['foreground']}; }}
        ''')
        menu.triggered.connect(partial(self._activate, path))
        menu.aboutToHide.connect(self._hidden)
        self._refresh_menu()
        if global_pos is None:
            global_pos = self.tabs.mapToGlobal(QPoint(12, 12))
        objects.qapp.installEventFilter(self)
        menu.popup(global_pos)

    def eventFilter(self, watched, event):
        # Qute consumes QWindow keys before Qt dispatches them to widgets.
        # Give the active popup its ordinary native navigation and dismissal.
        if (isinstance(watched, QWindow) and self.menu is not None
                and objects.qapp.activePopupWidget() is self.menu
                and watched in (self.menu.windowHandle(), self.window.windowHandle())
                and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress, QEvent.Type.KeyRelease)):
            objects.qapp.sendEvent(self.menu, event)
            return True
        return False

    def _hidden(self):
        objects.qapp.removeEventFilter(self)
        self.menu.deleteLater()
        self.menu = None
        self._path = None
        self._actions.clear()

    def dispose(self):
        if self.menu is not None:
            self.menu.close()
        self.browser.new_tab.disconnect(self._watch)
        self.browser.shutting_down.disconnect(self.dispose)
        for connections in self._connections.values():
            for connection in connections:
                QObject.disconnect(connection)
        self._connections.clear()
        self._audible.clear()
        self._muted.clear()
        self._counts.clear()
        self.bar._zen_sound = self.window._zen_sound = None
        self.bar.update()
        self.deleteLater()


def _install(window):
    old = getattr(window, '_zen_sound', None)
    if isinstance(old, _Sound):
        return
    if old is not None:
        old.dispose()
    control = _Sound(window)
    control.bar._zen_sound = window._zen_sound = control


objects.commands.pop('sounding-tabs', None)


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def sounding_tabs(win_id):
    """Mute a sounding tab or unmute a muted tab without switching pages."""
    objreg.window_registry[win_id]._zen_sound.open_menu()


MainWindow._zen_sound_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
