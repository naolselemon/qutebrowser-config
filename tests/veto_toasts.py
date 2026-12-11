"""Exercise Veto disclosure and replacement on the native notification surface.

Run: python tests/veto_toasts.py [--config /path/to/older/config.py]
"""
import os
from pathlib import Path
import traceback

from workspaces import launch, source_file, until


def visible_labels(widget):
    from qutebrowser.qt.widgets import QLabel
    return [label for label in widget.findChildren(QLabel) if label.isVisible()]


def details_button(card):
    from qutebrowser.qt.widgets import QToolButton
    return next((b for b in card.findChildren(QToolButton) if b.isVisible() and b.text() == 'Details'), None)


def veto_reply_text(view, *, require_details=False):
    """Read a single fresh command reply through its visible controls, not MessageInfo."""
    from PyQt6.QtTest import QTest
    from qutebrowser.qt.core import Qt

    card = until(lambda: next((label.parentWidget() for label in visible_labels(view) if label.text() == 'VETO'),
                              None), 'No Veto reply in the originating window')
    before = visible_labels(card)
    button = details_button(card)
    if button is None:
        assert not require_details, 'Missing Details control for the explanation'
    else:
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert any(label not in before and label.text() for label in visible_labels(card)), 'Details not revealed'
    return '\n'.join(label.text() for label in visible_labels(card))


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import Qt, QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import message, objreg, usertypes

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        window.resize(900, 650)
        run = CommandRunner(window.win_id).run
        run('set -t messages.timeout 0')
        message.global_bridge.clear_messages.emit()
        level = usertypes.MessageLevel

        def send(key, text, *, rich=False):
            message.global_bridge.show_message.emit(message.MessageInfo(level.warning, text, key, rich))

        # A similarly named but unrelated rich notification must remain intact, even on re-source.
        native = 'Other alert\n<b>Native markup</b>'
        diagnostic = '<b>Literal rule</b>\nRejected at line 12\nPrevious snapshot is still active.'
        send('veto-other', native, rich=True)
        send('veto-command', 'Update rejected\n' + diagnostic, rich=True)
        run(source_file(os.environ['QUTE_VETO_TOAST_SOURCE']))
        view = window._messageview

        def labels_with(text):
            return [label for label in visible_labels(view) if label.text() == text]

        def click(button):
            QApplication.processEvents()
            pos = button.mapTo(window, button.rect().center())
            assert window.childAt(pos) is button, 'Disclosure is not reachable in the viewport'
            QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)

        body, = labels_with('Update rejected')
        card = body.parentWidget()
        assert [label.text() for label in visible_labels(card)] == ['VETO', 'Update rejected']
        button = details_button(card)
        assert button is not None and button.accessibleName() and button.isCheckable() and not button.isChecked()
        compact = view.height()
        click(button)
        detail, = labels_with(diagnostic)
        assert detail.textFormat() == Qt.TextFormat.PlainText and button.isChecked()
        assert view.height() > compact and body.isVisible(), 'Expanded text did not grow the notification stack'
        click(button)
        assert not labels_with(diagnostic) and not button.isChecked() and view.height() == compact
        click(button)
        send('veto-command', 'Reloaded\nA different diagnostic')
        assert labels_with('Reloaded') and not labels_with('Update rejected') and not labels_with(diagnostic)
        assert not labels_with('A different diagnostic')
        assert 'A different diagnostic' in veto_reply_text(view, require_details=True)
        send('veto-command', 'Finished\n  \n')
        finished, = labels_with('Finished')
        assert not details_button(finished.parentWidget()) and not labels_with('A different diagnostic')

        send('veto-operation', 'Updating sources')
        send('veto-navigation', 'Popup blocked\nPopup diagnostic')
        send('veto-operation', 'Sources updated\nSource diagnostic')
        for summary in ('Sources updated', 'Popup blocked'):
            label, = labels_with(summary)
            assert details_button(label.parentWidget()) is not None
        assert not any(labels_with(text) for text in ('Updating sources', 'Popup diagnostic', 'Source diagnostic'))
        assert len(labels_with('VETO')) == 3
        other, = labels_with(native)
        assert other.textFormat() == Qt.TextFormat.RichText and not details_button(other.parentWidget())
        assert [label.text() for label in visible_labels(other.parentWidget())] == ['WARNING', native]
        report.write_text('PASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ['QUTE_VETO_TOAST_SOURCE'] = str(Path(__file__).resolve().parents[1] / 'config/ui/ui_toasts.py')
    launch(__file__, __doc__)
