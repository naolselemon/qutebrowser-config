"""Exercise late site UI and navigation under Trusted Types and a no-fetch policy.

Run: python tests/website_popups.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import traceback

from workspaces import js, launch, until


PAGE = '''<!doctype html><meta charset=utf-8><title>Dialogs</title><link rel=icon href="data:,">
<meta http-equiv="Content-Security-Policy" content="require-trusted-types-for 'script'; trusted-types 'none'; connect-src 'none'">
<link rel="stylesheet" href="EXTERNAL/panels.css">
<script>window.violations=[];document.addEventListener('securitypolicyviolation',e=>violations.push(e.effectiveDirective))</script>
<button id="open">Show panel</button> <a href="/next.html" target="_blank">New page</a>
<svg class="page-art" width="48" height="48" aria-hidden="true"><rect width="24" height="48" fill="#f04040"/>
<rect x="24" width="24" height="48" fill="#2040f0"/></svg>
<template id="frame-overlay"><div class="veil"></div><div class="sheet-host" role="dialog">
<iframe src="EXTERNAL/sheet.html" title="Options"></iframe></div></template>
<template><dialog><section class="panel"><h2>Share options</h2><button>Done<svg width="16" height="16"><path fill="#111" d="M0 0h16v16H0z"/></svg></button></section></dialog></template>
<script>openPanel=()=>{const node=document.querySelector('template:not([id])').content.cloneNode(true);document.body.append(node);
 document.querySelector('dialog').showModal()};document.querySelector('#open').onclick=openPanel</script>'''
CSS = '''body {background:white;color:black} dialog,.panel {background:rgb(250,251,252);color:#202124}
 .panel h2 {color:#17181b} .panel button {background:#fff;color:#17181b}
 .page-art {position:fixed;left:0;top:120px}
 dialog::backdrop {background:rgb(255 255 255 / .55)}
 .veil,.sheet-host,.sheet-host iframe {position:fixed;inset:0}
 .veil {background:rgb(0 0 0 / .55)}
 .sheet-host iframe {width:100%;height:100%;border:0;color-scheme:only light}'''
EMBED = '''<!doctype html><meta charset=utf-8><title>Options</title><style>
 body {margin:0} .card {position:absolute;left:0;top:144px;width:175px;height:120px;background:white;color:black}
</style><div class="card" role="dialog">Choose an option</div>'''

# A flat application shell, independent of the editor-specific host rules.
SHELL = '''<!doctype html><meta charset=utf-8><title>Library</title><link rel=icon href="data:,">
<style>
  * {box-sizing:border-box} body {margin:0;background:white;color:#202124}
  header {height:48px;background:#edf3fb;display:flex;gap:8px;padding:8px}
  button, nav a {position:relative;background:transparent;border:0;color:inherit;font:inherit}
  button {width:44px;height:32px;padding:0}
  .sprite, .tools::after, .action::before {position:absolute;left:8px;top:8px;width:16px;height:16px;
    mask:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M0 0h8v16H0z'/%3E%3C/svg%3E") center/contain no-repeat;
    color:#48566b;background-color:#14171b}
  .tools::after, .action::before {content:""}
  .action {background:#bcd5fa;color:#132e52;width:96px;padding-left:16px}
  nav {padding:8px;background:white}
  nav a {display:block;width:180px;height:32px;padding-left:12px;line-height:32px;text-decoration:none}
  .tail {position:absolute;right:0;width:72px;height:100%;background:white;color:white}
  nav a:hover .tail {background:transparent}
  nav a[aria-current] {background:rgb(0 0 0 / 16%)}
  nav a:hover {background:rgb(0 0 0 / 10%);color:#134da1}
  nav:has(a[aria-current]:hover) {-webkit-text-fill-color:#74400c}
  nav .label {color:inherit}
  nav svg {position:absolute;left:80px;top:8px;width:16px;height:16px}
  nav a:focus {outline:3px solid #235faa;outline-offset:-3px}
  img {margin-left:8px;display:block}
  #options span, #disclosure summary {background:#fff;color:#222}
  #options:popover-open span, #disclosure[open] summary, #open-reference {background:#459ccb;color:#182351}
</style>
<header role="toolbar"><button aria-label="Search"><span class="sprite"></span></button>
<button aria-label="Sort"><span class="tools"></span></button>
<button class="action">Create</button></header>
<nav><a href="#latest"><span class="label">Latest<svg viewBox="0 0 16 16"><path fill="currentColor" d="M0 0h8v16H0z"/></svg></span><span class="tail"></span></a>
<a href="#saved" aria-current="page"><span class="label">Saved<svg viewBox="0 0 16 16"><path fill="currentColor" d="M0 0h8v16H0z"/></svg></span></a></nav>
<img width="32" height="16" alt="Book cover" src="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 16'%3E%3Cpath fill='%23e58438' d='M0 0h16v16H0z'/%3E%3Cpath fill='%233578ac' d='M16 0h16v16H16z'/%3E%3C/svg%3E">
<button popovertarget="options">Options</button><div popover id="options"><span>Open item</span></div>
<details id="disclosure"><summary>More options</summary>Details</details><span id="open-reference">Open ink</span>'''


def shell_checks(tab, run, url):
    from qutebrowser.qt.core import QEvent, QPoint, QPointF, QRect, Qt
    from qutebrowser.qt.gui import QMouseEvent
    from PyQt6.QtTest import QTest
    from qutebrowser.qt.widgets import QApplication

    run('open ' + url)
    until(lambda: js(tab, 'document.images[0]?.naturalWidth > 0 && location.href') == url,
          'Library cover did not load')
    view = tab._widget

    def move(x, y):
        # Offscreen top-level pointer moves can land on browser chrome. Send
        # the native input event to Chromium's viewport, not a JS hover event.
        target = view.focusProxy()
        point = target.mapFrom(view, QPoint(x, y))
        QApplication.sendEvent(target, QMouseEvent(
            QEvent.Type.MouseMove, QPointF(point), QPointF(target.mapToGlobal(point)),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))

    def sample():
        # Probe opaque ink and the transparent half of the same mask. The latter
        # also catches accidental replacement of an icon by a solid square.
        image = view.grab(QRect(0, 0, 220, 152)).toImage()
        dpr = image.devicePixelRatio()

        def rgb(x, y):
            return image.pixelColor(round(x * dpr), round(y * dpr)).getRgb()[:3]

        return {
            'bar': rgb(216, 20), 'first button': rgb(42, 20), 'second button': rgb(94, 20),
            'button edge': rgb(8, 24),
            'sprite': rgb(19, 20), 'sprite hole': rgb(29, 20),
            'nested glyph': rgb(71, 20), 'nested hole': rgb(81, 20),
            'action': rgb(119, 20), 'action glyph': rgb(123, 20), 'action hole': rgb(133, 20),
            'nav': rgb(200, 70), 'ordinary': rgb(148, 70), 'selected': rgb(102, 102),
            'first icon': rgb(91, 70), 'second icon': rgb(91, 102),
            'focus edge': rgb(9, 70), 'cover': (rgb(14, 137), rgb(34, 137)),
        }

    def painted(predicate, why):
        def matches():
            p = sample()
            return p if predicate(p) else None
        try:
            return until(matches, why)
        except AssertionError as exc:
            raise AssertionError(f'{why}: {sample()}') from exc

    def luminance(rgb):
        def linear(c):
            return c/3294.6 if c <= 10 else ((c/255 + .055)/1.055)**2.4
        return sum(w*linear(c) for w, c in zip((.2126, .7152, .0722), rgb))

    def contrast(a, b):
        lo, hi = sorted((luminance(a), luminance(b)))
        return (hi + .05)/(lo + .05)

    def flat(p):
        return (p['bar'] == p['first button'] == p['second button'] == p['button edge']
                == p['sprite hole'] == p['nested hole']
                and p['action'] == p['action hole'] and p['ordinary'] == p['nav'] == p['focus edge'])

    move(216, 146)
    authored = painted(lambda p: p['cover'] == ((229, 132, 56), (53, 120, 172)) and flat(p),
                       'Authored flat controls or cover did not paint')
    run('site-theme dark')

    def dark(p):
        return (flat(p) and max(luminance(p[k]) for k in ('bar', 'nav')) < .18
                and p['cover'] == authored['cover']
                and contrast(p['selected'], p['nav']) > 1.1
                and p['action'] != p['bar']
                and all(contrast(p[glyph], p[surface]) >= 3 for glyph, surface in (
                    ('sprite', 'bar'), ('nested glyph', 'bar'), ('action glyph', 'action'))))

    painted(dark, 'Dark library lost its flat controls, selected row, glyph contrast, mask or cover')

    def row_state():
        return js(tab, '''Array.from(document.querySelectorAll("nav a"), row => [
          row.matches(":hover"), getComputedStyle(row).backgroundColor,
          getComputedStyle(row.querySelector(".label")).color,
          getComputedStyle(row.querySelector(".label")).webkitTextFillColor,
          getComputedStyle(row.querySelector("path")).fill])''')

    def compare_refresh(hover, ready):
        until(lambda: [row[0] for row in row_state()] == hover, 'Pointer did not reach row')
        local = painted(ready, 'Row state did not paint')
        inks = row_state()
        # Re-enable the theme without moving the pointer: a fresh application
        # sees the identical CSS state but has no previous row paints to reuse.
        run('site-theme dark')
        painted(lambda p: p['bar'] == authored['bar'], 'Reference did not opt out')
        run('site-theme dark')
        painted(lambda p: p == local, 'Pointer update differs from fresh theme application')
        assert row_state() == inks, 'Inherited text or SVG ink differs after refresh'

    def legible(p):
        return (contrast(p['first icon'], p['ordinary']) >= 3
                and contrast(p['second icon'], p['selected']) >= 3)

    move(148, 70)
    compare_refresh([True, False], lambda p: legible(p) and contrast(p['ordinary'], p['nav']) > 1.1)
    # Enter the second row, then return without reinstalling the controller:
    # the parent's :has() ink changes without a DOM mutation.
    move(148, 102)
    until(lambda: row_state()[1][0], 'Pointer did not reach the selected row')
    move(148, 70)
    compare_refresh([True, False], lambda p: legible(p) and contrast(p['ordinary'], p['nav']) > 1.1)
    move(148, 102)
    compare_refresh([False, True], lambda p: legible(p) and p['ordinary'] == p['nav'])
    js(tab, '''document.querySelector("nav a").addEventListener("pointerenter", () =>
      document.querySelector("[aria-current]").removeAttribute("aria-current"), {once:true})''')
    move(148, 70)
    compare_refresh([True, False], lambda p: legible(p) and p['selected'] == p['nav']
                    and contrast(p['ordinary'], p['nav']) > 1.1)
    move(216, 146)
    compare_refresh([False, False], lambda p: legible(p) and p['ordinary'] == p['selected'] == p['nav'])
    js(tab, '''document.querySelector("nav a:last-child").setAttribute("aria-current", "page");
               document.querySelector(".action").focus()''')
    QTest.keyClick(view.focusProxy(), Qt.Key.Key_Tab)
    until(lambda: js(tab, 'document.activeElement.matches("nav a:first-child:focus-visible")'),
          'Keyboard focus did not reach the first row')
    painted(lambda p: legible(p) and p['ordinary'] == p['nav'] and contrast(p['focus edge'], p['nav']) > 1.5,
            'Keyboard focus outline lost or hover paint stuck')
    js(tab, 'document.activeElement.blur()')
    def ink(selector):
        return js(tab, f'''(() => {{ const s=getComputedStyle(document.querySelector("{selector}"));
                           return [s.color,s.backgroundColor]; }})()''')

    expected = ink('#open-reference')
    assert expected[1] != 'rgb(69, 156, 203)', 'Open-state reference was not themed'
    js(tab, '''options.addEventListener('beforetoggle', e=>e.preventDefault(), {once:true});
               document.querySelector('[popovertarget]').click()''')
    assert not js(tab, 'options.matches(":popover-open")'), 'Canceled menu opened'
    js(tab, '''options.showPopover();options.hidePopover();options.showPopover()''')
    until(lambda: ink('#options span') == expected, 'Rapid reopen left closed-state paints on a visible item')
    js(tab, 'options.hidePopover();disclosure.open=true')
    until(lambda: ink('#disclosure summary') == expected, 'Disclosure missed its open-state paints')
    js(tab, 'disclosure.open=false')
    until(lambda: ink('#disclosure summary') != expected, 'Disclosure kept its open-state paints')
    run('site-theme dark')
    painted(lambda p: p == authored, 'Opting out did not restore the original library pixels')


def run_checks(root, window):
    from unittest.mock import patch
    from qutebrowser.browser import shared
    from qutebrowser.commands.runners import CommandRunner

    origin = os.environ['QUTE_TEST_ORIGIN']
    external = origin.replace('127.0.0.1', 'localhost')  # Same server; unreadable CSSOM without CORS.
    site = root / 'site'
    for page in ('start.html', 'next.html'):
        (site / page).write_text(PAGE.replace('EXTERNAL', external))
    (site / 'panels.css').write_text(CSS)
    (site / 'sheet.html').write_text(EMBED)
    (site / 'library.html').write_text(SHELL)
    tabs = window.tabbed_browser
    tab = tabs.widget.currentWidget()
    run = CommandRunner(window.win_id).run
    errors = []
    native_log = shared.javascript_log_message

    def observe(level, source, line, msg):
        if level.name == 'error':
            errors.append((source, msg))
        native_log(level=level, source=source, line=line, msg=msg)

    def ready(view, path):
        until(lambda: js(view, 'document.readyState === "complete" && typeof openPanel === "function" && location.href') ==
              origin + path, 'Popup document or its stylesheet did not load: ' + path)

    def panel(view):
        js(view, 'document.querySelector("#open").click()')
        until(lambda: js(view, '!!document.querySelector("dialog:modal")'), 'Dialog did not open')

    def readable(view, dark):
        # Sample each foreground against its actual enclosing painted surface, not against <html>.
        return js(view, '''(() => {
          const rgb = s => s.match(/[\\d.]+/g).map(Number);
          const lum = a => a.slice(0,3).reduce((v,x,i)=>v+[.2126,.7152,.0722][i]*(x<=10.31475?x/3294.6:((x/255+.055)/1.055)**2.4),0);
          return ['dialog','.panel','.panel h2','.panel button','.panel path'].every(sel=>{
            const n=document.querySelector(sel); if(!n)return false;
            let bg, el=n; while(el){const p=rgb(getComputedStyle(el).backgroundColor);if(p.length<4||p[3]>=.95){bg=lum(p);break}el=el.parentElement}
            if(bg===undefined)return false;const s=getComputedStyle(n),fg=lum(rgb(n.localName==='path'?s.fill:s.color));
            return DARK ? bg<.16 && (fg+.05)/(bg+.05)>=4.5 : bg>.9 && fg<.05;
          });})()'''.replace('DARK', 'true' if dark else 'false'))

    def backdrop(view, dark, *, embedded=False):
        from qutebrowser.qt.core import QRect
        img = view._widget.grab(QRect(0, 120, 48, 48)).toImage()
        dpr = img.devicePixelRatio()
        def pixel(x, y):
            return img.pixelColor(round(x * dpr), round(y * dpr)).getRgb()[:3]
        red, blue = pixel(8, 8), pixel(32, 8)
        # Two independent colors remain visible beneath the authored 55% veil.
        if abs(red[0] - blue[0] - .45 * 208) > 3 or abs(blue[2] - red[2] - .45 * 176) > 3:
            return False
        if embedded:
            # Below the card's first line of text, over the two underlying colors.
            left, right = pixel(8, 45), pixel(32, 45)
            return left == right and (max(left) < 100 if dark else min(left) > 240)
        return red[2] < 90 if dark else red[2] > 150

    with patch.object(shared, 'javascript_log_message', side_effect=observe):
        run('open ' + origin + '/start.html')
        ready(tab, '/start.html')
        run('site-theme dark')
        panel(tab)
        until(lambda: readable(tab, True), 'Late dialog, title or button was not readable on its own dark surface')
        until(lambda: backdrop(tab, True), 'Native modal lost the page or washed it out in dark mode')
        js(tab, "document.querySelector('dialog').close()")
        js(tab, "document.body.append(document.querySelector('#frame-overlay').content.cloneNode(true))")
        until(lambda: backdrop(tab, True, embedded=True),
              'Cross-origin dialog frame lost transparency or failed to paint its opaque card')
        run('site-theme dark')
        until(lambda: backdrop(tab, False, embedded=True), 'Embedded overlay did not restore in place')
        js(tab, "document.querySelectorAll('.sheet-host,.veil').forEach(n=>n.remove())")
        run('site-theme dark')
        # A real target=_blank link, not a direct call to qutebrowser.tabopen().
        run('set -t content.javascript.can_open_tabs_automatically true')
        js(tab, "document.querySelector('a').click()")
        other = until(lambda: next((t for t in tabs.widgets() if t is not tab and t.url().path() == '/next.html'), None),
                      'Site-created window did not open')
        tabs.widget.setCurrentWidget(other)
        ready(other, '/next.html')
        panel(other)
        until(lambda: readable(other, True), 'New same-site page did not inherit the opt-in')
        run('site-theme dark')
        until(lambda: readable(other, False), 'Turning off changed the site popup colors')
        until(lambda: backdrop(other, False), 'Native backdrop opacity or original tint did not return')
        assert js(tab, 'violations') == js(other, 'violations') == [], 'Theme violated page CSP'
        shell_checks(other, run, external + '/library.html')
        assert not errors, f'Browser reported theme errors: {errors!r}'


def exercise():
    from qutebrowser.qt.core import QTimer
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg
    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    try:
        run_checks(root, next(iter(objreg.window_registry.values())))
        (root / 'report').write_text('Dialogs, navigation states, toolbar glyphs, artwork, CSP and restore passed.\nPASS\n')
    except BaseException:
        (root / 'report').write_text(traceback.format_exc())
    finally:
        QTimer.singleShot(0, QApplication.instance().quit)


if 'config' in globals():
    from qutebrowser.qt.core import QTimer
    QTimer.singleShot(300, exercise)
elif __name__ == '__main__':
    launch(__file__, __doc__)
