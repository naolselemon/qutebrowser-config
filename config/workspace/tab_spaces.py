"""Window-local folders of native pinned tabs; folder headings are not tabs."""

import re
from collections import defaultdict, namedtuple
from dataclasses import dataclass
from itertools import chain, islice
from weakref import WeakKeyDictionary, ref

from qutebrowser.api import cmdutils
from qutebrowser.keyinput import modeman
from qutebrowser.mainwindow.mainwindow import MainWindow
from qutebrowser.misc import objects
from qutebrowser.qt import sip
from qutebrowser.qt.core import QEvent, QObject, QTimer, Qt
from qutebrowser.utils import message, objreg, usertypes


# Keep the inverse slot, folds opened by this drop, and any row layout it replaced.
_Filing = namedtuple('_Filing', 'pages origin destination previous following ordinal opened temporary old_rows')

_ORDINARY = object()  # Distinct from None, the loose pinned group.


@dataclass
class _BatchRun:
    origin: object
    pages: list
    ordinal: int  # Number of *unmoved* siblings before this run.
    previous: ref | None
    following: ref | None = None


@dataclass
class _Batch:
    destination: object  # Folder path, None (loose pins), or _ORDINARY.
    pages: dict  # Moved tab -> its coupled filing partner or None, in native order.
    runs: list   # Only the inverse slots; never retain an old tab list or folder tree.


