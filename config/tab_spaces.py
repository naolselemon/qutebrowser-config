"""Window-local folders of native pinned tabs; folder headings are not tabs."""

import re
from collections import defaultdict
from itertools import chain
from weakref import WeakKeyDictionary

from qutebrowser.api import cmdutils
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt import sip
from qutebrowser.qt.core import QEvent, QObject, QTimer
from qutebrowser.utils import message, objreg


def _valid_name(name):
    return isinstance(name, str) and bool(name.strip()) and name.isprintable()


def _encode_label(label):
    return label.replace('%', '%25').replace('/', '%2F')


def _command_path(text):
    if not _valid_name(text):
        raise cmdutils.CommandError('Use a nonempty, single-line space path.')
    segments = [part.strip() for part in text.split('/')]
    if not all(segments):
        raise cmdutils.CommandError('Empty space path segment. Use Parent/Child.')
    if re.search(r'%(?!25|2[Ff])', text):
        raise cmdutils.CommandError('Use %2F for a literal slash and %25 for a literal percent.')
    return '/'.join(segments).replace('%2f', '%2F')


class _Spaces(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.browser = window.tabbed_browser
        self.tabs = self.browser.widget
        self.bar = self.tabs.tab_bar()
        self.names = {}  # Canonical path -> own collapsed flag, in shelf preorder.
        self.previewed = ()  # Spring-open headings, outermost first; never serialized.
        self._folded = set()  # Effective fold flags, indexed with visible_owner.
        self._parents = {}  # Path -> parent or None, in creation order.
        self.heading_info = {}  # Path -> (literal leaf label, depth).
        self.visible_owner = {}  # Path -> its visible heading, even inside a folded branch.
        self.counts = {}  # Path -> all pins in its subtree (including hidden split mates).
        self.peek_rows = {}  # Closed heading -> first four native indices, including split mates.
        self.members = WeakKeyDictionary()
        self.changing = False
        self.first = self.last = -1
        self.pin_total = 0
        self.loose_total = 0
        self.loose_rows = 0
        self.visible_indices = ()  # Includes zero-height folded bands, but not hidden split mates.
        self.folded_rows = set()
        self.grid = {}  # Native index -> the (at most three) members sharing its visual row.
        self.paint_rows = []  # (Shared grid row, first visible pin ordinal), in native order.
        self.columns = self._columns()
        self.before = {}
        self.header_anchors = ()
        self.heading_slots = {}  # Visible path -> (native anchor or trailing strip, slot).
        self.after = ()
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.timeout.connect(self.regroup)
        self.browser.new_tab.connect(self.schedule_layout)
        self.bar.currentChanged.connect(self._selection_changed)
        self.bar._zen_spaces = self
        self.bar.installEventFilter(self)

    def _columns(self):
        return max(1, min(3, (self.bar.width() - 22) // 42))

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize and self._columns() != self.columns:
            self._layout_timer.start(0)
        return False

    def _selection_changed(self, _index):
        if self.pin_total:
            self.bar.update()  # Selection may belong to another cell or a folded heading.

    def schedule_layout(self, *_):
        if not self._layout_timer.isActive():
            self._layout_timer.start(0)

    def _ensure_path(self, path):
        """Insert the missing suffix, parent first, without recursion."""
        missing = []
        while path and path not in self.names:
            parent, _, leaf = path.rpartition('/')
            missing.append((path, parent or None, leaf))
            path = parent
        for path, parent, leaf in reversed(missing):
            self.names[path] = False
            self._parents[path] = parent
            label = leaf.replace('%2F', '/').replace('%25', '%')
            self.heading_info[path] = (label, 0 if parent is None else self.heading_info[parent][1] + 1)

    def _index_tree(self):
        # Only topology edits need to walk the child lists. Siblings retain insertion order.
        children = defaultdict(list)
        for path, parent in self._parents.items():
            children[parent].append(path)
        stack = list(reversed(children.get(None, ())))
        preorder = {}
        while stack:
            path = stack.pop()
            preorder[path] = self.names[path]
            stack.extend(reversed(children.get(path, ())))
        self.names = preorder
        self._index_folds()

    def _index_folds(self):
        self._folded = {path for path, closed in self.names.items() if closed}
        self._folded.difference_update(self.previewed)
        owners = {}
        for path in self.names:
            above = owners.get(self._parents[path])
            owners[path] = above if self.is_folded(above) else path
        self.visible_owner = owners

    def is_folded(self, name):
        return name in self._folded

    def preview_folders(self, paths):
        """Override durable folds for the drag only. Repeated hits cost no layout."""
        if paths == self.previewed:
            return
        paths = tuple(path for path in paths if self.names.get(path))
        if paths != self.previewed:
            self._remember_place()
            self.previewed = paths
            self._index_folds()
            self.refresh_layout()
            self.bar.update()  # An empty heading's arrow changes without a size change.

    def refresh_layout(self):
        """Index only real, visible rail rows. A split counts both its live tabs."""
        if self.browser.is_shutting_down:
            return
        counts = dict.fromkeys(self.names, 0)
        folded = set()
        peek_rows = {}
        heads = {}
        columns = self._columns()
        grid, row = {}, []
        paint_rows = []
        group = None
        visible_indices = []
        loose_rows = 0
        first = last = -1
        total = loose = 0
        visible_pins = 0
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if tab is None:
                continue
            visible = self.bar.isTabVisible(i)
            if visible:
                visible_indices.append(i)
            if not tab.data.pinned:
                continue
            total += 1
            name = self.members.get(tab)
            if name is None:
                loose += 1
            else:
                counts[name] += 1
                owner = self.visible_owner[name]
                if self.is_folded(owner):
                    if visible:
                        folded.add(i)
                    rows = peek_rows.get(owner)
                    if rows is None:
                        peek_rows[owner] = [i]
                    elif len(rows) < 4:
                        rows.append(i)
                if visible:
                    heads.setdefault(owner, i)  # First direct pin or first pin hidden by this fold.
            if visible:
                visible_pins += 1
                if i not in folded:
                    if group != name or len(row) == columns:
                        row = []
                    group = name
                    if not row:
                        paint_rows.append((row, visible_pins))
                        if name is None:
                            loose_rows += 1
                    row.append(i)
                    grid[i] = row
                if first < 0:
                    first = i
                last = i

        for name in reversed(self.names):
            parent = self._parents[name]
            if parent is not None:
                counts[parent] += counts[name]
        self.counts = counts
        self.peek_rows = peek_rows
        before = {}
        pending = []
        for name, count in counts.items():
            if self.visible_owner[name] != name:
                continue
            pending.append((name, count))
            if name in heads:
                before[heads[name]] = tuple(pending)
                pending.clear()
        if first < 0 and self.names and visible_indices:
            # No pins yet: reserve a shelf above (not instead of) the first tab.
            first = last = visible_indices[0]
            before[first] = tuple(pending)
            pending.clear()
        self.visible_indices = tuple(visible_indices)
        self.loose_rows = loose_rows
        layout = (first, last, total, loose, before, tuple(pending), folded, grid, columns)
        if layout != (self.first, self.last, self.pin_total, self.loose_total, self.before,
                      self.after, self.folded_rows, self.grid, self.columns):
            (self.first, self.last, self.pin_total, self.loose_total, self.before, self.after,
             self.folded_rows, self.grid, self.columns) = layout
            self.paint_rows = paint_rows
            self.header_anchors = tuple(sorted(before))
            self.heading_slots = {name: (index, slot) for index, entries in chain(before.items(), ((None, self.after),))
                                  for slot, (name, _) in enumerate(entries)}
            self.bar.refresh()
            self.bar.update()
        viewport = getattr(self.bar, '_zen_rail_viewport', None)
        if viewport is not None:
            viewport.refresh_layout()
        peek = getattr(self.bar, '_zen_tab_peek', None)
        if peek is not None:
            peek.folder_changed()

    def name_of(self, tab):
        return self.members.get(tab) if tab.data.pinned else None

    def pin_changed(self, tab):
        if not tab.data.pinned:
            self.members.pop(tab, None)
        if not self.changing:
            self._layout_timer.start(0)

    def regroup(self, pages=(), neighbor=None, after=False):
        """Loose pins first, then each folder's direct pins in tree preorder."""
        if self.changing or self.browser.is_shutting_down:
            return False
        moved = False
        if self.names or pages:
            groups = defaultdict(list)
            for tab in self.browser.widgets():
                if tab.data.pinned and tab not in pages:
                    groups[self.members.get(tab)].append(tab)
            if pages:
                name = self.members.get(pages[0])
                group = groups[name]
                slot = len(group) if neighbor is None else group.index(neighbor) + after
                group[slot:slot] = pages
                # Move the source, not every intervening pin. The ordinary regroup
                # below still repairs unrelated pending native pin/order changes.
                start = slot
                for path in chain((None,), self.names):
                    if path == name:
                        break
                    start += len(groups.get(path, ()))
                offsets = range(len(pages))
                if self.tabs.indexOf(pages[0]) < start:
                    offsets = reversed(offsets)
                for offset in offsets:
                    index = self.tabs.indexOf(pages[offset])
                    if index != start + offset:
                        self.bar.moveTab(index, start + offset)
                        moved = True
            dest = 0
            for name in chain((None,), self.names):
                for tab in groups.get(name, ()):
                    if self.tabs.widget(dest) is not tab:
                        self.bar.moveTab(self.tabs.indexOf(tab), dest)
                        moved = True
                    dest += 1
        self.refresh_layout()
        return moved

    def _changed(self):
        # Same throttled, private-window-aware save as native session edits.
        from qutebrowser.misc import sessions
        if sessions.session_manager is not None and not self.window.is_private:
            sessions.session_manager.save_autosave()
        self.bar.on_current_changed()  # Reveal the rail briefly in compact mode.

    def _name(self, text, *, new=False):
        name = _command_path(text)
        if new and name in self.names:
            raise cmdutils.CommandError(f'Space “{name}” already exists.')
        if not new and name not in self.names:
            raise cmdutils.CommandError(f'No space named “{name}”. Use :space-list or :space-create.')
        return name

    def _remember_place(self):
        view = getattr(self.bar, '_zen_rail_viewport', None)
        if view is not None:
            view.remember_folder_place()

    def create(self, text):
        name = self._name(text, new=True)
        self._remember_place()
        self._ensure_path(name)
        self._index_tree()
        self.refresh_layout()
        self._changed()
        message.info(f'Created “{name}”. Use :space-add {name} to file a tab.')

    def toggle(self, text):
        name = self._name(text)
        self._remember_place()
        self.previewed = ()
        self.names[name] = not self.names[name]
        self._index_folds()
        self.refresh_layout()
        self.bar.update()  # Empty folders also have a disclosure indicator.
        self._changed()

    def delete(self, text):
        name = self._name(text)
        if name in self._parents.values():
            raise cmdutils.CommandError(f'Space “{name}” has subfolders. Delete its subfolders first.')
        self._remember_place()
        self.previewed = ()
        parent = self._parents.pop(name)
        del self.names[name]
        del self.heading_info[name]
        for tab in self.browser.widgets():
            if self.members.get(tab) == name:
                if parent is None:
                    del self.members[tab]
                else:
                    self.members[tab] = parent
        self._index_tree()
        self.regroup()
        self._changed()
        message.info(f'Deleted “{name}”. Its tabs are still pinned.')

    def file_current(self, text):
        name = None if text is None else self._name(text)
        current = self.tabs.currentWidget()
        if current is None:
            raise cmdutils.CommandError('No current tab.')
        old = self.name_of(current)
        if old == name:
            if name is None:
                raise cmdutils.CommandError('The current tab is not in a space.')
            message.info(f'Already in “{name}”.')
            return
        self._remember_place()
        self._file(self._pages(current), name)
        self._changed()
        message.info(f'Filed in “{name}”.' if name is not None else 'Removed from space; still pinned.')

    def _pages(self, tab):
        splits = getattr(self.window, '_zen_splits', None)
        other = splits.partner(tab) if splits is not None else None
        return (tab,) if other is None else sorted((tab, other), key=self.tabs.indexOf)

    def _file(self, pages, name, neighbor=None, after=False):
        self.changing = True
        try:
            for tab in pages:
                if name is None:
                    self.members.pop(tab, None)
                else:
                    if not tab.data.pinned:
                        tab.set_pinned(True)
                    self.members[tab] = name
        finally:
            self.changing = False
        return self.regroup(pages, neighbor, after)

    def _live_pin(self, tab):
        return (tab is not None and not sip.isdeleted(tab) and not tab.pending_removal
                and tab.data.pinned and self.tabs.indexOf(tab) >= 0)

    def drop_pin(self, tab, path, neighbor=None, after=False):
        """Drop a native pin or split at a visible, open destination without selecting it."""
        if (not self._live_pin(tab)
                or (path is not None and (self.visible_owner.get(path) != path or self.is_folded(path)))
                or (neighbor is not None and (not self._live_pin(neighbor) or self.name_of(neighbor) != path))):
            self.preview_folders(())
            return False
        pages = self._pages(tab)
        if neighbor in pages:
            self.preview_folders(())
            return False
        if neighbor is not None:
            neighbor = self._pages(neighbor)[-1 if after else 0]

        self._remember_place()
        changed = self.name_of(tab) != path
        if self.previewed:
            ancestor = path
            while ancestor is not None:
                if self.names[ancestor]:  # Valid open destination: only a preview could have opened it.
                    self.names[ancestor] = False
                    changed = True
                ancestor = self._parents[ancestor]
            self.previewed = ()
            self._index_folds()
            self.bar.update()
        if self._file(pages, path, neighbor, after) or changed:
            self._changed()
            return True
        return False

    def snapshot(self, tabs):
        if not self.names:
            return None
        records = {}
        for name, collapsed in self.names.items():
            parent = self._parents[name]
            label = self.heading_info[name][0]
            if parent is None:
                record = {'name': label, 'tabs': []}  # Legacy root names are literal, even with '/'.
            else:
                above = records[parent]
                labels = above['path'] if 'path' in above else (above['name'],)
                record = {'path': [*labels, label], 'tabs': []}
            records[name] = record
            if collapsed:
                record['collapsed'] = True
        for i, tab in enumerate(tabs):
            name = self.name_of(tab)
            if name is not None:
                records[name]['tabs'].append(i)
        return list(records.values())

    def restore(self, data, tabs):
        self.previewed = ()
        self.names.clear()
        self._parents.clear()
        self.heading_info.clear()
        self.members.clear()
        if isinstance(data, list):
            defined = set()  # An implicit parent may have its own record later.
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                indices = entry.get('tabs')
                if not isinstance(indices, list):
                    continue
                if 'path' in entry:
                    labels = entry['path']
                    if 'name' in entry or not isinstance(labels, list) or len(labels) < 2:
                        continue
                else:
                    labels = (entry.get('name'),)
                if not all(_valid_name(s) and s == s.strip() for s in labels):
                    continue
                name = '/'.join(map(_encode_label, labels))
                if name in defined:
                    continue
                defined.add(name)
                self._ensure_path(name)
                self.names[name] = entry.get('collapsed') is True
                for i in indices:
                    if type(i) is int and 0 <= i < len(tabs) and tabs[i].data.pinned:
                        self.members.setdefault(tabs[i], name)
        self._index_tree()
        self.regroup()
        self.bar.update()  # Restoring an empty folder's fold flag need not change its height.


def _install(window):
    old = getattr(window, '_zen_spaces', None)
    if isinstance(old, _Spaces):
        return
    if old is not None:
        tabs = old.browser.widgets()
        data = old.snapshot(tabs)
        old.browser.new_tab.disconnect(old.schedule_layout)
        if hasattr(old, '_selection_changed'):
            old.bar.currentChanged.disconnect(old._selection_changed)
        old.bar.removeEventFilter(old)
        old._layout_timer.stop()
        old.deleteLater()
    window._zen_spaces = _Spaces(window)
    if old is not None:
        window._zen_spaces.restore(data, tabs)
    else:
        window._zen_spaces.refresh_layout()


def _at(win_id):
    return objreg.get('main-window', scope='window', window=win_id)._zen_spaces


def _space_names(*, info):
    from qutebrowser.completion.models import completionmodel, listcategory
    model = completionmodel.CompletionModel()
    names = _at(info.win_id).names
    model.add_category(listcategory.ListCategory('Pinned spaces', ((name,) for name in names)))
    return model


for _name in ('space-create', 'space-add', 'space-remove', 'space-delete', 'space-list', 'space-toggle'):
    objects.commands.pop(_name, None)


@cmdutils.register(maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('name', completion=_space_names)
def space_create(win_id, name: str):
    """Create a pinned folder path, including missing parents."""
    _at(win_id).create(name)


@cmdutils.register(maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('name', completion=_space_names)
def space_add(win_id, name: str):
    """Pin the current tab (or split pair) and file it in a named space."""
    _at(win_id).file_current(name)


@cmdutils.register(maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('name', completion=_space_names)
def space_toggle(win_id, name: str):
    """Collapse or expand a folder without switching pages."""
    _at(win_id).toggle(name)


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_remove(win_id):
    """Take the current tab or split out of its folder, keeping it pinned."""
    _at(win_id).file_current(None)


@cmdutils.register(maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('name', completion=_space_names)
def space_delete(win_id, name: str):
    """Delete a leaf folder, moving its pins to the parent or loose shelf."""
    _at(win_id).delete(name)


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_list(win_id):
    """List folder paths and their pin counts, including subfolders."""
    spaces = _at(win_id)
    if spaces._layout_timer.isActive():
        spaces.refresh_layout()  # Native close/pin and :space-list may share a command chain.
    message.info('\n'.join(f'{path} · {count}' for path, count in spaces.counts.items()) or
                 'No spaces in this window. Use :space-create Parent/Child.')


MainWindow._zen_spaces_install = staticmethod(_install)
for _window in tuple(objreg.window_registry.values()):
    _install(_window)
