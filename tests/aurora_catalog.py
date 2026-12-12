"""Exercise Aurora's live sources and privacy boundaries in an offline profile."""

import os
from pathlib import Path
import time
import traceback

from workspaces import launch, until


def exercise():
    from qutebrowser.browser import history
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.mainwindow.mainwindow import MainWindow
    from qutebrowser.qt.core import QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        run = CommandRunner(window.win_id).run
        catalog = MainWindow._zen_aurora_catalog(window)
        browser = window.tabbed_browser
        tabs = browser.widget
        bookmarks = objreg.get('bookmark-manager')
        quickmarks = objreg.get('quickmark-manager')
        visits = history.web_history

        path = root / 'summit map.html'
        path.write_text('<title>Summit survey</title>')
        url = QUrl.fromLocalFile(str(path))
        first = browser.tabopen(url, background=False)
        second = browser.tabopen(url, background=False)
        until(lambda: all(tabs.page_title(tabs.indexOf(t)) == 'Summit survey' for t in (first, second)),
              'Local title never appeared')
        selected, other = catalog.pages('survey MAP', 'tabs')
        assert {selected.tab, other.tab} == {first, second} and selected.win_id == window.win_id
        assert selected.url.endswith('/summit%20map.html')
        tabs.tab_bar().moveTab(tabs.indexOf(selected.tab), tabs.indexOf(other.tab))
        assert [r.tab for r in catalog.pages('survey MAP', 'tabs')] == [other.tab, selected.tab]
        browser.close_tab(other.tab)
        assert [r.tab for r in catalog.pages('survey MAP', 'tabs')] == [selected.tab]

        bookmarks.add(url, 'Summit bookmark')
        visits.add_url(url, 'Summit history')
        for i in range(40):
            bookmarks.add(QUrl(f'https://saved.invalid/{i}'), f'Summit {i}')
        quickmarks.quickmark_add('https://notes.invalid/trail', 'Summit notebook')
        assert catalog.pages('notebook', 'bookmarks')[0].kind == 'quickmark'
        assert any(r.title == 'Summit bookmark' for r in catalog.pages('summit', 'bookmarks'))
        visits.add_url(QUrl('https://past.invalid/ice%20field'), 'Summit 100%_real',
                       atime=int(time.time()) - 2 * 86400)
        visits.add_url(QUrl('https://past.invalid/wrong'), 'Summit 100xxreal')
        visits.add_url(QUrl('https://past.invalid/redirect'), 'Summit 100%_real', redirect=True)
        visit, = catalog.pages('100%_real', 'history')
        assert visit.url.endswith('/ice%20field') and visit.detail == '2 days ago'
        assert catalog.pages('field 100%', 'history') == [visit]
        rows = catalog.pages('summit', 'all')
        assert [r.kind for r in rows[:3]] == ['tab', 'bookmark', 'history']
        assert [r.tab for r in rows if r.url == selected.url] == [selected.tab]
        assert any(r.url == visit.url for r in catalog.pages('', 'history'))
        visits.delete_url(visit.url)
        assert not catalog.pages('100%_real', 'history')

        commands = window.status.cmd.history
        for text in (':open -t winter trails', ':open -rb -- @google winter camps',
                     ':@google Winter camps', ':open --window @google winter equipment',
                     ':open -p @google winter private', ':open --private winter private',
                     ':open winter ;; quit', ':open winter.invalid', ':open winter'):
            commands.append(text)
        visits.add_url(QUrl('https://other.invalid/?q=winter+unrelated'))
        visits.add_url(QUrl('https://duckduckgo.com/?q=winter+boots&ia=web'))
        assert catalog.recent('winter', 'DEFAULT') == ['winter trails', 'winter boots']
        assert catalog.recent('WINTER', '@google') == ['winter equipment', 'Winter camps']
        assert catalog.recent('winter c', '@google') == ['Winter camps']

        run('open -w about:blank#regular-peer')
        peer = until(lambda: next((w for w in objreg.window_registry.values() if w is not window), None),
                     'Regular peer did not open')
        until(lambda: catalog.pages('regular-peer', 'tabs'), 'Missing tab in another regular window')
        assert catalog.pages('regular-peer', 'tabs')[0].win_id == peer.win_id
        run('open --private about:blank#confidential')
        private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                        'Private window did not open')
        incognito = MainWindow._zen_aurora_catalog(private)
        until(lambda: incognito.pages('confidential', 'tabs'), 'Private tab did not load')
        private.status.cmd.history.append(':open winter confidential')
        assert not incognito.pages('', 'history') and not incognito.recent('winter', 'DEFAULT')
        assert not incognito.pages('regular-peer', 'all') and not incognito.pages('survey', 'tabs')
        assert not catalog.pages('confidential', 'all') and not catalog.recent('winter conf', 'DEFAULT')

        run('set completion.web_history.max_items 0')
        assert not catalog.pages('', 'history') and catalog.recent('winter', 'DEFAULT') == ['winter trails']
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
