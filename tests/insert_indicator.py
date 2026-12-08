"""Exercise the insert cue with a native window, WebEngine editor and real keys.

Run: python tests/insert_indicator.py [--config /path/to/config.py]
For live migration, start with --config OLD/config.py and set QUTE_INSERT_UPGRADE
to the absolute path of the new ui_status.py (relative config.source calls
resolve against the startup config directory, not the sourced file).
"""

import os
from pathlib import Path
import traceback

from workspaces import js, launch, source_file, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.config import config as runtime
    from qutebrowser.keyinput import modeman
    from qutebrowser.qt.core import QPoint, QRect, Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication, QLabel, QWidget
    from qutebrowser.utils import message, objreg, usertypes

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        w = next(iter(objreg.window_registry.values()))
        w.resize(900, 650)
        w.show()
        w.activateWindow()
        status = w.status
        run = CommandRunner(w.win_id).run
        manager = modeman.instance(w.win_id)
        modes = usertypes.KeyMode
        (root / 'site' / 'edit.html').write_text(
            '<!doctype html><title>Field</title><link rel="icon" href="data:,">'
            '<input id="field" style="position:fixed;inset:40% 30%;width:40%;height:20%">')
        tab = w.tabbed_browser.tabopen(QUrl(os.environ['QUTE_TEST_ORIGIN'] + '/edit.html'), background=False)
        until(lambda: js(tab, '!!document.querySelector("#field")'), 'Editor did not load')

        def box(widget):
            return QRect(widget.mapTo(w, QPoint()), widget.size())

        def key(k):
            QTest.keyClick(w.windowHandle(), k)

        # Wait out startup navigation and the first tab switch; a completing
        # navigation may replace the document that contained the initial field.
        until(lambda: js(tab, 'document.readyState') == 'complete' and
              not w.tabbed_browser.widget.tab_bar().isVisible(), 'Initial navigation did not settle')

        def enter():
            view = tab._widget
            QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton,
                             pos=view.mapTo(w, view.rect().center()))
            until(lambda: manager.mode == modes.insert, 'Could not enter insert mode')
            until(lambda: js(tab, 'document.activeElement === field'), 'Page click did not focus its input')

        def escape():
            key(Qt.Key.Key_Escape)
            until(lambda: manager.mode == modes.normal, 'Escape did not leave mode')

        def cue():
            visible = [label for label in status.findChildren(QLabel, 'zen-insert-indicator') if label.isVisible()]
            assert len(visible) == 1, 'Expected one inline insert indicator'
            assert 'Insert' in visible[0].text() and 'Esc' in visible[0].text()
            return visible[0]

        def assert_row():
            until(lambda: status.isVisible() and not box(status).intersects(box(tab._widget)),
                  'Insert status covers web content')
            indicator = cue()
            assert box(status).contains(box(indicator)) and status.url.isVisible()
            assert not box(indicator).intersects(box(status.url)) and status.txt.text() != '-- INSERT MODE --'
            if runtime.val.statusbar.position == 'top':
                assert box(status).bottom() < box(tab._widget).top()
            else:
                assert box(status).top() > box(tab._widget).bottom()

        # Source while typing, not in a freshly constructed window. The optional
        # older starting profile exercises removal of the actual legacy slots.
        enter()
        key(Qt.Key.Key_A)
        until(lambda: js(tab, 'field.value') == 'a', 'No text entered before reload')
        upgrade = os.environ.get('QUTE_INSERT_UPGRADE')
        if upgrade:
            assert w.findChild(QWidget, 'zen-insert-badge').isVisible()
        source = source_file(upgrade) if upgrade else 'config-source'
        for expected in ('ax', 'axx'):
            run(source)
            assert_row()
            until(lambda: not w.findChildren(QWidget, 'zen-insert-badge'), 'Old page overlay survived reload')
            key(Qt.Key.Key_X)
            until(lambda: js(tab, 'field.value') == expected, f'Field did not receive {expected!r} after reload')
        editing_height = tab._widget.height()
        escape()
        until(lambda: not status.isVisible() and tab._widget.height() > editing_height,
              'Compact normal mode retained a status row')

        for position in ('bottom', 'top'):
            run('set statusbar.position ' + position)
            normal_height = tab._widget.height()
            enter()
            assert_row()
            assert tab._widget.height() + status.height() == normal_height, 'Not exactly one reserved row'
            escape()
            until(lambda: tab._widget.height() == normal_height, 'Escape did not return row to page')

        for k in (Qt.Key.Key_Comma, Qt.Key.Key_Z):
            key(k)
        until(lambda: runtime.val.statusbar.show == 'always' and status.isVisible(), ',z did not dock status')
        docked = box(status)
        enter()
        assert_row()
        assert box(status) == docked, 'Docked insert mode allocated extra space'
        run('message-info Insert notification')
        until(w._messageview.isVisible, 'Notification not shown')
        answer = []
        message.ask_async('Continue editing?', usertypes.PromptMode.yesno, answer.append)
        until(lambda: manager.mode == modes.yesno and w._prompt_container.isVisible(), 'Prompt not shown')
        assert not status.findChild(QLabel, 'zen-insert-indicator').isVisible()
        key(Qt.Key.Key_Y)
        until(lambda: answer == [True] and manager.mode == modes.insert, 'Prompt did not resume editing')
        assert_row()
        escape()
        for k in (Qt.Key.Key_Comma, Qt.Key.Key_Z):
            key(k)
        until(lambda: runtime.val.statusbar.show == 'in-mode' and not status.isVisible(), ',z did not compact')

        for prefix in (':', '/'):
            run('set-cmd-text ' + prefix)
            until(lambda: manager.mode == modes.command and status.cmd.isVisible(), 'Missing command/find editor')
            assert status.cmd.hasFocus() and not status.isVisible(), 'Unexpected second command row'
            escape()
        report.write_text('PASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
