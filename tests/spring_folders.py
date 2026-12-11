"""Exercise spring-open folder drops with the native rail and pointer input.

Run: python tests/spring_folders.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import traceback
from unittest.mock import patch

from workspaces import launch, rail_text, source_file, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, Qt, QTimer
    from qutebrowser.qt.widgets import QApplication, QToolButton
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        browser = window.tabbed_browser
        tabs, spaces, splits = browser.widget, window._zen_spaces, window._zen_splits
        bar = tabs.tab_bar()
        run = CommandRunner(window.win_id).run
        window.resize(1200, 900)
        window.show()
        window.activateWindow()
        run('set tabs.show always')
        run('set tabs.width 265')
        run('set messages.timeout 50')
        until(lambda: bar.isVisible() and bar.width() == 265, 'Pinned rail did not open')
        parent, child, empty = 'Atlas', 'Atlas/Maps', 'Inbox'
        run('space-create ' + child)
        run('space-create ' + empty)

        selected = tabs.currentWidget()

        def pin(path=None):
            tab = browser.tabopen(background=False, related=False)
            run('tab-pin' if path is None else 'space-add ' + path)
            return tab

        single, left, right = pin(), pin(), pin()
        tabs.setCurrentWidget(left)
        run(f'tab-split {tabs.indexOf(right) + 1}')
        tail = pin()  # Keep an actual loose pin on each side of the split.
        direct = pin(parent)
        maps = [pin(child), pin(child)]
        ordinary = browser.tabopen(background=True, related=False)
        tabs.setCurrentWidget(selected)
        for path in (child, parent, empty):
            run('space-toggle ' + path)

        def row(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        def label(text):
            return next((pt for name, pt in rail_text(bar, body=True) if name == text and bar.rect().contains(pt)), None)

        def heading(text):
            return until(lambda: label(text), 'Heading not painted: ' + text)

        def point(pt):
            assert pt is not None and bar.rect().contains(pt), ('Outside rail', pt)
            return bar.mapTo(window, pt)

        button = Qt.MouseButton.LeftButton
        handle = window.windowHandle()

        def press(tab):
            assert not row(tab).isEmpty(), 'Drag source not visible'
            QTest.mousePress(handle, button, pos=point(row(tab).center()))

        def move(pt):
            QTest.mouseMove(handle, pos=point(pt))

        def release(pt):
            QTest.mouseRelease(handle, button, pos=point(pt))

        def slot(tab, *, after):
            rect = row(tab)
            assert not rect.isEmpty(), 'Drop neighbor not visible'
            quarter = 3 if after else 1
            if spaces.name_of(tab) is not None:
                return QPoint(rect.center().x(), rect.top() + rect.height() * quarter // 4)
            return QPoint(rect.left() + rect.width() * quarter // 4, rect.center().y())

        def drop(tab, pt):
            press(tab)
            move(pt)
            release(pt)

        def action():
            return next((w for w in window._messageview.findChildren(QToolButton)
                         if w.text() == 'Undo' and w.isVisible()), None)

        def click(widget):
            def hit():
                pt = widget.mapTo(window, widget.rect().center())
                return pt if window.childAt(pt) is widget else None
            QTest.mouseClick(handle, button, pos=until(hit, 'Toast button is not hittable'))

        def no_undo():
            assert action() is None, 'An unavailable move still offers Undo'
            try:
                run('space-undo')
            except cmdutils.CommandError:
                return
            raise AssertionError('A consumed or invalidated filing could still be undone')

        def snapshot():
            return spaces.snapshot(browser.widgets())

        def record(path):
            return next(r for r in snapshot() if '/'.join(r.get('path', [r.get('name')])) == path)

        def folded():
            return label('Maps') is None and row(direct).isEmpty() and all(row(t).isEmpty() for t in maps)

        until(lambda: label(parent) and folded(), 'Initial parent not folded')
        initial = list(browser.widgets())
        saved = snapshot()
        pair = sorted((left, right), key=tabs.indexOf)
        first, second = sorted(maps, key=tabs.indexOf)
        assert initial[:4] == [single, *pair, tail], 'Split fixture did not start in a middle slot'
        changes = []
        def selection_changed(index):
            if tabs.widget(index) is not selected:
                changes.append(index)
        tabs.currentChanged.connect(selection_changed)

        def unchanged():
            assert snapshot() == saved, 'Temporary disclosure or membership reached the session snapshot'
            assert list(browser.widgets()) == initial, 'Hover or cancelled drop reordered native tabs'
            assert not changes and tabs.currentWidget() is selected, 'Drag changed active page'

        def peek_parent():
            move(heading(parent))
            until(lambda: label('Maps') and not row(direct).isEmpty(), 'Dwell did not reveal parent')
            assert all(row(t).isEmpty() for t in maps), 'Parent dwell opened folded child too'
            unchanged()

        def peek_child():
            move(heading('Maps'))
            until(lambda: all(not row(t).isEmpty() for t in maps), 'Dwell did not reveal child pins')
            unchanged()

        # Appending uses the trailing edge, never a phantom column.
        last_cell = row(tail)
        target = slot(tail, after=True)
        strip = last_cell.adjusted(last_cell.width(), 10, 6, -10)
        untouched = bar.grab(strip).toImage()
        press(single)
        move(target)
        until(lambda: bar.grab(strip).toImage() != untouched, 'Trailing drop guide was not painted')
        release(target)
        assert tabs.indexOf(single) == tabs.indexOf(tail) + 1
        run('space-undo')
        unchanged()

        # A short hover, even followed by release on the heading, cannot file.
        press(single)
        move(heading(parent))
        QTest.qWait(240)
        assert folded(), 'Parent opened during brief hover'
        release(heading(parent))
        unchanged()

        # Each level owns its own lifetime. Leaving Maps for a direct Atlas
        # pin closes only Maps; leaving Atlas for the shelf closes Atlas too.
        press(single)
        peek_parent()
        peek_child()
        move(row(direct).center())
        until(lambda: all(row(t).isEmpty() for t in maps), 'Child stayed open outside its subtree')
        assert label('Maps') and not row(direct).isEmpty(), 'Child exit also closed parent'
        move(row(single).center())
        until(folded, 'Parent stayed open after leaving its subtree')
        release(row(single).center())
        unchanged()

        # Escape cancels even while the pointer remains over a valid slot.
        press(single)
        peek_parent()
        dst = slot(direct, after=True)
        move(dst)
        QTest.keyClick(handle, Qt.Key.Key_Escape)
        until(folded, 'Escape did not cancel the peek')
        release(dst)
        unchanged()

        # Recompute the regular row after collapsing: shelf disclosure changes
        # the actual screen coordinate of every row below it.
        press(single)
        peek_parent()
        move(row(ordinary).center())
        until(folded, 'Leaving for an ordinary row did not restore disclosure')
        move(row(ordinary).center())
        release(row(ordinary).center())
        unchanged()

        press(ordinary)
        move(heading(parent))
        QTest.qWait(825)  # Past the full dwell; ordinary tabs may not spring folders.
        assert folded(), 'An unpinned drag opened a folder'
        release(heading(parent))
        unchanged()
        assert not ordinary.data.pinned and spaces.name_of(ordinary) is None
        no_undo()

        # Drop a represented pair into the upper half of the SECOND pin.
        # Appending, prepending, or moving only the painted half would all fail.
        representative, = [tab for tab in pair if not row(tab).isEmpty()]
        press(representative)
        peek_parent()
        peek_child()
        dst = slot(second, after=False)
        move(dst)
        release(dst)
        expected = [t for t in initial if t not in pair]
        at = expected.index(second)
        expected[at:at] = pair
        assert list(browser.widgets()) == expected, 'Before-slot drop did not move the intact pair in order'
        assert splits.partner(left) is right and splits.partner(right) is left
        assert all(spaces.name_of(t) == child for t in pair)
        assert record(child)['tabs'] == [tabs.indexOf(t) for t in (first, *pair, second)]
        assert not record(child).get('collapsed') and not record(parent).get('collapsed')
        assert record(empty).get('collapsed'), 'Success expanded an unrelated folder'
        assert label('Maps') and all(not row(t).isEmpty() for t in maps)
        assert not changes and tabs.currentWidget() is selected

        undo = until(action, 'Drop did not offer an Undo button')
        # Dropping back into the same slot (or releasing an ordinary tab here)
        # does not replace or clear the original receipt.
        drop(representative, slot(second, after=False))
        drop(ordinary, slot(first, after=False))
        assert action() is undo and list(browser.widgets()) == expected
        click(undo)
        until(folded, 'Undo did not restore the spring-open branch')
        unchanged()  # Both live pages return between single and tail, not to the end.
        assert splits.partner(left) is right and all(spaces.name_of(t) is None for t in pair)
        no_undo()

        press(representative)
        peek_parent()
        peek_child()
        dst = slot(second, after=False)
        move(dst)
        release(dst)

        # An empty folder has no member to aim for: release on its open title.
        press(single)
        move(heading(empty))
        until(lambda: not spaces.is_folded(empty), 'Empty heading never opened')
        assert record(empty).get('collapsed'), 'Empty peek persisted before release'
        view = window._messageview
        with patch.object(view, 'show_filing', wraps=view.show_filing) as notify:
            release(heading(empty))
            old_click = notify.call_args.args[1]
        assert spaces.name_of(single) == empty and record(empty)['tabs'] == [tabs.indexOf(single)]
        assert not record(empty).get('collapsed') and not row(single).isEmpty()
        assert [t for t in browser.widgets() if t is not single] == [t for t in expected if t is not single]

        # The lower half of the first row inserts after it, not before it
        # or at the folder's end. Check the entire native order, not just rows.
        press(single)
        dst = slot(first, after=True)
        move(dst)
        release(dst)
        expected.remove(single)
        expected.insert(expected.index(first) + 1, single)
        assert list(browser.widgets()) == expected, 'After-slot drop misplaced the pin'
        assert spaces.name_of(single) == child and record(empty)['tabs'] == []
        assert record(child)['tabs'] == [tabs.indexOf(t) for t in (first, single, *pair, second)]
        old_click()  # A stale action may not undo the next drop, even of the very same tab.
        assert spaces.name_of(single) == child and list(browser.widgets()) == expected

        # Refusing to spring a folded heading is not enough: a regular drag
        # must not enter either a tile slot or a heading that's already open.
        committed = snapshot()
        for dst in (slot(second, after=True), heading(empty)):
            press(ordinary)
            move(dst)
            release(dst)
            assert list(browser.widgets()) == expected and snapshot() == committed
            assert not ordinary.data.pinned and spaces.name_of(ordinary) is None

        # A folder has no vacant columns: the last row's lower half appends.
        dst = slot(second, after=True)
        press(direct)
        move(dst)
        guide = bar._zen_rail_drop_guide
        until(guide.isVisible, 'No row drop guide')
        assert guide.width() > guide.height() and guide.geometry().center().y() > dst.y()
        release(dst)
        assert spaces.name_of(direct) == child and tabs.indexOf(direct) == tabs.indexOf(second) + 1
        tabs.currentChanged.disconnect(selection_changed)
        assert not changes and tabs.currentWidget() is selected

        # Dismissing just this toast leaves :space-undo available. An empty
        # origin group still has a canonical position ahead of its child.
        undo = until(action, 'Missing Undo after appended drop')
        dismiss, = (w for w in undo.parentWidget().findChildren(QToolButton)
                    if w.accessibleName() == 'Dismiss notification')
        click(dismiss)
        assert action() is None
        run('space-undo')
        assert list(browser.widgets()) == expected and snapshot() == committed
        assert tabs.currentWidget() is selected
        no_undo()

        # Reorder *within* Maps; then close the old preceding neighbor. A
        # numeric index or a whole-window restore would resurrect/misplace a tab.
        drop(single, slot(second, after=True))
        assert tabs.indexOf(single) == tabs.indexOf(second) + 1
        browser.close_tab(first)
        until(lambda: first not in browser.widgets(), 'Unrelated neighbor did not close')
        expected.remove(first)
        run('space-undo')
        assert list(browser.widgets()) == expected and spaces.name_of(single) == child
        assert tabs.currentWidget() is selected

        # Fold state manually chosen after the drop wins, even if toggled
        # twice. An independently toggled sibling is not in the inverse either.
        run('space-toggle ' + empty)
        press(single)
        move(heading(empty))
        until(lambda: not spaces.is_folded(empty), 'Destination did not spring open again')
        release(heading(empty))
        run('space-toggle ' + empty)
        run('space-toggle ' + empty)
        run('space-toggle ' + child)
        run('space-undo')
        assert not spaces.is_folded(empty) and spaces.is_folded(child)
        assert list(browser.widgets()) == expected and spaces.name_of(single) == child
        run('space-toggle ' + child)

        # Removing and recreating either endpoint must not revive a receipt.
        drop(single, heading(empty))
        drop(single, slot(second, after=False))
        run('space-delete ' + empty)
        run('space-create ' + empty)
        no_undo()
        assert spaces.name_of(single) == child
        drop(single, heading(empty))
        run('space-delete ' + empty)
        run('space-create ' + empty)
        no_undo()
        assert single.data.pinned and spaces.name_of(single) is None

        drop(single, heading(empty))
        tabs.setCurrentWidget(single)
        run('space-add ' + child)
        run('space-add ' + empty)
        no_undo()  # A later explicit refile, even away and back.
        drop(single, slot(second, after=True))
        run('tab-pin')
        run('space-add ' + child)
        no_undo()

        drop(representative, heading(empty))
        tabs.setCurrentWidget(representative)
        run('split-separate')
        assert splits.partner(representative) is None and all(spaces.name_of(t) == empty for t in pair)
        mate = right if representative is left else left
        run(f'tab-split {tabs.indexOf(mate) + 1}')
        no_undo()  # Same tabs, new pairing.

        drop(single, heading(empty))
        browser.close_tab(single)
        until(lambda: single not in browser.widgets(), 'Filed tab did not close')
        no_undo()
        drop(representative, slot(tail, after=False))
        ordered = list(browser.widgets())
        spaces.restore(snapshot(), ordered)
        no_undo()
        assert list(browser.widgets()) == ordered and all(spaces.name_of(t) is None for t in pair)
        drop(tail, slot(representative, after=False))
        assert tabs.indexOf(tail) < min(map(tabs.indexOf, pair))
        run('space-undo')
        assert list(browser.widgets()) == ordered
        drop(tail, slot(representative, after=False))
        reordered = list(browser.widgets())
        assert reordered != ordered
        run(source_file(Path(os.environ['QUTE_TEST_CONFIG']).parent / 'workspace/tab_spaces.py'))
        no_undo()
        assert list(browser.widgets()) == reordered
        report.write_text('Native spring folders, live pair drops, one-shot filing Undo and invalidation passed.\nPASS\n')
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
