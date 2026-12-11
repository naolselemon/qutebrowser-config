"""Mark native tabs in one window; only a nonempty selection installs UI or key handling."""
import re

from qutebrowser.api import cmdutils
from qutebrowser.commands.runners import CommandRunner
from qutebrowser.keyinput import modeman
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt import sip
from qutebrowser.qt.core import QEvent, QObject, Qt
from qutebrowser.qt.widgets import QBoxLayout, QFrame, QLabel, QTabWidget, QToolButton
from qutebrowser.utils import message, objreg, usertypes


_EMPTY = 'No tabs marked. Ctrl-click a tab or use :space-mark (for example, :space-mark 2-5,8).'


class _Strip(QFrame):
    def __init__(self, batch):
        spaces = batch.parent()
        super().__init__(spaces.tabs)  # Sibling of the page stack, never a layout item.
        self.batch = batch
        self.spaces = spaces
        self.manager = modeman.instance(spaces.window.win_id)
        self.setObjectName('zen-batch-strip')
        self.setAccessibleName('Batch filing')
        self.count = QLabel(self)
        self.row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self.row.setContentsMargins(9, 4, 4, 4)
        self.row.setSpacing(4)
        self.row.addWidget(self.count)
        self._button('Pin && file…', 'Pin & file…', 'Choose a folder (,fb)', 'space-file-picker').setObjectName('zen-batch-file')
        self._button('Remove from Space', 'Remove from Space', 'Move folder pins to the loose shelf (,fl)', 'space-unfile')
        self._button('Unpin', 'Unpin', 'Move marked pins to ordinary tabs (,fu)', 'space-unpin')
        self._button('Clear', 'Clear marked tabs', 'Clear marked tabs (Esc)', 'space-clear')
        self.refresh_theme()

    def _button(self, label, name, tip, command):
        button = QToolButton(self)
        button.setText(label)
        button.setAccessibleName(name)
        button.setToolTip(tip)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # Mouse gestures don't redirect keyboard input.
        button.clicked.connect(lambda: CommandRunner(self.spaces.window.win_id).run_safely(command))
        self.row.addWidget(button)
        return button

    def retire(self):
        objects.qapp.removeEventFilter(self)
        for button in self.findChildren(QToolButton):
            button.clicked.disconnect()
        self.hide()
        self.deleteLater()

    def refresh_theme(self):
        p = MainWindow._zen_theme_palette
        self.setStyleSheet(f'''
            QFrame#zen-batch-strip {{ background: {p['lighter_background']};
                border: 1px solid {p['muted']}; border-radius: 8px; }}
            QLabel {{ background: transparent; color: {p['foreground']}; padding-right: 4px; }}
            QToolButton {{ color: {p['foreground']}; background: transparent;
                border: 1px solid transparent; border-radius: 4px; padding: 4px 7px; }}
            QToolButton#zen-batch-file {{ color: {p['accent']}; border-color: {p['accent']}; }}
            QToolButton:hover, QToolButton:pressed {{ background: {p['selection']}; }}
            QToolButton:focus {{ border-color: {p['foreground']}; }}
        ''')

    def set_count(self, count):
        self.count.setText(f'{count} marked')
        self.count.setAccessibleName(f'{count} marked tab' + ('s' if count != 1 else ''))
        self.position_strip()

    def position_strip(self):
        tabs, bar = self.spaces.tabs, self.spaces.bar
        area = tabs.rect()
        side = tabs.tabPosition()
        if side in (QTabWidget.TabPosition.West, QTabWidget.TabPosition.East):
            # Keep the target stationary as a switching rail glides away from
            # the pointer. Its final footprint is reserved even mid-animation.
            if bar.isVisible() or getattr(tabs, '_zen_overlay_rail', False):
                width = bar.width() or bar.tabSizeHint(bar.currentIndex()).width()
                if side == QTabWidget.TabPosition.West:
                    area.setLeft(width)
                else:
                    area.setRight(area.right() - width)
        elif bar.isVisible():
            if side == QTabWidget.TabPosition.North:
                area.setTop(bar.geometry().bottom() + 1)
            else:
                area.setBottom(bar.geometry().top() - 1)
        margin = 10
        margins = self.row.contentsMargins()
        width = (sum(self.row.itemAt(i).sizeHint().width() for i in range(self.row.count()))
                 + self.row.spacing() * (self.row.count() - 1) + margins.left() + margins.right() + 2 * self.frameWidth())
        self.row.setDirection(QBoxLayout.Direction.TopToBottom if width > area.width() - margin * 2
                              else QBoxLayout.Direction.LeftToRight)
        self.adjustSize()
        x = (area.right() - self.width() + 1 - margin if side == QTabWidget.TabPosition.East
             else area.left() + margin)
        # Keep the controls clear of Undo and guidance at the top of the page.
        self.move(x, max(area.top(), area.bottom() + 1 - self.height() - margin))

    def eventFilter(self, watched, event):
        kind = event.type()
        spaces = self.spaces
        if kind in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.LayoutRequest):
            if watched is spaces.bar or watched is spaces.tabs:
                self.position_strip()
        elif kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            if (watched is spaces.window.windowHandle() and self.manager.mode == usertypes.KeyMode.normal
                    and event.key() == Qt.Key.Key_Escape and event.modifiers() == Qt.KeyboardModifier.NoModifier
                    and getattr(getattr(spaces.window, '_zen_glance', None), 'page', None) is None):
                event.accept()
                if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
                    self.manager.clear_keychain()
                    self.batch.clear()
                return True
        return False


