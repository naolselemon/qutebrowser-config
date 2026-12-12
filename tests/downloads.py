"""Exercise save, completion and transfer actions in a disposable qutebrowser."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from threading import Event, Thread
import traceback

from workspaces import launch, until


@contextmanager
def partial_transfer():
    received = Event()
    release = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Length', str(100 * 1024))
            self.end_headers()
            # Qt throttles downloadProgress to 100 ms. Start the gap only
            # after the browser has consumed the first write, not on send.
            self.wfile.write(bytes(64 * 1024 - 1))
            received.wait()
            if not release.wait(.2):
                self.wfile.write(b'\0')
            release.wait()

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}/Nordic-atlas.zip', received
        finally:
            release.set()
            received.set()
            server.shutdown()
            thread.join()


def exercise():
    from PyQt6.QtTest import QTest
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.mainwindow import prompt
    from qutebrowser.qt.core import Qt, QTimer, QUrl
    from qutebrowser.qt.gui import QColor, QImage
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    # Keep ~ expansion and completions inside this disposable profile.
    os.environ['HOME'] = str(root)
    site, target, opened = root / 'site', root / 'Pictures', root / 'opened'
    origin = os.environ['QUTE_TEST_ORIGIN']
    report = root / 'report'
    try:
        window = next(iter(objreg.window_registry.values()))
        run = CommandRunner(window.win_id).run
        window.resize(1120, 780)
        window.show()
        window.activateWindow()
        until(window.isActiveWindow, 'No active browser window')
        host = window._prompt_container
        key, mod = Qt.Key, Qt.KeyboardModifier
        handle = window.windowHandle()

        def press(k, mods=mod.NoModifier):
            QTest.keyClick(handle, k, mods)

        def click(button):
            point = button.mapTo(window, button.rect().center())
            assert window.childAt(point) is button, ('Unreachable action', button.accessibleName())
            QTest.mouseClick(handle, Qt.MouseButton.LeftButton, pos=point)

        def capture(name):
            if folder := os.environ.get('QUTE_TRANSFER_CAPTURE'):
                assert window.grab().save(str(Path(folder) / (name + '.png')))

        def save_bar():
            until(lambda: host.isVisible() and isinstance(host._prompt, prompt.DownloadFilenamePrompt),
                  'Missing save prompt')
            return host._prompt

        def toggle():
            press(key.Key_Comma)
            press(key.Key_D)

        run('set tabs.show never')
        run('set messages.timeout 100')
        run('set downloads.location.remember false')
        (target / 'Wallpapers').mkdir(parents=True)
        (target / 'Work Notes').mkdir()
        run('set downloads.location.directory ' + str(target))
        # Exercise the native open dispatcher without starting a file manager.
        opened.mkdir()
        run(f'set downloads.open_dispatcher "ln -s -t {opened}"')
        photo = site / 'Alpine-night.jpg'
        if image := os.environ.get('QUTE_TRANSFER_BACKGROUND'):
            photo.write_bytes(Path(image).read_bytes())
        else:
            sample = QImage(96, 64, QImage.Format.Format_RGB32)
            sample.fill(QColor('#437fc1'))
            assert sample.save(str(photo))
        (site / 'index.html').write_text('<title>Photos</title><body style="background:center / cover url(Alpine-night.jpg)">')
        run('open ' + origin + '/index.html')
        page = window.tabbed_browser.widget.currentWidget()._widget.page()
        until(lambda: page.title() == 'Photos' and not page.isLoading() and window._zen_reload_ring.isHidden(),
              'Local page did not settle')
        if image:
            until(lambda: window.grab().toImage().pixelColor(100, 180).lightness() < 235,
                  'The capture backdrop has not painted yet')

        run('download ' + origin + '/' + photo.name)
        bar = save_bar()
        assert bar.filename.text() == photo.name
        assert bar._lineedit.text() == '~/Pictures/'
        until(bar._lineedit.hasFocus, 'A shortcut would land outside the folder field')
        QTest.keyClicks(bar._lineedit, 'W')
        until(lambda: bar.suggestions.model().rowCount() == 2, 'Folder prefix did not show both matches')
        capture('save')
        press(key.Key_Tab)
        assert bar._lineedit.text().endswith('Wallpapers/')
        press(key.Key_Tab)
        assert bar._lineedit.text().endswith('Work Notes/')
        press(key.Key_Tab, mod.ShiftModifier)
        assert bar._lineedit.text().endswith('Wallpapers/')
        press(key.Key_F2)
        until(bar.filename.hasFocus, 'F2 did not enter filename editing')
        QTest.keyClicks(bar.filename, 'Polar sky')
        press(key.Key_Return)
        saved = target / 'Wallpapers' / 'Polar sky.jpg'
        until(lambda: saved.exists() and saved.read_bytes() == photo.read_bytes(), 'Renamed file not saved intact')
        assert host.isHidden() and window._downloadview.isHidden()

        # A second request for that file must still get the native overwrite question.
        run('download ' + origin + '/' + photo.name)
        save_bar()
        run(f'prompt-accept "{saved}"')
        until(lambda: isinstance(host._prompt, prompt.YesNoPrompt), 'Overwrite guard bypassed')
        press(key.Key_N)
        until(host.isHidden, 'Declining overwrite left a prompt open')
        assert saved.read_bytes() == photo.read_bytes()

        pdf = site / 'Field-notes.pdf'
        run(f'download --dest {target / pdf.name} {origin}/{pdf.name}')  # 404 until retry
        until(lambda: any(d.error_msg for d in window._download_model), 'Missing failed download')
        with partial_transfer() as (url, received):
            run(f'download --dest {target / "Nordic-atlas.zip"} {url}')
            active = next(d for d in window._download_model if not d.done)
            until(lambda: active.fileobj.tell() == 64 * 1024 - 1, 'Download did not consume the first chunk')
            received.set()
            toggle()
            library = window._downloadview
            until(library.isVisible, ',d did not show Downloads')

            def row(action):
                return next((r for r in library._rows if r.isVisible() and r._action.accessibleName() == action), None)

            until(lambda: row('Cancel') and '64%' in row('Cancel')._percent.text(), 'Missing real transfer progress')
            until(lambda: row('Open folder') and row('Open folder')._thumbnail,
                  'Completed local photo did not get a thumbnail')
            for action in ('Open folder', 'Retry', 'Cancel'):
                button = row(action)._action
                assert not button.icon().isNull() and not button.text() and button.toolTip(), action
            capture('downloads')
            click(row('Open folder')._more)
            menu = until(QApplication.activePopupWidget, 'More actions did not open')
            copy = next(a for a in menu.actions() if a.text() == 'Copy URL')
            QTest.mouseClick(menu.windowHandle(), Qt.MouseButton.LeftButton, pos=menu.actionGeometry(copy).center())
            assert QApplication.clipboard().text() == origin + '/' + photo.name
            click(library.filters['complete'])
            assert row('Open folder') and not row('Retry') and not row('Cancel')
            click(row('Open folder')._action)
            until(lambda: (opened / 'Wallpapers').resolve() == saved.parent, 'Wrong folder opened')
            click(library.filters['all'])
            press(key.Key_F, mod.ControlModifier)
            until(library.field.hasFocus, 'Search field not focused')
            for letter in (key.Key_P, key.Key_D, key.Key_F):
                press(letter)
            assert row('Retry') and not row('Open folder') and not row('Cancel')
            press(key.Key_Escape)
            until(library.isHidden, 'Escape did not restore the browser')
            toggle()
            until(lambda: row('Cancel') and row('Retry'), 'Stale filter after reopening')
            click(row('Cancel')._action)
            until(lambda: not window._download_model.running_downloads(), 'Cancel left the transfer running')
            assert not (target / 'Nordic-atlas.zip').exists()

        pdf.write_bytes(b'%PDF-1.4\n%%EOF\n')
        click(row('Retry')._action)
        save_bar()
        press(key.Key_Return)
        retried = target / pdf.name
        until(lambda: retried.exists() and retried.read_bytes() == pdf.read_bytes(), 'Retry lost the target')
        if library.isHidden():
            toggle()
        until(library._clear.isEnabled, 'Cannot clear finished transfers')
        click(library._clear)
        until(lambda: not list(window._download_model), 'Finished entries not removed')
        assert retried.is_file() and saved.is_file(), 'Clearing removed files from disk'
        if library.isVisible():
            toggle()

        # A page-triggered transfer asks inside a blocking WebEngine event loop.
        def accept_page_download(question):
            if question is not None:
                QTimer.singleShot(0, lambda: press(key.Key_Return))

        prompt.prompt_queue.show_prompts.connect(accept_page_download)
        page.download(QUrl(origin + '/' + photo.name), 'From page.jpg')
        result = target / 'From page.jpg'
        until(lambda: result.exists() and result.read_bytes() == photo.read_bytes(), 'WebEngine save failed')
        prompt.prompt_queue.show_prompts.disconnect(accept_page_download)
        run('download ' + origin + '/' + photo.name)
        save_bar()
        press(key.Key_Escape)
        until(host.isHidden, 'Save prompt ignored Escape')
        assert not (target / photo.name).exists()
        report.write_text('QtNetwork and WebEngine saves, completion, rename, overwrite, filters, '
                          'folder handoff, cancel, retry and clear passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
