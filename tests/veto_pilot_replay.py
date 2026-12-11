"""Disposable loopback catalog, news and sign-in pages; no external content or accounts."""
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from urllib.parse import urlsplit


def fixture(case_type, *, covered):
    return _site(case_type, 'catalog', covered)


def news_fixture(case_type, *, gated=False):
    return _site(case_type, 'gated' if gated else 'news', False)


def popup_fixture(case_type):
    return _site(case_type, 'popup', False)


def article_fixture(case_type, scenario):
    return _site(case_type, {'readable': 'article', 'gated': 'article-gated',
                             'broken': 'article-broken'}[scenario], False)


@contextmanager
def _site(case_type, kind, covered):
    counts = Counter()
    shop, ads = ('catalog.example.test' if kind == 'catalog' else 'news.example.test'), 'ads.other.test'
    stock_host, veto_host = 'stock-only.example.test', 'baseline.other.test'
    probe, account = 'child.' + veto_host, 'account.example.test'
    names = (shop, ads, stock_host, probe, account)
    section = '/category/movies/' if kind == 'catalog' else '/news/world/'
    item = '/title/paper-airplanes/' if kind == 'catalog' else '/stories/council/'
    article = kind.startswith('article')
    if article:
        section, item = '/tech', '/tech/123/council-releases-study'
    head = '<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">'

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            counts['unexpected', 'POST'] += 1
            self.send_error(405)

        def do_GET(self):
            host = self.headers['Host'].partition(':')[0]
            path = urlsplit(self.path).path
            port = self.server.server_port
            counts[host, path] += 1
            provider = f'http://{account}:{port}'
            mime = 'text/plain'
            if (host, path) == ('127.0.0.1', '/stock'):
                body = '0.0.0.0 ' + stock_host + '\n'
                if kind == 'gated':
                    body += '0.0.0.0 ' + ads + '\n'
            elif (host, path) == ('127.0.0.1', '/list'):
                body = '[Adblock Plus]\n||' + veto_host + '^\n'
                if covered:
                    body += f'||{ads}^\n'
            elif (host, path) == (ads, '/tag.min.js'):
                mime = 'application/javascript'
                body = "document.addEventListener('click', () => window.open('/sponsor'), {once:true});"
                if article:
                    body = '// Labeled script: no navigation, requests or popups.'
                if kind == 'article-broken':
                    body = "sessionStorage.setItem('story-bootstrap', 'ready');"
                if covered:
                    # Original, inert visual fixture; don't click through a covered link.
                    body = ('const cover = document.createElement("div"); cover.textContent = "Sponsor";'
                            'cover.style.cssText = "position:fixed;inset:0;z-index:2;background:white";'
                            'document.body.append(cover)')
            elif host in (stock_host, probe) and path == '/probe.js':
                mime, body = 'application/javascript', '// Harmless baseline probe.'
            elif host == account and path == '/signin/start':
                self.send_response(302)
                self.send_header('Location', provider + '/signin/identify?state=disposable')
                self.send_header('Content-Length', '0')
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                return
            elif host == account and path == '/signin/identify':
                mime = 'text/html; charset=utf-8'
                body = (head + '<title>Fixture account sign in</title><main><h1>Sign in</h1>'
                        '<p>Use your fixture account to continue.</p><label>Email address '
                        '<input type="email" autocomplete="username"></label>'
                        '<button type="button">Continue</button></main>')
            elif article and host == shop and path in ('/', section, item):
                mime = 'text/html; charset=utf-8'
                headline = 'Council releases technology study'
                if path == '/':
                    body = (head + '<title>Local news</title><main><h1>Latest news</h1>'
                            f'<nav><a href="{section}">Tech</a></nav><p>Reporting from the news desk.</p></main>'
                            f'<script src="http://{ads}:{port}/tag.min.js"></script>')
                    if kind == 'article-gated':
                        body += '<dialog open>Privacy choices <a href="/unsafe">Continue</a></dialog>'
                elif path == section:
                    body = (head + '<title>Tech</title><main><h1>Tech</h1>'
                            '<article><a rel="sponsored" href="/tech/999/unsafe-story">Sponsored story</a></article>'
                            f'<article><a href="{item}">{headline}</a></article></main>')
                else:
                    body = (head + f'<title>{headline}</title><main><article><h1>{headline}</h1>'
                            '<p>The city council published a study of how libraries maintain their digital collections. '
                            'The report follows the work of librarians in five towns over the past year.</p>'
                            '<p>Researchers documented how readers find material that is missing from the catalog. '
                            'The next phase will examine how the libraries share resources.</p></article></main>')
                    if kind == 'article-broken':
                        # A mixed-purpose script also bootstraps the real story. Both policies
                        # get HTTP 200 at the same URL; only an intact reader is a pass.
                        body += ("<script>if (!sessionStorage.getItem('story-bootstrap')) "
                                 "document.querySelector('article').textContent='Error loading page';</script>")
            elif host == shop and path in ('/', section):
                mime = 'text/html; charset=utf-8'
                heading, title = (('Movies catalog', 'Paper Airplanes') if kind == 'catalog'
                                  else ('World news', 'Council publishes budget'))
                body = (head + f'<title>{heading}</title><main><h1>{heading}</h1>'
                        f'<p>Browse the latest {heading.lower()} listings on this fixture.</p>'
                        f'<nav><a id="section" href="{section}">{heading}</a></nav>'
                        f'<article><a href="{item}">{title}</a></article></main>')
                if path == '/':
                    body += (f'<script src="http://{stock_host}:{port}/probe.js"></script>'
                             f'<script src="http://{probe}:{port}/probe.js"></script>')
                    if kind == 'catalog':
                        body += (f'<script>const tag = document.createElement("script"); '
                                 f'tag.src="http://{ads}:{port}/tag.min.js"; document.head.append(tag)</script>')
                    elif kind == 'gated':
                        # A parser-blocking ad request precedes the visible consent gate.
                        # Capture the decision without clicking or dismissing the gate.
                        body += (f'<script src="http://{ads}:{port}/tag.min.js"></script>'
                                 '<dialog open>Privacy choices <button>Continue</button></dialog>')
                    elif kind == 'news':
                        body += ("<script>document.querySelector('#section').onclick = e => {"
                                 f"if (e.isTrusted) window.open('{provider}/sponsor');"
                                 "};</script>")
                    else:
                        body += ('<button type="button" id="sign-in">Sign in</button>'
                                 "<script>document.querySelector('#sign-in').onclick = e => {"
                                 f"if (e.isTrusted) window.open('{provider}/signin/start?client_id=fixture');"
                                 "};</script>")
            else:
                self.send_error(404)
                return
            data = body.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        try:
            port = server.server_port
            base = f'http://{shop}:{port}'
            feeds = tuple(f'http://127.0.0.1:{port}/{name}' for name in ('stock', 'list'))
            provider = f'http://{account}:{port}'
            local_rule = f'|{provider}/sponsor|$popup,domain={shop}' if kind in ('news', 'popup') else None
            if article:
                case = case_type(base + '/', base + section, f'http://{ads}:{port}/tag.min.js', name='news', flow='article')
            elif kind in ('catalog', 'gated'):
                case = case_type(base + '/', base + section, f'http://{ads}:{port}/tag.min.js',
                                 name='news' if kind == 'gated' else 'catalog')
            elif kind == 'news':
                case = case_type(base + '/', base + section, name='news')
            else:
                case = case_type(base + '/', provider + '/signin/start', name='signin',
                                 flow='popup', trigger='#sign-in', landing=provider + '/signin/identify')
            flags = ('--proxy-server=http://127.0.0.1:9 --host-resolver-rules="' +
                     ', '.join(f'MAP {name} 127.0.0.1' for name in names) +
                     '" --proxy-bypass-list="' + ';'.join(names) + '"')

            def check(mode, row, before):
                delta = counts - before
                if article:
                    blocked, navigated = mode == 'candidate', kind != 'article-gated'
                    expected = Counter({(shop, '/'): 1, (ads, '/tag.min.js'): int(not blocked),
                                        (shop, section): int(navigated), (shop, item): int(navigated)})
                    # No contact with the sponsored destination, consent control, or extra article.
                    # Chromium may issue an incidental same-site favicon request.
                    delta.pop((shop, '/favicon.ico'), None)
                    assert delta == expected, (mode, delta, expected)
                    readable = navigated and not (blocked and kind == 'article-broken')
                    assert row['section_ok'] == navigated and row['flow_ok'] == row['article_ok'] == readable, row
                    assert (row['home_tag_seen'], row['home_tag_blocked']) == (1, int(blocked)), row
                    return
                stock = mode in ('stock', 'observe')
                assert delta[stock_host, '/probe.js'] == int(not stock), (mode, delta)
                assert delta[probe, '/probe.js'] == int(stock), (mode, delta)
                assert delta[shop, '/'] == 1 and not delta[shop, item], (mode, delta)
                assert not delta[account, '/sponsor'] and not delta['unexpected', 'POST'], (mode, delta)
                if kind == 'gated':
                    blocked = stock or mode == 'candidate'
                    assert not row['flow_ok'] and row['reason'] == 'home-consent-or-dialog', row
                    assert not delta[shop, section] and not row['popup_attempts'], (mode, delta)
                    assert (row['home_tag_seen'], row['home_tag_blocked']) == (1, int(blocked)), row
                    assert delta[ads, '/tag.min.js'] == int(not blocked), (mode, delta)
                    return
                if kind != 'catalog':
                    assert row['home_ok'] and row['flow_ok'] and row['reason'] == 'ok', (mode, row)
                    assert not row['tag_labeled'] and not row['tag_seen'] and not row['tag_blocked'], row
                    news = kind == 'news'
                    assert delta[shop, section] == int(news), delta
                    assert delta[account, '/signin/start'] == delta[account, '/signin/identify'] == int(not news), delta
                    assert row['popup_attempts'] == 1 and row['popup_verified'] == (not news), row
                    assert row['popup_unexpected'] == int(news), row
                    assert row['popup_veto_denied'] == int(news and mode == 'veto'), row
                    assert row['popup_guard'] == int(news and mode != 'veto'), row
                    return
                candidate = mode == 'candidate'
                tag_blocked = candidate or (covered and not stock)
                flow_ok = not covered or tag_blocked
                assert row['home_ok'] and row['flow_ok'] == flow_ok, (mode, row)
                assert row['reason'] == ('ok' if flow_ok else 'flow-link-obscured'), (mode, row)
                assert (row['home_tag_seen'], row['home_tag_blocked']) == (1, int(tag_blocked)), (mode, row)
                assert (row['tag_seen'], row['tag_blocked']) == (1, int(tag_blocked)), (mode, row)
                assert delta[ads, '/tag.min.js'] == int(not tag_blocked), (mode, delta)
                assert delta[shop, section] == int(flow_ok) and not delta[shop, '/sponsor'], (mode, delta)
                assert row['popup_attempts'] == int(not covered and not candidate), (mode, row)
                if covered:
                    assert (row['source'], row['policy']) == ('hagezi-light:3', 'block'), row
                if mode == 'observe':
                    assert row['observed_matches'] >= 1, row
                if candidate:
                    assert (row['source'], row['policy']) == ('veto.txt:1', 'block'), row

            yield SimpleNamespace(case=case, feeds=feeds, flags=flags, counts=counts,
                                  local_rule=local_rule, check=check)
            assert counts['127.0.0.1', '/stock'] == int(not article) and counts['127.0.0.1', '/list'] == 1, counts
        finally:
            server.shutdown()
            thread.join()