class _Batch(QObject):
    def __init__(self, spaces):
        super().__init__(spaces)
        self._marks = {}  # Tab -> the mate (or None) the user actually chose.
        self._anchor = None  # Last single selection, which can have been toggled off.
        self.strip = None

    def is_marked(self, tab):
        return tab in self._marks

    def _eligible(self, tab):
        if tab is None or sip.isdeleted(tab) or tab.pending_removal:
            return False
        spaces = self.parent()
        return (index := spaces.tabs.indexOf(tab)) >= 0 and not spaces.outside_focus(index)

    @property
    def anchor(self):
        if self._anchor is not None and not self._eligible(self._anchor):
            self._anchor = None
        return self._anchor

    def _changed(self):
        spaces = self.parent()
        if self._marks:
            if self.strip is None:
                self.strip = _Strip(self)
                self.strip.set_count(len(self._marks))
                self.strip.show()
                objects.qapp.installEventFilter(self.strip)
            else:
                self.strip.set_count(len(self._marks))
        elif self.strip is not None:
            self._anchor = None
            self.strip.retire()
            self.strip = None
        spaces.bar.update()

    def _mate(self, tab):
        if not self._eligible(tab):
            raise cmdutils.CommandError('Choose a live tab in this window’s current folder view.')
        splits = getattr(self.parent().window, '_zen_splits', None)
        other = splits.group_partner(tab) if splits is not None else None
        if other is not None and not self._eligible(other):
            raise cmdutils.CommandError('This split is not available in the current folder view.')
        return other

    def _add(self, tab, other):
        self._marks[tab] = other
        tab.shutting_down.connect(self._closing)

    def toggle(self, tab):
        other = self._mate(tab)
        self._anchor = tab
        if tab in self._marks:
            self._remove_group(tab)
        else:
            self._add(tab, other)
            if other is not None:
                self._add(other, tab)
        self._changed()

    def mark_many(self, tabs):
        # Validate the whole request (including any late parser error) before
        # installing a single signal handler or changing the visible marks.
        pending = {}
        for tab in tabs:
            if tab not in pending:
                other = self._mate(tab)
                if tab not in self._marks:
                    pending[tab] = other
                    if other is not None:
                        pending[other] = tab
        if pending:
            for tab, other in pending.items():
                self._add(tab, other)
            self._changed()

    def _remove(self, tab):
        del self._marks[tab]
        if not sip.isdeleted(tab):
            tab.shutting_down.disconnect(self._closing)

    def _remove_group(self, tab):
        other = self._marks[tab]
        self._remove(tab)
        if other is not None:
            self._remove(other)

    def _closing(self):
        self._remove_group(self.sender())
        self._changed()

    def sync(self):
        if not self._marks:
            return
        if self._anchor is not None and not self._eligible(self._anchor):
            self._anchor = None
        splits = getattr(self.parent().window, '_zen_splits', None)
        # If a tab now moves with a different partner, its mark no longer
        # represents the user's selection. Visual-only splits don't change it.
        stale = [tab for tab, other in self._marks.items() if not self._eligible(tab)
                 or (splits.group_partner(tab) if splits is not None else None) is not other]
        if stale:
            for tab in stale:
                if tab in self._marks:
                    self._remove_group(tab)
            self._changed()

    def clear(self):
        if self._marks:
            for tab in self._marks:
                if not sip.isdeleted(tab):
                    tab.shutting_down.disconnect(self._closing)
            self._marks.clear()
            self._changed()

    def require_marks(self):
        self.sync()
        if not self._marks:
            raise cmdutils.CommandError(_EMPTY)

    def file_in(self, name):
        spaces = self.parent()
        if not hasattr(spaces, 'file_batch'):
            raise cmdutils.CommandError('Reload the folder configuration with :config-source to file marked tabs.')
        if not spaces.file_batch(self._marks, name):
            spaces.window._messageview.show_message(message.MessageInfo(
                usertypes.MessageLevel.info, 'The marked tabs are already in this folder.'))
        self.clear()

    def move_pins(self, move, no_change):
        if move(self._marks):
            self.clear()
        else:
            self.parent().window._messageview.show_message(message.MessageInfo(usertypes.MessageLevel.info, no_change))

    def dispose(self):
        self.clear()
        spaces = self.parent()
        spaces._zen_batch = spaces.bar._zen_batch = None
        self.deleteLater()


