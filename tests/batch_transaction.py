"""Exercise native batch filing and its window-local, one-operation inverse.

Run: python tests/batch_transaction.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import QTimer, QUrl
    from qutebrowser.qt.gui import QIcon, QPixmap
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        w = next(iter(objreg.window_registry.values()))
        run = CommandRunner(w.win_id).run
        browser, spaces, splits = w.tabbed_browser, w._zen_spaces, w._zen_splits
        tabs = browser.widget
        bar = tabs.tab_bar()
        blank = tabs.currentWidget()
        src, dest, tail = 'Source', 'Inbox/Filed', 'Later'
        for path in (src, dest, tail):
            spaces.create(path)

        fixture = root / 'batch.html'
        fixture.write_text('<!doctype html><title>Batch fixture</title>')
        ordinary = object()

        def page(group=ordinary):
            tab = browser.tabopen(QUrl.fromLocalFile(str(fixture)), background=False, idx=tabs.count())
            until(lambda: tab._widget.page().title() == 'Batch fixture', 'Local page did not load')
            if group is None:
                tab.set_pinned(True)
            elif group is not ordinary:
                spaces.file_current(group)
            return tab

        loose, shelf = page(None), page(None)
        a, b, c, d, e = [page(src) for _ in range(5)]
        existing, existing2, late_pin = page(dest), page(dest), page(tail)
        solo, left, right = page(), page(), page()
        tabs.setCurrentWidget(left)
        splits.split(tabs.indexOf(right) + 1)
        splits.activate(right)  # Hidden left member comes first, despite active right pane.
        spaces.toggle(dest)
        spaces.toggle('Inbox')
        initial = browser.widgets()
        assert initial == [loose, shelf, a, b, c, d, e, existing, existing2, late_pin, blank, solo, left, right]
        pane_pages = (left._widget.page(), right._widget.page())
        selected = []
        record_selection = selected.append
        browser.current_tab_changed.connect(record_selection)

        def same_pair():
            assert tabs.currentWidget() is right and all(tab is right for tab in selected)
            assert splits.partner(left) is right and splits.is_visible(left) and splits.is_visible(right)
            assert tabs.indexOf(right) == tabs.indexOf(left) + 1
            assert (left._widget.page(), right._widget.page()) == pane_pages

        def rejects(fn, *args):
            try:
                fn(*args)
            except cmdutils.CommandError:
                return
            raise AssertionError(f'Unexpectedly accepted {args!r}')

        def direct(path):
            return [t for t in browser.widgets() if t.data.pinned and spaces.name_of(t) == path]

        # Regular drags still cannot file, even inside a visible, open folder.
        assert not spaces.drop_pin(solo, src, c, after=True) and not solo.data.pinned
        marked = (right, existing, d, loose, solo, c, a, late_pin, d)
        moved = [loose, a, c, d, late_pin, solo, left, right]
        assert spaces.file_batch(iter(marked), dest)
        assert browser.widgets() == [shelf, b, e, existing, existing2, *moved, blank]
        assert direct(dest) == [existing, existing2, *moved]
        assert spaces.names['Inbox'] and spaces.names[dest]
        same_pair()
        assert not spaces.file_batch(reversed(moved), dest)
        rejects(spaces.file_batch, [], dest)
        rejects(spaces.file_batch, [blank], 'Missing')
        assert not spaces.drop_pin(blank, src, b)
        run('space-undo')  # Invalid requests and an all-already-filed batch leave the inverse intact.
        assert browser.widgets() == initial and not spaces.undo_filing()
        assert direct(None) == [loose, shelf] and direct(src) == [a, b, c, d, e]
        assert direct(dest) == [existing, existing2] and direct(tail) == [late_pin]
        assert not any(t.data.pinned for t in (blank, solo, left, right))
        same_pair()
        # Mixed marks in click order; nonconsecutive runs from the same
        # folder must return to separate slots and ineligible marks stay put.
        mixed = (late_pin, right, c, loose, existing2, a, c)
        for action, expected in (
            (spaces.unfile_batch,
             [loose, shelf, a, c, existing2, late_pin, b, d, e, existing, blank, solo, left, right]),
            (spaces.unpin_batch,
             [shelf, b, d, e, existing, loose, a, c, existing2, late_pin, blank, solo, left, right]),
        ):
            assert action(iter(mixed))
            assert browser.widgets() == expected
            if action == spaces.unfile_batch:
                assert direct(None) == [loose, shelf, a, c, existing2, late_pin]
            else:
                assert not any(t.data.pinned for t in (loose, a, c, existing2, late_pin))
            assert not action(mixed)
            rejects(action, [])
            same_pair()
            assert spaces.undo_filing() and browser.widgets() == initial
            assert direct(None) == [loose, shelf] and direct(src) == [a, b, c, d, e]
            assert direct(dest) == [existing, existing2] and direct(tail) == [late_pin]
            assert not spaces.undo_filing()
            same_pair()

        browser.current_tab_changed.disconnect(record_selection)

        # An unrelated change can reverse the remaining anchors. Keep each
        # subsequence's order rather than replaying an old whole-group snapshot.
        assert spaces.file_batch([c, a, d], dest)
        bar.moveTab(tabs.indexOf(e), tabs.indexOf(b))
        fresh = page(src)
        run('space-undo')
        restored = direct(src)
        assert [t for t in restored if t in (a, c, d)] == [a, c, d]
        assert [t for t in restored if t not in (a, c, d)] == [e, b, fresh]
        assert set(restored) == {a, b, c, d, e, fresh}

        # Create two discontiguous runs whose gap anchors close. Both old gaps
        # are counted among *survivors*, not among all originally selected tabs.
        for i, tab in enumerate((a, b, c, d, e, fresh)):
            bar.moveTab(tabs.indexOf(tab), tabs.indexOf(direct(src)[0]) + i)
        assert spaces.file_batch([b, d], dest)
        for neighbor in (a, c, e):
            browser.close_tab(neighbor)
        until(lambda: not any(t in browser.widgets() for t in (a, c, e)), 'Old anchors did not close')
        newer = page(src)
        assert spaces.undo_filing()
        assert direct(src) == [fresh, b, newer, d]

        # The right-hand neighbor is now the second pane of a newer split.
        # Undo restores before the unit, not between its two members.
        assert spaces.file_batch([b], dest)
        tabs.setCurrentWidget(fresh)
        splits.split(tabs.indexOf(newer) + 1)
        assert spaces.undo_filing() and direct(src) == [b, fresh, newer, d]
        assert splits.partner(fresh) is newer and tabs.currentWidget() is fresh
        splits.separate(fresh)

        # A drag replaces a batch and vice versa. Neither inverse undoes both.
        assert spaces.file_batch([b, solo], dest)
        assert spaces.drop_pin(loose, src, d)
        assert not spaces.file_batch([existing], dest)
        assert spaces.undo_filing() and direct(None) == [loose, shelf]
        assert spaces.name_of(b) == spaces.name_of(solo) == dest and not spaces.undo_filing()
        assert spaces.drop_pin(loose, src, d)
        assert spaces.file_batch([solo], tail) and spaces.undo_filing()
        assert spaces.name_of(loose) == src and spaces.name_of(solo) == dest and not spaces.undo_filing()

        # Moving one receipt member across another invalidates the *whole*
        # batch, even if the native order is subsequently restored.
        assert spaces.file_batch([b, solo], tail)
        original = tabs.indexOf(b)
        bar.moveTab(original, tabs.indexOf(solo))
        bar.moveTab(tabs.indexOf(b), original)
        assert not spaces.undo_filing() and spaces.name_of(b) == spaces.name_of(solo) == tail
        assert spaces.file_batch([left, b], dest)
        splits.separate(right)
        tabs.setCurrentWidget(left)
        splits.split(tabs.indexOf(right) + 1)
        assert not spaces.undo_filing() and all(spaces.name_of(t) == dest for t in (b, left, right))
        assert spaces.file_batch([shelf, left], tail)
        browser.close_tab(shelf)
        until(lambda: shelf not in browser.widgets(), 'Filed pin did not close')
        assert not spaces.undo_filing() and splits.partner(left) is right and spaces.name_of(left) == tail
        assert spaces.file_batch([fresh, newer], dest)
        fresh.set_pinned(False)
        tabs.setCurrentWidget(fresh)
        spaces.file_current(dest)
        assert not spaces.undo_filing() and spaces.name_of(newer) == dest
        assert spaces.file_batch([left, blank], dest)
        spaces.delete(tail)
        spaces.create(tail)
        assert not spaces.undo_filing() and spaces.name_of(blank) == dest

        # Save with a live receipt. Restore the workspace, not Undo, into a
        # different window. Manipulating its sleeping tabs must not wake them.
        sleepy = page()
        assert spaces.file_batch([loose, b], tail)
        original = browser.widgets()
        saved = spaces.snapshot(original)
        session = sessions.session_manager
        session.save('batch-filing', only_window=w.win_id)
        known = set(objreg.window_registry)
        session.load('batch-filing', temp=True)
        copy = objreg.window_registry[(set(objreg.window_registry) - known).pop()]
        clone, ctabs = copy._zen_spaces, copy.tabbed_browser
        cloned = ctabs.widgets()
        assert clone.snapshot(cloned) == saved and not clone.undo_filing()
        sleepers = [t for t in cloned if hasattr(t, '_pinned_restore')]
        targets = [cloned[original.index(t)] for t in (b, right, sleepy)]
        assert all(t in sleepers for t in targets)
        rejects(spaces.file_batch, [existing, targets[0]], src)
        assert spaces.snapshot(browser.widgets()) == saved
        assert clone.file_batch(targets, src) and all(hasattr(t, '_pinned_restore') for t in sleepers)
        assert clone.undo_filing() and ctabs.widgets() == cloned and clone.snapshot(cloned) == saved
        assert not targets[-1].data.pinned
        assert all(hasattr(t, '_pinned_restore') for t in sleepers)
        for action in (clone.unfile_batch, clone.unpin_batch):
            assert action(targets)
            assert all(hasattr(t, '_pinned_restore') for t in sleepers)
            assert clone.undo_filing() and ctabs.widgets() == cloned and clone.snapshot(cloned) == saved
            assert all(hasattr(t, '_pinned_restore') for t in sleepers)
        copy.close()

        run('open --private about:blank')
        private = until(lambda: next((win for win in objreg.window_registry.values() if win.is_private), None),
                        'Missing private window')
        ps = private._zen_spaces
        pt = private.tabbed_browser.widget.currentWidget()
        ps.create('Local')
        assert ps.file_batch([pt], 'Local') and not session._save_all(only_window=private.win_id)['windows']
        assert ps.undo_filing() and not pt.data.pinned and spaces.snapshot(browser.widgets()) == saved
        private.close()
        assert spaces.undo_filing() and spaces.name_of(loose) == src and spaces.name_of(b) == dest

        splits.activate(right)
        original = browser.widgets()
        for action in (spaces.unfile_batch, spaces.unpin_batch):
            selected.clear()
            browser.current_tab_changed.connect(record_selection)
            try:
                assert action([right])
                assert left.data.pinned == right.data.pinned == (action == spaces.unfile_batch)
                same_pair()
                assert spaces.undo_filing() and browser.widgets() == original
                assert left.data.pinned and right.data.pinned and spaces.name_of(left) == spaces.name_of(right) == dest
                same_pair()
            finally:
                browser.current_tab_changed.disconnect(record_selection)

        # Later edits to survivors belong to the user, including pins created
        # in the moved tabs' original folder. Undo only re-inserts its own pages.
        for action in (spaces.unfile_batch, spaces.unpin_batch):
            assert action([right, b])
            added = page(dest)
            bar.moveTab(tabs.indexOf(added), tabs.indexOf(existing))
            moved = {left, right, b}
            survivors = [t for t in browser.widgets() if t not in moved]
            assert spaces.undo_filing()
            assert [t for t in browser.widgets() if t not in moved] == survivors
            assert tabs.currentWidget() is added and splits.partner(left) is right
            assert all(t.data.pinned and spaces.name_of(t) == dest for t in moved)

        # An ordinary receipt member is just as editable as a pin. Moving it
        # away and back, or repinning it then unpinning, permanently voids Undo.
        assert spaces.unpin_batch([loose, b])
        slot = tabs.indexOf(loose)
        bar.moveTab(slot, tabs.indexOf(b))
        bar.moveTab(tabs.indexOf(loose), slot)
        assert not spaces.undo_filing()
        assert spaces.unpin_batch([existing])
        existing.set_pinned(True)
        existing.set_pinned(False)
        assert not spaces.undo_filing()
        # Exercise the actual commands with site icons visible only on pins.
        # Intercept the native getter rather than ever invoking the faulty Qt path.
        probe = page()
        reads = []
        probe._widget.icon = lambda: reads.append(True) or QIcon()
        run('set -t tabs.favicons.show pinned')
        art = QPixmap(16, 16)
        art.fill(QApplication.palette().highlight().color())
        logo = QIcon(art)
        probe._widget.iconChanged.emit(logo)
        def shown():
            return tabs.tabIcon(tabs.indexOf(probe))
        assert shown().isNull()
        run('space-mark')
        run('space-file ' + dest)
        assert spaces.name_of(probe) == dest and shown().cacheKey() == logo.cacheKey()
        run('space-mark')
        run('space-unfile')
        assert probe.data.pinned and spaces.name_of(probe) is None and shown().cacheKey() == logo.cacheKey()
        run('space-mark')
        run('space-unpin')
        assert not probe.data.pinned and shown().isNull()
        run('space-undo')
        assert probe.data.pinned and shown().cacheKey() == logo.cacheKey()
        probe._widget.iconChanged.emit(QIcon())
        assert shown().isNull() and not reads, 'Stale favicon or native favicon getter used'
        report.write_text('Mixed native filing, split identity, one-shot inverse, stale edits and privacy passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') + ' --renderer-process-limit=2'
    launch(__file__, __doc__)
