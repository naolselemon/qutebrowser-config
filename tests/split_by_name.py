"""Exercise split-by-name in the native command deck of an isolated qutebrowser."""
import os
from pathlib import Path
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.api import cmdutils
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    try:
        win = next(iter(objreg.window_registry.values()))
        win.resize(1000, 600); win.show(); win.activateWindow()
        until(win.isActiveWindow, 'Browser not active')
        browser, splits = win.tabbed_browser, win._zen_splits
        tabs, cmd, view = browser.widget, win.status.cmd, win._completion
        run = CommandRunner(win.win_id).run
        path = 'Work/API Guides'
        blank = tabs.currentWidget()
        run('space-create ' + path)
        run('space-create Archive')

        def page(slug, title, folder=None):
            file = root / (slug + '.html')
            file.write_text('<title>' + title + '</title>')
            tab = browser.tabopen(QUrl.fromLocalFile(str(file)), background=False)
            until(lambda: tabs.page_title(tabs.indexOf(tab)) == title, 'Page not titled')
            if folder:
                run('space-add ' + folder)
            return tab

        source = page('source', 'Review workspace', path)
        http = page('requests', 'API reference', path)
        sql = page('queries', 'API reference', path)
        page('archive', 'API reference', 'Archive')
        regular = page('unpinned', 'API reference')
        tabs.setCurrentWidget(source); source.setFocus()

        def key(value, mods=Qt.KeyboardModifier.NoModifier):
            QTest.keyClick(win.windowHandle(), value, mods)

        def deck():
            key(Qt.Key.Key_Comma); key('V', Qt.KeyboardModifier.ShiftModifier)
            until(lambda: cmd.hasFocus() and cmd.text() == ':tab-split ', 'Split picker shortcut failed')

        def choices():
            model = view.model()
            if not view.isVisible() or not hasattr(model, '_zen_tab_results'):
                return {}
            parent = model.index(0, 0)
            return {index.data(): model._zen_tab_results[index.data()]
                    for row in range(model.rowCount(parent)) if (index := model.index(row, 0, parent)).isValid()}

        def id_of(tab):
            return f'@tab/{tab.tab_id}'

        def reject(query, word):
            try:
                run('tab-split ' + query)
            except cmdutils.CommandError as exc:
                assert word in str(exc), str(exc)
            else:
                raise AssertionError('Unexpectedly split with ' + query)

        deck()
        eligible = {id_of(tab) for tab in (http, sql, blank, regular)}
        until(lambda: choices().keys() == eligible, 'Picker did not distinguish mixed splits from cross-folder pins')
        results = choices()
        assert all(path in results[id_of(tab)].location for tab in (sql, http))
        assert 'Unpinned tabs' in results[id_of(regular)].location
        QTest.keyClicks(cmd, 'Guides REFERENCE'); key(Qt.Key.Key_Return)
        until(lambda: cmd.hasFocus() and len(choices()) == 2, 'Ambiguous title did not leave a choice')
        assert splits.partner(source) is None
        for _ in range(2):
            key(Qt.Key.Key_Tab)
            if cmd.text().endswith(id_of(sql)):
                break
        assert cmd.text().endswith(id_of(sql))
        # A user can move or close a background tab before accepting a row.
        tabs.tab_bar().moveTab(tabs.indexOf(sql), tabs.indexOf(http))
        key(Qt.Key.Key_Return)
        until(lambda: splits.partner(source) is sql and sql.isVisible(), 'Reorder retargeted the split')
        assert source.geometry().right() < sql.geometry().left()
        run('split-separate')

        deck(); QTest.keyClicks(cmd, 'Work/API requests'); key(Qt.Key.Key_Return)
        until(lambda: splits.partner(source) is http, 'Unique folder + URL match failed')
        run('split-separate')
        deck(); QTest.keyClicks(cmd, 'missing'); key(Qt.Key.Key_Escape)
        assert splits.partner(source) is None and tabs.currentWidget() is source
        reject('archive', 'No eligible'); reject('not-a-match', 'No eligible')
        order = list(browser.widgets())
        run('tab-split Unpinned reference')
        assert splits.partner(source) is regular
        run('split-separate')
        assert list(browser.widgets()) == order
        tabs.setCurrentWidget(regular)
        run('tab-split Guides Review')
        assert splits.partner(regular) is source
        run('split-separate')
        assert list(browser.widgets()) == order

        key_to_close = id_of(sql)
        browser.close_tab(sql)
        until(lambda: all(id_of(tab) != key_to_close for tab in browser.widgets()), 'Tab did not close')
        reject(key_to_close, 'no longer'); assert splits.partner(source) is None
        (root / 'report').write_text('Keyboard picker, folder eligibility, duplicate names, stable selection, unique search, cancellation and stale target passed.\nPASS\n')
    except BaseException:
        (root / 'report').write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
