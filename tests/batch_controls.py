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

            def target():
                point = button.mapTo(win, button.rect().center())
                return point if win.childAt(point) is button else None

            QTest.mouseClick(win.windowHandle(), Qt.MouseButton.LeftButton,
                             pos=until(target, f'{name} is not clickable'))

        def feedback(text):
            return any(label.isVisible() and text in label.text() for label in win._messageview.findChildren(QLabel))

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
        batch = spaces.bar._zen_batch
        assert batch.anchor is None
        mark(regular)
        a, b = sorted(tabs.indexOf(t) + 1 for t in (left, right))
        for invalid in ('0', f'{a},{tabs.count() + 1}', f'{a},{b}-{a}', f'{a},1-1000000000000', f'{a},oops'):
            rejects('space-mark ' + invalid)
            assert count(1) and batch.is_marked(regular) and batch.anchor is regular
        selection = f'space-mark {a} - {b}, {tabs.indexOf(regular) + 1}'
        run(selection); run(selection)
        assert count(3) and batch.anchor is regular, 'Ranges must add marks without toggling or moving the anchor'
        mark(right)  # Toggle off a marked split by its hidden native half.
        assert count(1) and batch.anchor is right
        mark(right)
        until(lambda: count(3), 'Split pair or regular tab not counted')
        assert all(batch.is_marked(t) for t in (left, right, regular)) and not batch.is_marked(reading)
        assert not strip().geometry().intersects(bar.geometry()), 'Strip blocks rail gestures'
        assert tabs.currentWidget() is reading and reading.geometry() == geometry and QApplication.focusWidget() is focus
        if capture := os.environ.get('QUTE_TEST_CAPTURE'):
            area = QRect(bar.mapTo(win, QPoint()), bar.size()).united(QRect(strip().mapTo(win, QPoint()), strip().size()))
            lowest = max(bar._zen_rail_rect(tabs.indexOf(t)).bottom() for t in (left, regular, reading))
            area.setBottom(max(bar.mapTo(win, QPoint(0, lowest + 18)).y(),
                               strip().mapTo(win, strip().rect().bottomRight()).y()))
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

        def restored():
            assert list(browser.widgets()) == order and before == spaces.snapshot(order)
            assert left.data.pinned and right.data.pinned and not regular.data.pinned
            assert win._zen_splits.partner(left) is right and tabs.currentWidget() is reading

        for name, command, shortcut, stay_pinned, none_eligible in (
                ('Remove from Space', 'space-unfile', Qt.Key.Key_L, True, 'No marked tabs are in a space'),
                ('Unpin', 'space-unpin', Qt.Key.Key_U, False, 'No marked tabs are pinned')):
            mark(right); mark(regular)
            if stay_pinned:
                win.resize(505, 550)
                def compact():
                    s = strip()
                    buttons = s.findChildren(QToolButton)
                    return (len({b.y() for b in buttons}) == len(buttons)
                            and all(b.isVisible() and s.rect().contains(b.geometry()) for b in buttons)
                            and tabs.rect().contains(s.geometry()) and not s.geometry().intersects(bar.geometry()))
                until(compact, 'Compact strip hides controls or covers the rail')
            reading.setFocus()
            page_focus = QApplication.focusWidget()
            action(name)
            until(lambda: count(0) and feedback('2 tabs'), 'Action did not display a receipt for the two eligible tabs')
            assert QApplication.focusWidget() is page_focus and tabs.currentWidget() is reading
            assert all(t.data.pinned == stay_pinned and spaces.name_of(t) is None for t in (left, right))
            assert not regular.data.pinned and win._zen_splits.partner(left) is right
            win.resize(960, 550)
            assert 'No tabs marked' in rejects(command)
            chord(shortcut)
            until(lambda: feedback('No tabs marked'), 'Empty keyboard action gave no guidance')
            mark(regular)
            chord(shortcut)
            until(lambda: feedback(none_eligible), 'Ineligible mark received no feedback')
            assert count(1) and batch.is_marked(regular)
            run('space-undo')  # Neither empty nor ineligible actions can replace the prior receipt.
            restored()
            mark(right)  # The previously ineligible mark can participate in another action.
            chord(shortcut)
            until(lambda: count(0), 'Shortcut did not apply the marked action')
            assert all(t.data.pinned == stay_pinned and spaces.name_of(t) is None for t in (left, right))
            run('space-undo')
            restored()
        assert js(reading, '[document.querySelector("#draft").value, scrollY]') == ['fieldwork', 640]

        mark(regular); action('Clear marked tabs')
        assert count(0) and not regular.data.pinned and tabs.currentWidget() is reading
        mark(regular); run('space-focus ' + source)
        assert count(0), 'Selection crossed a scope boundary'
        rejects(f'space-mark {tabs.indexOf(regular) + 1}'); rejects('space-mark')
        rejects(f'space-mark {tabs.indexOf(left) + 1},{tabs.indexOf(regular) + 1}')
        assert count(0), 'A partially in-scope list marked only its valid prefix'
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
        run('space-clear')

        # The farthest ordinary page and the second source pin have distinct
        # native slots, including another pin to cross when unfiling.
        ordinary = order[-1]
        tabs.setCurrentWidget(right); run(f'tab-split {tabs.indexOf(ordinary) + 1}')

        def undo_mixed():
            run('space-undo')
            assert list(browser.widgets()) == order and spaces.snapshot(order) == before
            assert right.data.pinned and not ordinary.data.pinned and win._zen_splits.partner(right) is ordinary

        mark(ordinary)
        assert count(1) and batch.is_marked(ordinary) and not batch.is_marked(right)
        run('space-file ' + source)
        assert count(0) and spaces.name_of(ordinary) == source and tabs.indexOf(right) == order.index(right)
        assert win._zen_splits.partner(right) is ordinary
        mark(right)  # Now both are in the same folder, but they still file independently.
        assert count(1) and not batch.is_marked(ordinary)
        run('space-clear')
        undo_mixed()

        run('space-focus ' + source)
        mark(right)
        assert count(1) and batch.is_marked(right) and not batch.is_marked(ordinary)
        run('space-unfile')
        assert count(0) and right.data.pinned and spaces.name_of(right) is None
        assert tabs.indexOf(right) < tabs.indexOf(left) and not ordinary.data.pinned
        assert win._zen_splits.partner(ordinary) is right
        undo_mixed()
        run('space-unfocus'); run('split-separate'); tabs.setCurrentWidget(reading)
        mark(regular)
        mark(left); browser.close_tab(left)
        until(lambda: count(1), 'Closing an item did not prune its mark')
        tabs.setCurrentWidget(regular); run(f'tab-split {tabs.indexOf(reading) + 1}')
        assert count(0) and not batch.is_marked(reading), 'A newly paired, unchosen tab was silently marked'
        run('split-separate'); tabs.setCurrentWidget(reading)
        mark(regular)
        run('open --private about:blank')
        private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None), 'Private window missing')
        prun = CommandRunner(private.win_id).run
        for command in ('space-unfile', 'space-unpin'):
            assert 'No tabs marked' in rejects(command, prun) and count(1) and batch.is_marked(regular)
        prun('space-create Private only'); prun('space-mark'); prun('space-file-picker')
        until(lambda: private.status.cmd.hasFocus() and private._completion.isVisible(), 'Private picker not shown')
        private_model = private._completion.model()
        cat = private_model.index(0, 0)
        assert [private_model.index(i, 0, cat).data() for i in range(private_model.rowCount(cat))] == ['Private only']
        key(Qt.Key.Key_Escape, private); key(Qt.Key.Key_Escape, private)
        until(lambda: count(0, private), 'Private selection was not cleared')
        assert count(1) and batch.is_marked(regular) and not regular.data.pinned
        private_id = private.win_id
        private.close(); win.activateWindow()
        # Qt reactivates the first window before objreg's zero-timer removes the closed one.
        until(lambda: win.isActiveWindow() and private_id not in objreg.window_registry,
              'Private window did not finish closing before config reload')
        run('config-source')
        assert count(0) and 'space-mark' in rejects('space-file-picker'), 'Marks outlived re-source'
        run('bind <Escape> space-toggle ' + source)
        key(Qt.Key.Key_Escape)
        until(lambda: win._zen_spaces.names[source], 'A stale Escape listener survived reload')
        report.write_text('Native mark ranges, filing/removal buttons and chords, compact layout, Undo, scope, split lifecycle, focus and reload passed.\nPASS\n')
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
