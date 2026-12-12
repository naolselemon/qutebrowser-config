"""Exercise Aurora consent, filtering and cancellation in a disposable qutebrowser."""
import json
import os
from pathlib import Path
from threading import Event
import traceback
from urllib.parse import parse_qs, urlsplit

from veto_download import site
from workspaces import launch, source_file, until


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.config import config as settings
    from qutebrowser.qt.core import Qt, QTimer
    from qutebrowser.qt.widgets import QApplication, QLabel
    from qutebrowser.utils import objreg, standarddir

    report = Path(os.environ['QUTE_WORKSPACE_TEST']) / 'report'
    source = Path(os.environ['QUTE_TEST_CONFIG']).parent / 'ui/aurora_suggestions.py'
    release = Event()

    def serve(req):
        url = urlsplit(req.path)
        term = parse_qs(url.query).get('q', [''])[0]
        if term == 'slow search':
            release.wait(4)
        if term == 'redirect':
            req.send(status=302, Location='/followed')
        elif term == 'oversized':
            req.send(b' ' * 65536 + b'[{"phrase":"too large"}]')
        elif term == 'broken':
            req.send(b'[{"phrase":"bad \xff"}]')
        elif term == 'mismatch':
            req.send(b'["earlier",["wrong query"]]')
        elif url.path == '/google.com':
            req.send(json.dumps([term, [term, 'Aurora borealis', 'aurora BOREALIS', None,
                                        'bad\nline', '<b>markup</b>', 'bad\u202etext', ';; quit',
                                        'a' * 121, 'Northern lights']]).encode(),
                     **{'Set-Cookie': 'tracking=yes; Path=/'})
        else:
            req.send(json.dumps([{}, 5, {'phrase': term + ' guide'}, {'phrase': False}]).encode())

    try:
        win = next(iter(objreg.window_registry.values()))
        run = CommandRunner(win.win_id).run
        calls = []

        def command(window, mode, expected):
            view = window._messageview
            view.clear_messages()
            CommandRunner(window.win_id).run(('aurora-suggestions ' + mode).strip())
            until(lambda: any(label.isVisible() and expected in label.text() for label in view.findChildren(QLabel)),
                  'No local feedback: ' + expected)

        with site(serve) as (origin, requests):
            def client(window=win):
                service = window._zen_aurora_suggestions(window, calls.append)
                # All requests, even ones a broken privacy gate lets through, stay on loopback.
                service._endpoints = {host: f'{origin}/{host}?q=' for host in service._endpoints}
                return service

            command(win, '', 'suggestions off')
            service = client()
            service.request('before opt in', 'DEFAULT')
            run('open --private about:blank')
            private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                            'No private window')
            command(private, 'on', 'always off')
            command(win, 'status', 'suggestions off')
            command(win, 'on', 'suggestions on')
            QTest.qWait(420)
            assert not requests and not calls, 'Enabling sent a previous query'

            run(source_file(source))
            command(win, 'status', 'suggestions on')
            run('quickmark-add https://example.invalid/ observatory')
            engines = dict(settings.val.url.searchengines)
            engines['@other'] = 'https://google.com.example.invalid/search?q={}'
            settings.instance.set_obj('url.searchengines', engines)
            client(private).request('private window', 'DEFAULT')
            client().request('private destination', '@google', private=True)
            client().request('unsupported provider', '@other')
            for query in ('https://example.org/', 'example.com', 'qute://settings', 'file:///tmp/example',
                          '~/notes', '/etc/hosts', 'localhost', 'localhost:8000', 'intranet', '10.0.0.1',
                          'user@example.org', 'observatory', 'observat', 'api key abc', 'abc123secret',
                          'Bearer opaque', 'sk-proj-test', 'password hidden', 'two\nlines'):
                client().request(query, 'DEFAULT')
            cancelled = client()
            cancelled.request('never sent', 'DEFAULT')
            cancelled.cancel()
            service.request('discard this', 'DEFAULT')
            service.request('aurora', '@google')
            until(lambda: calls, 'No Google result')
            assert calls == [['Aurora borealis', 'Northern lights']], calls
            assert [path for path, _ in requests] == ['/google.com?q=aurora'], requests

            service.request('café nearby', 'DEFAULT')
            until(lambda: len(calls) == 2, 'No DuckDuckGo result')
            assert calls[-1] == ['café nearby guide']
            assert requests[-1][0] == '/duckduckgo.com?q=caf%C3%A9%20nearby'
            assert 'Cookie' not in requests[-1][1]
            # The client predates :config-source. It must still lose its offered rows immediately.
            command(win, 'off', 'suggestions off')
            assert calls[-1] == []
            calls.clear()
            command(win, 'on', 'suggestions on')
            service.request('slow search', 'DEFAULT')
            until(lambda: any('slow%20search' in path for path, _ in requests), 'No delayed request')
            service.request('replacement', 'DEFAULT')
            release.set()
            for term in ('redirect', 'broken', 'oversized', 'mismatch'):
                client().request(term, '@google' if term == 'mismatch' else 'DEFAULT')
            until(lambda: len(requests) >= 8 and calls, 'Missing loopback responses')
            QTest.qWait(100)
            assert calls == [['replacement guide']], calls
            assert not any('/followed' in path for path, _ in requests), requests

            calls.clear()
            release.clear()
            service.request('slow search', 'DEFAULT')
            until(lambda: len(requests) == 9, 'No request before opt-out')
            command(win, 'off', 'suggestions off')
            release.set()
            run(source_file(source))
            command(win, '', 'suggestions off')
            service.request('disabled again', 'DEFAULT')
            QTest.qWait(420)
            assert not calls and len(requests) == 9, (calls, requests)

            # Verify the palette itself: navigating local sources must not
            # request completions, and opt-out must clear already visible ones.
            private.close()
            win.activateWindow()
            until(win.isActiveWindow, 'Original window not active')
            command(win, 'on', 'suggestions on')
            run('aurora')
            panel = win._zen_aurora
            panel.online._endpoints = service._endpoints
            panel.filters['bookmarks'].click()
            QTest.keyClicks(panel.field, 'polar ice')
            QTest.qWait(380)
            assert len(requests) == 9
            panel.filters['all'].click()
            QTest.keyClicks(panel.field, ' cap')
            until(lambda: any(r.title == 'polar ice cap guide' for r in panel.model.items), 'No inline suggestion')
            assert len(requests) == 10 and requests[-1][0] == '/duckduckgo.com?q=polar%20ice%20cap'
            command(win, 'off', 'suggestions off')
            assert not any(r.kind == 'suggestion' for r in panel.model.items)
            command(win, 'on', 'suggestions on')
            panel.destination_button.click()
            menu = until(QApplication.activePopupWidget, 'No destination menu')
            action = next(a for a in menu.actions() if a.text() == 'Private window')
            QTest.mouseClick(menu.windowHandle(), Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
            QTest.keyClicks(panel.field, ' study')
            QTest.qWait(380)
            assert len(requests) == 10 and panel.field.text() == 'polar ice cap study'
            QTest.keyClick(win.windowHandle(), Qt.Key.Key_Escape)

            # Invalid data must not be interpreted as consent after restart/reload.
            marker = Path(standarddir.data()) / 'aurora-suggestions'
            marker.write_bytes(b'on\ntrailing')
            run(source_file(source))
            command(win, 'status', 'suggestions off')
        report.write_text('Loopback suggestions, consent, privacy, parsing and cancellation passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        release.set()
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
