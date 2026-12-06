"""Exercise folder edits through the native keyboard-driven command deck.

Run: python tests/branch_shortcuts.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import split
    from qutebrowser.qt.core import Qt, QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        w = next(iter(objreg.window_registry.values()))
        w.activateWindow()
        cmd, view = w.status.cmd, w._completion
        run = CommandRunner(w.win_id).run
        spaces = w._zen_spaces
        original = "Reader's Room/Field Notes"
        leaf = 'Diary%2F100%25 Log'
        renamed = "Reader's Room/" + leaf
        dest = 'Long Term'
        moved = dest + '/' + leaf
        run('space-create ' + original)
        run('space-add ' + original)
        pin = w.tabbed_browser.widget.currentWidget()
        run('space-create ' + dest)

        def key(value):
            QTest.keyClick(w.windowHandle(), value)

        def rows():
            model = view.model()
            if not view.isVisible() or model is None:
                return set()
            return {model.index(row, 0, category).data()
                    for i in range(model.rowCount()) for category in (model.index(i, 0),)
                    for row in range(model.rowCount(category))}

        def deck(last_key, source):
            for k in (Qt.Key.Key_Comma, Qt.Key.Key_F, last_key):
                key(k)
            until(lambda: cmd.hasFocus() and source in rows(), 'Source picker did not open: ' + source)

        def choose(pattern, path, position):
            # Type a fragment; Tab through real rows. A single match can advance
            # automatically; with multiple matches the user presses Space.
            QTest.keyClicks(cmd, pattern)
            until(lambda: path in (choices := rows()) and all(pattern in p for p in choices),
                  'No matching completion for ' + path)
            for _ in range(len(rows())):
                key(Qt.Key.Key_Tab)
                if split.split(cmd.text())[position:] == [path]:
                    break
            else:
                raise AssertionError(('Tab did not insert one argument', path, cmd.text()))
            if position == 1 and not cmd.text().endswith(' '):
                key(Qt.Key.Key_Space)

        def expect(path):
            until(lambda: spaces.name_of(pin) == path and path in spaces.names, 'Pin not filed at ' + path)

        deck(Qt.Key.Key_R, original)
        choose('Field', original, 1)
        QTest.keyClicks(cmd, '"' + leaf + '"')
        key(Qt.Key.Key_Return)
        expect(renamed)
        assert original not in spaces.names

        run('space-create ' + renamed + '/Sketch')
        run('space-create Taken/' + leaf)  # Moving to Taken would collide.
        deck(Qt.Key.Key_M, renamed)
        choose('Diary', renamed, 1)
        until(lambda: '/' in rows() and dest in rows(), 'Root or spaced parent not offered')
        assert not {renamed, renamed + '/Sketch', "Reader's Room", 'Taken'} & rows(), rows()
        choose('Long', dest, 2)
        key(Qt.Key.Key_Return)
        expect(moved)
        assert moved + '/Sketch' in spaces.names and renamed not in spaces.names

        # Cancelling a staged move must neither change the tree nor replace Undo.
        deck(Qt.Key.Key_M, moved)
        choose('Diary', moved, 1)
        until(lambda: '/' in rows(), 'Root not offered')
        key(Qt.Key.Key_Escape)
        until(lambda: not cmd.hasFocus() and not view.isVisible(), 'Escape did not close the picker')
        expect(moved)
        run('space-undo')
        expect(renamed)

        # Select the root row, not a folder named "/" or a text-only fallback.
        deck(Qt.Key.Key_M, renamed)
        choose('Diary', renamed, 1)
        until(lambda: '/' in rows(), 'Root not offered after undo')
        choose('/', '/', 2)
        key(Qt.Key.Key_Return)
        expect(leaf)
        assert leaf + '/Sketch' in spaces.names and renamed not in spaces.names
        report.write_text('Physical ,fr and ,fm: native quoted paths, filtered parents, cancel, Undo and root move passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
