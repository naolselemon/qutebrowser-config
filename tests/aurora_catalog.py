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
        first_live = selected.tab
        first_live._widget.page().runJavaScript('document.title = \"Crevasse route\"')
        until(lambda: catalog.pages('crvss', 'tabs'), 'Tab title update was not indexed')
        assert not catalog.pages('survey', 'tabs')
        first_live._widget.page().runJavaScript('document.title = \"Summit survey\"')
        until(lambda: catalog.pages('survey', 'tabs'), 'Restored title missing')

        bookmarks.add(url, 'Summit bookmark')
        visits.add_url(url, 'Summit history')
        for i in range(40):
            bookmarks.add(QUrl(f'https://saved.invalid/{i}'), f'Summit {i}')
        quickmarks.quickmark_add('https://notes.invalid/trail', 'Summit notebook')
        assert catalog.pages('notebook', 'bookmarks')[0].kind == 'quickmark'
        assert any(r.title == 'Summit bookmark' for r in catalog.pages('summit', 'bookmarks'))
        quickmarks.delete('Summit notebook')
        bookmarks.delete('https://saved.invalid/14')
        assert not catalog.pages('notebook', 'bookmarks') and not catalog.pages('summit 14', 'bookmarks')
        quickmarks.quickmark_add('https://notes.invalid/ridge', 'Summit notebook')
        assert catalog.pages('notebook', 'bookmarks')[0].url.endswith('/ridge')
        visits.add_url(QUrl('https://past.invalid/ice%20field'), 'Summit 100%_real',
                       atime=int(time.time()) - 2 * 86400)
        visits.add_url(QUrl('https://past.invalid/wrong'), 'Summit 100xxreal')
        visits.add_url(QUrl('https://past.invalid/redirect'), 'Summit 100%_real', redirect=True)
        visit, = catalog.pages('100%_real', 'history')
        assert visit.url.endswith('/ice%20field') and visit.detail == '2 days ago'
        assert catalog.pages('field 100%', 'history') == [visit]
        rows = catalog.pages('summit', 'all')
        assert rows[0].tab is selected.tab
        assert any(r.kind == 'bookmark' for r in rows) and visit in rows
        assert [r.tab for r in rows if r.url == selected.url] == [selected.tab]
        assert any(r.url == visit.url for r in catalog.pages('', 'history'))
        visits.delete_url(visit.url)
        assert not catalog.pages('100%_real', 'history')

        now = int(time.time())
        github = QUrl('https://github.com/')
        visits.add_url(github, 'GitHub', atime=now - 90 * 86400)
        bookmarks.add(QUrl('https://docs.invalid/'), 'GitHub help')
        quickmarks.quickmark_add('https://tools.invalid/', 'GitHub desktop')
        visits.add_url(QUrl('https://media.invalid/'), 'YouTube')
        assert {p.title for p in catalog.pages('GTHB', 'all')} == {'GitHub desktop', 'GitHub help', 'GitHub'}
        assert catalog.pages('ytbe', 'history')[0].title == 'YouTube'
        assert catalog.pages('githbu', 'history')[0].title == 'GitHub'
        assert catalog.pages('gihtub', 'history')[0].title == 'GitHub'
        assert catalog.pages('gitxub', 'history')[0].title == 'GitHub'
        assert catalog.pages('giithub', 'history')[0].title == 'GitHub'
        assert catalog.pages('gthb help', 'bookmarks')[0].title == 'GitHub help'
        assert catalog.pages('smmt', 'tabs')[0].tab is selected.tab
        assert not catalog.pages('ghb', 'history')
        encoded = QUrl('https://library.invalid/caf%C3%A9%20notes')
        visits.add_url(encoded, 'Straße')
        for text in ('STRASSE', 'café notes', 'caf%C3%A9%20notes'):
            assert catalog.pages(text, 'history')[0].title == 'Straße'
        assert catalog.pages('github', 'all')[0].title == 'GitHub'
        visits.add_url(QUrl('https://literal.invalid/'), 'GTHB')
        assert catalog.pages('gthb', 'all')[0].title == 'GTHB'

        fresh = QUrl('https://fresh.invalid/')
        frequent = QUrl('https://usual.invalid/a%20b')
        visits.add_url(frequent, 'Atlas guide', atime=now - 3 * 86400)
        visits.add_url(fresh, 'Atlas journal', atime=now - 60)
        bookmarks.add(QUrl('https://saved.invalid/atlas'), 'Atlas map')
        assert catalog.pages('atlas', 'all')[0].title == 'Atlas journal'
        for i in range(7):
            visits.add_url(frequent, 'Atlas guide', atime=now - 3 * 86400 + i)
            visits.add_url(fresh, 'Atlas journal', redirect=True)
        assert catalog.pages('atlas', 'all')[0].title == 'Atlas guide'
        bookmarks.add(frequent, 'Other Atlas guide')
        assert catalog.pages('atlas', 'all')[0].kind == 'bookmark'
        visits.delete_url(frequent.toString())
        assert catalog.pages('atlas', 'all')[0].title == 'Atlas journal'
        assert not catalog.pages('atlas', 'history', use_history=False)

        # Ranking must happen before the display limit, not after.
        for i in range(270):
            visits.add_url(QUrl(f'https://catalog.invalid/{i}'), f'About GitHub {i}', atime=now + 2 - i)
        assert catalog.pages('github', 'history')[0].title == 'GitHub'
        run('set completion.web_history.max_items 2')
        assert not catalog.pages('ytbe', 'history') and not catalog.pages('github.com', 'history')
        # Eviction, delete/backfill and reuse of the maximum SQLite rowid.
        visits.add_url(QUrl('https://latest.invalid/'), 'Horizon line', atime=now + 10)
        visits.add_url(QUrl('https://next.invalid/'), 'Waterfall', atime=now + 11)
        assert [p.title for p in catalog.pages('', 'history')] == ['Waterfall', 'Horizon line']
        visits.delete_url('https://next.invalid/')
        assert [p.title for p in catalog.pages('', 'history')] == ['Horizon line', 'About GitHub 0']
        visits.add_url(QUrl('https://reuse.invalid/'), 'Stone bridge', atime=now + 12)
        assert catalog.pages('stne brdge', 'history')[0].title == 'Stone bridge'
        visits.add_url(QUrl('https://reuse.invalid/'), 'Stone arch', atime=now + 13)
        assert not catalog.pages('brdge', 'history')
        assert catalog.pages('arch', 'history')[0].title == 'Stone arch'
        run('set completion.web_history.max_items -1')
        assert catalog.pages('ytbe', 'history')[0].title == 'YouTube'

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
        peer_catalog = MainWindow._zen_aurora_catalog(peer)
        visits.add_url(QUrl('https://other.invalid/valley'), 'Canyon cliffs')
        assert peer_catalog.pages('cnyn', 'history') == catalog.pages('cnyn', 'history')
        assert peer_catalog.pages('cnyn', 'history')[0].title == 'Canyon cliffs'
        run('open --private about:blank#confidential')
        private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                        'Private window did not open')
        incognito = MainWindow._zen_aurora_catalog(private)
        until(lambda: incognito.pages('confidential', 'tabs'), 'Private tab did not load')
        private.status.cmd.history.append(':open winter confidential')
        assert not incognito.pages('', 'history') and not incognito.recent('winter', 'DEFAULT')
        assert not incognito.pages('regular-peer', 'all') and not incognito.pages('survey', 'tabs')
        assert not catalog.pages('confidential', 'all') and not catalog.recent('winter conf', 'DEFAULT')
        assert not incognito.pages('ytbe', 'all') and not incognito.pages('gthb', 'history')
        run('set completion.web_history.max_items 0')
        assert not catalog.pages('ytbe', 'history') and not catalog.pages('', 'history')
        assert catalog.recent('winter', 'DEFAULT') == ['winter trails']
        run('set completion.web_history.max_items -1')
        assert catalog.pages('ytbe', 'history')[0].title == 'YouTube'
        visits.clear()
        assert not catalog.pages('ytbe', 'history') and not catalog.pages('github', 'history')
        assert not peer_catalog.pages('cnyn', 'history')

        # Split a single second across idle turns. Replace one loaded
        # completion with an older one and promote an unread encoded URL.
        tied = [QUrl(f'https://tie.invalid/{i}%20notes') for i in range(130)]
        for i, link in enumerate(tied):
            visits.add_url(link, f'Ridge {i}', atime=now)
        run('set completion.web_history.max_items 130')
        store = MainWindow._zen_aurora_library.history
        store.timer.timeout.emit()
        boundary = QUrl(store.pages.order[-1][2])
        visits.delete_url(boundary.toString())
        visits.add_url(tied[-1], 'Ridge older', atime=now - 1)
        visits.add_url(tied[7], 'Ridge repeat', atime=now)
        visits.add_url(QUrl('https://tie.invalid/new'), 'Ridge latest', atime=now)
        expected = ['Ridge latest', 'Ridge repeat']
        expected.extend(f'Ridge {i}' for i in reversed(range(129)) if tied[i] != boundary and i != 7)
        expected.append('Ridge older')
        assert [p.title for p in catalog.pages('', 'history')] == expected
        assert catalog.pages('ridge', 'history')[0].title == 'Ridge repeat'

        visits.add_url(QUrl('https://new.invalid/'), 'Canyon sunrise')
        assert peer_catalog.pages('cnyn', 'history')[0].title == 'Canyon sunrise'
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
