"""Exercise Folder Focus with physical keys, actual sidebar targets and live pages."""
import os
from pathlib import Path
import shutil
import traceback

from workspaces import js, launch, rail_text, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.keyinput import modeman
    from qutebrowser.qt.core import QPoint, QRect, Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication, QToolButton
    from qutebrowser.utils import objreg, usertypes

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        run = CommandRunner(win.win_id).run
        browser, spaces = win.tabbed_browser, win._zen_spaces
        tabs = browser.widget
        bar = tabs.tab_bar()
        outside = tabs.currentWidget()
        doc = root / 'reading.html'
        doc.write_text('<title>Reading outside this folder</title><body style="height:4000px"><input id="draft">')
        outside.load_url(QUrl.fromLocalFile(str(doc)))
        until(lambda: js(outside, '!!document.querySelector("#draft")'), 'No reading page')
        source = 'Atlas/Field notes'
        run('set tabs.show always'); run('set tabs.width 244'); run('set messages.timeout 50')
        for name in (source + '/Sources', 'Atlas/Field notebook', 'Inbox'):
            run('space-create ' + name)
        folder_pins = []
        for n, (host, folder) in enumerate((('github.com', source), ('wikipedia.org', source),
                                            ('penpot.app', source + '/Sources'), ('slack.com', None))):
            site = root / 'site'
            shutil.copyfile(Path(os.environ['QUTE_TEST_CONFIG']).parent / 'sidebar/tab-logos' / (host + '.png'), site / f'{n}.png')
            (site / f'{n}.html').write_text(f'<title>{host}</title><link rel="icon" href="{n}.png">')
            tab = browser.tabopen(QUrl(os.environ['QUTE_TEST_ORIGIN'] + f'/{n}.html'), background=False)
            until(lambda: not tabs.tabIcon(tabs.indexOf(tab)).isNull() and tabs.page_title(tabs.indexOf(tab)) == host,
                  'Missing real favicon for ' + host)
            run('space-add ' + folder if folder else 'tab-pin')
            if folder:
                folder_pins.append(tab)
            else:
                until(lambda: tabs.widget(0) is tab, 'Loose pin did not settle above the folders')
        tabs.setCurrentWidget(outside)
        run('space-toggle Atlas')
        order = list(browser.widgets())
        full = spaces.snapshot(order)
        win.resize(1024, 600); win.show(); win.activateWindow()
        until(lambda: bar.isVisible() and bar.width() == 244, 'Sidebar unavailable')
        cmd, comp = win.status.cmd, win._completion
        mode = modeman.instance(win.win_id)
        key = lambda k: QTest.keyClick(win.windowHandle(), k)

        def captions():
            return {text for text, _ in rail_text(bar)}

        def back():
            return next((b for b in bar.findChildren(QToolButton) if b.isVisible()
                         and b.accessibleName() == 'Exit folder focus'), None)

        def click(point, button=Qt.MouseButton.LeftButton):
            QTest.mouseClick(win.windowHandle(), button, pos=bar.mapTo(win, point))

        def enter_picker():
            for k in (Qt.Key.Key_Comma, Qt.Key.Key_F, Qt.Key.Key_F):
                key(k)
            until(lambda: cmd.hasFocus() and cmd.text().startswith(':space-focus ') and comp.isVisible(),
                  'Physical ,ff did not open the folder picker')

        js(outside, 'document.querySelector("#draft").value="unfinished";window.scrollTo(0,500)')
        until(lambda: js(outside, 'scrollY') == 500, 'Reading page not at its starting position')
        enter_picker()
        QTest.keyClicks(cmd, 'Field notes')
        def options():
            model = comp.model()
            return {model.index(i, 0, cat).data() for j in range(model.rowCount())
                    for cat in (model.index(j, 0),) for i in range(model.rowCount(cat))} if model else set()
        until(lambda: options() == {source, source + '/Sources'}, 'No unique subtree suggestions')
        for _ in range(2):
            key(Qt.Key.Key_Tab)
            if cmd.text().rstrip() == ':space-focus ' + source:
                break
        key(Qt.Key.Key_Return)
        until(lambda: back() and spaces.focus_root == source, 'Completion did not focus the selected folder')
        focus_ink = captions()
        assert {'‹ Spaces', 'Field notes', 'Sources'} <= focus_ink
        assert not {'Atlas', 'Field notebook', 'Inbox', 'Reading outside this folder'} & focus_ink
        assert tabs.currentWidget() is outside and list(browser.widgets()) == order and spaces.snapshot(order) == full
        assert js(outside, '[document.querySelector("#draft").value, window.scrollY]') == ['unfinished', 500]
        for tab in folder_pins:
            hit = bar._zen_rail_rect(tabs.indexOf(tab)).center()
            assert bar._zen_rail_index(hit) == tabs.indexOf(tab), 'Painted pin has wrong native target'
        assert bar._zen_rail_rect(tabs.indexOf(outside)).isEmpty()
        if capture := os.environ.get('QUTE_TEST_CAPTURE'):
            bottom = bar._zen_rail_rect(tabs.indexOf(folder_pins[-1])).bottom() + 27
            assert bar.grab(QRect(0, 0, bar.width(), bottom)).save(capture)

        # Nested UI owns the first Escape. Cancelling either the picker or insert
        # mode does not drop the projection or expose any other window's tabs.
        enter_picker(); key(Qt.Key.Key_Escape)
        until(lambda: mode.mode == usertypes.KeyMode.normal and back(), 'Cancelling picker left folder focus')
        key(Qt.Key.Key_I)
        until(lambda: mode.mode == usertypes.KeyMode.insert, 'Could not enter insert mode')
        key(Qt.Key.Key_Escape)
        until(lambda: mode.mode == usertypes.KeyMode.normal and back(), 'Insert Escape was stolen')
        key(Qt.Key.Key_Escape)
        until(lambda: 'Inbox' in captions() and not back(), 'Normal Escape did not restore the full shelf')
        assert spaces.snapshot(order) == full and tabs.currentWidget() is outside

        # A miss on an empty focus shelf must never hit the native padding
        # host, even when the selected page is elsewhere and middle closes tabs.
        run('space-focus Inbox')
        until(lambda: 'No pins in this folder' in captions(), 'Empty folder not identified')
        for button in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            click(QPoint(bar.width() // 2, 150), button)
        assert list(browser.widgets()) == order and tabs.currentWidget() is outside
        click(back().geometry().center())
        until(lambda: not back() and 'Atlas' in captions(), 'Clicking the back station did not restore the rail')
        assert js(outside, '[document.querySelector("#draft").value, window.scrollY]') == ['unfinished', 500]

        run('space-focus ' + source)
        inside = folder_pins[-1]
        click(bar._zen_rail_rect(tabs.indexOf(inside)).center())
        until(lambda: tabs.currentWidget() is inside and back(), 'Focused pin selected the wrong live page')
        run('space-unfocus')
        assert tabs.currentWidget() is inside and spaces.snapshot(order) == full and not back()
        # No permanent interception: a user-defined normal Escape binding still runs.
        run('bind <Escape> space-toggle Inbox')
        key(Qt.Key.Key_Escape)
        until(lambda: spaces.names['Inbox'], 'Outside focus the user’s Escape was swallowed')
        report.write_text('Physical picker and completion, nested Escapes, scoped ink, live page state, empty targets and mouse exit passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
