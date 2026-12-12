"""Exercise Aurora by driving the real qutebrowser window with native input.

Run: python tests/aurora.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import time
import traceback
from urllib.parse import parse_qs, urlsplit

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.browser import history
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.config import config as runtime
    from qutebrowser.keyinput import modeman
    from qutebrowser.qt.core import QPoint, Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg, usertypes

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    origin = os.environ['QUTE_TEST_ORIGIN']
    report = root / 'report'
    try:
        win = next(iter(objreg.window_registry.values()))
        run = CommandRunner(win.win_id).run
        win.resize(1200, 820)
        win.show(); win.activateWindow()
        until(win.isActiveWindow, 'Window inactive')
        browser = win.tabbed_browser
        tabs = browser.widget
        key, mod, left = Qt.Key, Qt.KeyboardModifier, Qt.MouseButton.LeftButton
        handle = win.windowHandle()

        def press(k, mods=mod.NoModifier):
            QTest.keyClick(handle, k, mods)

        def current():
            panel = getattr(win, '_zen_aurora', None)
            return panel if panel is not None and panel.field.hasFocus() and panel.isVisible() else None

        def palette():
            return until(current, 'Aurora did not take focus')

        def click(button):
            pt = button.mapTo(win, button.rect().center())
            assert win.childAt(pt) is button, ('Unreachable button', button.accessibleName())
            QTest.mouseClick(handle, left, pos=pt)

        def pick(button, name):
            click(button)
            menu = until(QApplication.activePopupWidget, 'No choices')
            action, = [a for a in menu.actions() if a.text() == name]
            QTest.mouseClick(menu.windowHandle(), left, pos=menu.actionGeometry(action).center())
            palette()

        def row(panel, text, fill=False):
            i = next(i for i, item in enumerate(panel.model.items) if item.title == text)
            view = panel.results
            index = panel.model.index(i, 0)
            view.scrollTo(index)
            pos = view.visualRect(index).center()
            if fill:
                pos.setX(view.viewport().width() - 32)
            QTest.mouseClick(handle, left, pos=view.viewport().mapTo(win, pos))

        def type_query(panel, text):
            panel.field.selectAll()
            QTest.keyClicks(panel.field, text)

        run('set tabs.show never')
        base = tabs.currentWidget()
        site = root / 'site'
        (site / 'aurora.html').write_text('<title>Northern Lights Forecast</title>')
        (site / 'find.html').write_text('<title>Results</title>')
        (site / 'search.html').write_text('<title>Alternate</title>')
        page = browser.tabopen(QUrl(origin + '/aurora.html'), background=True)
        until(lambda: tabs.page_title(tabs.indexOf(page)) == 'Northern Lights Forecast', 'Local page did not load')
        if background := os.environ.get('QUTE_AURORA_BACKGROUND'):
            html = root / 'backdrop.html'
            html.write_text('<body style="background:center / cover url(' + Path(background).as_uri() + ')">')
            base.load_url(QUrl.fromLocalFile(str(html)))
            until(lambda: base.url().isLocalFile(), 'Missing backdrop')
        books = objreg.get('bookmark-manager')
        books.add(QUrl('https://en.wikipedia.org/wiki/Aurora'), 'Northern lights in the Arctic')
        history.web_history.add_url(QUrl('https://www.youtube.com/watch?v=sky'), 'Northern Lights 101',
                                    atime=int(time.time()) - 2 * 86400)
        win.status.cmd.history.append(':@google northern lights in Iceland')
        win.status.cmd.history.append(':open -t @google northern lights forecast tonight')
        # Moving between modes starts a fresh input. Neither text field can
        # reinterpret (or suggest online completions for) the other's contents.
        press(key.Key_O)
        search = palette()
        anchor = search.surface.geometry().topLeft()
        type_query(search, 'tab-close')
        click(search.filters['commands'])
        commands = palette()
        cmd = win.status.cmd
        view = win._completion
        assert commands.field is cmd and commands.filters['commands'].isChecked()
        assert commands.surface.geometry().topLeft() == anchor and cmd.text() == ':'
        until(lambda: view.isVisible() and view.height() and view.model().count(), 'Commands missing')
        if capture := os.environ.get('QUTE_AURORA_CAPTURE'):
            assert win.grab().save(str(Path(capture).with_suffix('.empty.png')))
        QTest.keyClicks(cmd, 'tab-')
        until(lambda: view.pattern == 'tab-', 'Command matches not refreshed')
        press(key.Key_Tab)
        selected = view.currentIndex()
        assert selected.isValid() and cmd.text().startswith(':' + selected.data())
        if capture:
            assert win.grab().save(str(Path(capture).with_suffix('.commands.png')))
        press(key.Key_Tab)
        assert view.currentIndex() != selected
        press(key.Key_Tab, mod.ShiftModifier)
        assert view.currentIndex() == selected and cmd.hasFocus()
        click(commands.filters['bookmarks'])
        search = palette()
        assert search.filters['bookmarks'].isChecked() and not search.field.text()
        assert not cmd.isVisible() and not view.isVisible()
        press(key.Key_5, mod.ControlModifier)
        assert palette().field is cmd
        press(key.Key_1, mod.ControlModifier)
        search = palette()
        assert search.scope == 'all' and not search.field.text()
        search.field.insert(':tab-close')
        assert palette() is search and search.field.text() == ':tab-close'
        search.field.clear()
        press(key.Key_Colon)
        assert palette().field is cmd and cmd.text() == ':'
        win.resize(400, 355)
        until(lambda: view.isVisible() and win.rect().contains(commands.surface.geometry()), 'Narrow command overflow')
        entry = view.model().first_item()
        assert view.visualRect(entry).width() > view.viewport().width() / 2
        for button in commands.filters.values():
            assert commands.surface.rect().contains(button.geometry())
        if capture:
            assert win.grab().save(str(Path(capture).with_suffix('.command-narrow.png')))
        QTest.mouseClick(handle, left, pos=QPoint(4, 4))
        assert not current() and tabs.count() == 2
        win.resize(1200, 820)
        press(key.Key_T, mod.ControlModifier)
        panel = palette()
        assert panel.destination_button.text() == 'New tab'
        pick(panel.engine_button, 'Google')
        type_query(panel, 'northern lights')
        assert panel.selected().title == 'Search Google for “northern lights”'
        assert [r.kind for r in panel.model.items[:4]] == ['search', 'recent', 'recent', 'heading']
        assert {r.kind for r in panel.pages} == {'tab', 'bookmark', 'history'}
        QTest.mouseMove(handle, pos=QPoint(10, 10))
        QTest.qWait(120)
        if capture:
            assert win.grab().save(capture)
        press(key.Key_Tab)
        assert panel.selected().title == 'northern lights forecast tonight'
        press(key.Key_Tab, mod.ShiftModifier)
        assert panel.selected().kind == 'search'
        row(panel, 'northern lights in Iceland', fill=True)
        assert palette().field.text() == 'northern lights in Iceland' and tabs.count() == 2
        type_query(panel, 'northern lights')
        press(key.Key_Tab, mod.ControlModifier)
        assert panel.selected().tab is page
        click(panel.filters['history'])
        assert panel.selected().kind == 'history'
        click(panel.filters['bookmarks'])
        assert panel.selected().kind == 'bookmark'
        type_query(panel, 'not a match')
        press(key.Key_Return)
        assert current() is panel and not panel.selected() and tabs.count() == 2
        win.resize(400, 355)
        type_query(panel, 'northern lights')
        until(lambda: win.rect().contains(panel.surface.geometry()), 'Narrow palette overflow')
        if capture:
            assert win.grab().save(str(Path(capture).with_suffix('.narrow.png')))
        click(panel.filters['tabs'])
        type_query(panel, 'nrthrn lghts')
        assert panel.selected().tab is page
        tabs.tab_bar().moveTab(tabs.indexOf(page), 0)
        press(key.Key_Return)
        until(lambda: tabs.currentWidget() is page and not current(), 'Reorder retargeted tab switch')
        assert tabs.count() == 2
        win.resize(940, 680)

        press(key.Key_L, mod.ControlModifier)
        assert palette().field.selectedText() == page.url().toDisplayString()
        press(key.Key_Escape)
        assert not current() and tabs.currentWidget() is page
        run('mode-enter insert')
        press(key.Key_T, mod.ControlModifier)
        panel = palette()
        press(key.Key_D)
        assert panel.field.text() == 'd' and tabs.count() == 2
        press(key.Key_Escape)
        if modeman.instance(win.win_id).mode == usertypes.KeyMode.insert:
            run('mode-leave')

        engines = dict(runtime.val.url.searchengines)
        runtime.instance.set_obj('url.searchengines', {'DEFAULT': origin + '/find.html?q={}',
                                                       '@google': origin + '/search.html?q={}'})
        press(key.Key_O)
        panel = palette()
        type_query(panel, '@google aurora & ice ;; tab-close')
        assert panel.field.text() == 'aurora & ice ;; tab-close'
        press(key.Key_Return)
        until(lambda: page.url().path() == '/search.html', 'Selected engine was ignored')
        assert parse_qs(urlsplit(page.url().toString()).query)['q'] == ['aurora & ice ;; tab-close']
        assert tabs.count() == 2 and tabs.currentWidget() is page
        press(key.Key_O)
        panel = palette()
        press(key.Key_D, mod.AltModifier)
        until(QApplication.activePopupWidget, 'Keyboard menu did not open')
        press(key.Key_Escape)
        assert palette() is panel
        pick(panel.destination_button, 'Background tab')
        type_query(panel, 'ice shelf')
        press(key.Key_Return)
        until(lambda: any(t.url().path() == '/find.html' for t in browser.widgets()), 'Missing default search')
        assert tabs.count() == 3 and tabs.currentWidget() is page
        assert win.status.cmd.history.history[-1] == ':open -b ice shelf'

        books.add(QUrl('about:blank#exact'), 'Unique saved page')
        press(key.Key_O)
        panel = palette()
        click(panel.filters['bookmarks'])
        type_query(panel, 'unique saved')
        row(panel, 'Unique saved page')
        until(lambda: page.url().fragment() == 'exact', 'Bookmark click did not open its URL')
        history.web_history.add_url(QUrl(origin + '/find.html#visited'), 'Unique visit')
        run('aurora')
        panel = palette()
        click(panel.filters['history'])
        type_query(panel, 'unique visit')
        press(key.Key_Return)
        until(lambda: page.url().fragment() == 'visited', 'History key did not open its URL')

        for destination, private in (('New window', False), ('Private window', True)):
            old = set(objreg.window_registry)
            run('aurora')
            panel = palette()
            pick(panel.destination_button, destination)
            if private:
                type_query(panel, 'northern lights')
                assert not any(r.kind in ('recent', 'history') for r in panel.model.items)
            type_query(panel, 'new window query')
            previous = list(win.status.cmd.history.history)
            press(key.Key_Return)
            other = until(lambda: next((w for k,w in objreg.window_registry.items() if k not in old), None),
                          'No new window')
            assert other.is_private == private
            until(lambda: other.tabbed_browser.widget.currentWidget().url().path() == '/find.html', 'New window target')
            if private:
                assert previous == list(win.status.cmd.history.history), 'Private search saved in command history'
            other.close(); win.activateWindow()
            until(win.isActiveWindow, 'Main window not restored')

        runtime.instance.set_obj('url.searchengines', engines)
        run('aurora')
        panel = palette()
        QTest.mouseClick(handle, left, pos=QPoint(4, 4))
        assert not current(), 'Click outside did not cancel'
        # Type during a reload, before the idle scan can finish. The pending
        # search must use the latest text and keep its original web action.
        for i in range(160):
            history.web_history.add_url(QUrl(f'https://example.invalid/aurora/{i}'), f'Nightfall {i}')
        run('config-source')
        run('aurora')
        panel = palette()
        type_query(panel, 'nghtfll')
        until(lambda: len(panel.pages) == 160, 'Late history did not populate the active query')
        assert panel.selected().kind == 'search' and panel.field.text() == 'nghtfll'
        press(key.Key_Up)
        assert panel.selected() is panel.pages[-1]
        until(lambda: panel.results.visualRect(panel.results.currentIndex()).intersects(panel.results.viewport().rect()),
              'Wrapping to the last search result did not scroll it into view')
        # Even when the results stay identical, an edit after wrapping must
        # return to the web action, not leave a hidden history target selected.
        press(key.Key_Space)
        assert panel.selected().kind == 'search' and panel.results.verticalScrollBar().value() == 0
        type_query(panel, 'zzunmatched')
        assert panel.selected().kind == 'search'
        QTest.keyClicks(panel.field, '.invalid')
        assert panel.selected().kind == 'open'
        type_query(panel, 'zzunmatched')
        assert panel.selected().kind == 'search'
        press(key.Key_Escape)
        run('aurora --switch')
        panel = palette()
        assert panel.filters['tabs'].isChecked()
        press(key.Key_Escape)
        press(key.Key_Colon)
        assert palette().field is cmd and commands.filters['commands'].isChecked()
        QTest.keyClicks(win.status.cmd, 'open -t about:blank#native')
        press(key.Key_Return)
        until(lambda: tabs.currentWidget().url().fragment() == 'native', 'Raw :open was intercepted')
        press(key.Key_Colon)
        press(key.Key_P, mod.ControlModifier)
        assert palette().field.text() == ':open -t about:blank#native'
        press(key.Key_Escape)
        for prefix in ('/', '?'):
            run('cmd-set-text ' + prefix)
            panel = palette()
            assert panel.field is cmd and panel.scope == 'find'
            assert not any(b.isVisible() for b in panel.filters.values())
            assert panel.field._zen_find_lens.isVisible()
            press(key.Key_Escape)
            assert not current()
        report.write_text('Search, native commands, mode isolation, completion, history and page find passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