@dataclass
class _BranchEdit:
    origin: str
    destination: str
    parent: str | None
    ordinal: int  # Gap among the original parent's surviving children.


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
        self.appearance = {}  # Canonical path -> (icon, color); an empty field means automatic.
        self._section_closed = False
        self.focus_root = None
        self._focus_folds = {}  # Temporary overrides; names always carries the durable flags.
        self._scope_indices = None  # Native membership, including hidden tabs in this folder.
        self._projected_root = None
        self.previewed = ()  # Spring-open headings, outermost first; never serialized.
        self._folded = set()  # Effective fold flags, indexed with visible_owner.
        self._parents = {}  # Path -> parent or None, in creation order.
        self.heading_info = {}  # Path -> (literal leaf label, depth).
        self.visible_owner = {}  # Path -> its visible heading, even inside a folded branch.
        self.counts = {}  # Path -> all pins in its subtree (including hidden split mates).
        self.peek_rows = {}  # Closed heading -> first four native indices, including split mates.
        self.card_roots = ()
        self.group_ends = set()  # Last painted pin before a heading or the end of the shelf.
        self.first_regular = -1
        self.members = WeakKeyDictionary()
        self._filing = None
        self.changing = False
        self.first = self.last = -1
        self.pin_total = 0
        self.shelf_has_pins = False
        self.loose_total = 0
        self.pin_rows = ()  # Per-window capacities, in order. Unspecified rows fill automatically.
        self.loose_rows = 0
        self.visible_indices = ()  # Includes zero-height folded bands, but not hidden split mates.
        self.folded_rows = set()
        self.grid = {}  # Loose pins share a row; each filed pin has a full title row.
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
            self._append_heading(path, parent, leaf)

    def _append_heading(self, path, parent, leaf, closed=False):
        self.names[path] = closed
        self._parents[path] = parent
        label = leaf.replace('%2F', '/').replace('%25', '%')
        self.heading_info[path] = (label, 0 if parent is None else self.heading_info[parent][1] + 1)

    def _index_tree(self, inserted=None, ordinal=None):
        # The published preorder also carries sibling order into the next edit.
        children = defaultdict(list)
        for path in self.names:
            children[self._parents[path]].append(path)
        if ordinal is not None:
            siblings = children[self._parents[inserted]]
            siblings.remove(inserted)
            siblings.insert(ordinal, inserted)
        stack = list(reversed(children.get(None, ())))
        preorder = {}
        while stack:
            path = stack.pop()
            preorder[path] = self.names[path]
            stack.extend(reversed(children.get(path, ())))
        self.names = preorder
        self._index_folds()

    @property
    def section_collapsed(self):
        return self._section_closed and self.focus_root is None

    def _index_folds(self):
        if self.section_collapsed:
            self._folded.clear()
            self.visible_owner.clear()
            return
        folded, owners = set(), {}
        preview = set(self.previewed) if self.previewed else ()
        for path, closed in self.names.items():
            above = owners.get(self._parents[path])
            if self.focus_root is not None:
                if path != self.focus_root and above is None:
                    continue
                closed = path != self.focus_root and self._focus_folds.get(path, closed)
            if closed and path not in preview:
                folded.add(path)
            owners[path] = above if above in folded else path
        self._folded, self.visible_owner = folded, owners

    def is_folded(self, name):
        return name in self._folded

    def outside_focus(self, index):
        return self._scope_indices is not None and index not in self._scope_indices

    def _clear_drag(self):
        self.bar._zen_transitions.cancel()
        guide = getattr(self.bar, '_zen_rail_drop_guide', None)
        self.previewed = ()
        if guide is not None:
            guide._clear()

    def _clear_marks(self):
        batch = getattr(self.bar, '_zen_batch', None)
        if batch is not None:
            batch.clear()

    def focus_folder(self, text):
        name = self._name(text)
        if name == self.focus_root:
            return
        self._clear_marks()
        self._clear_drag()
        view = getattr(self.bar, '_zen_rail_viewport', None)
        if hasattr(view, 'begin_folder_focus'):
            view.begin_folder_focus()
        entering = self.focus_root is None
        self.focus_root = name
        if entering:
            _FocusKeys.attach(self)
        self._index_folds()
        self.refresh_layout()

    def _reset_focus(self):
        self._clear_marks()
        _FocusKeys.detach(self)
        self.focus_root = None
        self._focus_folds.clear()
        if isinstance(self._filing, _Filing) and self._filing.temporary:
            self._filing.opened.clear()  # Undo can still move the pins after focus ends.

    def _restore_focus_place(self):
        view = getattr(self.bar, '_zen_rail_viewport', None)
        if hasattr(view, 'end_folder_focus'):
            view.end_folder_focus()

    def leave_focus(self):
        if self.focus_root is None:
            return False
        self._clear_drag()
        self._reset_focus()
        self._index_folds()
        self.refresh_layout()
        self._restore_focus_place()
        return True

    def preview_folders(self, paths):
        """Override durable folds for the drag only. Repeated hits cost no layout."""
        if paths == self.previewed:
            return
        paths = tuple(path for path in paths if path in self.visible_owner and path != self.focus_root
                      and self._focus_folds.get(path, self.names[path]))
        if paths != self.previewed:
            self._remember_place()
            self.previewed = paths
            self._index_folds()
            self.refresh_layout()
            self.bar.update()  # An empty heading's arrow changes without a size change.

    def refresh_layout(self, *, moved=False):
        """Index only real, visible rail rows. A split counts both its live tabs."""
        if self.browser.is_shutting_down:
            return
        # Splitting and separating both refresh the rail synchronously. Check now,
        # not just on Undo: separating and re-pairing must not revive an old move.
        if self._filing is not None and not self._filing_live(self._filing):
            self._clear_filing()
        counts = dict.fromkeys(self.names, 0)
        folded = set()
        peek_rows = {}
        heads = {}
        columns = self._columns()
        capacity = columns
        grid, row = {}, []
        paint_rows = []
        group_ends = set()
        last_filed = None
        visible_indices = []
        scope = set() if self.focus_root is not None else None
        first_native = first_regular = -1
        loose_rows = 0
        first = last = -1
        total = loose = 0
        visible_pins = 0
        section_closed = self.section_collapsed
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if tab is None:
                continue
            visible = self.bar.isTabVisible(i)
            if visible and first_native < 0:
                first_native = i
            if not tab.data.pinned:
                if visible and scope is None:
                    if first_regular < 0:
                        first_regular = i
                    visible_indices.append(i)
                continue
            total += 1
            name = self.members.get(tab)
            if visible:
                visible_pins += 1  # Painted ordinals stay global, even in a focused subtree.
            if name is not None:
                counts[name] += 1
                if section_closed:
                    if visible:
                        folded.add(i)
                    continue
            if scope is not None:
                if name not in self.visible_owner:
                    continue
                scope.add(i)
            if visible:
                visible_indices.append(i)
            if name is None:
                loose += 1
            else:
                if last_filed is not None and last_filed != name:
                    group_ends.add(row[0])
                    last_filed = None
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
                if i not in folded:
                    if name is not None or len(row) == capacity:
                        row = []
                    last_filed = name
                    if not row:
                        paint_rows.append((row, visible_pins))
                        if name is None:
                            capacity = (min(columns, self.pin_rows[loose_rows])
                                        if loose_rows < len(self.pin_rows) else columns)
                            loose_rows += 1
                    row.append(i)
                    grid[i] = row
                if first < 0:
                    first = i
                last = i

        if last_filed is not None:
            group_ends.add(row[0])
        for name in reversed(self.names):
            parent = self._parents[name]
            if parent is not None:
                counts[parent] += counts[name]
        self.counts = counts
        self.peek_rows = peek_rows
        before = {}
        pending = []
        for name, owner in self.visible_owner.items():
            if name != owner:
                continue
            pending.append((name, counts[name]))
            if name in heads:
                before[heads[name]] = tuple(pending)
                pending.clear()
        has_pins = first >= 0
        if not has_pins and (pending or section_closed) and first_native >= 0:
            # Prefer an ordinary row when available. Only an all-filed or
            # empty focused rail needs a hidden tab's band for its title.
            if not visible_indices:
                visible_indices.append(first_native)
            first = last = visible_indices[0]
            if pending:
                before[first] = tuple(pending)
                pending.clear()
        self.visible_indices = tuple(visible_indices)
        self.loose_rows = loose_rows
        # moveTab carries the old native band's height to its new index.
        # Even if the painted grid is identical, the next hit must use the new bands.
        projection_changed = moved or self.focus_root != self._projected_root
        self._scope_indices, self._projected_root = scope, self.focus_root
        self.shelf_has_pins = has_pins
        layout = (first, last, total, loose, before, tuple(pending), folded, grid, columns, first_regular)
        if projection_changed or layout != (self.first, self.last, self.pin_total, self.loose_total, self.before,
                                            self.after, self.folded_rows, self.grid, self.columns, self.first_regular):
            (self.first, self.last, self.pin_total, self.loose_total, self.before, self.after,
             self.folded_rows, self.grid, self.columns, self.first_regular) = layout
            self.group_ends = group_ends
            self.paint_rows = paint_rows
            self.header_anchors = tuple(sorted(before))
            self.heading_slots = {name: (index, slot) for index, entries in chain(before.items(), ((None, self.after),))
                                  for slot, (name, _) in enumerate(entries)}
            self.card_roots = tuple(name for name in self.heading_slots
                                    if name == self.focus_root or self._parents[name] is None)
            self.bar.refresh()
            self.bar.update()
        elif scope is not None and self.paint_rows != paint_rows:
            self.paint_rows = paint_rows  # Native split visibility outside focus changed the numbering.
            self.bar.update()
        viewport = getattr(self.bar, '_zen_rail_viewport', None)
        if viewport is not None:
            viewport.refresh_layout()
        peek = getattr(self.bar, '_zen_tab_peek', None)
        if peek is not None:
            peek.folder_changed()
        batch = getattr(self.bar, '_zen_batch', None)
        if batch is not None:
            batch.sync()

    def name_of(self, tab):
        return self.members.get(tab) if tab.data.pinned else None

    def pin_changed(self, tab):
        if isinstance(self._filing, (_Filing, _Batch)) and tab in self._filing.pages:
            self._clear_filing()
        if not tab.data.pinned:
            self.members.pop(tab, None)
        if not self.changing:
            self._layout_timer.start(0)

    def regroup(self):
        """Loose pins first, then each folder's direct pins in tree preorder."""
        if self.changing or self.browser.is_shutting_down:
            return
        if self.names:
            groups = defaultdict(list)
            for tab in self.browser.widgets():
                if tab.data.pinned:
                    groups[self.members.get(tab)].append(tab)
            dest = 0
            for name in chain((None,), self.names):
                for tab in groups.get(name, ()):
                    if self.tabs.widget(dest) is not tab:
                        self.bar.moveTab(self.tabs.indexOf(tab), dest)
                    dest += 1
        self.refresh_layout()

    def _changed(self):
        # Same throttled, private-window-aware save as native session edits.
        from qutebrowser.misc import sessions
        if sessions.session_manager is not None and not self.window.is_private:
            sessions.session_manager.save_autosave()
        self.bar.on_current_changed()  # Reveal the rail briefly in compact mode.

    def set_pin_rows(self, text):
        sizes = text.split()
        if sizes == ['auto']:
            rows = ()
        elif sizes and all(size in ('1', '2', '3') for size in sizes):
            rows = tuple(map(int, sizes))
        else:
            raise cmdutils.CommandError('Use 1–3 pins per row, e.g. :pin-rows 3 2 3, or :pin-rows auto.')
        if rows != self.pin_rows:
            if isinstance(self._filing, _Filing) and self._filing.old_rows is not None:
                self._clear_filing()  # Don't undo over an explicit :pin-rows.
            self.bar._zen_transitions.begin('pins')
            self.pin_rows = rows
            self.refresh_layout()
            self._changed()

    def style_folder(self, path, icon, color):
        if path not in self.names or self.appearance.get(path, ('', '')) == (icon, color):
            return
        if icon or color:
            self.appearance[path] = icon, color
        else:
            self.appearance.pop(path, None)
        self.bar.update()
        self._changed()

    def _name(self, text, *, new=False):
        name = _command_path(text)
        if new and name in self.names:
            raise cmdutils.CommandError(f'Space “{name}” already exists.')
        if not new and name not in self.names:
            raise cmdutils.CommandError(f'No space named “{name}”. Use :space-list or :space-create.')
        return name

    def _remember_place(self, renamed=None):
        view = getattr(self.bar, '_zen_rail_viewport', None)
        if view is not None:
            view.remember_folder_place(renamed)

    def create(self, text):
        name = self._name(text, new=True)
        self._remember_place()
        self._ensure_path(name)
        self._index_tree()
        self.refresh_layout()
        self._changed()
        message.info(f'Created “{name}”. Use :space-add {name} to file a tab.')

    def _sibling_slot(self, path):
        parent = self._parents[path]
        siblings = (p for p in self.names if self._parents[p] == parent)
        return next(i for i, sibling in enumerate(siblings) if sibling == path)

    def _relocate(self, source, target, ordinal):
        """Rekey today's subtree, never replay an old list of its pins or children."""
        prefix = source + '/'
        renamed = {path: target + path[len(source):] for path in self.names
                   if path == source or path.startswith(prefix)}
        self._remember_place(renamed)
        self._clear_drag()
        if self.focus_root is not None:
            self.focus_root = renamed.get(self.focus_root, self.focus_root)
            self._focus_folds = {renamed.get(p, p): flag for p, flag in self._focus_folds.items()}
        same_parent = source.rpartition('/')[0] == target.rpartition('/')[0]
        for old, new in renamed.items():  # Preorder: the new parent already exists.
            del self._parents[old]
            del self.heading_info[old]
            if old in self.appearance:
                self.appearance[new] = self.appearance.pop(old)
            parent, _, leaf = new.rpartition('/')
            self._append_heading(new, parent or None, leaf, self.names.pop(old))
        for tab, path in self.members.items():
            if path in renamed:
                self.members[tab] = renamed[path]
        self._index_tree(target, ordinal)
        if same_parent:
            self.refresh_layout()  # A rename never moves a native tab.
        else:
            self.regroup()
        self._changed()

    def _edit_branch(self, source, parent, leaf):
        target = f'{parent}/{leaf}' if parent is not None else leaf
        if target == source:
            raise cmdutils.CommandError(f'Space “{source}” is already there with that name.')
        if target in self.names:
            raise cmdutils.CommandError(f'Space “{target}” already exists.')
        # A missing root guarantees no descendant collisions: every path has all its parents.
        filing = _BranchEdit(source, target, self._parents[source], self._sibling_slot(source))
        rename = parent == filing.parent
        self._clear_filing()
        self._relocate(source, target, filing.ordinal if rename else None)
        verb = 'Renamed' if rename else 'Moved'
        self._offer_undo(filing, f'{verb} “{source}” to “{target}”.')

    def rename(self, source, leaf):
        source = self._name(source)
        leaf = _command_path(leaf)
        if '/' in leaf:
            raise cmdutils.CommandError('Use one new folder name, with %2F for a literal slash.')
        self._edit_branch(source, self._parents[source], leaf)

    def move(self, source, parent):
        source = self._name(source)
        parent = None if parent == '/' else self._name(parent)
        if parent is not None and (parent == source or parent.startswith(source + '/')):
            raise cmdutils.CommandError('Cannot move a space into itself or its descendants.')
        self._edit_branch(source, parent, source.rpartition('/')[2])

    def toggle_section(self):
        """Fold the named shelf, not its individual folders or the native tabs."""
        if not self.names:
            return
        ending_focus = self.focus_root is not None
        closed = not self.section_collapsed
        self._clear_drag()
        self.bar._zen_transitions.begin('folder')
        if ending_focus:
            self._reset_focus()
        else:
            self._remember_place()
        self._section_closed = closed
        self._index_folds()
        self.refresh_layout()
        if ending_focus:
            self._restore_focus_place()
        self._changed()

    def toggle(self, text):
        name = self._name(text)
        if name == self.focus_root:
            return  # The focused root is always open.
        self.bar._zen_transitions.begin('folder', name)
        self._remember_place()
        self.previewed = ()
        temporary = self.focus_root is not None
        flags = self._focus_folds if temporary else self.names
        flags[name] = not flags.get(name, self.names[name])
        if isinstance(self._filing, _Filing) and self._filing.temporary == temporary:
            self._filing.opened.discard(name)  # Even toggling twice expresses a newer choice.
        self._index_folds()
        self.refresh_layout()
        self.bar.update()  # Empty folders also have a disclosure indicator.
        if not temporary:
            self._changed()

    def delete(self, text):
        name = self._name(text)
        if name in self._parents.values():
            raise cmdutils.CommandError(f'Space “{name}” has subfolders. Delete its subfolders first.')
        filing = self._filing
        if isinstance(filing, _Filing) and name in (filing.origin, filing.destination):
            self._clear_filing()
        elif (isinstance(filing, _BranchEdit) and self._parents[name] == filing.parent
              and self._sibling_slot(name) < filing.ordinal):
            filing.ordinal -= 1  # Keep the inverse before newly appended siblings, even after deletions.
        self._remember_place()
        self._clear_drag()
        ending_focus = name == self.focus_root
        if ending_focus:
            self._reset_focus()
        self._focus_folds.pop(name, None)
        parent = self._parents.pop(name)
        del self.names[name]
        self.appearance.pop(name, None)
        if not self.names:
            self._section_closed = False
        del self.heading_info[name]
        for tab in self.browser.widgets():
            if self.members.get(tab) == name:
                if parent is None:
                    del self.members[tab]
                else:
                    self.members[tab] = parent
        self._index_tree()
        self.regroup()
        if ending_focus:
            self._restore_focus_place()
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
        self.bar._zen_transitions.begin('pins', current)
        pages = self._pages(current)
        if isinstance(self._filing, (_Filing, _Batch)) and current in self._filing.pages:
            self._clear_filing()
        self._file(pages, name)
        self._changed()
        message.info(f'Filed in “{name}”.' if name is not None else 'Removed from space; still pinned.')

    def _group(self, tab):
        return self.members.get(tab) if tab.data.pinned else _ORDINARY

    def file_batch(self, tabs, path):
        """Append marked tabs to an existing folder, in native (not click) order."""
        return self._move_batch(tabs, self._name(path))

    def unfile_batch(self, tabs):
        """Append marked folder pins to the loose shelf, leaving other tabs alone."""
        return self._move_batch(tabs, None)

    def unpin_batch(self, tabs):
        """Prepend marked pins to the ordinary tabs, leaving ordinary tabs alone."""
        return self._move_batch(tabs, _ORDINARY)

    def _move_batch(self, tabs, destination):
        splits = getattr(self.window, '_zen_splits', None)
        requested = {}
        for tab in tabs:
            if tab not in requested:
                mate = splits.group_partner(tab) if splits is not None else None
                requested[tab] = mate
                if mate is not None:
                    requested[mate] = tab
        if not requested:
            raise cmdutils.CommandError('Mark at least one tab first.')

        # Loose pins always precede the insertion gap. For ordinary tabs every
        # folder does too; otherwise only folders through the destination do.
        through = self.names if destination is _ORDINARY else set()
        if isinstance(destination, str):
            for name in self.names:
                through.add(name)
                if name == destination:
                    break
        before = None
        filing = _Batch(destination, {}, [])
        previous, pending = {}, {}
        counts = defaultdict(int)
        for i in range(self.tabs.count()):
            tab = self.tabs.widget(i)
            if tab is None:
                continue
            origin = self._group(tab)
            if tab in requested:
                mate = requested.pop(tab)
                if tab.pending_removal:
                    raise cmdutils.CommandError('A marked tab is closing.')
                if mate is not None:
                    left = splits.by_tab[tab].tabs[0]
                    if (self.tabs.widget(i + (1 if tab is left else -1)) is not mate
                            or self._group(mate) != origin):
                        raise cmdutils.CommandError('The marked split has changed.')
                if origin != destination and not (destination is None and origin is _ORDINARY):
                    filing.pages[tab] = mate
                    run = pending.get(origin)
                    if run is None:
                        prior = previous.get(origin)
                        run = _BatchRun(origin, [], counts[origin], ref(prior) if prior is not None else None)
                        pending[origin] = run
                        filing.runs.append(run)
                    run.pages.append(tab)
                    continue
            if before is None and origin is not None and origin not in through:
                before = tab
            if (run := pending.pop(origin, None)) is not None:
                run.following = ref(tab)
            previous[origin] = tab
            counts[origin] += 1
        if requested or self.browser.is_shutting_down:
            raise cmdutils.CommandError('A marked tab no longer belongs to this window.')
        if not filing.pages:
            return False  # Ineligible marks keep their slots and the older Undo.

        self._remember_place()
        self._clear_filing()
        self.changing = True  # No single-pin placement or split separation mid-transaction.
        try:
            for tab in filing.pages:
                self._set_group(tab, destination)
            self._move_before(filing.pages, before)
        finally:
            self.changing = False
        self.refresh_layout()
        self._changed()
        n = len(filing.pages)
        count = f'{n} {"tab" if n == 1 else "tabs"}'
        if destination is _ORDINARY:
            text = f'Unpinned {count}.'
        elif destination is None:
            text = f'Moved {count} to the loose shelf.'
        else:
            text = f'Filed {count} in “{destination}”.'
        self._offer_undo(filing, text)
        return True

    def _set_group(self, tab, group):
        pinned = group is not _ORDINARY
        if tab.data.pinned != pinned:
            tab.set_pinned(pinned)
        if group is None or group is _ORDINARY:
            self.members.pop(tab, None)
        else:
            self.members[tab] = group

    def _move_before(self, pages, before):
        """Move only these pages. Sources can lie on *both* sides of the insertion gap."""
        gap = self.tabs.count() if before is None else self.tabs.indexOf(before)
        for tab in reversed(pages):
            index = self.tabs.indexOf(tab)
            target = gap - (index < gap)
            if index != target:
                self.bar.moveTab(index, target)
            gap = target

    def _pages(self, tab):
        splits = getattr(self.window, '_zen_splits', None)
        other = splits.group_partner(tab) if splits is not None else None
        return (tab,) if other is None else tuple(sorted((tab, other), key=self.tabs.indexOf))

    def _insertion(self, pages, path, neighbor=None, after=False):
        """Native insertion index with the moving pages excluded."""
        if neighbor is not None:
            edge = self._pages(neighbor)[-1 if after else 0]
            index = self.tabs.indexOf(edge) + after
            return index - sum(self.tabs.indexOf(tab) < index for tab in pages)
        # Heading (including an empty folder): append after all earlier groups.
        through = set()
        for name in chain((None,), self.names):
            through.add(name)
            if name == path:
                break
        return sum(tab.data.pinned and tab not in pages and self.members.get(tab) in through
                   for tab in self.browser.widgets())

    def _file(self, pages, name, start=None):
        if start is None:
            start = self._insertion(pages, name)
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
        # Shift only the filed block. Moving backwards through it on a move
        # towards the end preserves both native split halves in their exact order.
        offsets = range(len(pages))
        first = self.tabs.indexOf(pages[0])
        if first < start:
            offsets = reversed(offsets)
        for offset in offsets:
            index = self.tabs.indexOf(pages[offset])
            if index != start + offset:
                self.bar.moveTab(index, start + offset)
        self.refresh_layout(moved=first != start)

    def _live_pin(self, tab):
        return (tab is not None and not sip.isdeleted(tab) and not tab.pending_removal
                and tab.data.pinned and self.tabs.indexOf(tab) >= 0)

    def _filing_live(self, filing):
        if self.browser.is_shutting_down:
            return False
        if isinstance(filing, _BranchEdit):
            return (filing.destination in self.names and filing.origin not in self.names
                    and (filing.parent is None or filing.parent in self.names))
        if isinstance(filing, _Batch):
            splits = getattr(self.window, '_zen_splits', None)
            return ((filing.destination in (None, _ORDINARY) or filing.destination in self.names)
                    and all(run.origin in (None, _ORDINARY) or run.origin in self.names for run in filing.runs)
                    and all(not sip.isdeleted(t) and not t.pending_removal and self._group(t) == filing.destination
                            and (splits.group_partner(t) if splits is not None else None) is mate
                            for t, mate in filing.pages.items()))
        return ((filing.origin is None or filing.origin in self.names)
                and (filing.destination is None or filing.destination in self.names)
                and all(self._live_pin(t) and self.name_of(t) == filing.destination for t in filing.pages)
                and self._pages(filing.pages[0]) == filing.pages)

    def _clear_filing(self):
        filing = self._filing
        if filing is None:
            return
        self._filing = None
        if isinstance(filing, (_Filing, _Batch)):
            self.bar.tabMoved.disconnect(self._filed_page_moved)
            for tab in filing.pages:
                if not sip.isdeleted(tab):
                    tab.shutting_down.disconnect(self._clear_filing)
        self.window._messageview.clear_filing()

    def _offer_undo(self, filing, text):
        self._filing = filing
        if isinstance(filing, (_Filing, _Batch)):
            for page in filing.pages:
                page.shutting_down.connect(self._clear_filing)
            self.bar.tabMoved.connect(self._filed_page_moved)
        # A late click on a replaced card must never consume the newer receipt.
        self.window._messageview.show_filing(text, lambda: self._filing is filing and self.undo_filing())

    def _filed_page_moved(self, old, new):
        filing = self._filing
        if self.tabs.widget(new) in filing.pages:
            # Native pin regrouping may move this page past *other groups*
            # after an unrelated edit. Only its own group's order matters.
            crossed = range(old, new) if old < new else range(new + 1, old + 1)
            for index in crossed:
                tab = self.tabs.widget(index)
                if (self._group(tab) == filing.destination
                        and (isinstance(filing, _Batch) or tab not in filing.pages)):
                    self._clear_filing()
                    break

    def _anchor(self, index, path):
        tab = self.tabs.widget(index)
        return ref(tab) if self._live_pin(tab) and self.name_of(tab) == path else None

    def _old_slot(self, filing):
        for anchor, after in ((filing.following, False), (filing.previous, True)):
            tab = anchor() if anchor is not None else None
            if self._live_pin(tab) and self.name_of(tab) == filing.origin:
                return self._insertion(filing.pages, filing.origin, tab, after)
        # Both adjacent pins left. Clamp the old *folder-local* ordinal to
        # today's group, respecting any new split pair straddling that slot.
        group = (t for t in self.browser.widgets() if t not in filing.pages
                 and t.data.pinned and not t.pending_removal and self.name_of(t) == filing.origin)
        neighbor = next(islice(group, filing.ordinal, None), None)
        return self._insertion(filing.pages, filing.origin, neighbor)

    def _undo_batch(self, filing):
        # Resolve the saved gaps against today's survivors. A newer split around
        # an anchor is indivisible; restoring cannot undo unrelated reorders.
        groups = {run.origin: [] for run in filing.runs}
        first, positions = {}, {}
        found = 0
        for tab in self.browser.widgets():
            if tab in filing.pages:
                found += 1
            elif not tab.pending_removal:
                origin = self._group(tab)
                first.setdefault(origin, tab)
                if origin in groups:
                    positions[tab] = len(groups[origin])
                    groups[origin].append(tab)
        if found != len(filing.pages):
            return False
        ends = {}
        following = None
        for origin in chain((_ORDINARY,), reversed(self.names), (None,)):
            if origin in groups:
                ends[origin] = following
            following = first.get(origin, following)

        splits = getattr(self.window, '_zen_splits', None)
        last_gap = {}
        self._remember_place()
        self.changing = True
        try:
            for run in filing.runs:
                siblings = groups[run.origin]
                gap = min(run.ordinal, len(siblings))
                after = False
                for anchor, offset in ((run.following, 0), (run.previous, 1)):
                    tab = anchor() if anchor is not None else None
                    if tab in positions and self._group(tab) == run.origin:
                        gap = positions[tab] + offset
                        after = bool(offset)
                        break
                if (0 < gap < len(siblings) and splits is not None
                        and splits.group_partner(siblings[gap - 1]) is siblings[gap]):
                    gap += 1 if after else -1
                # Conflicting anchors after manual reorders: keep restored runs
                # in their original relative order without moving any survivor.
                gap = max(last_gap.get(run.origin, 0), gap)
                last_gap[run.origin] = gap
                for tab in run.pages:
                    self._set_group(tab, run.origin)
                self._move_before(run.pages, siblings[gap] if gap < len(siblings) else ends[run.origin])
        finally:
            self.changing = False
        self.refresh_layout()
        self._changed()
        return True

    def undo_filing(self):
        filing = self._filing
        if filing is None:
            return False
        self._clear_filing()
        if not self._filing_live(filing):
            return False
        if isinstance(filing, _BranchEdit):
            self._relocate(filing.destination, filing.origin, filing.ordinal)
            return True
        if isinstance(filing, _Batch):
            return self._undo_batch(filing)
        self.bar._zen_transitions.begin('pins', filing.pages[0])
        if filing.old_rows is not None:
            self.pin_rows = filing.old_rows
        self._remember_place()
        if filing.opened:
            flags = self._focus_folds if filing.temporary else self.names
            for path in filing.opened:
                flags[path] = True
            self._index_folds()
            self.bar.update()
        self._file(filing.pages, filing.origin, self._old_slot(filing))
        self._changed()
        return True

    def _drop_rows(self, tab, neighbor, after, new_row):
        """Translate a shelf drop to capacities, counting a visible split just once."""
        index = self.tabs.indexOf(tab)
        source = self.grid.get(index) if index < self.loose_total else None
        dest = self.tabs.indexOf(neighbor) if neighbor is not None else -1
        target = self.grid.get(dest) if 0 <= dest < self.loose_total else None
        if not new_row and (source is target or (target is None and not self.pin_rows)):
            return self.pin_rows

        sizes = []
        for i in range(self.loose_rows):
            row = self.paint_rows[i][0]
            if row is target and new_row and not after:
                sizes.append(1)
            if row is source:
                if len(row) > 1:
                    sizes.append(len(row) - 1)
            elif row is target and new_row and after:
                sizes.append(len(row))  # Seal a partial last row before starting the next one.
            elif row is target and not new_row:
                if len(row) < self.columns:
                    sizes.append(len(row) + 1)
                else:
                    # Spill at the far edge. If the source is there, the
                    # displaced pin fills its vacancy without a new row.
                    left = dest == row[-1]
                    adjacent = i - 1 if left else i + 1
                    if 0 <= adjacent < self.loose_rows and self.paint_rows[adjacent][0] is source:
                        return self.pin_rows
                    sizes.extend((1, len(row)) if left else (len(row), 1))
            else:
                sizes.append(self.pin_rows[i] if i < len(self.pin_rows) else 3)
            if row is target and new_row and after:
                sizes.append(1)
        sizes.extend(self.pin_rows[self.loose_rows:])
        while sizes and sizes[-1] == 3:  # Default capacity need not be stored.
            sizes.pop()
        return tuple(sizes)

    def drop_pin(self, tab, path, neighbor=None, after=False, *, new_row=False):
        """Drop a native pin or split at a visible, open destination without selecting it."""
        if (not self._live_pin(tab)
                or (self.focus_root is not None and (path is None or self.name_of(tab) not in self.visible_owner))
                or (path is not None and (self.visible_owner.get(path) != path or self.is_folded(path)))
                or (neighbor is not None and (not self._live_pin(neighbor) or self.name_of(neighbor) != path))):
            self.preview_folders(())
            return False
        pages = self._pages(tab)
        origin = self.name_of(tab)
        first = self.tabs.indexOf(pages[0])
        if ((neighbor in pages and not new_row)
                or any(not self._live_pin(page) or self.name_of(page) != origin
                       or self.tabs.widget(first + i) is not page for i, page in enumerate(pages))):
            self.preview_folders(())
            return False
        start = self._insertion(pages, path, neighbor, after)
        rows = self._drop_rows(tab, neighbor, after, new_row)
        if origin == path and first == start and (rows == self.pin_rows or
                                                 (new_row and len(self.grid[self.tabs.indexOf(tab)]) == 1)):
            self.preview_folders(())
            return False

        self.bar._zen_transitions.begin('pins', tab)
        self._remember_place()
        self._clear_filing()
        opened = set()
        temporary = self.focus_root is not None
        if self.previewed:
            flags = self._focus_folds if temporary else self.names
            ancestor = path
            while ancestor is not None:
                if ancestor in self.previewed:
                    flags[ancestor] = False
                    opened.add(ancestor)
                ancestor = self._parents[ancestor]
            self.previewed = ()
            self._index_folds()
            self.bar.update()
        previous = self._anchor(first - 1, origin)
        following = self._anchor(first + len(pages), origin)
        ordinal = 0
        while first > ordinal:
            sibling = self.tabs.widget(first - ordinal - 1)
            if not sibling.data.pinned or self.name_of(sibling) != origin:
                break
            ordinal += 1
        old_rows = self.pin_rows if rows != self.pin_rows else None
        filing = _Filing(pages, origin, path, previous, following, ordinal, opened, temporary, old_rows)
        self.pin_rows = rows
        self._file(pages, path, start)
        if path is None:
            self.bar._zen_rail_viewport.reveal_drop(self.tabs.indexOf(tab))
        self._changed()
        what = 'split' if len(pages) == 2 else 'pin'
        where = 'the loose shelf' if path is None else f'“{path}”'
        text = f'Reordered {what} in {where}.' if origin == path else f'Moved {what} to {where}.'
        self._offer_undo(filing, text)
        return True

    def snapshot(self, tabs):
        if not self.names:
            return [{'pin_rows': list(self.pin_rows)}] if self.pin_rows else None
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
            if name in self.appearance:
                icon, color = self.appearance[name]
                if icon:
                    record['icon'] = icon
                if color:
                    record['color'] = color
            if collapsed:
                record['collapsed'] = True
        if self.pin_rows:
            next(iter(records.values()))['pin_rows'] = list(self.pin_rows)
        if self._section_closed:
            # Add window metadata once. Older loaders still read every folder
            # and ignore the extra key, just as we accept their unmarked lists.
            next(iter(records.values()))['section_collapsed'] = True
        for i, tab in enumerate(tabs):
            name = self.name_of(tab)
            if name is not None:
                records[name]['tabs'].append(i)
        return list(records.values())

    def restore(self, data, tabs):
        self._clear_marks()
        self._clear_filing()
        self._clear_drag()
        ending_focus = self.focus_root is not None
        if ending_focus:
            self._reset_focus()
        self.names.clear()
        self._parents.clear()
        self.heading_info.clear()
        self.members.clear()
        self.appearance.clear()
        self._section_closed = False
        self.pin_rows = ()
        if isinstance(data, list):
            defined = set()  # An implicit parent may have its own record later.
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                sizes = entry.get('pin_rows')
                if isinstance(sizes, list) and all(type(n) is int and 1 <= n <= 3 for n in sizes):
                    self.pin_rows = tuple(sizes)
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
                icon, color = entry.get('icon'), entry.get('color')
                cards = MainWindow._zen_space_cards
                icon = icon if isinstance(icon, str) and icon in cards.icons else ''
                color = color if isinstance(color, str) and color in cards.colors else ''
                if icon or color:
                    self.appearance[name] = icon, color
                self.names[name] = entry.get('collapsed') is True
                if entry.get('section_collapsed') is True:
                    self._section_closed = True
                for i in indices:
                    if type(i) is int and 0 <= i < len(tabs) and tabs[i].data.pinned:
                        self.members.setdefault(tabs[i], name)
        self._index_tree()
        self.regroup()
        if ending_focus:
            self._restore_focus_place()
        self.bar.update()  # Restoring an empty folder's fold flag need not change its height.


