"""Exercise native selections, command delivery and feedback after live config reloads."""
import os
from pathlib import Path
import traceback

from workspaces import launch, source_file, until


def exercise():
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication, QLabel
    from qutebrowser.utils import objreg

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    config_path = Path(os.environ['QUTE_TEST_CONFIG'])
    try:
        first = next(iter(objreg.window_registry.values()))
        first.show()
        first.activateWindow()
        run = CommandRunner(first.win_id).run
        run('open -t about:blank#second')
        run('cmd-set-text -s :tab-select')
        view, editor = first._completion, first.status.cmd
        until(lambda: view.isVisible() and hasattr(view.model(), '_zen_tab_results'),
              'Tab picker did not open')
        run('completion-item-focus next')
        selected = view.currentIndex().data()
        assert selected and editor.text().endswith(selected)

        # Source a single feature, replace the hook alone, then reload the
        # entire composition twice. None should retarget a live picker row.
        for path in (config_path.parent / 'ui/centered_command.py',
                     config_path.parent / 'core/lifecycle.py', config_path, config_path):
            run(source_file(path))
            QApplication.processEvents()
            assert editor.hasFocus() and editor.text().endswith(selected)
            assert view.currentIndex().data() == selected, f'{path.name} lost the native selection'
        run('mode-leave')

        run('open -w about:blank')
        other = until(lambda: next((w for w in objreg.window_registry.values() if w is not first), None),
                      'New window did not open after re-source')
        for window in (first, other):
            window.activateWindow()
            until(window.isActiveWindow, 'Window did not activate')
            send = CommandRunner(window.win_id).run
            # Native Return must deliver to the runner exactly once; stacked
            # startup hooks would create two tabs or leave slots on old widgets.
            tabs = window.tabbed_browser.widget
            before = tabs.count()
            send('cmd-set-text :open -t about:blank#submitted')
            window.status.cmd.command_accept()
            assert tabs.count() == before + 1, 'One submitted command did not create exactly one tab'
            send('zen-toggle-downloads')
            until(window._downloadview.isVisible, 'Download control did not show the dock')
            send('zen-toggle-downloads')
            assert window._downloadview.isHidden()
            send('message-info "Window lifecycle ready"')
            assert any(label.isVisible() and label.text() == 'Window lifecycle ready'
                       for label in window._messageview.findChildren(QLabel)), 'Message did not reach the toast stack'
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
