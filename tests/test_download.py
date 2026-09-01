"""Fetching an archive from a URL, and refusing the URLs we should refuse.

The tests that need a server run a throwaway one on localhost. Because the
downloader refuses non-public addresses on purpose, those tests patch the
address check rather than weakening it - the refusal itself is tested
separately, against the real check.
"""

from __future__ import annotations

import http.server
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from liverymanager import download
from liverymanager.download import DownloadError

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 400


def zip_bytes() -> bytes:
    import io

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("Swiss HB-JHA/paint.png", PNG)
    return buffer.getvalue()


class _Handler(http.server.BaseHTTPRequestHandler):
    payload = b""
    content_type = "application/zip"
    disposition = ""
    lie_about_length = False

    def do_GET(self):  # noqa: N802 - stdlib hook
        self.send_response(200)
        self.send_header("Content-Type", self.content_type)
        if not self.lie_about_length:
            self.send_header("Content-Length", str(len(self.payload)))
        if self.disposition:
            self.send_header("Content-Disposition", self.disposition)
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *args):
        pass


class _Server:
    def __init__(self, handler_cls):
        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), handler_cls)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/pack.zip"

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class UrlRefusalTests(unittest.TestCase):
    """These run against the real checks - no patching."""

    def test_refuses_file_scheme(self):
        with self.assertRaises(DownloadError) as ctx:
            download.fetch("file:///etc/passwd")
        self.assertIn("Only http and https", str(ctx.exception))

    def test_refuses_loopback(self):
        with self.assertRaises(DownloadError) as ctx:
            download.fetch("http://127.0.0.1:8756/api/state")
        self.assertIn("not a public address", str(ctx.exception))

    def test_refuses_private_network(self):
        with self.assertRaises(DownloadError) as ctx:
            download.fetch("http://192.168.1.1/router")
        self.assertIn("not a public address", str(ctx.exception))

    def test_refuses_localhost_by_name(self):
        with self.assertRaises(DownloadError):
            download.fetch("http://localhost/pack.zip")


class FilenameTests(unittest.TestCase):
    def test_strips_directories(self):
        self.assertEqual(download.safe_filename("../../etc/passwd"), "passwd")
        self.assertEqual(download.safe_filename("C:\\windows\\evil.zip"), "evil.zip")

    def test_falls_back_when_empty(self):
        self.assertEqual(download.safe_filename("..."), "download.zip")
        self.assertEqual(download.safe_filename(""), "download.zip")

    def test_removes_illegal_characters(self):
        self.assertEqual(download.safe_filename('pa:i*nt?.zip'), "pa_i_nt_.zip")


class ShareLinkTests(unittest.TestCase):
    def test_dropbox_forces_direct_download(self):
        self.assertIn("dl=1", download.direct_url("https://www.dropbox.com/s/abc/livery.zip?dl=0"))

    def test_google_drive_share_link_becomes_a_file_link(self):
        got = download.direct_url("https://drive.google.com/file/d/1AbC-dEf/view?usp=sharing")
        self.assertIn("drive.usercontent.google.com/download", got)
        self.assertIn("id=1AbC-dEf", got)

    def test_unknown_host_is_left_alone(self):
        url = "https://example.com/liveries/pack.zip"
        self.assertEqual(download.direct_url(url), url)


class FetchTests(unittest.TestCase):
    """Loopback is allowed only here, by patching the check it enforces."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        patcher = mock.patch.object(download, "_check_address", lambda host: None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_downloads_an_archive(self):
        handler = type("H", (_Handler,), {"payload": zip_bytes()})
        with _Server(handler) as url:
            got = download.fetch(url, destination=self.tmp)
        self.assertEqual(got.filename, "pack.zip")
        self.assertEqual(got.size_bytes, len(handler.payload))
        self.assertTrue(got.path.is_file())

    def test_content_disposition_name_is_sanitised(self):
        handler = type(
            "H",
            (_Handler,),
            {"payload": zip_bytes(), "disposition": 'attachment; filename="../../evil.zip"'},
        )
        with _Server(handler) as url:
            got = download.fetch(url, destination=self.tmp)
        self.assertEqual(got.filename, "evil.zip")
        self.assertEqual(got.path.parent, self.tmp)

    def test_refuses_html_login_page(self):
        handler = type(
            "H",
            (_Handler,),
            {"payload": b"<html>Please sign in</html>", "content_type": "text/html"},
        )
        with _Server(handler) as url, self.assertRaises(DownloadError) as ctx:
            download.fetch(url, destination=self.tmp)
        self.assertIn("download page", str(ctx.exception))

    def test_declared_size_over_the_cap_is_refused_before_reading(self):
        handler = type("H", (_Handler,), {"payload": b"x" * 4096})
        with _Server(handler) as url, self.assertRaises(DownloadError) as ctx:
            download.fetch(url, destination=self.tmp, max_bytes=1024)
        self.assertIn("over the", str(ctx.exception))

    def test_cap_is_enforced_when_the_server_hides_the_length(self):
        handler = type(
            "H", (_Handler,), {"payload": b"x" * 500_000, "lie_about_length": True}
        )
        with _Server(handler) as url, self.assertRaises(DownloadError) as ctx:
            download.fetch(url, destination=self.tmp, max_bytes=1024)
        self.assertIn("was stopped", str(ctx.exception))
        self.assertEqual(list(self.tmp.glob("*")), [])

    def test_empty_response_is_refused(self):
        handler = type("H", (_Handler,), {"payload": b""})
        with _Server(handler) as url, self.assertRaises(DownloadError) as ctx:
            download.fetch(url, destination=self.tmp)
        self.assertIn("empty file", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
