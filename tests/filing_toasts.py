"""Exercise filing toast lifetime, action isolation, and hot upgrade in a disposable browser.

Run: python tests/filing_toasts.py [--config /path/to/older/config.py]
"""
import os
from pathlib import Path
import traceback

from workspaces import launch, source_file, until


def exercise():
    from PyQt6 import sip
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import Qt, QTimer
    from qutebrowser.qt.widgets import QApplication, QLabel, QToolButton
    from qutebrowser.utils import message, objreg

    def buttons(view):
        return [b for b in view.findChildren(QToolButton)
                if b.isVisible() and b.accessibleName() == 'Undo filing']

    def visible_text(view):
        return [label.text() for label in view.findChildren(QLabel) if label.isVisible()]

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    try:
        w = next(iter(objreg.window_registry.values()))
        w.resize(900, 650)
        w.activateWindow()
        run = CommandRunner(w.win_id).run
        source = source_file(os.environ['QUTE_FILING_TOAST_SOURCE'])
        calls = []
        run('set messages.timeout 0')
        message.warning('Keep this alert')
        message.info('Before upgrade', replace='upgrade')
        if hasattr(w._messageview, 'show_filing'):
            w._messageview.show_filing('Before reload', lambda: calls.append('reload'))
            stale, = buttons(w._messageview)
        else:
            stale = None  # Optional starting config predates actionable toasts.
        run(source)
        view = w._messageview
        assert not buttons(view) and 'Keep this alert' in visible_text(view)
        message.info('After upgrade', replace='upgrade')
        assert 'After upgrade' in visible_text(view) and 'Before upgrade' not in visible_text(view)
        if stale is not None and not sip.isdeleted(stale):
            stale.click()  # Before deferred deletion: no old-config callback.

        run('cmd-set-text :')
        until(w.status.cmd.hasFocus, 'Command entry not focused')
        view.show_filing('First filing', lambda: calls.append('first'))
        first, = buttons(view)
        text = 'Moved to <b>Books & papers</b>'
        view.show_filing(text, lambda: calls.append('second'))
        undo, = buttons(view)
        assert undo.text() == 'Undo'
        card = undo.parentWidget()
        body, = (label for label in card.findChildren(QLabel) if label.text() == text)
        assert body.textFormat() == Qt.TextFormat.PlainText
        first.click()
        assert not calls and buttons(view) == [undo]
        for n in range(6):
            message.info(f'Notification {n}')
        QApplication.processEvents()
        pos = undo.mapTo(w, undo.rect().center())
        assert w.childAt(pos) is undo, 'Ordinary churn pushed Undo outside the viewport'
        QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)
        if not sip.isdeleted(undo):
            undo.click()  # No second activation in the deferred-delete interval.
        assert calls == ['second'] and not buttons(view) and w.status.cmd.hasFocus()
        assert 'Notification 5' in visible_text(view)
        QTest.keyClick(w.windowHandle(), Qt.Key.Key_Escape)

        view.show_filing('Dismiss me', lambda: calls.append('dismiss'))
        undo, = buttons(view)
        dismiss, = (b for b in undo.parentWidget().findChildren(QToolButton)
                    if b.accessibleName() == 'Dismiss notification')
        dismiss.click()
        undo.click()
        view.clear_filing()
        assert not buttons(view) and 'Notification 5' in visible_text(view)

        run('open -w about:blank')
        until(lambda: len(objreg.window_registry) == 2, 'No second window')
        other = next(win._messageview for win in objreg.window_registry.values() if win is not w)
        view.show_filing('Original window only', lambda: calls.append('timeout'))
        assert not buttons(other)
        other.show_filing('Second window only', lambda: calls.append('other'))
        message.global_bridge.clear_messages.emit()
        assert 'Original window only' in visible_text(view) and 'Second window only' in visible_text(other)
        undo, = buttons(view)
        timer = undo.parentWidget().findChild(QTimer)
        assert not timer.isActive(), 'Configured zero must keep the action available'
        run('set messages.timeout 12000')
        assert timer.isActive() and timer.interval() >= 12000
        run('set messages.timeout 20')
        assert timer.interval() >= 8000, 'Native message duration gave too little time for Undo'
        message.info('Short-lived notice')
        until(lambda: 'Short-lived notice' not in visible_text(view), 'Ordinary alert never expired')
        assert buttons(view) == [undo]
        timer.start(1)  # Exercise real timeout delivery without waiting eight seconds.
        until(view.isHidden, 'Expired filing did not leave the viewport')
        other_undo, = buttons(other)
        other_undo.click()
        assert calls == ['second', 'other'] and other.isHidden()
        report.write_text('PASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ['QUTE_FILING_TOAST_SOURCE'] = str(Path(__file__).resolve().parents[1] / 'config/ui/ui_toasts.py')
    launch(__file__, __doc__)
