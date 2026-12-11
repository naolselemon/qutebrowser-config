"""Exercise the website theme in real, offline WebEngine documents.

Run: python tests/website_theme.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import traceback

from workspaces import js, launch, until


HEAD = '<!doctype html><meta charset=utf-8><link rel="icon" href="data:,">'
PAGE = HEAD + '''<style>
  :root {color-scheme:only light}
  html[data-mode=dark] {color-scheme:dark}
  body {margin:0}
  main {height:100px;padding-left:20px;background:#faf1dc;color:#302419}
  html[data-mode=dark] main {background:#172637;color:#f4ead4}
  iframe {position:absolute;left:120px;top:10px;width:80px;height:40px;border:0}
  </style><main>Field notes</main><input aria-label="Draft">
  <button onclick="document.documentElement.dataset.mode =
    document.documentElement.dataset.mode === 'dark' ? 'light' : 'dark'">Switch appearance</button>
  <iframe src="/frame.html"></iframe>'''
FRAME = HEAD + '''<style>
  html {background:#e7f1fa;color:#1d3141}
  body {margin:0;padding:0 0 0 25px}
  </style><title>Embedded</title><body>Note</body>'''
LIGHT = (250, 241, 220)
DARK = (23, 38, 55)
FRAME_COLOR = (231, 241, 250)

# Sample currentColor alongside the background so screenshots exercise the
# authored foreground and semantic roles without depending on font rasterization.
SWATCHES = '''
  <style>
    body {margin:0;background:var(--bg);color:var(--fg);min-height:100vh}
    i {display:inline-block;width:32px;height:32px;background:currentColor}
    .success {color:var(--success)} .danger {color:var(--danger)}
  </style><body><i></i><i class=success></i><i class=danger></i></body>'''
PRIMER = '''<!doctype html>
  <html data-color-mode="auto" data-light-theme="light" data-dark-theme="dark">
  <meta charset=utf-8><link rel=icon href="data:,"><style>
    :root {color-scheme:light;--bg:#fff;--fg:#1f2328;--success:#1a7f37;--danger:#d1242f}
    [data-color-mode=dark][data-dark-theme=dark] {
      color-scheme:dark;--bg:#0d1117;--fg:#f0f6fc;--success:#3fb950;--danger:#f85149}
    [data-color-mode=dark][data-dark-theme=dark_dimmed] {
      color-scheme:dark;--bg:#22272e;--fg:#adbac7;--success:#57ab5a;--danger:#e5534b}
  </style>''' + SWATCHES


def role_page(*, dark):
    canvas, panel, line, ink, muted, good, bad, link = (
        ('242424', '393939', '606060', 'eeeeee', 'aaaaaa', '61cf83', 'ff7980', '77aeff') if dark else
        ('ffffff', 'eeeeee', 'bbbbbb', '000000', '666666', '087733', 'b51725', '155ac0'))
    return HEAD + f'''<style>
      :root {{color-scheme:only {'dark' if dark else 'light'};background:#{canvas};color:#{ink}}}
      body {{display:flex;margin:0;background:#{canvas};color:#{ink}}}
      i,img {{width:24px;height:32px;box-sizing:border-box}}
      i {{background:currentColor}}
      .panel {{background:#{panel};border-right:6px solid #{line}}}
      .muted {{color:#{muted}}} .success {{color:#{good}}}
      .danger {{color:#{bad}}} .link {{color:#{link}}}
      </style><body><i class=panel></i><i></i><i class=muted></i><i class=success></i>
      <i class=danger></i><i class=link></i><img alt="Artwork"
      src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='24' height='32'%3E%3Crect width='24' height='32' fill='%23e67c3b'/%3E%3C/svg%3E"></body>'''


def site_modes(root, origin, window, alternate):
    from configparser import ConfigParser
    import json

    from qutebrowser.api import cmdutils
    from qutebrowser.commands import cmdexc
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.misc import objects
    from qutebrowser.qt.core import QRect, QUrl
    from qutebrowser.qt.webenginecore import QWebEngineSettings
    from qutebrowser.utils import objreg, standarddir

    tabs = window.tabbed_browser
    run = CommandRunner(window.win_id).run
    tab = tabs.widget.currentWidget()
    url = origin + '/notes.html'
    child = url.replace('notes.test', 'child.notes.test')
    store = Path(standarddir.data()) / 'site-themes.ini'

    def saved():
        ini = ConfigParser(interpolation=None)
        ini.read(store)
        return ini.get('General', 'notes.test', fallback=None)

    def loaded(view, address):
        until(lambda: js(view, 'document.querySelector("iframe")?.contentDocument?.title === "Embedded"'
                        ' && location.href') == address, f'Did not load {address} and its frame')

    def pixels(view, x, y):
        return view._widget.grab(QRect(x, y, 1, 1)).toImage().pixelColor(0, 0).getRgb()[:3]

    def paint(view, expected, *, reader=False):
        # Sample solid areas away from glyphs. Also require readable document
        # colors: darkening the final pixels with ForceDarkMode is not enough.
        def matches():
            outer, inner = pixels(view, 8, 8), pixels(view, 130, 20)
            if not reader:
                return (outer, inner) == (expected, FRAME_COLOR)
            if max(outer) >= 145 or max(inner) >= 145:
                return False
            return js(view, '''(() => {
                const frame = document.querySelector('iframe')?.contentDocument;
                if (!frame?.body) return false;
                const luminance = value => {
                    const [r, g, b] = value.match(/[\\d.]+/g).map(n => Number(n) / 255)
                      .map(n => n <= .04045 ? n / 12.92 : ((n + .055) / 1.055) ** 2.4);
                    return .2126 * r + .7152 * g + .0722 * b;
                };
                const readable = (background, text) => {
                    const bg = luminance(background), fg = luminance(text);
                    return bg < .2 && (fg + .05) / (bg + .05) >= 4.5;
                };
                const style = getComputedStyle(document.querySelector('main'));
                const frameStyle = frame.defaultView.getComputedStyle(frame.documentElement);
                return readable(style.backgroundColor, style.color) &&
                       readable(frameStyle.backgroundColor, frame.defaultView.getComputedStyle(frame.body).color);
            })()''')

        until(matches, f'Wrong page or frame appearance for {view.url().toString()} (site palette={reader})')
        native_dark = getattr(QWebEngineSettings.WebAttribute, 'ForceDarkMode', None)
        if native_dark is not None:
            assert not view._widget.page().settings().testAttribute(native_dark), 'Enabled native forced inversion'

    def authored(view, mode=None):
        # Compare against an inert parse, not a capture taken after a possible
        # theme injection. This catches extra styles, attributes and wrappers.
        assert js(view, f'''(() => {{
            const parse = html => new DOMParser().parseFromString(html, 'text/html').documentElement;
            const content = doc => {{
              const copy = doc.documentElement.cloneNode(true);
              // Stock qutebrowser inserts an empty user stylesheet in each frame.
              for (const style of copy.querySelectorAll('style:empty'))
                if (!style.hasAttributes()) style.remove();
              return copy;
            }};
            const expected = parse({json.dumps(PAGE)});
            if ({json.dumps(mode)}) expected.dataset.mode = {json.dumps(mode)};
            const frame = document.querySelector('iframe').contentDocument;
            return content(document).isEqualNode(expected) &&
              content(frame).isEqualNode(parse({json.dumps(FRAME)})) &&
              getComputedStyle(document.body).backgroundColor === 'rgba(0, 0, 0, 0)' &&
              getComputedStyle(document.querySelector('main')).backgroundColor ===
                '{'rgb(23, 38, 55)' if mode == 'dark' else 'rgb(250, 241, 220)'}';
        }})()'''), 'Website markup or authored CSS changed'

    def refuses(command, error):
        try:
            run(command)
        except error:
            return
        raise AssertionError('Expected rejection: ' + command)

    def picker(win, runner, expected):
        runner('theme list')
        view = win._completion
        def matches():
            if not view.isVisible() or view.model() is None:
                return False
            model = view.model()
            category = model.index(0, 0)
            rows = [model.index(i, 0, category).data() for i in range(model.rowCount(category))]
            return (category.data() == ('Restore website appearance' if expected else
                                        'No dark website overrides in this profile') and rows == expected)
        until(matches, 'Theme picker did not show ' + repr(expected))

    run('open ' + url)
    loaded(tab, url)
    paint(tab, LIGHT)
    authored(tab)
    assert pixels(tab, 8, 160) == (255, 255, 255), 'Theme forced a background on the unpainted canvas'
    assert saved() is None
    refuses('theme light', cmdexc.ArgumentTypeError)
    refuses('theme dark notes.test', cmdutils.CommandError)
    refuses('theme restore notes.test', cmdutils.CommandError)
    picker(window, run, [])
    run('mode-leave')
    js(tab, '''window.draftDocument = document;
               document.querySelector('input').value = 'unsaved';
               document.querySelector('button').click()''')
    paint(tab, DARK)
    authored(tab, 'dark')
    js(tab, "document.querySelector('button').click()")
    paint(tab, LIGHT)

    # Same hostname across paths and ports, but not across subdomains.
    sibling_url = alternate + '/draft.html'
    sibling = tabs.tabopen(QUrl(sibling_url), background=True)
    loaded(sibling, sibling_url)
    independent = tabs.tabopen(QUrl(child), background=True)
    loaded(independent, child)
    run('theme dark')
    paint(tab, LIGHT, reader=True)
    assert saved() == 'dark'
    tabs.widget.setCurrentWidget(sibling)
    paint(sibling, LIGHT, reader=True)
    tabs.widget.setCurrentWidget(independent)
    paint(independent, LIGHT)
    run('theme dark')
    picker(window, run, ['child.notes.test', 'notes.test'])
    run('completion-item-focus next')
    run('completion-item-focus next')
    assert window.status.cmd.text() == ':theme restore notes.test'
    run('command-accept')
    until(lambda: saved() is None, 'Accept did not restore the selected host')
    assert independent.url() == QUrl(child)
    paint(independent, LIGHT, reader=True)
    tabs.widget.setCurrentWidget(sibling)
    paint(sibling, LIGHT)
    tabs.widget.setCurrentWidget(tab)
    paint(tab, LIGHT)
    assert js(tab, 'window.draftDocument === document')
    run('theme dark')
    run('theme restore child.notes.test')
    tabs.widget.setCurrentWidget(independent)
    paint(independent, LIGHT)

    # Reevaluate the saved choice in a different view across real navigations.
    # Simulate an already-running process with the retired spelling registered.
    objects.commands['site-theme'] = objects.commands['theme']
    run('config-source')
    assert 'theme' in objects.commands and 'site-theme' not in objects.commands
    for address, reader in [(url, True), (child, False), (url, True)]:
        independent.load_url(QUrl(address))
        loaded(independent, address)
        paint(independent, LIGHT, reader=reader)
        if not reader:
            authored(independent)
    assert saved() == 'dark'

    tabs.widget.setCurrentWidget(tab)
    paint(tab, LIGHT, reader=True)
    js(tab, "document.querySelector('button').click()")
    run('fake-key --global ,s')
    paint(tab, DARK)
    authored(tab, 'dark')
    assert saved() is None
    assert js(tab, '''window.draftDocument === document &&
                      document.querySelector('input').value === 'unsaved' '''), 'Lost draft or reloaded'
    tabs.widget.setCurrentWidget(sibling)
    paint(sibling, LIGHT)
    tabs.widget.setCurrentWidget(tab)
    js(tab, "document.querySelector('button').click()")
    run('fake-key --global ,s')
    paint(tab, LIGHT, reader=True)
    assert saved() == 'dark'

    run('open --private ' + url)
    private = until(lambda: next((w for w in objreg.window_registry.values() if w.is_private), None),
                    'Private window not created')
    ptab = private.tabbed_browser.widget.currentWidget()
    prun = CommandRunner(private.win_id).run
    loaded(ptab, url)
    paint(ptab, LIGHT)
    picker(private, prun, [])
    prun('mode-leave')
    prun('theme dark')
    paint(ptab, LIGHT, reader=True)
    picker(private, prun, ['notes.test'])
    prun('completion-item-focus next')
    prun('command-accept')
    paint(ptab, LIGHT)
    assert saved() == 'dark', 'Private restore changed the normal profile'
    paint(tab, LIGHT, reader=True)
    prun('theme dark')
    run('theme restore notes.test')
    paint(tab, LIGHT)
    paint(ptab, LIGHT, reader=True)
    assert saved() is None, 'Normal reset did not clear the on-disk preference'
    prun('theme dark')
    paint(ptab, LIGHT)
    prun('theme dark')
    paint(ptab, LIGHT, reader=True)
    paint(tab, LIGHT)
    assert saved() is None, 'Private toggle changed the on-disk preference'

    def open_swatches(address):
        run('open ' + address)
        until(lambda: js(tab, "document.querySelector('.danger') && location.href") == address,
              'Did not load palette fixture: ' + address)

    def palette(background, foreground, success, danger):
        expected = tuple(bytes.fromhex(color) for color in (background, foreground, success, danger))
        until(lambda: tuple(bytes(pixels(tab, x, 8)) for x in (112, 8, 40, 72)) == expected,
              f'Expected authored background, text, success and danger colors {expected!r}')
        # A native theme needs only the two authored stylesheets. Ignore the
        # browser's empty user stylesheet, but not an injected recoloring layer.
        assert js(tab, 'Array.from(document.styleSheets).filter(s => s.cssRules.length).length') == 2

    light_palette = ('ffffff', '1f2328', '1a7f37', 'd1242f')
    open_swatches(origin.replace('notes.test', 'primer.test') + '/primer.html')
    palette(*light_palette)
    run('theme dark')
    palette('0d1117', 'f0f6fc', '3fb950', 'f85149')
    js(tab, "document.documentElement.dataset.darkTheme = 'dark_dimmed'")
    palette('22272e', 'adbac7', '57ab5a', 'e5534b')
    run('config-source')
    js(tab, "document.documentElement.dataset.colorMode = 'light'")
    until(lambda: js(tab, "document.documentElement.dataset.colorMode === 'dark'"),
          'Host opt-in did not retain the selected dark variant')
    palette('22272e', 'adbac7', '57ab5a', 'e5534b')
    run('theme dark')  # The private window owns global keyboard focus.
    palette(*light_palette)
    assert js(tab, """document.documentElement.dataset.colorMode === 'light' &&
                      document.documentElement.dataset.darkTheme === 'dark_dimmed'"""), 'Lost site preference'

    def role_pixels():
        # Single frame, with samples inside each flat fill rather than on edges or text.
        row = tab._widget.grab(QRect(0, 8, 180, 1)).toImage()
        return tuple(row.pixelColor(round(x * row.devicePixelRatio()), 0).getRgb()[:3]
                     for x in (176, 8, 21, 32, 56, 80, 104, 128, 152))

    def luminance(rgb):
        channels = (c / 255 for c in rgb)
        return sum(w * (c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4)
                   for c, w in zip(channels, (.2126, .7152, .0722)))

    geometry = '''JSON.stringify(Array.from(document.body.children, el => {
      const {x, y, width, height} = el.getBoundingClientRect(); return [x, y, width, height];
    }))'''
    for dark, host in [(False, origin), (True, origin.replace('notes.test', 'child.notes.test'))]:
        open_swatches(host + ('/native.html' if dark else '/light.html'))
        authored_canvas = (36, 36, 36) if dark else (255, 255, 255)
        def fixture_painted():
            canvas, *_, media = role_pixels()
            return canvas == authored_canvas and media == (230, 124, 59)
        until(fixture_painted, 'Authored fixture not painted')
        before, layout = role_pixels(), js(tab, geometry)
        run('theme dark')

        def themed():
            canvas, panel, line, ink, muted, good, bad, link, media = role_pixels()
            bg, raised, border, text, secondary = map(luminance, (canvas, panel, line, ink, muted))
            if not dark and (canvas != (13, 17, 23) or ink != (240, 246, 252)):
                return False
            return (canvas != before[0] and bg < raised < border and raised < .12 and
                    text > secondary and (secondary + .05) / (bg + .05) >= 4.5 and
                    all(color[i] > max(color[:i] + color[i + 1:]) + 20
                        for color, i in ((good, 1), (bad, 0), (link, 2))) and
                    media == before[-1])

        until(themed, f'Palette lost surface, border, ink, semantic or media roles on {host}')
        assert js(tab, geometry) == layout, 'Opting in moved or resized page content'
        run('theme dark')
        until(lambda: role_pixels() == before, 'Opting out did not restore authored colors')
        assert js(tab, geometry) == layout

    for address in ('qute://version/', (root / 'site' / 'notes.html').as_uri()):
        run('open ' + address)
        until(lambda: tab.url() == QUrl(address), 'Protected URL did not open: ' + address)
        refuses('theme dark', cmdutils.CommandError)


def exercise():
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    import ssl
    import subprocess
    from threading import Thread

    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        site = root / 'site'
        (site / 'frame.html').write_text(FRAME)
        (site / 'primer.html').write_text(PRIMER)
        (site / 'native.html').write_text(role_page(dark=True))
        (site / 'light.html').write_text(role_page(dark=False))
        for name in ('notes.html', 'draft.html'):
            (site / name).write_text(PAGE)
        origin = os.environ['QUTE_TEST_ORIGIN'].replace('127.0.0.1', 'notes.test')
        handler = partial(SimpleHTTPRequestHandler, directory=str(site))
        cert, key = root / 'cert.pem', root / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                        '-nodes', '-keyout', key, '-out', cert, '-days', '1', '-subj', '/CN=notes.test',
                        '-addext', 'subjectAltName=DNS:notes.test'], check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
            thread.start()
            try:
                site_modes(root, origin, next(iter(objreg.window_registry.values())),
                           f'https://notes.test:{server.server_port}')
            finally:
                server.shutdown()
                thread.join()
        report.write_text('Native appearance, host toggles, navigation and private isolation passed.\nPASS\n')
    except BaseException:
        report.write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = (
        os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '') +
        ' --host-resolver-rules="MAP notes.test 127.0.0.1, MAP child.notes.test 127.0.0.1, MAP primer.test 127.0.0.1"'
        ' --proxy-bypass-list=notes.test;child.notes.test;primer.test --ignore-certificate-errors')
    launch(__file__, __doc__)
