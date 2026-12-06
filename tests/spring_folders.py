"""Exercise spring-open folder drops with the native rail and pointer input.

Run: python tests/spring_folders.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import traceback

from workspaces import launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, Qt, QTimer
    from qutebrowser.qt.widgets import QApplication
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
            return QPoint(rect.left() + rect.width() * (3 if after else 1) // 4, rect.center().y())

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

        # Drop a represented pair into the leading half of the SECOND pin.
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

        # An empty folder has no member to aim for: release on its open title.
        press(single)
        move(heading(empty))
        until(lambda: not spaces.is_folded(empty), 'Empty heading never opened')
        assert record(empty).get('collapsed'), 'Empty peek persisted before release'
        release(heading(empty))
        assert spaces.name_of(single) == empty and record(empty)['tabs'] == [tabs.indexOf(single)]
        assert not record(empty).get('collapsed') and not row(single).isEmpty()
        assert [t for t in browser.widgets() if t is not single] == [t for t in expected if t is not single]

        # The trailing half of the first tile inserts after it, not before it
        # or at the folder's end. Check the entire native order, not just tiles.
        press(single)
        dst = slot(first, after=True)
        move(dst)
        release(dst)
        expected.remove(single)
        expected.insert(expected.index(first) + 1, single)
        assert list(browser.widgets()) == expected, 'After-slot drop misplaced the pin'
        assert spaces.name_of(single) == child and record(empty)['tabs'] == []
        assert record(child)['tabs'] == [tabs.indexOf(t) for t in (first, single, *pair, second)]

        # Refusing to spring a folded heading is not enough: a regular drag
        # must not enter either a tile slot or a heading that's already open.
        committed = snapshot()
        for dst in (slot(second, after=True), heading(empty)):
            press(ordinary)
            move(dst)
            release(dst)
            assert list(browser.widgets()) == expected and snapshot() == committed
            assert not ordinary.data.pinned and spaces.name_of(ordinary) is None

        # Append into unused grid space. The painted outline belongs to the
        # next vacant cell, not to the existing neighbor or the drag cursor.
        last_cell = row(second)
        pitch = row(single).left() - row(first).left()
        assert pitch > 0 and last_cell.top() > row(first).bottom()
        blank_cell = last_cell.translated(pitch, 0)
        strip = blank_cell.adjusted(0, 8, 4 - blank_cell.width(), -8)
        untouched = bar.grab(strip).toImage()
        press(direct)
        move(blank_cell.center())
        until(lambda: bar.grab(strip).toImage() != untouched, 'Empty-slot outline was not painted')
        release(blank_cell.center())
        assert spaces.name_of(direct) == child and tabs.indexOf(direct) == tabs.indexOf(second) + 1
        tabs.currentChanged.disconnect(selection_changed)
        assert not changes and tabs.currentWidget() is selected
        report.write_text('Native spring-folder cancellation, nested peeks, ordered pair and heading drops passed.\nPASS\n')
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
