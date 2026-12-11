"""Check Google Docs canvas ink and portaled controls in an offline WebEngine profile.

Run: python tests/website_editor_ink.py [--config /path/to/config.py]
"""
from html import escape
import os
from pathlib import Path
import secrets
import traceback

from workspaces import js, launch, until


NONCE = secrets.token_urlsafe(18)
CSP = (f"default-src 'none'; script-src 'nonce-{NONCE}'; style-src 'nonce-{NONCE}'; "
       "frame-src 'self'; img-src data:; base-uri 'none'; require-trusted-types-for 'script'; trusted-types 'none'")
TILE = '<canvas class="kix-canvas-tile-content" width="48" height="36" id="{}"></canvas>'
EDITOR = f'''<!doctype html><meta charset=utf-8><link rel="icon" href="data:,">
<script nonce="{NONCE}">
window.cspViolations = [];
addEventListener('securitypolicyviolation', e => cspViolations.push([e.effectiveDirective, e.sourceFile]));
</script><style nonce="{NONCE}">''' + '''
    :root {color-scheme:only light} body {margin:0}
    .kix-page {position:relative; height:36px; background:white}
    .kix-page > div.kix-canvas-tile-content {position:absolute;inset:0}
    .kix-page svg {display:block}
    canvas, iframe {position:absolute; top:0; left:0}
    #under, #alpha {left:48px} #csspaper {left:96px; background:white}
    #chart {left:144px} .kix-cursor-caret {position:absolute; left:196px;
        height:30px; border-left:3px solid black}
    .kix-selection-overlay {position:absolute; left:208px; width:20px; height:30px;
        background:rgba(48,132,240,.4)}
    iframe {width:232px; height:36px; border:0}
    #subdoc {top:40px} #sheets {top:80px} #slides {top:120px}
</style><div id="docs-editor"><div class="kix-page kix-page-paginated">
<div class="kix-canvas-tile-content"><svg width="232" height="36">
<rect width="232" height="36" fill="rgba(255,255,255,1)"/></svg></div>''' + ''.join(
    TILE.format(name) for name in ('opaque', 'under', 'alpha', 'csspaper')
) + '''<canvas id="chart" width="48" height="36"></canvas>
<div class="kix-cursor-caret"></div><div class="kix-selection-overlay"></div>
</div></div>''' + f'<script nonce="{NONCE}">' + '''
for (const canvas of document.querySelectorAll('canvas')) {
    const ctx = canvas.getContext('2d');
    if (['opaque', 'chart'].includes(canvas.id)) {
        ctx.fillStyle = 'white'; ctx.fillRect(0, 0, 48, 36);
    }
    if (canvas.id !== 'under') {
        ctx.fillStyle = '#202124'; ctx.font = 'bold 22px sans-serif'; ctx.fillText('H', 4, 26);
    }
    if (canvas.id === 'opaque' || canvas.id === 'under') {
        ctx.fillStyle = '#1976d2'; ctx.fillRect(32, 4, 12, 12);
    }
}
</script>'''
SHEETS = '/spreadsheets/d/fixture/edit'
SLIDES = '/presentation/d/fixture/edit'
DOCUMENT = '/document/u/0/d/fixture/edit'
# A dialog and a menu portal created after enabling the theme. Each child has
# its own authored colors: fixing just the outer dialog cannot pass this test.
PORTAL = f'<style nonce="{NONCE}">' + '''
    .fixture-popup {position:fixed; left:0; width:196px; z-index:99;
        font:bold 19px/30px sans-serif; color:#202124; background:white}
    .modal-dialog {top:0} .goog-menu {top:90px} .docs-tooltip {top:150px}
    .fixture-popup .row {display:block; box-sizing:border-box; height:30px; padding-left:4px}
    .modal-dialog-title, .modal-dialog-content, .modal-dialog-buttons,
    .goog-menuitem, .goog-menuitem-content, .docs-tooltip-content {color:#202124; background:white}
    .modal-dialog-title-text, .goog-menuitem-label {color:#202124}
    .goog-menuitem-icon {position:absolute; top:6px; left:116px}
    .swatch {position:absolute; top:6px; left:144px}
    .fixture-popup select {background:white; color:#202124; font:inherit; height:28px; width:132px}
    [aria-disabled=true] .goog-menuitem-label {color:#63686e}
    #share-scrim, #share-shell, #share-shell > .modal-dialog-content {position:fixed; inset:0}
    #share-scrim {background:black; opacity:.6; z-index:98}
    #share-shell {z-index:99}
    #share-shell, #share-shell > .modal-dialog-content {background:transparent}
    #page-art {position:fixed;left:200px;top:180px}
</style><svg id="page-art" width="32" height="12" aria-hidden="true">
<rect width="16" height="12" fill="#f04040"/><rect x="16" width="16" height="12" fill="#2040f0"/></svg>
<button id="open-controls">Page setup</button><template id="controls">
<div id="share-scrim"></div><div id="share-shell" class="modal-dialog" role="dialog">
<div class="modal-dialog-content">
<section class="fixture-popup modal-dialog" role="dialog" aria-labelledby="dt">
    <header class="modal-dialog-title row"><span class="modal-dialog-title-text" id="dt">Page setup</span></header>
    <div class="modal-dialog-content row">Paper size</div>
    <footer class="modal-dialog-buttons row"><select aria-label="Size"><option>Letter</option></select></footer>
</section>
<div role="menu" class="fixture-popup goog-menu">
    <div role="menuitem" class="goog-menuitem"><div class="goog-menuitem-content row">
        <span class="goog-menuitem-label">Rename</span>
        <svg class="goog-menuitem-icon" width="16" height="16"><path fill="#444746" d="M0 6H16V10H0z"/></svg>
        <svg class="swatch" width="16" height="16"><rect fill="#ed5734" width="16" height="16"/></svg>
    </div></div>
    <div role="menuitem" aria-disabled="true" class="goog-menuitem"><div class="goog-menuitem-content row">
        <span class="goog-menuitem-label">Unavailable</span>
    </div></div>
</div>
<aside role="tooltip" class="fixture-popup docs-tooltip"><div class="docs-tooltip-content row">Shortcut</div></aside>
</div></div>
</template>''' + f'<script nonce="{NONCE}">' + '''
document.getElementById('open-controls').addEventListener('click', () => {
    document.body.append(document.getElementById('controls').content.cloneNode(true));
});
</script>'''
# A role=menuitem is not always in a popup. Docs uses it for the top menu
# and outline, and displays access state with the alpha mask of a sprite.
CHROME = f'<style nonce="{NONCE}">' + '''
    #docs-chrome {position:fixed; top:190px; left:0; width:216px; background:white; color:#202124}
    #docs-menubar, #docs-toolbar-wrapper, .navigation-widget {height:28px}
    #docs-toolbar-wrapper {background:#f1f4f8}
    #docs-chrome .menu-button, #docs-chrome .goog-toolbar-button,
    #docs-chrome .navigation-item {display:inline-block; width:86px; line-height:26px;
        box-sizing:border-box; border:1px solid transparent}
    #docs-chrome .goog-toolbar-button {background:#fff}
    #docs-chrome .goog-toolbar-button-checked {background:#c2e7ff}
    .navigation-widget {background:white}
    #docs-titlebar-share-client-button {background:#c2e7ff; width:96px; height:28px; color:#004a77}
    .scb-icon {display:inline-block; width:18px; height:18px; margin:4px;
        background-color:#17394f; mask:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 18 18'%3E%3Cpath d='M4 8h10v8H4zM6 8V5a3 3 0 0 1 6 0v3' fill='black' stroke='black'/%3E%3C/svg%3E")}
</style><div id="docs-chrome">
  <div id="docs-menubar" role="menubar"><div class="menu-button" role="menuitem">File</div></div>
  <div id="docs-toolbar-wrapper"><div id="docs-toolbar" role="toolbar">
    <div class="goog-toolbar-button" role="button">Undo</div><div role="button"
      aria-pressed="true" class="goog-toolbar-button goog-toolbar-button-checked">Bold</div></div></div>
  <div class="navigation-widget"><div class="navigation-item location-indicator-highlight" role="menuitem">
    <span class="navigation-item-content">Proposal</span></div><div class="navigation-item" role="menuitem">
    <span class="navigation-item-content">1. Review</span></div></div>
  <div id="docs-titlebar-share-client-button" role="button"><span class="scb-button-icon scb-icon
    apps-share-sprite scb-lock-s900"></span>Share</div></div>'''
