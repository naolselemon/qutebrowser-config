"""Exercise window-local filing marks, the action strip and real command completion."""
import os
from pathlib import Path
import traceback

from workspaces import js, launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.keyinput import modeman
    from qutebrowser.qt.core import QPoint, QRect, Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication, QFrame, QLabel, QToolButton
    from qutebrowser.utils import objreg, usertypes

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        browser, spaces = win.tabbed_browser, win._zen_spaces
        tabs, bar = browser.widget, spaces.bar
        run = CommandRunner(win.win_id).run
        mode = modeman.instance(win.win_id)
        cmd, comp = win.status.cmd, win._completion
        source, dest = 'Atlas/Sources', "Reader's Room/Field Notes"

        def strip(window=win):
            return next((s for s in window.findChildren(QFrame, 'zen-batch-strip') if s.isVisible()), None)

        def count(n, window=win):
            s = strip(window)
            return s is None if not n else s and any(label.text() == f'{n} marked' for label in s.findChildren(QLabel))

        def key(k, window=win):
            QTest.keyClick(window.windowHandle(), k)

        def chord(last):
            for k in (Qt.Key.Key_Comma, Qt.Key.Key_F, last):
                key(k)

        def action(name):
            button = next(b for b in strip().findChildren(QToolButton) if b.accessibleName() == name)
            QTest.mouseClick(win.windowHandle(), Qt.MouseButton.LeftButton,
                             pos=button.mapTo(win, button.rect().center()))

        def rows():
            model = comp.model()
            if model is None or not comp.isVisible():
                return set()
            return {model.index(i, 0, cat).data() for j in range(model.rowCount())
                    for cat in (model.index(j, 0),) for i in range(model.rowCount(cat))}

        def rejects(command, runner=run):
            try:
                runner(command)
            except cmdutils.CommandError as exc:
                return str(exc)
            raise AssertionError('Should have refused: ' + command)

        def mark(tab):
            run(f'space-mark {tabs.indexOf(tab) + 1}')

        def page(title):
            path = root / f'{title}.html'
            path.write_text(f'<!doctype html><title>{title}</title>')
            tab = browser.tabopen(QUrl.fromLocalFile(str(path)), background=False)
            until(lambda: tabs.page_title(tabs.indexOf(tab)) == title, 'Missing tab: ' + title)
            return tab

        run('set tabs.show always'); run('set tabs.width 232'); run('set messages.timeout 50')
        win.resize(960, 550); win.show(); win.activateWindow()
        until(lambda: win.isActiveWindow() and bar.isVisible() and bar.width() == 232, 'Rail unavailable')
        reading = tabs.currentWidget()
        article = root / 'fieldwork.html'
        article.write_text('<title>Reading notes</title><body style="height:4000px"><input id="draft">'
                           '<a style="position:fixed;bottom:2em" href="fieldwork.html">Read the notes</a>')
        reading.load_url(QUrl.fromLocalFile(str(article)))
        until(lambda: js(reading, '!!document.querySelector("#draft")'), 'No reading page')
        run('space-create ' + source); run('space-create ' + dest)
        left = page('Museum catalogue'); run('space-add ' + source)
        right = page('Materials index'); run('space-add ' + source)
        tabs.setCurrentWidget(left); run(f'tab-split {tabs.indexOf(right) + 1}')
        regular = page('Studio notebook')
        tabs.setCurrentWidget(reading); reading.setFocus()
        js(reading, 'document.querySelector("#draft").value="fieldwork";window.scrollTo(0,640)')
        until(lambda: js(reading, 'scrollY') == 640, 'Reading position unavailable')
        order = list(browser.widgets())
        before = spaces.snapshot(order)
        geometry = reading.geometry()
        focus = QApplication.focusWidget()
        assert 'space-mark' in rejects('space-file-picker')
        for index in (0, len(order) + 1):
            rejects(f'space-mark {index}')
        assert count(0)
        chord(Qt.Key.Key_T)
        until(lambda: count(1), 'Current-tab keyboard mark missing')
        assert spaces.bar._zen_batch.is_marked(reading)
        chord(Qt.Key.Key_T)
        until(lambda: count(0), 'Mark shortcut did not toggle off')
        mark(right)  # This is the hidden half of a native split, not a painted row number.
        mark(regular)
        batch = spaces.bar._zen_batch
        until(lambda: count(3), 'Split pair or regular tab not counted')
        assert all(batch.is_marked(t) for t in (left, right, regular)) and not batch.is_marked(reading)
        assert not strip().geometry().intersects(bar.geometry()), 'Strip blocks rail gestures'
        assert tabs.currentWidget() is reading and reading.geometry() == geometry and QApplication.focusWidget() is focus
        if capture := os.environ.get('QUTE_TEST_CAPTURE'):
            area = QRect(bar.mapTo(win, QPoint()), bar.size()).united(QRect(strip().mapTo(win, QPoint()), strip().size()))
            lowest = max(bar._zen_rail_rect(tabs.indexOf(t)).bottom() for t in (left, regular, reading))
            area.setBottom(bar.mapTo(win, QPoint(0, lowest + 18)).y())
            assert win.grab(area.adjusted(0, 0, 12, 0)).save(capture)

        action('Pin & file…')
        until(lambda: cmd.hasFocus() and cmd.text() == ':space-file ' and dest in rows(), 'Button did not open native picker')
        key(Qt.Key.Key_Escape)
        until(lambda: mode.mode == usertypes.KeyMode.normal and count(3), 'Cancelling picker cleared marks')
        rejects('space-file Missing folder')
        assert count(3) and list(browser.widgets()) == order and spaces.snapshot(order) == before
        chord(Qt.Key.Key_B)
        until(lambda: cmd.hasFocus() and dest in rows(), ',fb did not open completion')
        QTest.keyClicks(cmd, 'Field Notes')
        until(lambda: rows() == {dest}, 'Destination did not filter in native completion')
        key(Qt.Key.Key_Tab)
        until(lambda: cmd.text().rstrip() == ':space-file ' + dest, 'Completion did not insert the raw spaced path')
        key(Qt.Key.Key_Return)
        until(lambda: count(0) and all(spaces.name_of(t) == dest for t in (left, right, regular)), 'Batch not filed')
        run('space-undo')
        assert list(browser.widgets()) == order and spaces.snapshot(order) == before and not regular.data.pinned
        assert tabs.currentWidget() is reading and js(reading, '[document.querySelector("#draft").value, scrollY]') == ['fieldwork', 640]

        mark(regular); action('Clear marked tabs')
        assert count(0) and not regular.data.pinned and tabs.currentWidget() is reading
        mark(regular); run('space-focus ' + source)
        assert count(0), 'Selection crossed a scope boundary'
        rejects(f'space-mark {tabs.indexOf(regular) + 1}'); rejects('space-mark')
        mark(left)
        run('set hints.auto_follow always'); run('glance')
        until(lambda: win._zen_glance.page is not None, 'Native link Glance did not open')
        key(Qt.Key.Key_Escape)
        until(lambda: win._zen_glance.page is None, 'Mark handler stole Glance Escape')
        assert count(2) and spaces.focus_root == source
        key(Qt.Key.Key_I)
        until(lambda: mode.mode == usertypes.KeyMode.insert, 'Insert mode unavailable')
        key(Qt.Key.Key_Escape)
        until(lambda: mode.mode == usertypes.KeyMode.normal, 'Mark handler stole insert Escape')
        assert count(2) and spaces.focus_root == source
        key(Qt.Key.Key_Escape)
        until(lambda: count(0) and spaces.focus_root == source, 'Normal Escape exited the folder before clearing marks')
        key(Qt.Key.Key_Escape)
        until(lambda: spaces.focus_root is None, 'Next Escape did not exit folder focus')

        # Changing the identity of a marked split removes that mark, not other
        # selections. A later pair or reopened tab cannot inherit its mark.
        mark(left); mark(regular)
        win._zen_splits.separate(right)
        assert count(1) and batch.is_marked(regular) and not batch.is_marked(left) and not batch.is_marked(right)
        mark(left); browser.close_tab(left)
        until(lambda: count(1), 'Closing an item did not prune its mark')
        tabs.setCurrentWidget(regular); run(f'tab-split {tabs.indexOf(reading) + 1}')
        assert count(0) and not batch.is_marked(reading), 'A newly paired, unchosen tab was silently marked'
        run('split-separate'); tabs.setCurrentWidget(reading)
        mark(regular)
        run('open --private about:blank')
        private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None), 'Private window missing')
        prun = CommandRunner(private.win_id).run
        prun('space-create Private only'); prun('space-mark'); prun('space-file-picker')
        until(lambda: private.status.cmd.hasFocus() and private._completion.isVisible(), 'Private picker not shown')
        private_model = private._completion.model()
        cat = private_model.index(0, 0)
        assert [private_model.index(i, 0, cat).data() for i in range(private_model.rowCount(cat))] == ['Private only']
        key(Qt.Key.Key_Escape, private); key(Qt.Key.Key_Escape, private)
        until(lambda: count(0, private), 'Private selection was not cleared')
        assert count(1) and batch.is_marked(regular) and not regular.data.pinned
        private.close(); win.activateWindow()
        until(win.isActiveWindow, 'Original window was not reactivated')
        run('config-source ' + os.environ['QUTE_TEST_CONFIG'])
        assert count(0) and 'space-mark' in rejects('space-file-picker'), 'Marks outlived re-source'
        run('bind <Escape> space-toggle ' + source)
        key(Qt.Key.Key_Escape)
        until(lambda: win._zen_spaces.names[source], 'A stale Escape listener survived reload')
        report.write_text('Native mark shortcuts and indices, centered picker, clear, split lifecycle, focus, privacy and reload passed.\nPASS\n')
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
