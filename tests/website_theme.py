"""Exercise the website theme in real, offline WebEngine documents.

Run: python tests/website_theme.py [--config /path/to/config.py]
"""
import os
from pathlib import Path
import traceback

from workspaces import js, launch, until


HEAD = '<!doctype html><meta charset=utf-8><link rel="icon" href="data:,">'
ARTICLE = ('<main><article style="background:#e1d7c9;color:#293040"><h1>Reading the contours</h1>'
           + ('<p>' + 'The tighter the contours, the steeper the ground. ' * 8 + '</p>') * 4
           + '<pre>elevation = <span style="color:#a72957">123</span></pre></article></main>')
SCOPE = 'document.documentElement?.getAttribute("data-zen-web")'
STYLE = 'document.getElementById("zen-website-style")'


def exercise():
    from qutebrowser.commands.runners import CommandRunner
    from qutebrowser.qt.core import QTimer, QUrl
    from qutebrowser.qt.webenginecore import QWebEnginePage, QWebEngineScript
    from qutebrowser.qt.widgets import QApplication
    from qutebrowser.utils import objreg

    root = Path(os.environ['QUTE_WORKSPACE_TEST'])
    report = root / 'report'
    origin = os.environ['QUTE_TEST_ORIGIN']
    world = QWebEngineScript.ScriptWorldId.ApplicationWorld

    def app(tab, script):
        result = []
        tab._widget.page().runJavaScript(script, world.value, result.append)
        until(lambda: bool(result), 'No ApplicationWorld response')
        return result[0]

    def scope(tab, expected):
        until(lambda: js(tab, SCOPE) == expected, f'Expected website scope {expected!r}')

    def remember(tab):
        assert app(tab, f'''globalThis.proof = {{owner: globalThis.__zenWebsiteTheme, style: {STYLE}}};
                            !!(proof.owner && proof.style)'''), 'No live owner/style to track'

    def unchanged(tab):
        assert app(tab, f'proof.owner === globalThis.__zenWebsiteTheme && proof.style === {STYLE}'), (
            'Replaced the controller or its style in the same document')

    def code_colors(tab):
        colors = js(tab, '''(() => {
            const pre = document.querySelector('pre'), style = getComputedStyle(pre);
            return [style.color, style.backgroundColor, getComputedStyle(pre.firstElementChild).color];
        })()''')
        assert colors == ['rgb(41, 48, 64)', 'rgb(225, 215, 201)', 'rgb(167, 41, 87)'], colors

    def background(tab):
        return js(tab, 'getComputedStyle(document.querySelector("article")).backgroundColor')

    try:
        site = root / 'site'
        (site / 'frame.html').write_text(HEAD + '<title>Embedded</title>' + ARTICLE)
        (site / 'article.html').write_text(HEAD + '<title>Field guide</title>' + ARTICLE +
                                           '<iframe src="frame.html"></iframe>')
        url = origin + '/article.html'
        w = next(iter(objreg.window_registry.values()))
        run = CommandRunner(w.win_id).run
        tabs = w.tabbed_browser.widget
        tab = tabs.currentWidget()
        page = tab._widget.page()
        # Capture the actual isolated-world owner BEFORE loadFinished. A probe
        # only installed by Python after loading would miss a second bootstrap.
        probe = QWebEngineScript()
        probe.setName('fixture-document-owner')
        probe.setWorldId(world)
        probe.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
        probe.setSourceCode('globalThis.readyOwner = globalThis.__zenWebsiteTheme;')
        page.profile().scripts().insert(probe)
        finished = []
        page.loadFinished.connect(finished.append)
        run('open ' + url)
        until(lambda: finished and page.title() == 'Field guide', 'Article never finished loading')
        assert finished[-1]
        scope(tab, 'article')
        remember(tab)
        assert app(tab, 'proof.owner === globalThis.readyOwner'), 'Owner replaced around loadFinished'
        assert js(tab, 'typeof window.__zenWebsiteTheme') == 'undefined'
        assert app(tab, '''frames[0].document.title === 'Embedded' &&
            !frames[0].__zenWebsiteTheme && !frames[0].__zenWebSettings &&
            !frames[0].document.documentElement.hasAttribute('data-zen-web')'''), 'Themed a subframe'
        code_colors(tab)
        js(tab, 'document.querySelector("main").setAttribute("role", "application")')
        scope(tab, 'controls')
        assert background(tab) == 'rgb(225, 215, 201)'
        assert js(tab, '!document.querySelector("[data-zen-reading], [data-zen-code]")')
        js(tab, 'document.querySelector("main").removeAttribute("role")')
        scope(tab, 'article')
        code_colors(tab)
        unchanged(tab)

        # Discard a real loaded background tab. Do not execute JS there again
        # until intentionally selecting it: runJavaScript itself could wake it.
        sleeper = w.tabbed_browser.tabopen(QUrl(url), background=False)
        scope(sleeper, 'article')
        sleep_page = sleeper._widget.page()
        tabs.setCurrentWidget(tab)
        until(lambda: not sleep_page.isVisible(), 'Background tab still visible')
        discarded = QWebEnginePage.LifecycleState.Discarded
        sleep_page.setLifecycleState(discarded)
        until(lambda: sleep_page.lifecycleState() == discarded, 'Tab did not discard')
        wakes = []
        sleep_page.lifecycleStateChanged.connect(wakes.append)

        run('zen-toggle-web')
        scope(tab, None)
        assert background(tab) == 'rgb(225, 215, 201)'
        assert js(tab, '!document.querySelector("[data-zen-reading], [data-zen-code]")')
        assert app(tab, 'proof.owner === globalThis.__zenWebsiteTheme')
        run('open --private ' + url)
        private = until(lambda: next((win for win in objreg.window_registry.values() if win.is_private), None),
                        'Private window not created')
        ptab = private.tabbed_browser.widget.currentWidget()
        until(lambda: js(ptab, 'document.title') == 'Field guide' and
              app(ptab, '!!globalThis.__zenWebsiteTheme'), 'Private article did not load')
        assert ptab._widget.page().profile().isOffTheRecord() and js(ptab, SCOPE) is None
        run('zen-toggle-web')
        scope(tab, 'article')
        scope(ptab, 'article')
        unchanged(tab)
        remember(ptab)

        # Real Omarchy palette input, but exclusively under launch()'s temporary XDG state.
        palette = Path(os.environ['XDG_STATE_HOME']) / 'omarchy/current/theme/colors.toml'
        palette.parent.mkdir(parents=True, exist_ok=True)
        rgb = 'rgb(45, 64, 97)'
        assert background(tab) != rgb
        palette.write_text('background = "#2d4061"\n')
        reload_config = 'config-source ' + os.environ['QUTE_TEST_CONFIG']
        run(reload_config)
        for live in (tab, ptab):
            until(lambda: background(live) == rgb, 'Live palette change did not paint')
            unchanged(live)
            code_colors(live)
        app(tab, '''proof.edits = 0;
            proof.watcher = new MutationObserver(records => proof.edits += records.length);
            proof.watcher.observe(proof.style, {subtree:true, childList:true, characterData:true});''')
        run(reload_config)
        unchanged(tab)
        assert app(tab, 'proof.edits') == 0, 'Unchanged palette rewrote the stylesheet'
        assert not wakes and sleep_page.lifecycleState() == discarded, 'Settings woke the discarded tab'
        tabs.setCurrentWidget(sleeper)
        until(lambda: sleep_page.lifecycleState() == QWebEnginePage.LifecycleState.Active, 'Tab did not wake')
        scope(sleeper, 'article')
        assert background(sleeper) == rgb, 'Restored document used stale palette'

        # Drive a path-sensitive site through Chromium's real session history.
        # Only this test process resolves its hostname to the loopback server.
        tabs.setCurrentWidget(tab)
        finished.clear()
        (site / 'index.html').write_text(HEAD + '<title>Routes</title>' + ARTICLE)
        page.setUrl(QUrl(origin.replace('127.0.0.1', 'www.google.com') + '/'))
        until(lambda: finished and page.title() == 'Routes', 'Fresh top document did not load')
        assert finished[-1] and app(tab, 'typeof proof === "undefined"'), 'Not a new JS document'
        known = app(tab, '''matchMedia('(prefers-color-scheme: dark)').matches ===
                            (__zenWebSettings.scheme === 'dark') ? 'google' : 'controls' ''')
        scope(tab, known)
        remember(tab)
        until(lambda: app(tab, 'typeof readyOwner !== "undefined"'), 'DocumentReady probe missing on route page')
        assert app(tab, 'proof.owner === globalThis.readyOwner'), 'Route document replaced its owner'
        # All transitions are same-document; no route handler mutates the DOM.
        # The page changes ONLY its URL. Observing DOM mutations cannot detect
        # these transitions; the same article qualifies only off the search paths.
        for change, path, expected in (
            ("history.pushState({}, '', '/field')", '/field', 'article'),
            ("history.replaceState({}, '', '/webhp')", '/webhp', known),
            ("history.pushState({}, '', '/notes')", '/notes', 'article'),
            ('history.back()', '/webhp', known),
        ):
            error = js(tab, "(() => { try { " + change + "; return '' } catch(e) { return String(e) } })()")
            assert not error, (change, error)
            until(lambda: js(tab, 'location.pathname') == path, f'{change} did not reach {path}')
            scope(tab, expected)
            unchanged(tab)
        report.write_text('Load and URL-only push/replace/back kept one controller per document. '
                          'Article, app, code, subframe, native toggle, normal/private palette updates, '
                          'no-op config reload and discard/restore passed.\nPASS\n')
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
        ' --host-resolver-rules="MAP www.google.com 127.0.0.1" --proxy-bypass-list=www.google.com')
    launch(__file__, __doc__)