def _install(window):
    old = getattr(window, '_zen_spaces', None)
    if isinstance(old, _Spaces):
        return
    if old is not None:
        batch = getattr(old.bar, '_zen_batch', None)
        if batch is not None:
            batch.dispose()
        if getattr(old, 'focus_root', None) is not None:
            old.leave_focus()
        if hasattr(old, '_clear_filing'):
            old._clear_filing()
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


def _space_choices(title, names):
    from qutebrowser.completion.models import completionmodel, listcategory
    model = completionmodel.CompletionModel()
    model.add_category(listcategory.ListCategory(title, ((name,) for name in names)))
    return model


def _space_names(*, info):
    return _space_choices('Pinned spaces', _at(info.win_id).names)


def _space_parents(source, *, info):
    from qutebrowser.misc import split

    # The completer passes the preceding token *with* its native quotes.
    source, = split.split(source)
    names = _at(info.win_id).names

    def parents():
        if source not in names:
            return
        leaf = source.rpartition('/')[2]
        if leaf not in names:
            yield '/'
        subtree = source + '/'
        for parent in names:
            if parent != source and not parent.startswith(subtree) and parent + '/' + leaf not in names:
                yield parent

    return _space_choices('Destination parent (/ = root)', parents())


class _FocusKeys(QObject):
    """Own plain normal-mode Escape only while this window has a focused rail."""

    @classmethod
    def attach(cls, spaces):
        keys = cls(spaces)
        keys.manager = modeman.instance(spaces.window.win_id)
        spaces._focus_keys = keys
        objects.qapp.installEventFilter(keys)

    @staticmethod
    def detach(spaces):
        keys = spaces._focus_keys
        objects.qapp.removeEventFilter(keys)
        keys.deleteLater()
        spaces._focus_keys = None

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return False
        spaces = self.parent()
        if (watched is not spaces.window.windowHandle() or self.manager.mode != usertypes.KeyMode.normal
                or event.key() != Qt.Key.Key_Escape or event.modifiers() != Qt.KeyboardModifier.NoModifier
                or getattr(getattr(spaces.window, '_zen_glance', None), 'page', None) is not None):
            return False
        event.accept()
        if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
            self.manager.clear_keychain()
            spaces.leave_focus()
        return True