PAGE = (EDITOR + '<textarea aria-label="Draft"></textarea>'
        + f'<iframe id="subdoc" srcdoc="{escape(EDITOR, quote=True)}"></iframe>'
        + f'<iframe id="sheets" src="{SHEETS}"></iframe>'
        + f'<iframe id="slides" src="{SLIDES}"></iframe>' + PORTAL + CHROME)


def exercise_ink(window, origin):
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QRect

    run = CommandRunner(window.win_id).run
    tab = window.tabbed_browser.widget.currentWidget()
    address = origin + DOCUMENT
    run('open ' + address)
    until(lambda: js(tab, '''document.readyState === 'complete' && window.frames.length === 3 &&
          Array.from(window.frames).every(f => f.document.querySelector('#opaque')) && location.href''') == address,
          'Did not load the local Docs fixture and frames')

    def sample(width, height):
        image = tab._widget.grab(QRect(0, 0, width, height)).toImage()
        scale = image.devicePixelRatio()

        return lambda x, y: image.pixelColor(round(x * scale), round(y * scale)).getRgb()[:3]

    def painted(dark):
        rgb = sample(232, 156)

        def tile(x, y, inverted):
            paper = rgb(x + 26, y + 22)
            # Find an interior pixel of the actual canvas glyph, independent of font hinting.
            glyph = (rgb(x + dx, y + dy) for dx in range(5, 21, 2) for dy in range(9, 26, 2))
            if inverted:
                return max(paper) < 85 and any(min(p) > 180 for p in glyph)
            return paper == (255, 255, 255) and any(max(p) < 60 for p in glyph)

        for y in (0, 40):  # Main editor and same-origin srcdoc editor.
            if not all(tile(x, y, dark) for x in (0, 48, 96)) or not tile(144, y, False):
                return False
            # Transparent glyph tile must not hide a colored mark on the tile below it.
            mark = rgb(36, y + 8)
            if mark != rgb(84, y + 8) or max(mark) - min(mark) < 60:
                return False
            if dark:
                background, caret, selection = (rgb(x, y + 12) for x in (192, 197, 214))
                if min(caret) < 170 or max(abs(a - b) for a, b in zip(selection, background)) < 24:
                    return False
        # Deliberately identical editor markup on Sheets and Slides URLs.
        return all(tile(0, y, False) for y in (80, 120))

    def controls_painted(dark):
        rgb = sample(196, 180)

        # For each text row sample its actual backing and find solid glyph
        # pixels, not merely matching declarations on an ancestor.
        def row(y, disabled=False, select=False):
            surface = rgb(92 if select else 185, y + 16)
            pixels = (rgb(x, y + dy) for x in range(8, 60, 2) for dy in range(7, 24))
            if not dark:
                return min(surface) > 240 and any(max(p) < (130 if disabled else 70) for p in pixels)
            peak = max(min(p) for p in pixels)
            return max(surface) < 94 and (140 <= peak < 205 if disabled else peak > 208)

        icon = rgb(124, 104)
        footer = rgb(185, 76)
        return (all(row(y, disabled=y == 120, select=y == 60) for y in range(0, 180, 30))
                and (max(footer) < 94 if dark else min(footer) > 240)
                and (min(icon) > 208 if dark else max(icon) < 90)
                and rgb(152, 104) == (237, 87, 52))

    def page_shows_through():
        rgb = sample(232, 192)
        red, blue = rgb(206, 186), rgb(225, 186)
        # The real layout has a .6-opacity scrim, a transparent full-screen
        # dialog host, then a smaller card. Both underlying colors must reach
        # the screen with .4 of their original separation.
        return abs(red[0] - blue[0] - .4 * (240 - 32)) < 3 and abs(blue[2] - red[2] - .4 * (240 - 64)) < 3

    def chrome_pixels():
        rgb = sample(216, 306)
        # Blank areas inside controls versus the adjacent painted rail. Sample
        # inside the lock silhouette and beside it, not the text of the button.
        return tuple(rgb(x, y) for x, y in ((80, 203), (201, 203), (80, 231), (201, 231),
                                            (160, 231), (80, 259), (163, 259), (201, 259),
                                            (13, 289), (83, 289)))

    def chrome_painted():
        menu, header, tool, rail, pressed, title, row, nav, lock, button = chrome_pixels()
        return (menu == header and tool == rail and pressed != rail and title == row == nav
                and max(nav) < 90 and min(lock) > 115 and max(button) < 110)

    until(lambda: painted(False), 'Authored canvas glyphs, paper or layered artwork not visible')
    native_chrome = chrome_pixels()
    js(tab, '''document.querySelector('textarea').value = 'unsaved draft';
        window.originalEditor = document.querySelector('#docs-editor');
        window.readBuffers = () => Array.from(document.querySelectorAll('canvas'), c => c.toDataURL()).join('|');
        window.authoredBuffers = readBuffers();
        window.authoredMarkup = originalEditor.outerHTML''')

    def data_intact():
        return js(tab, '''window.originalEditor === document.querySelector('#docs-editor') &&
            document.querySelector('textarea').value === 'unsaved draft' && readBuffers() === authoredBuffers''')

    # Stock WebEngine userscripts run at document start, before the opt-in.
    # Attribute violations to the action under test without muting any directive.
    reports = 'JSON.stringify([window, ...Array.from(window.frames)].flatMap(w => w.cspViolations))'
    before = js(tab, reports)
    run('site-theme dark')
    until(lambda: painted(True), 'Unreadable tile, hidden overlay, or non-editor canvas recolored')
    until(chrome_painted, 'Idle outline/header controls formed boxes, selected state disappeared, or Share lock lacked contrast')
    js(tab, "document.getElementById('open-controls').click()")
    until(lambda: controls_painted(True), 'Late Docs dialog, menu, tooltip, select, icon or swatch painted incorrectly')
    until(page_shows_through, 'Dark dialog shell hid or failed to dim the editor behind it')
    assert data_intact(), 'Enabling changed a canvas bitmap or the editing session'
    run('site-theme dark')
    until(lambda: controls_painted(False), 'Open Docs controls did not recover their authored colors')
    until(page_shows_through, 'Native dimming did not return with the share dialog still open')
    js(tab, "document.querySelectorAll('#share-scrim, #share-shell').forEach(el => el.remove())")
    until(lambda: painted(False), 'Original editor colors did not return')
    until(lambda: chrome_pixels() == native_chrome, 'Original header, outline and Share lock did not return')
    assert data_intact() and js(tab, 'originalEditor.outerHTML === authoredMarkup'), 'Restore changed the document'
    violations = js(tab, reports)
    assert violations == before, f'Toggling introduced a CSP violation: before={before}, after={violations}'


