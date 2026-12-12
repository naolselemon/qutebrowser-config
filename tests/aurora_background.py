"""Exercise Aurora history races in a disposable, offline qutebrowser profile."""
from concurrent.futures import CancelledError
from contextlib import contextmanager
import os
from pathlib import Path
from threading import Event, get_ident
import time
import traceback

from workspaces import launch, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.browser import history
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.config import config as settings
    from qutebrowser.mainwindow.mainwindow import MainWindow
    from qutebrowser.qt.core import QEvent, Qt, QTimer, QUrl
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg, standarddir

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        if not Path(standarddir.data()).resolve().is_relative_to(root):
            raise RuntimeError('Requires disposable profile')
        win = next(iter(objreg.window_registry.values()))
        run = CommandRunner(win.win_id).run
        gui = get_ident()
        tab = win.tabbed_browser.widget.currentWidget()
        until(lambda: tab.load_status().name == 'success', 'Initial navigation did not finish')
        origin = os.environ['QUTE_TEST_ORIGIN']
        settings.instance.set_obj('url.searchengines', {'DEFAULT': origin + '/search?q={}'})
        visits = history.web_history
        now = int(time.time())
        for i in range(270):
            # Real, broad vocabulary buckets for the gated searches below.
            url = f'{origin}/entry{i}/chapter{i}/record{i}/section{i}'
            visits.add_url(QUrl(url), f'Field almanac {i}', atime=now - 3 * 86400 - i)
        visits.add_url(QUrl(origin + '/loose'), 'Field manual almanac')
        visits.add_url(QUrl(origin + '/old'), 'Almanac', atime=now - 90 * 86400)
        objreg.get('bookmark-manager').add(QUrl(origin + '/guide'), 'Almanac guide')
        visits.add_url(QUrl(origin + '/workbench'), 'GitHub Café')
        visits.add_url(QUrl(origin + '/zenith'), 'Zenith')
        secret = 'Eclipse Cinder Retreat Reload Erased'
        visits.add_url(QUrl(origin + '/secret'), secret)
        path = root / 'target.html'
        path.write_text('<title>Solstice</title>')
        target = QUrl.fromLocalFile(str(path))
        visits.add_url(target, 'Solstice')
        visits.add_url(QUrl(origin + '/other'), 'Solstice forecast')

        def palette():
            store = MainWindow._zen_aurora_library.history
            until(lambda: not store.timer.isActive(), 'History index did not settle')
            win.activateWindow()
            until(win.isActiveWindow, 'Window inactive after popup dismissal')
            run('aurora')
            panel = win._zen_aurora
            until(panel.field.hasFocus, 'Palette did not take focus')
            return panel

        def edit(panel, text):
            panel.field.selectAll()
            QTest.keyClicks(panel.field, text)

        def press(key):
            QTest.keyClick(win.windowHandle(), key)

        @contextmanager
        def pending(panel, text):
            # Hold exactly one real lookup. Never wait on the GUI thread, even
            # if navigation asks for the same matches synchronously.
            index = type(MainWindow._zen_aurora_library.history.pages.index)
            original = index.bands
            started, release, finished = Event(), Event(), Event()
            aborted = Event()
            timed_out = False

            def gated(self, query):
                nonlocal timed_out
                if query.text != text or get_ident() == gui or len(self.docs) < 256 or started.is_set():
                    yield from original(self, query)
                    return
                started.set()
                timed_out = not release.wait(5)
                try:
                    yield from original(self, query)
                except CancelledError:
                    aborted.set()
                    raise
                finally:
                    finished.set()

            index.bands = gated
            try:
                edit(panel, text)
                until(started.is_set, f'{text}: history lookup did not run off the GUI thread')
                assert panel._pending is not None and panel.query == text
                token = panel._pending
                yield
            finally:
                release.set()
                index.bands = original
            until(finished.is_set, f'{text}: worker did not finish')
            assert not timed_out, f'{text}: GUI blocked waiting for the worker'
            assert aborted.is_set() == token.is_set(), f'{text}: superseded lookup kept scanning'

        def settle(panel):
            # Cancellation can clear the panel before the queued Qt delivery.
            worker = MainWindow._zen_aurora_library.worker
            until(lambda: panel._pending is None and worker._active is None, 'Search did not settle')

        def watch(panel):
            # Catch even a stale publication replaced before the next event-loop turn.
            shown = set()

            def record(*_):
                shown.update(r.title for r in panel.model.items if r.kind in ('history', 'recent'))

            panel.model.modelReset.connect(record)
            panel.model.dataChanged.connect(record)
            record()
            return shown

        panel = palette()
        # Compare each edit with a fresh catalog, including a typo that
        # appears after neither of the two preceding prefixes matched.
        for text in ('g', 'gt', 'gth', 'gthb', 'git', 'githbu', 'github', 'git cafe', 'git caf', 'git'):
            edit(panel, text)
            settle(panel)
            fresh = MainWindow._zen_aurora_catalog(win).pages(text, 'all')
            assert [p.url for p in panel.pages] == [p.url for p in fresh], text
            if text in ('gthb', 'githbu', 'git caf'):
                assert any(p.title == 'GitHub Café' for p in panel.pages), text

        # No event-loop turn between edits. Don't show even a cheap first
        # hit, and apply Down to the final text, not the previously drawn row.
        edit(panel, 'spinnak')
        settle(panel)
        shown = watch(panel)
        edit(panel, 'zenith')
        edit(panel, 'gthb')
        press(Qt.Key.Key_Down)
        settle(panel)
        assert 'Zenith' not in shown and panel.selected().title == 'GitHub Café'

        # An empty refinement must not hide a new hit from the next edit.
        edit(panel, 'spinnak')
        settle(panel)
        assert not panel.pages
        visits.add_url(QUrl(origin + '/sail'), 'Spinnaker')
        edit(panel, 'spinnake')
        settle(panel)
        assert panel.pages[0].title == 'Spinnaker'

        panel.filters['history'].click()
        with pending(panel, 'eclipse'):
            # A prior mixed search must not bind one bookmark to the busy
            # history worker. It is usable immediately, before we unblock it.
            panel.filters['bookmarks'].click()
            edit(panel, 'almanac')
            assert panel._pending is None and [p.title for p in panel.pages] == ['Almanac guide']
            panel.filters['history'].click()
            for text in ('cinder', 'retreat', 'almanac'):
                edit(panel, text)
            shown = watch(panel)
        for scope in ('history', 'all'):
            if scope == 'all':
                panel.filters['all'].click()
            settle(panel)
            expected = panel.catalog.pages('almanac', scope)
            assert panel.query == 'almanac' and panel.pages == expected and secret not in shown
            assert expected[0].title == 'Almanac' and sum(r.kind == 'history' for r in expected) == 256

        # A newer loose match must not displace an older phrase at the limit.
        edit(panel, 'field almanac')
        settle(panel)
        assert len(panel.pages) == 256 and all(r.title.startswith('Field almanac ') for r in panel.pages)
        edit(panel, 'field manual almanac')
        settle(panel)
        assert panel.pages[0].url == origin + '/loose'

        # A different first hit was visible immediately before this edit.
        with pending(panel, 'solstice'):
            press(Qt.Key.Key_Down)
            press(Qt.Key.Key_Return)
        until(lambda: tab.url() == target and tab.load_status().name == 'success',
              'Down + Enter did not open the new first page')

        # Return in the same turn as a burst still opens the latest action.
        panel = palette()
        edit(panel, 'zenith')
        edit(panel, target.toString() + '#burst')
        press(Qt.Key.Key_Return)
        until(lambda: tab.url().fragment() == 'burst', 'Return opened a superseded action')

        panel = palette()
        with pending(panel, 'cinder'):
            panel.destination_button.click()
            menu = until(QApplication.activePopupWidget, 'Missing destination menu')
            action = next(a for a in menu.actions() if a.text() == 'Private window')
            QTest.mouseClick(menu.windowHandle(), Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
            shown = watch(panel)
        settle(panel)
        assert panel.destination == 'private' and panel.query == 'cinder' and not panel.pages and not shown
        assert panel.catalog._refinement is None
        win.activateWindow()
        until(panel.field.hasFocus, 'Search focus not restored after destination popup')
        press(Qt.Key.Key_Escape)
        assert win._zen_aurora is None

        for text in ('retreat', 'reload'):
            panel = palette()
            with pending(panel, text):
                if text == 'retreat':
                    press(Qt.Key.Key_Escape)
                else:
                    run('config-source')
                assert win._zen_aurora is None and panel._pending is None
                QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            assert win._zen_aurora is None

        panel = palette()
        with pending(panel, 'erased'):
            visits.clear()
            shown = watch(panel)
        settle(panel)
        assert panel.query == 'erased' and not panel.pages and not shown
        report.write_text('Background ranking, cancellation, navigation and privacy passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
