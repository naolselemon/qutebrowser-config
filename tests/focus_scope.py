"""Exercise Folder Focus against native tabs, split pairs, folder edits and sessions.

Run: python tests/focus_scope.py [--config /path/to/config.py]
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
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        w = next(iter(objreg.window_registry.values()))
        browser, spaces, splits = w.tabbed_browser, w._zen_spaces, w._zen_splits
        tabs = browser.widget
        bar = tabs.tab_bar()
        blank = tabs.currentWidget()
        run = CommandRunner(w.win_id).run
        run('set tabs.show always')
        run('set messages.timeout 0')
        until(bar.isVisible, 'Rail did not appear')

        def page(title, group=None):
            path = root / (title + '.html')
            path.write_text('<!doctype html><title>' + title + '</title>')
            tab = browser.tabopen(QUrl.fromLocalFile(str(path)), background=False)
            until(lambda: tab._widget.page().title() == title, 'Page did not load: ' + title)
            run('tab-pin' if group is None else 'space-add ' + group)
            return tab

        def snapshot():
            return spaces.snapshot(browser.widgets())

        def native():
            return [(t, bar.isTabVisible(i), t._widget.page()) for i, t in enumerate(browser.widgets())]

        folder = 'Atlas/Log%2FBook'
        child = folder + '/Plans'
        empty = child + '/Empty'
        other = folder + 'case'  # A string prefix is not a subtree boundary.
        for path in (empty, other, 'Locker'):
            spaces.create(path)
        loose = page('Loose')
        direct = page('Direct', folder)
        left = page('Left', child)
        right = page('Right', child)
        outsider = page('Elsewhere', other)
        tabs.setCurrentWidget(left)
        run(f'tab-split {tabs.indexOf(right) + 1}')
        tabs.setCurrentWidget(blank)
        spaces.toggle(folder)
        spaces.toggle('Atlas')
        original, saved = native(), snapshot()
        spaces.focus_folder(' Atlas / Log%2fBook ')
        assert spaces.focus_root == folder and tabs.currentWidget() is blank
        assert native() == original and splits.partner(left) is right
        assert spaces.pin_total == 5 and spaces.shelf_has_pins and not spaces.loose_rows and not spaces.loose_total
        assert spaces.counts['Atlas'] == 4 and spaces.counts[other] == 1
        assert set(spaces.heading_slots) == {folder, child, empty}
        assert not spaces.is_folded(folder) and not spaces.is_folded(child)
        assert snapshot() == saved
        inside = {tabs.indexOf(t) for t in (direct, left, right)}
        visible = tuple(i for i in sorted(inside) if bar.isTabVisible(i))
        assert len(visible) == 2 and spaces.visible_indices == visible
        assert set(spaces.grid) == set(visible)
        assert [spaces.outside_focus(i) for i in range(tabs.count())] == [i not in inside for i in range(tabs.count())]
        assert all(bar._zen_rail_rect(tabs.indexOf(t)).isEmpty() for t in (loose, outsider, blank))
        assert [n for _, n in spaces.paint_rows] == [2, 3], 'Focus renumbered the native tiles'
        try:
            spaces.focus_folder('Missing')
        except cmdutils.CommandError:
            pass
        else:
            raise AssertionError('Accepted missing focus root')
        assert spaces.focus_root == folder and native() == original

        # Folds, spring-open previews and their drop receipts live in the
        # projection. Undo may run before or after that projection is gone.
        spaces.toggle(folder)
        spaces.toggle(child)
        assert spaces.is_folded(child) and empty not in spaces.heading_slots
        assert spaces.counts[child] == 2 and set(spaces.grid) == {tabs.indexOf(direct)}
        assert not spaces.drop_pin(direct, None) and not spaces.drop_pin(direct, other)
        assert not spaces.drop_pin(outsider, folder) and snapshot() == saved
        spaces.preview_folders((child,))
        assert not spaces.is_folded(child) and snapshot() == saved
        assert spaces.drop_pin(direct, child) and spaces.name_of(direct) == child
        assert spaces.undo_filing() and spaces.is_folded(child)
        assert spaces.name_of(direct) == folder and snapshot() == saved and native() == original
        spaces.preview_folders((child,))
        assert spaces.drop_pin(direct, child)
        spaces.leave_focus()
        assert spaces.undo_filing() and not spaces.is_folded(child)
        assert spaces.is_folded('Atlas') and spaces.is_folded(folder) and snapshot() == saved
        assert native() == original and tabs.currentWidget() is blank

        # Saving a focused window exports the durable tree, all pins and the
        # hidden native split mate. Loading it cannot inherit this projection.
        spaces.focus_folder(folder)
        spaces.toggle(child)
        session = sessions.session_manager
        session.save('folder-focus', only_window=w.win_id)
        previous = set(objreg.window_registry)
        session.load('folder-focus', temp=True)
        restored = objreg.window_registry[(set(objreg.window_registry) - previous).pop()]
        rt = restored.tabbed_browser.widgets()
        rs = restored._zen_spaces
        assert rs.focus_root is None and rs.snapshot(rt) == saved
        assert restored._zen_splits.partner(rt[tabs.indexOf(left)]) is rt[tabs.indexOf(right)]
        assert spaces.focus_root == folder and tabs.currentWidget() is blank
        rs.focus_folder(empty)
        rs.restore([{'name': 'Replacement', 'tabs': []}], rt)
        assert rs.focus_root is None and set(rs.names) == {'Replacement'}
        assert all(hasattr(t, '_pinned_restore') for t in rt if t.data.pinned)
        restored.close()

        # Even a nested empty subtree needs a heading band. Its host is *not*
        # a pin tile or an ordinary row and can be a real pin from another group.
        tabs.setCurrentWidget(left)
        paired = native()
        spaces.focus_folder(empty)
        assert native() == paired and tabs.currentWidget() is left
        assert splits.partner(left) is right and all(splits.is_visible(t) for t in (left, right))
        assert spaces.pin_total == 5 and not spaces.shelf_has_pins and not spaces.grid and not spaces.paint_rows
        assert spaces.visible_indices == (spaces.first,) and spaces.first == spaces.last
        assert bar.isTabVisible(spaces.first) and spaces.before[spaces.first] == ((empty, 0),)
        assert all(spaces.outside_focus(i) and bar._zen_rail_rect(i).isEmpty() for i in range(tabs.count()))
        assert snapshot() == saved

        # Rekey both focus and its temporary folds. Undo works on today's
        # subtree: a newly-created child survives, and no old path stays live.
        spaces.rename('Atlas', 'Archive')
        assert spaces.focus_root == empty.replace('Atlas', 'Archive') and native() == paired
        assert spaces.undo_filing() and spaces.focus_root == empty
        spaces.focus_folder(folder)
        assert spaces.is_folded(child)
        spaces.move(folder, 'Locker')
        moved = 'Locker/Log%2FBook'
        assert spaces.focus_root == moved and spaces.is_folded(moved + '/Plans')
        spaces.create(moved + '/Added')
        assert spaces.undo_filing() and spaces.focus_root == folder and spaces.is_folded(child)
        assert folder + '/Added' in spaces.names and spaces.name_of(direct) == folder
        spaces.focus_folder(empty)
        spaces.delete(empty)
        assert spaces.focus_root is None and empty not in spaces.names and folder + '/Added' in spaces.names
        assert spaces.is_folded('Atlas') and spaces.is_folded(folder) and not spaces.is_folded(child)
        assert tabs.currentWidget() is left and splits.partner(left) is right
        assert native() == paired

        # Config-source discards the temporary filter, not the durable edits.
        spaces.focus_folder(child)
        edited = snapshot()
        run('config-source ' + os.environ['QUTE_TEST_CONFIG'])
        spaces = w._zen_spaces
        assert spaces.focus_root is None and snapshot() == edited and tabs.currentWidget() is left
        assert native() == paired and w._zen_splits.partner(left) is right
        report.write_text('Native focused projection, spring drops, edits, empty folders, splits and sessions passed.\nPASS\n')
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
