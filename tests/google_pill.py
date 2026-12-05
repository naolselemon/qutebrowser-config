"""Check rendered engine-token spacing and native editing in an offline command deck.

Run: python tests/google_pill.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import Qt, QTimer
    from qutebrowser.qt.gui import QPalette
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        w = next(iter(objreg.window_registry.values()))
        w.resize(920, 660)
        w.activateWindow()
        run = CommandRunner(w.win_id).run
        cmd = w.status.cmd
        run('cmd-set-text :open -t @google notebook')
        badge = cmd._google_badge
        until(lambda: cmd.hasFocus() and badge.isVisible(), 'No inline Google selector')

        # Measure the ink in the actual composited pill, not its layout margins.
        image = badge._pill.grab().toImage()
        ink = badge._label.palette().color(QPalette.ColorRole.WindowText)
        points = [(x, y) for y in range(image.height()) for x in range(image.width())
                  if sum(abs(a - b) for a, b in zip(image.pixelColor(x, y).getRgb()[:3],
                                                     ink.getRgb()[:3])) <= 30]
        assert points, 'Engine name was not rendered in the pill'
        xs, ys = zip(*points)
        dpr = image.devicePixelRatio()
        left, right = min(xs) / dpr, (image.width() - 1 - max(xs)) / dpr
        top, bottom = min(ys) / dpr, (image.height() - 1 - max(ys)) / dpr
        assert min(left, right) >= 7 and abs(left - right) <= 3, (left, right)
        assert min(top, bottom) >= 3 and (max(ys) - min(ys) + 1) / dpr >= 9, (top, bottom)
        assert cmd.text() == ':open -t @google notebook' and cmd.hasFocus()

        raw = cmd.text()
        start = raw.index('@google')
        cmd.setSelection(start + 1, 2)
        assert not badge.isVisible() and cmd.selectedText() == 'go'
        cmd.setSelection(start, 7)
        assert badge.isVisible() and cmd.selectedText() == '@google'
        cmd.setCursorPosition(start + 7)
        cmd.insert('maps')
        assert not badge.isVisible() and cmd.text() == ':open -t @googlemaps notebook'
        cmd.undo()
        until(badge.isVisible, 'Undo did not restore the decorated selector')

        cmd.setText(':@google')
        cmd.setCursorPosition(len(cmd.text()))
        QTest.keyClick(cmd, Qt.Key.Key_Backspace)
        assert cmd.text() == ':open ' and not badge.isVisible()
        cmd.setText(':open -t @google ' + 'many words ' * 40)
        cmd.setCursorPosition(len(cmd.text()))
        until(lambda: not badge.isVisible(), 'Scrolled-off token painted over the query')
        cmd.setCursorPosition(cmd.text().index('@google') + 7)
        until(badge.isVisible, 'Returning to the token did not restore the badge')
        report.write_text(f'Rendered Google ink: left/right {left:g}/{right:g}px; '
                          f'top/bottom {top:g}/{bottom:g}px. Native selection, undo, removal and scrolling intact.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
