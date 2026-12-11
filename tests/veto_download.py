"""Run with python tests/veto_download.py. Uses Qt Network and loopback only."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from qutebrowser.qt.core import QCoreApplication, QEventLoop, QTimer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'config'))
from veto import download


class SourcesTest(unittest.TestCase):
    def test_order_and_verbatim_urls(self):
        url = 'https://EXAMPLE.org:443/r%20s?key=a%2Fb'
        manifest = f'  # a\r\n ! b\n\t\nNews.en-1\t{url}\r\n2nd_list http://[::1]:8000/'
        self.assertEqual(download.sources(manifest), (('News.en-1', url), ('2nd_list', 'http://[::1]:8000/')))
        self.assertEqual(download.sources(''), ())

    def test_invalid_manifest_and_ambiguous_urls(self):
        for line in (
            'no-url', 'bad https://example.org/ inline-comment',
            '../bad https://example.org/', 'é https://example.org/',
            'a' * 33 + ' https://example.org/', 'VETO.txt https://example.org/',
            'a', 'a file:///etc/passwd', 'a ftp://example.org/',
            'a http://localhost/', 'a http://example.org/', 'a http://10.1.2.3/',
            'a http://127.1/', 'a https://0x7f.0.0.1/', 'a http://0177.0.0.1/',
            'a https://2130706433/', 'a https://example.0x1/', 'a https://127.000.0.1/',
            'a https://name:secret@example.org/', 'a https://@example.org/',
            'a https://example.org/#', 'a https://example.org/#secret',
            'a https://a..test/', 'a https://-x.test/', 'a https://bad%2Etest/',
            'a https://[::1%25iface]/', 'a https://example.org:/', 'a https://example.org:65536/',
            'a https://example.org/a%zz', 'a https://example.org/a%0d%0aHost:',
            'a https://example.org/a\rfoo', 'a https://example.org/\x0bfoo',
            'a https://example.org/α', r'a https://other.test\@example.org',
        ):
            with self.subTest(line=line), self.assertRaisesRegex(ValueError, 'line 3'):
                download.sources('valid https://valid.test/\n# comment\n' + line)

    def test_duplicates_and_limit(self):
        first = 'Name https://example.org\n'
        for other in ('name https://other.test', 'NAME https://other.test', 'two https://Example.org:443/'):
            with self.subTest(other=other), self.assertRaises(ValueError):
                download.sources(first + other)
        eight = '\n'.join(f's{i} https://example.org/{i}' for i in range(8))
        self.assertEqual(len(download.sources(eight)), 8)
        with self.assertRaises(ValueError):
            download.sources(eight + '\nextra https://extra.test/')

    def test_redirect_must_remain_on_explicit_origin(self):
        base = download._url('https://source.test/list/start')
        self.assertEqual(download._redirect(base, '../v2?q=a').toString(), 'https://source.test/v2?q=a')
        for location in ('https://127.0.0.1/a', 'http://127.0.0.1/a', 'https://elsewhere.test/a',
                         '//source.test:444/', 'http://source.test/', 'https://guest@source.test/',
                         '#', 'file:///tmp/other', '///another-host', r'\example.com', '/%00'):
            with self.subTest(location=location), self.assertRaises(ValueError):
                download._redirect(base, location)


@contextmanager
def site(handler, tls=None):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, self.headers))
            handler(self)

        def send(self, body=b'', status=200, **headers):
            self.send_response(status)
            for key, val in headers.items():
                self.send_header(key, val)
            self.end_headers()
            if body:
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # A deliberately rejected response may already be closed.

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        if tls:
            server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield f'{"https" if tls else "http"}://127.0.0.1:{server.server_port}', requests
        finally:
            server.shutdown()
            thread.join()


class DownloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def result(self, entries):
        calls = []
        loop = QEventLoop()
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(loop.quit)

        def done(payload, error):
            calls.append((payload, error))
            loop.quit()

        job = download.fetch(entries, done)
        self.assertIsNotNone(job)
        self.assertFalse(calls, 'fetch called back before returning')
        guard.start(3000)
        loop.exec()
        self.app.processEvents()  # pending abort/finished signals must not notify again
        self.assertEqual(len(calls), 1, calls)
        return calls[0]

    def test_empty_batch(self):
        self.assertEqual(self.result(()), ((), None))

    def test_redirect_order_bom_identity_and_no_credentials(self):
        def serve(req):
            if req.path == '/redirect':
                req.send(status=302, Location='one', **{'Set-Cookie': 'tracking=yes; Path=/'})
            elif req.path == '/one':
                req.send(b'\xef\xbb\xbf# plain\r\n\xce\xb1', **{'Content-Length': '14', 'Set-Cookie': 'tracking=again; Path=/'})
            else:
                req.send(b'! next\n')

        with site(serve) as (url, requests):
            self.assertEqual(self.result((('a', url + '/redirect'), ('b', url + '/two'))),
                             ((('a', '# plain\r\nα'), ('b', '! next\n')), None))
            self.assertEqual([path for path, _ in requests], ['/redirect', '/one', '/two'])
            for _, headers in requests:
                self.assertEqual(headers['Accept-Encoding'], 'identity')
                self.assertNotIn('Authorization', headers)
                self.assertNotIn('Cookie', headers)

    def test_failure_discards_prior_success_and_sanitizes_errors(self):
        cases = {
            'range': (200, {'Content-Range': 'bytes 0-3/10'}, b'four'),
            'missing': (404, {}, b'not found'),
            'partial': (206, {}, b'some'),
            'auth': (401, {'WWW-Authenticate': 'Basic realm="secret"'}, b''),
            'utf8': (200, {}, b'abc\xff'),
            'truncated': (200, {'Content-Length': '12'}, b'four'),
            'inflate': (200, {'Content-Encoding': 'gzip'}, b'compressed'),
            'location': (302, {'Location': 'https://user:secret@example.org/'}, b''),
        }

        def serve(req):
            status, headers, body = cases.get(req.path.split('?')[0][1:], (200, {}, b'first'))
            req.send(body, status, **headers)

        with site(serve) as (url, requests):
            for name in cases:
                with self.subTest(name=name):
                    requests.clear()
                    payload, error = self.result((('good', url + '/good'), ('bad', url + '/' + name + '?secret'),
                                                  ('later', url + '/later')))
                    self.assertIsNone(payload)
                    self.assertIn('bad:', error)
                    self.assertNotIn('secret', error)
                    self.assertNotIn(url, error)
                    self.assertNotIn('/later', [path for path, _ in requests])

    def test_foreign_loopback_origin_never_contacted(self):
        with site(lambda req: req.send(b'private')) as (other, private_hits):
            with site(lambda req: req.send(status=307, Location=other + '/private')) as (url, _):
                payload, error = self.result((('remote', url),))
                self.assertIsNone(payload)
                self.assertIn('redirect', error)
            self.assertEqual(private_hits, [])

    def test_redirect_loop_is_finite(self):
        with site(lambda req: req.send(status=301, Location='/again')) as (url, requests):
            payload, error = self.result((('loop', url),))
            self.assertIsNone(payload)
            self.assertIn('redirect', error)
            self.assertEqual(len(requests), download._MAX_REDIRECTS + 1)

    def test_limits_check_headers_streams_and_aggregate(self):
        def serve(req):
            if req.path == '/declared':
                req.send(**{'Content-Length': '9999999'})
            else:
                req.send(b'123456' if req.path == '/six' else b'1234')  # no length header

        with site(serve) as (url, _), patch.object(download, '_MAX_BODY', 5), patch.object(download, '_MAX_TOTAL', 7):
            for paths in (('/declared',), ('/six',), ('/four', '/alsofour')):
                with self.subTest(paths=paths):
                    payload, error = self.result(tuple((f's{i}', url + p) for i, p in enumerate(paths)))
                    self.assertIsNone(payload)
                    self.assertIn('size limit', error)
            self.assertEqual(self.result((('ok', url + '/four'),)), ((('ok', '1234'),), None))

    def test_wall_timeout_despite_progress(self):
        stop = threading.Event()

        def serve(req):
            req.send_response(200)
            req.end_headers()
            while not stop.wait(0.01):
                try:
                    req.wfile.write(b'x')
                except (ConnectionResetError, BrokenPipeError):
                    return

        with site(serve) as (url, _), patch.object(download, '_TIMEOUT_MS', 200):
            try:
                payload, error = self.result((('slow', url),))
                self.assertIsNone(payload)
                self.assertIn('timed out', error)
            finally:
                stop.set()

    def test_self_signed_tls_refused_before_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            key, cert = (Path(tmp) / n for n in ('key.pem', 'cert.pem'))
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                            '-nodes', '-keyout', key, '-out', cert, '-days', '1', '-subj', '/CN=127.0.0.1',
                            '-addext', 'subjectAltName=IP:127.0.0.1'], check=True, capture_output=True)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            with site(lambda req: req.send(b'untrusted'), tls) as (url, requests):
                payload, error = self.result((('selfsigned', url),))
                self.assertIsNone(payload)
                self.assertIn('selfsigned:', error)
                self.assertEqual(requests, [])


if __name__ == '__main__':
    unittest.main()
