"""Bounded P0 checks: HTTP behavior, interrupted downloads and archive boundaries."""

from functools import partial
import hashlib
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import tarfile
import tempfile
import threading
import unittest

from tools.ros2_lite_ops.fetch_lichtblick import download, extract_verified
from tools.ros2_lite_ops.serve import Handler


class StaticHostTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.web = self.root / 'web'
        self.web.mkdir()
        (self.web / 'index.html').write_text(
            '<script>var x=[/*LICHTBLICK_SUITE_DEFAULT_LAYOUT_PLACEHOLDER*/][0]</script>',
            encoding='utf-8')
        (self.web / 'app.js').write_text('console.log("local")', encoding='utf-8')
        self.data = self.root / 'recording.mcap'
        self.data.write_bytes(bytes(range(256)))
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), partial(
            Handler, web_root=self.web, data_file=self.data,
            layout={'name': '</script><script>not-executable</script>'}))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, path, method='GET', headers=None):
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=3)
        try:
            connection.request(method, path, headers=headers or {})
            result = connection.getresponse()
            return result.status, dict(result.getheaders()), result.read()
        finally:
            connection.close()

    def test_subpath_and_spa_do_not_turn_missing_assets_into_html(self):
        status, headers, _ = self.request('/viz')
        self.assertEqual((status, headers['Location']), (307, '/viz/'))
        status, _, body = self.request('/viz/')
        self.assertEqual(status, 200)
        self.assertNotIn(b'</script><script>', body)
        self.assertIn(b'\\u003c/script>', body)
        self.assertEqual(self.request('/viz/saved-layout', headers={'Accept': 'text/html'})[0], 200)
        self.assertEqual(self.request('/viz/missing.js', headers={'Accept': 'text/html'})[0], 404)
        self.assertEqual(self.request('/viz/app.js')[1]['Content-Type'], 'text/javascript')

    def test_range_head_suffix_and_unsatisfiable_range(self):
        for header, expected in [('bytes=8-15', bytes(range(8, 16))),
                                 ('bytes=-4', bytes(range(252, 256))),
                                 ('bytes=254-', bytes(range(254, 256)))]:
            status, headers, body = self.request('/data/recording.mcap', headers={'Range': header})
            self.assertEqual((status, body), (206, expected))
            self.assertEqual(int(headers['Content-Length']), len(expected))
            self.assertIn('/256', headers['Content-Range'])
        status, headers, body = self.request('/data/recording.mcap', method='HEAD')
        self.assertEqual((status, body, headers['Content-Length']), (200, b'', '256'))
        self.assertEqual(self.request('/data/recording.mcap', headers={'Range': 'bytes=999-'})[0], 416)
        self.assertEqual(self.request('/data/recording.mcap', headers={'Range': 'bytes=1-2,4-5'})[0], 416)

    def test_explicit_file_only_and_no_control_endpoints(self):
        for path in ['/viz/%2e%2e/recording.mcap', '/viz/%5c../recording.mcap',
                     '/data/other.mcap', '/api/v1/navigation/goals', '/web/']:
            self.assertEqual(self.request(path)[0], 404)
        self.assertEqual(self.request('/data/recording.mcap', method='POST')[0], 501)
        self.assertTrue(json.loads(self.request('/health')[2])['read_only'])


class Response(io.BytesIO):
    def __init__(self, data, status=200, headers=None):
        super().__init__(data)
        self.status = status
        self.headers = headers or {}


class DownloadTest(unittest.TestCase):
    def test_short_body_resumes_then_checks_pinned_hash(self):
        data = b'verified upstream archive'

        class Opener:
            calls = 0

            def open(self, request, timeout):
                self.calls += 1
                if self.calls == 1:
                    return Response(data[:7])
                self.range = request.get_header('Range')
                return Response(data[7:], 206, {'Content-Range': 'bytes 7-{}/{}'.format(
                    len(data)-1, len(data))})

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'release.tar.gz'
            opener = Opener()
            download(opener, 'https://example.invalid/release', path, len(data),
                     hashlib.sha256(data).hexdigest())
            self.assertEqual(path.read_bytes(), data)
            self.assertEqual(opener.range, 'bytes=7-')
            download(opener, 'https://example.invalid/release', path, len(data),
                     hashlib.sha256(data).hexdigest())
            self.assertEqual(opener.calls, 2)

    def test_hash_failure_and_bad_resume_preserve_evidence(self):
        class Opener:
            def open(self, *args, **kwargs):
                return Response(b'bad')

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'release.tar.gz'
            with self.assertRaises(ValueError):
                download(Opener(), 'https://example.invalid', path, 3, '0'*64)
            self.assertFalse(path.exists())
            self.assertTrue(path.with_name(path.name + '.part').exists())
            with self.assertRaises(ValueError):
                download(Opener(), 'https://example.invalid', path, 10, '0'*64)

    def test_archive_rejects_traversal_and_links_before_extraction(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, kind in [('../escape', tarfile.REGTYPE), ('linked', tarfile.SYMTYPE)]:
                archive = root / ('link.tar.gz' if kind == tarfile.SYMTYPE else 'traversal.tar.gz')
                with tarfile.open(archive, 'w:gz') as tar:
                    member = tarfile.TarInfo(name)
                    member.type = kind
                    member.linkname = '../escape'
                    tar.addfile(member)
                destination = root / 'output'
                with self.assertRaises(ValueError):
                    extract_verified(archive, destination)
                self.assertFalse(destination.exists())
            archive = root / 'good.tar.gz'
            with tarfile.open(archive, 'w:gz') as tar:
                member = tarfile.TarInfo('./index.html')
                member.size = 5
                tar.addfile(member, io.BytesIO(b'local'))
            extract_verified(archive, root / 'good')
            self.assertEqual((root / 'good/index.html').read_bytes(), b'local')


if __name__ == '__main__':
    unittest.main()
