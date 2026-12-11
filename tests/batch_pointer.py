"""File a mixed selection through the painted rail, command deck and native Undo button."""
import os
from pathlib import Path
import shutil
import traceback

from workspaces import js, launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QPoint, Qt, QTimer, QUrl
    from qutebrowser.qt.gui import QColor
    from qutebrowser.qt.widgets import QApplication, QToolButton
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        browser, spaces = win.tabbed_browser, win._zen_spaces
        run = CommandRunner(win.win_id).run
        tabs = browser.widget
        bar, reading = tabs.tab_bar(), tabs.currentWidget()
        win.resize(870, 580); win.show(); win.activateWindow()
        run('set tabs.show always'); run('set tabs.width 238'); run('set messages.timeout 50')
        until(lambda: bar.isVisible() and bar.width() == 238, 'Rail did not open')
        # The selection pulse also paints accent pixels as it travels across the marked rows.
        bar._zen_rail_viewport._preference._set(False)
        dest = 'Notebook/Field notes'
        run('space-create ' + dest)
        run('space-create Shelf')
        doc = root / 'draft.html'
        doc.write_text('<title>Reading notebook</title><style>body { margin: 3em; font: 17px sans-serif }'
                       'textarea { width: 90%; height: 5em; font: inherit }</style>'
                       '<h1>Reading notebook</h1><p>Notes from the morning session.</p><textarea></textarea>')
        reading.load_url(QUrl.fromLocalFile(str(doc)))
        until(lambda: js(reading, '!!document.querySelector("textarea")'), 'Reading page did not load')
        def page(title, host, pin=None):
            site = root / 'site'
            shutil.copyfile(Path(os.environ['QUTE_TEST_CONFIG']).parent / 'sidebar/tab-logos' / (host + '.png'), site / (host + '.png'))
            (site / (host + '.html')).write_text(f'<title>{title}</title><link rel="icon" href="{host}.png">')
            # The shift-range case below needs reading, ordinary, then the split in native order.
            t = browser.tabopen(QUrl(f'{os.environ["QUTE_TEST_ORIGIN"]}/{host}.html'), background=False, idx=tabs.count())
            until(lambda: tabs.page_title(tabs.indexOf(t)) == title and not tabs.tabIcon(tabs.indexOf(t)).isNull(), title)
            if pin is not None:
                run('space-add ' + pin if pin else 'tab-pin')
            return t
        loose = page('Paper index', 'github.com', '')
        filed = page('Material studies', 'penpot.app', 'Shelf')
        ordinary = page('Type specimens', 'wikipedia.org')
        left = page('Field recordings', 'youtube.com')
        right = page('Sound notes', 'drive.google.com')
        tabs.setCurrentWidget(left)
        run(f'tab-split {tabs.indexOf(right) + 1}')
        tabs.setCurrentWidget(reading)
        until(lambda: len(spaces.grid) == 2 and sum(bar.isTabVisible(tabs.indexOf(t)) for t in (left, right)) == 1,
              'Split or grid did not settle')
        original = list(browser.widgets())
        states = [(t.data.pinned, spaces.name_of(t)) for t in original]
        saved = spaces.snapshot(original)
        active_changes = []
        def switched(tab):
            if tab is not reading:
                active_changes.append(tab)
        browser.current_tab_changed.connect(switched)
        js(reading, 'document.querySelector("textarea").value="Keep the pencil marks."')
        handle, ctrl = win.windowHandle(), Qt.KeyboardModifier.ControlModifier
        button = Qt.MouseButton.LeftButton

        def rect(tab):
            return bar._zen_rail_rect(tabs.indexOf(tab))
        def point(tab):
            r = rect(tab)
            assert not r.isEmpty() and bar.rect().contains(r.center()), ('Invisible row', tab.title())
            return bar.mapTo(win, r.center())
        def mark(tab):
            QTest.mouseClick(handle, button, ctrl, point(tab))
        def marked(tab):
            batch = getattr(bar, '_zen_batch', None)
            return batch is not None and batch.is_marked(tab)
        def park():
            QTest.mouseMove(handle, pos=bar.mapTo(win, QPoint(bar.width() + 40, 55)))
        def colored_pixels(tab):
            image = bar.grab(rect(tab)).toImage()
            accent = QColor(win._zen_theme_palette['accent']).rgba()
            return sum(image.pixel(x, y) == accent for x in range(image.width()) for y in range(image.height()))

        # Control-press is not selection; dragging out and back is not a click.
        QTest.mousePress(handle, button, ctrl, point(ordinary))
        QTest.mouseMove(handle, pos=point(loose)); QTest.mouseMove(handle, pos=point(ordinary))
        QTest.mouseRelease(handle, button, ctrl, point(ordinary))
        assert not marked(ordinary) and list(browser.widgets()) == original and not active_changes
        # Modified clicks on folder headings must not accidentally fold them.
        heading = next(p for text, p in rail_text(bar, body=True) if text == 'Shelf')
        QTest.mouseClick(handle, button, ctrl, bar.mapTo(win, heading))
        assert spaces.snapshot(original) == saved

        park()
        baseline = {t: colored_pixels(t) for t in (ordinary, loose)}
        mark(ordinary); mark(loose); park()
        for tab in (ordinary, loose):
            assert marked(tab) and colored_pixels(tab) >= baseline[tab] + 35, 'Missing painted check on ' + tab.title()
        # An ordinary drag still cannot cross into Spaces, even with a batch marked.
        QTest.mousePress(handle, button, pos=point(ordinary))
        QTest.mouseMove(handle, pos=bar.mapTo(win, heading))
        QTest.mouseRelease(handle, button, pos=bar.mapTo(win, heading))
        assert marked(ordinary) and not ordinary.data.pinned and list(browser.widgets()) == original
        mark(ordinary); park()
        assert not marked(ordinary) and colored_pixels(ordinary) == baseline[ordinary]
        mark(ordinary); mark(filed)
        representative = next(t for t in (left, right) if bar.isTabVisible(tabs.indexOf(t)))
        mark(representative); park()
        selected = (loose, filed, ordinary, left, right)
        assert all(marked(t) for t in selected) and not marked(reading)
        assert tabs.currentWidget() is reading and not active_changes and list(browser.widgets()) == original
        if file := os.environ.get('QUTE_TEST_CAPTURE'):
            assert win.grab().save(file)
        for k in (Qt.Key.Key_Comma, Qt.Key.Key_F, Qt.Key.Key_B):
            QTest.keyClick(handle, k)
        cmd, deck = win.status.cmd, win._completion
        until(lambda: cmd.hasFocus() and cmd.text().startswith(':space-file ') and deck.isVisible(), 'No folder picker')
        QTest.keyClicks(cmd, 'Field notes')
        def only_destination():
            model = deck.model()
            return model is not None and [model.index(i, 0, cat).data() for j in range(model.rowCount())
                                          for cat in (model.index(j, 0),) for i in range(model.rowCount(cat))] == [dest]
        until(only_destination, 'Picker did not find the nested destination')
        QTest.keyClick(handle, Qt.Key.Key_Tab)
        until(lambda: cmd.text().strip() == ':space-file ' + dest, 'Folder path not completed as one name')
        QTest.keyClick(handle, Qt.Key.Key_Return)
        undo = until(lambda: next((b for b in win._messageview.findChildren(QToolButton)
                                   if b.text() == 'Undo' and b.isVisible()), None), 'No batch Undo action')
        assert [t for t in browser.widgets() if spaces.name_of(t) == dest] == [t for t in original if t in selected]
        assert all(t.data.pinned and not marked(t) for t in selected) and win._zen_splits.partner(left) is right
        assert tabs.currentWidget() is reading and not active_changes
        def button_point():
            at = undo.mapTo(win, undo.rect().center())
            return at if win.childAt(at) is undo else None
        QTest.mouseClick(handle, button, pos=until(button_point, 'Toast action not hittable'))
        assert list(browser.widgets()) == original and states == [(t.data.pinned, spaces.name_of(t)) for t in original]
        assert spaces.snapshot(original) == saved and win._zen_splits.partner(left) is right
        assert tabs.currentWidget() is reading and not active_changes
        assert js(reading, 'document.querySelector("textarea").value') == 'Keep the pencil marks.'
        def extend(tab):
            QTest.mouseClick(handle, button, Qt.KeyboardModifier.ShiftModifier, point(tab))

        extend(ordinary)  # With no anchor, start at the reading tab.
        assert {t for t in original if marked(t)} == {reading, ordinary}
        run('space-clear')
        run('space-toggle Shelf')
        mark(loose)
        for _ in range(2):
            extend(ordinary)
            assert {t for t in original if marked(t)} == {loose, reading, ordinary}  # Skip the folded pin.
        run('space-unpin')
        assert not loose.data.pinned and filed.data.pinned and spaces.name_of(filed) == 'Shelf'
        assert not any(marked(t) for t in original)
        run('space-undo')
        assert list(browser.widgets()) == original and loose.data.pinned and spaces.is_folded('Shelf')

        run('space-toggle Shelf')
        mark(representative)
        extend(filed)  # Reverse range: include the hidden mate of a visible split, but not the loose shelf.
        assert {t for t in original if marked(t)} == {filed, reading, ordinary, left, right}
        run('space-unfile')
        assert filed.data.pinned and spaces.name_of(filed) is None and not ordinary.data.pinned
        run('space-undo')
        assert list(browser.widgets()) == original and spaces.snapshot(original) == saved
        assert not active_changes and js(reading, 'document.querySelector("textarea").value') == 'Keep the pencil marks.'
        report.write_text('Native click and range marks, folded rows, reverse split range, batch unfile/unpin and Undo passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
