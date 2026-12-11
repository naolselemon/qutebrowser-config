"""Exercise nested pinned folders in a disposable, offline native qutebrowser.

Run: python tests/nested_spaces.py [--config /path/to/config.py]
"""

import os
from pathlib import Path
import traceback

from workspaces import launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import sessions
    from qutebrowser.qt.core import Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import message, objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    legacy = 'Map%2F100%25'  # One old literal name, not two components.
    percent = 'Map/100%25'
    branch = 'Map/Field Book'
    deep = branch + '/Daily Log'
    other = 'Elsewhere/Daily Log'
    labels = {'Map/100%', 'Map', '100%', 'Field Book', 'Daily Log', 'Elsewhere'}

    try:
        window = next(iter(objreg.window_registry.values()))
        browser = window.tabbed_browser
        tabs = browser.widget
        blank = tabs.currentWidget()
        bar = tabs.tab_bar()
        run = CommandRunner(window.win_id).run
        window.resize(1200, 990)
        window.show()
        run('set tabs.show always')
        run('set tabs.width 280')
        run('set messages.timeout 50')
        until(lambda: bar.isVisible() and bar.width() == 280, 'Shelf not visible')

        def page(title, path=None):
            file = root / (title + '.html')
            file.write_text(f'<!doctype html><title>{title}</title><p>{title}</p>')
            tab = browser.tabopen(QUrl.fromLocalFile(str(file)), background=False)
            until(lambda: tab._widget.page().title() == title, 'Failed to load ' + title)
            run('tab-pin' if path is None else 'space-add ' + path)
            return tab

        def rejects(command):
            try:
                run(command)
            except cmdutils.CommandError as exc:
                return str(exc)
            raise AssertionError('Expected rejection: ' + command)

        def headings():
            text = rail_text(bar, body=True)
            rows = sorted(((label, pt) for label, pt in text if label in labels), key=lambda row: row[1].y())
            result = []
            for label, pt in rows:
                counts = [int(s) for s, q in text if s.isdecimal() and q.x() > pt.x() and abs(q.y() - pt.y()) < 5]
                assert len(counts) == 1, ('Missing or ambiguous folder badge', label, pt, text)
                result.append((label, counts[0], pt))
            return result

        def expect(*rows):
            actual = [(label, count) for label, count, _ in headings()]
            assert actual == list(rows), (actual, rows)

        def click(label, nth=0):
            point = [pt for name, _, pt in headings() if name == label][nth]
            assert bar.rect().contains(point), ('Folder outside shelf', label, point)
            QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, pos=bar.mapTo(window, point))

        def tile(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))

        old_pin = page('Legacy')
        spaces = window._zen_spaces
        spaces.restore([{'name': 'Map/100%', 'tabs': [tabs.indexOf(old_pin)]}], browser.widgets())
        assert spaces.name_of(old_pin) == legacy
        run('space-create Map / 100%25')
        run('space-create ' + other)
        run('space-create Map / Field Book / Daily Log')
        snapshot = spaces.snapshot(browser.widgets())
        for bad in ('/Bad', 'New/Branch/', 'New/ /Leaf', 'New//Leaf', deep, legacy, percent):
            rejects('space-create ' + bad)
            assert spaces.snapshot(browser.widgets()) == snapshot, ('Partly created folder', bad)
        assert tabs.count() == 2, 'Folder created a synthetic tab'

        # Read the real completion view, not the backing folder dictionary.
        run('cmd-set-text :space-add Map')

        def completions():
            view = window._completion
            model = view.model()
            if not view.isVisible() or model is None:
                return set()
            return {model.index(row, 0, category).data()
                    for i in range(model.rowCount()) for category in (model.index(i, 0),)
                    for row in range(model.rowCount(category))}

        until(lambda: {legacy, percent, branch, deep} <= completions(), 'Missing distinct paths in native completion')
        run('mode-leave')

        # File in a deliberately different order than the tree. Field Book has
        # no direct pins: both its hit target and its count must come from below.
        sibling = page('Sibling', other)
        left = page('Left', deep)
        right = page('Right', deep)
        tabs.setCurrentWidget(left)
        run(f'tab-split {tabs.indexOf(right) + 1}')
        third = page('Third', deep)
        escaped = page('Percent', percent)
        direct = page('Map page', 'Map')
        loose = page('Loose', other)
        run('space-remove')
        native = browser.widgets()
        assert len(native) == 9 and set(native) == {blank, old_pin, sibling, left, right, third, escaped, direct, loose}
        assert [spaces.name_of(t) for t in native[:-1]] == [None, legacy, 'Map', percent, deep, deep, deep, other]
        assert native[0] is loose and native[-1] is blank and all(t.data.pinned for t in native[:-1])
        all_rows = [('Map/100%', 1), ('Map', 5), ('100%', 1), ('Field Book', 3),
                    ('Daily Log', 3), ('Elsewhere', 1), ('Daily Log', 1)]
        expect(*all_rows)
        listing = []
        connection = message.global_bridge.show_message.connect(listing.append)
        try:
            run('space-list')
        finally:
            message.global_bridge.show_message.disconnect(connection)
        assert listing[-1].text.splitlines() == [
            f'{path} · {count}' for path, count in
            ((legacy, 1), ('Map', 5), (percent, 1), (branch, 3), (deep, 3), ('Elsewhere', 1), (other, 1))]
        points = [p for name, _, p in headings() if name == 'Daily Log']
        assert points[0].x() > points[1].x(), 'Nested leaf was not indented relative to shallower namesake'
        visible_pair = [t for t in (left, right) if not tile(t).isEmpty()]
        assert len(visible_pair) == 1
        cell = tile(visible_pair[0])
        assert cell.bottom() < tile(third).top() and cell.left() == tile(third).left()
        assert cell.width() == tile(third).width() and cell.width() > bar.width() // 2
        assert tile(direct).bottom() < tile(escaped).top() < cell.top() < tile(sibling).top()

        tabs.setCurrentWidget(left)
        engine_pages = [t._widget.page() for t in (left, right)]
        click('Daily Log')
        expect(*all_rows)
        assert spaces.names[deep] and not spaces.names[other]
        assert all(tile(t).isEmpty() for t in (left, right, third)) and not tile(sibling).isEmpty()
        click('Field Book')
        expect(*all_rows[:4], *all_rows[5:])
        click('Map')
        expect(*all_rows[:2], *all_rows[5:])
        assert all(tile(t).isEmpty() for t in (direct, escaped, left, right, third))
        assert all(not tile(t).isEmpty() for t in (old_pin, loose, sibling))
        assert spaces.names[deep] and spaces.names[branch] and spaces.names['Map']
        click('Map')
        expect(*all_rows[:4], *all_rows[5:])
        click('Field Book')
        expect(*all_rows)
        assert tile(third).isEmpty() and spaces.names[deep]
        click('Daily Log', 1)
        assert spaces.names[other] and tile(sibling).isEmpty()
        click('Field Book')
        assert tabs.currentWidget() is left and [t._widget.page() for t in (left, right)] == engine_pages
        assert all(window._zen_splits.is_visible(t) for t in (left, right))

        # Assert the actual wire representation, including legacy root spelling,
        # rather than letting two mutually incompatible save/load changes agree.
        def record(parts, members=(), collapsed=False):
            result = {'name': parts[0]} if len(parts) == 1 else {'path': list(parts)}
            result['tabs'] = sorted(tabs.indexOf(t) for t in members)
            if collapsed:
                result['collapsed'] = True
            return result

        expected_rows = [record(('Map/100%',), (old_pin,)), record(('Map',), (direct,)),
                         record(('Map', '100%'), (escaped,)), record(('Map', 'Field Book'), collapsed=True),
                         record(('Map', 'Field Book', 'Daily Log'), (left, right, third), True),
                         record(('Elsewhere',)), record(('Elsewhere', 'Daily Log'), (sibling,), True)]
        saved_rows = spaces.snapshot(native)
        assert len(saved_rows) == len(expected_rows) and all(row in saved_rows for row in expected_rows)
        session = sessions.session_manager
        session.save('nested', only_window=window.win_id)
        previous = set(objreg.window_registry)
        session.load('nested', temp=True)
        win2 = objreg.window_registry[(set(objreg.window_registry) - previous).pop()]
        b2 = win2.tabbed_browser
        restored = b2.widgets()
        selected = b2.widget.currentWidget()
        sleepers = [t for t in restored if t.data.pinned]
        rrun = CommandRunner(win2.win_id).run

        def unchanged_sleepers():
            assert len(restored) == len(native) and set(b2.widgets()) == set(restored)
            assert b2.widget.currentWidget() is selected and not selected.data.pinned
            assert len(sleepers) == 8 and all(t.data.pinned and hasattr(t, '_pinned_restore') for t in sleepers)
            assert all(not t._widget.page().url().isLocalFile() for t in sleepers), 'Fold or reload woke a real page'

        unchanged_sleepers()
        assert win2._zen_spaces.snapshot(restored) == saved_rows
        restored_left, restored_right = (restored[tabs.indexOf(t)] for t in (left, right))
        assert win2._zen_splits.partner(restored_left) is restored_right
        rrun('space-toggle Map')
        rrun('config-source')
        rrun('set tabs.show always')
        bar2 = b2.widget.tab_bar()
        until(lambda: 'Map' in dict(rail_text(bar2, body=True)), 'Reloaded tree never painted')
        assert 'Field Book' not in dict(rail_text(bar2, body=True))
        assert [win2._zen_spaces.names[p] for p in ('Map', branch, deep, other)] == [True] * 4
        rrun('space-toggle Map')
        assert win2._zen_spaces.snapshot(b2.widgets()) == saved_rows
        unchanged_sleepers()
        win2.close()
        window.activateWindow()

        # Hot source replaced the original window's controller too. Refusals
        # and deletes must preserve tab identity, selection, and live split.
        spaces = window._zen_spaces
        for parent in ('Map', branch):
            reason = rejects('space-delete ' + parent)
            assert any(s in reason.lower() for s in ('child', 'subfolder', 'subspace', 'not empty', 'nested')), reason
            assert spaces.snapshot(browser.widgets()) == saved_rows
        for command in ('space-toggle', 'space-add', 'space-delete'):
            rejects(command + ' Daily Log')
        run('space-delete ' + deep)
        assert deep not in spaces.names and all(spaces.name_of(t) == branch for t in (left, right, third))
        run('space-delete ' + branch)
        assert all(spaces.name_of(t) == 'Map' for t in (left, right, third))
        run('space-delete ' + legacy)
        assert spaces.name_of(old_pin) is None and spaces.name_of(escaped) == percent
        assert set(browser.widgets()) == set(native) and all(t.data.pinned for t in native if t is not blank)
        assert tabs.currentWidget() is left and window._zen_splits.partner(left) is right
        assert [t._widget.page() for t in (left, right)] == engine_pages
        expect(('Map', 5), ('100%', 1), ('Elsewhere', 1), ('Daily Log', 1))
        report.write_text('Native nested commands, completion, shelf, migration, save/restore, reload and deletion passed.\nPASS\n')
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