def exercise():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import ssl
    import subprocess
    from threading import Thread

    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    class Pages(BaseHTTPRequestHandler):
        def do_GET(self):
            content = {DOCUMENT: PAGE, SHEETS: EDITOR, SLIDES: EDITOR}.get(self.path)
            if content is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Security-Policy', CSP)
            self.end_headers()
            self.wfile.write(content.encode())

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    try:
        # docs.google.com is preloaded for HSTS. Serve it only on loopback, with a
        # throwaway cert in the disposable profile, instead of contacting Google.
        cert, key = root / 'cert.pem', root / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                        '-nodes', '-keyout', key, '-out', cert, '-days', '1', '-subj', '/CN=docs.google.com',
                        '-addext', 'subjectAltName=DNS:docs.google.com'], check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        with ThreadingHTTPServer(('127.0.0.1', 0), Pages) as server:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
            thread.start()
            try:
                exercise_ink(next(iter(objreg.window_registry.values())), f'https://docs.google.com:{server.server_port}')
            finally:
                server.shutdown()
                thread.join()
        report.write_text('Docs editor ink, controls, tile compositing, isolation and restore passed.\nPASS\n')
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
        ' --host-resolver-rules="MAP docs.google.com 127.0.0.1"'
        ' --proxy-bypass-list=docs.google.com --ignore-certificate-errors')
    launch(__file__, __doc__)