for _name in ('pin-rows', 'space-create', 'space-add', 'space-remove', 'space-delete', 'space-list',
              'space-toggle', 'space-rename', 'space-move', 'space-undo', 'space-focus', 'space-unfocus'):
    objects.commands.pop(_name, None)


@cmdutils.register(maxsplit=0)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def pin_rows(win_id, sizes: str = None):
    """Set loose pins per row, e.g. :pin-rows 1 2 3. Use auto to reset."""
    spaces = _at(win_id)
    if sizes is None:
        layout = ' '.join(map(str, spaces.pin_rows)) or 'auto'
        message.info(f'Pin rows: {layout}. Use :pin-rows 1 2 3 or :pin-rows auto.')
    else:
        spaces.set_pin_rows(sizes)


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
    """Pin and file the current tab; split panes created in the same group move together."""
    _at(win_id).file_current(name)


@cmdutils.register(maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('name', completion=_space_names)
def space_toggle(win_id, name: str = None):
    """Collapse or expand the Spaces section or one named folder without switching pages."""
    spaces = _at(win_id)
    if name is None:
        spaces.toggle_section()
    else:
        spaces.toggle(name)


@cmdutils.register(maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('name', completion=_space_names)
def space_focus(win_id, name: str):
    """Show only this folder and its descendants in the sidebar; keep the current page."""
    spaces = _at(win_id)
    spaces.focus_folder(name)
    if not spaces.bar.isVisible():
        spaces.bar.on_current_changed()  # Briefly show a switching rail, without selecting a tab.


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_unfocus(win_id):
    """Return to the full sidebar at its previous position."""
    _at(win_id).leave_focus()


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_remove(win_id):
    """Remove the current tab from its folder, keeping it pinned. Coupled split panes move together."""
    _at(win_id).file_current(None)


@cmdutils.register(maxsplit=0, no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('name', completion=_space_names)
def space_delete(win_id, name: str):
    """Delete a leaf folder, moving its pins to the parent or loose shelf."""
    _at(win_id).delete(name)


@cmdutils.register(no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('source', completion=_space_names)
def space_rename(win_id, source: str, new_leaf: str):
    """Rename a folder in place. Quote spaced arguments; %2F and %25 are literal slash and percent."""
    _at(win_id).rename(source, new_leaf)


@cmdutils.register(no_cmd_split=True, no_replace_variables=True)
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
@cmdutils.argument('source', completion=_space_names)
@cmdutils.argument('dest_parent', completion=_space_parents)
def space_move(win_id, source: str, dest_parent: str):
    """Move a folder under an existing parent, or / for root. Quote paths containing spaces."""
    _at(win_id).move(source, dest_parent)


@cmdutils.register()
@cmdutils.argument('win_id', value=cmdutils.Value.win_id)
def space_undo(win_id):
    """Undo this window's last batch filing, pin drop, or folder edit."""
    if not _at(win_id).undo_filing():
        raise cmdutils.CommandError('No filing move or folder edit to undo in this window.')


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
