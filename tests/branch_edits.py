"""Exercise pin-folder branch edits and their inverse in an offline native browser.

Run: python tests/branch_edits.py [--config /path/to/config.py]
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
    from qutebrowser.qt.widgets import QApplication, QToolButton
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        w = next(iter(objreg.window_registry.values()))
        run = CommandRunner(w.win_id).run
        browser, spaces, splits = w.tabbed_browser, w._zen_spaces, w._zen_splits
        tabs = browser.widget
        blank = tabs.currentWidget()
        bar = tabs.tab_bar()
        w.resize(1000, 560)
        run('set tabs.show always')
        run('set messages.timeout 0')
        until(bar.isVisible, 'Rail did not appear')

        def page(title, group):
            path = root / (title + '.html')
            path.write_text('<!doctype html><title>' + title + '</title>')
            tab = browser.tabopen(QUrl.fromLocalFile(str(path)), background=False)
            until(lambda: tab._widget.page().title() == title, 'Page did not load: ' + title)
            run('tab-pin' if group is None else 'space-add ' + group)
            return tab

        def rejects(action, *args):
            try:
                action(*args)
            except cmdutils.CommandError:
                return
            raise AssertionError(f'Accepted invalid edit: {args}')

        def snapshot():
            return spaces.snapshot(browser.widgets())

        def action():
            return next((b for b in w._messageview.findChildren(QToolButton)
                         if b.text() == 'Undo' and b.isVisible()), None)

        suffix = '/Day One/Notes%2F50%25'
        deep = 'Work' + suffix
        for path in ('Trim', 'Keep', deep, 'Work/Empty', 'Workbench/Day One', 'Locker/Work', 'Tail'):
            spaces.create(path)
        loose = page('Loose', None)
        outside = page('Elsewhere', 'Workbench/Day One')
        direct = page('Direct', 'Work')
        left = page('Left', deep)
        right = page('Right', deep)
        tabs.setCurrentWidget(left)
        run(f'tab-split {tabs.indexOf(right) + 1}')
        pages = [tab._widget.page() for tab in (left, right)]

        def intact():
            assert tabs.currentWidget() is left and splits.partner(left) is right
            assert all(splits.is_visible(t) for t in (left, right))
            assert [tab._widget.page() for tab in (left, right)] == pages
            assert tabs.indexOf(right) == tabs.indexOf(left) + 1
            assert spaces.name_of(outside) == 'Workbench/Day One'
            assert set(browser.widgets()) == {blank, loose, direct, left, right, outside}

        initial = snapshot()
        for action_fn, args in ((spaces.move, ('Work', 'Work/Day One')),
                                (spaces.move, ('Work', 'Work')), (spaces.move, ('Work', '/')),
                                (spaces.move, ('Work', 'Locker')), (spaces.move, ('Work', 'Absent')),
                                (spaces.move, ('Missing', 'Work')), (spaces.rename, ('Work', 'Workbench')),
                                (spaces.rename, ('Work', '/')), (spaces.rename, ('Work', 'Bad/Leaf')),
                                (spaces.rename, ('Work', 'Wrong%')), (spaces.rename, ('Work', ' '))):
            rejects(action_fn, *args)
            assert snapshot() == initial and not spaces.undo_filing()

        # A later rename supersedes the pin receipt but not what the drop did.
        assert spaces.drop_pin(loose, 'Work')
        first_action = until(action, 'Missing drop action')
        spaces.toggle(deep)
        spaces.preview_folders((deep,))
        order = list(browser.widgets())
        edited = 'Field%2FBook 50%25'
        spaces.rename('Work', 'Field%2fBook 50%25')
        intact()
        assert list(browser.widgets()) == order and not spaces.previewed
        assert list(spaces.names) == ['Trim', 'Keep', edited, edited + '/Day One', edited + suffix,
                                      edited + '/Empty', 'Workbench', 'Workbench/Day One', 'Locker',
                                      'Locker/Work', 'Tail']
        assert spaces.name_of(left) == spaces.name_of(right) == edited + suffix
        assert spaces.is_folded(edited + suffix) and spaces.counts[edited] == 4
        assert {'path': ['Field/Book 50%', 'Day One', 'Notes/50%'], 'collapsed': True,
                'tabs': [tabs.indexOf(left), tabs.indexOf(right)]} in snapshot()
        first_action.click()  # Even before deleteLater runs, this cannot undo the rename.
        rename_action = action()
        assert rename_action is not None and rename_action is not first_action
        rejects(spaces.rename, edited, edited)
        rejects(spaces.move, edited, edited + suffix)
        assert action() is rename_action
        spaces.create(edited + '/New Empty')
        spaces.toggle(edited + '/New Empty')
        rename_action.click()
        assert spaces.name_of(loose) == 'Work' and spaces.is_folded('Work/New Empty')
        assert not spaces.undo_filing() and action() is None

        # Reparent to a prefix namesake as its *last child*. A later deletion
        # before the old slot, additions, folds and manual filing survive undo.
        spaces.move('Work', 'Workbench')
        moved = 'Workbench/Work'
        intact()
        assert list(browser.widgets()) == [outside, direct, loose, left, right, blank]
        assert list(spaces.names)[:8] == ['Trim', 'Keep', 'Workbench', 'Workbench/Day One', moved,
                                         moved + '/Day One', moved + suffix, moved + '/Empty']
        assert spaces.counts['Workbench'] == 5 and spaces.is_folded(moved + suffix)
        spaces.delete('Trim')
        spaces.create('Late')
        spaces.toggle('Locker')
        tabs.setCurrentWidget(loose)
        spaces.file_current(None)
        tabs.setCurrentWidget(left)
        run('space-undo')
        intact()
        assert list(spaces.names) == ['Keep', 'Work', 'Work/Day One', deep, 'Work/Empty', 'Work/New Empty',
                                      'Workbench', 'Workbench/Day One', 'Locker', 'Locker/Work', 'Tail', 'Late']
        assert list(browser.widgets()) == [loose, direct, left, right, outside, blank]
        assert spaces.name_of(loose) is None and spaces.is_folded('Locker')

        # An empty branch can move to the root. The next pin receipt replaces
        # that branch receipt, and never snapshots or restores the folder tree.
        spaces.move('Work/Empty', '/')
        assert list(spaces.names)[-1] == 'Empty' and spaces.counts['Empty'] == 0
        assert spaces.drop_pin(loose, 'Empty')
        run('space-undo')
        assert spaces.name_of(loose) is None and list(spaces.names)[-1] == 'Empty'
        rejects(run, 'space-undo')
        spaces.rename('Empty', 'New Locker')
        spaces.create('Empty/Replacement')  # Inverse may not clobber a namesake.
        rejects(run, 'space-undo')
        spaces.delete('Empty/Replacement')
        spaces.delete('Empty')
        assert not spaces.undo_filing() and 'New Locker' in spaces.names
        spaces.move('Locker/Work', 'New Locker')
        spaces.delete('Locker')
        spaces.create('Locker')  # A replacement parent is not the old one.
        assert not spaces.undo_filing() and 'New Locker/Work' in spaces.names

        # Save an edited tree, not an undone baseline. No receipt, live tab,
        # or private-window name may leak into another window's workspace.
        spaces.move('Work', 'Tail')
        spaces.rename('Tail/Work', edited)
        saved = snapshot()
        session = sessions.session_manager
        session.save('branch-edits', only_window=w.win_id)
        known = set(objreg.window_registry)
        session.load('branch-edits', temp=True)
        other = objreg.window_registry[(set(objreg.window_registry) - known).pop()]
        restored = other.tabbed_browser.widgets()
        other_spaces = other._zen_spaces
        assert other_spaces.snapshot(restored) == saved and not other_spaces.undo_filing()
        assert other._zen_splits.partner(restored[tabs.indexOf(left)]) is restored[tabs.indexOf(right)]
        sleepers = [t for t in restored if t.data.pinned]
        assert len(sleepers) == 5 and all(hasattr(t, '_pinned_restore') for t in sleepers)
        other_spaces.move('Tail/' + edited, '/')
        assert all(hasattr(t, '_pinned_restore') for t in sleepers) and snapshot() == saved
        other.close()
        run('open --private about:blank')
        private = until(lambda: next((window for window in objreg.window_registry.values()
                                     if window.is_private), None), 'Private window missing')
        p = private._zen_spaces
        p.create('Private/Local')
        p.move('Private/Local', '/')
        p.rename('Local', 'Secret Folder')
        assert p.undo_filing() and 'Local' in p.names and snapshot() == saved
        # An all-empty tree anchors to the heading itself (there is no pin
        # surrogate). Keep its seam position and rekey the clickable route.
        private.resize(900, 390)
        p.create('Local/Child')
        for n in range(18):
            p.create(f'Trailing/{n}')
        v = p.bar._zen_rail_viewport
        heading = 'Local/Child'
        until(lambda: v._limit >= v._heading_top(heading) - v.boundary() + 4,
              'Empty shelf did not become scrollable')
        v.scroll_by(v._heading_top(heading) - v.boundary() + 4 - v.offset)
        assert p.bar._zen_first_body_item() == (heading, -4) and v.route == 'Local'
        p.move('Local', 'Private')
        assert p.bar._zen_first_body_item() == ('Private/Local/Child', -4) and v.route == 'Private/Local'
        assert p.undo_filing() and p.bar._zen_first_body_item() == (heading, -4)
        assert not session._save_all(only_window=private.win_id)['windows']
        private.close()
        run('config-source ' + os.environ['QUTE_TEST_CONFIG'])
        spaces = w._zen_spaces
        assert snapshot() == saved and not spaces.undo_filing()
        intact()
        report.write_text('Native branch rekey, inverse, pin/split identity, save, privacy and reload passed.\nPASS\n')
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