def _batch_for(spaces):
    batch = getattr(spaces, '_zen_batch', None)
    if batch is None:
        batch = spaces._zen_batch = spaces.bar._zen_batch = _Batch(spaces)
    return batch


def _at(win_id):
    return objreg.window_registry[win_id]._zen_spaces


def _marked_batch(spaces):
    batch = getattr(spaces, '_zen_batch', None)
    if batch is None:
        raise cmdutils.CommandError(_EMPTY)
    batch.require_marks()
    return batch


def _folder_names(*, info):
    from qutebrowser.completion.models import completionmodel, listcategory
    model = completionmodel.CompletionModel()
    model.add_category(listcategory.ListCategory('File in folder', ((name,) for name in _at(info.win_id).names)))
    return model


for _name in ('space-mark', 'space-clear', 'space-file', 'space-file-picker', 'space-unfile', 'space-unpin'):
    objects.commands.pop(_name, None)


def _indices(text, count):
    for part in text.split(','):
        match = re.fullmatch(r'([0-9]+)(?:\s*-\s*([0-9]+))?', part.strip())
        if not match:
            raise cmdutils.CommandError('Use tab numbers or inclusive ranges, for example :space-mark 2-5,8.')
        try:
            first = int(match[1])
            last = first if match[2] is None else int(match[2])
        except ValueError:  # Python limits the number of digits converted at once.
            raise cmdutils.CommandError(f'Tab numbers must be between 1 and {count}.') from None
        if not 1 <= first <= last <= count:
            raise cmdutils.CommandError(f'Choose an ascending range of tab numbers between 1 and {count}.')
        yield from range(first - 1, last)


@cmdutils.register(maxsplit=0)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_mark(win_id, index: str = None):
    """Toggle one native tab (default: current), or add a list/range such as 2-5,8."""
    spaces = _at(win_id)
    batch = _batch_for(spaces)
    if index is None:
        batch.toggle(spaces.tabs.currentWidget())
    else:
        selected = (spaces.tabs.widget(i) for i in _indices(index, spaces.tabs.count()))
        if ',' in index or '-' in index:
            batch.mark_many(selected)
        else:
            batch.toggle(next(selected))


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_clear(win_id):
    """Clear this window's tab marks without changing the current page."""
    batch = getattr(_at(win_id), '_zen_batch', None)
    if batch is not None:
        batch.clear()


@cmdutils.register(maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('path', completion=_folder_names)
def space_file(win_id, path: str):
    """Pin and file this window's marked tabs in an existing folder path."""
    _marked_batch(_at(win_id)).file_in(path)


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_file_picker(win_id):
    """Choose a destination folder for the marked tabs in this window."""
    spaces = _at(win_id)
    _marked_batch(spaces)
    if not spaces.names:
        raise cmdutils.CommandError('No folders in this window. Create one with :space-create PATH first.')
    spaces.window.status.cmd.cmd_set_text(':space-file ')


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_unfile(win_id):
    """Remove marked folder pins from their spaces, keeping them on the loose shelf."""
    spaces = _at(win_id)
    _marked_batch(spaces).move_pins(spaces.unfile_batch, 'No marked tabs are in a space. Marks kept.')


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_unpin(win_id):
    """Unpin marked tabs in this window without closing them."""
    spaces = _at(win_id)
    _marked_batch(spaces).move_pins(spaces.unpin_batch, 'No marked tabs are pinned. Marks kept.')


def _retheme(window):
    batch = getattr(window.tabbed_browser.widget.tab_bar(), '_zen_batch', None)
    if batch is not None and batch.strip is not None:
        batch.strip.refresh_theme()


MainWindow._zen_batch_for = staticmethod(_batch_for)
MainWindow._zen_batch_retheme = staticmethod(_retheme)
for _window in tuple(objreg.window_registry.values()):
    _old = getattr(_window.tabbed_browser.widget.tab_bar(), '_zen_batch', None)
    if _old is not None:
        _old.dispose()
