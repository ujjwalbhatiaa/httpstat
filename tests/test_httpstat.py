"""Tests for httpstat.

All network behaviour is exercised against a local throwaway HTTP server
running in a thread, so the suite needs no internet access.
"""

import contextlib
import io
import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from httpstat.cli import (
    CheckResult,
    build_parser,
    check_url,
    check_urls,
    format_text,
    main,
)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status, body=b"", content_type="text/plain", extra=None):
        headers = {"Content-Type": content_type, "Content-Length": str(len(body))}
        if extra:
            headers.update(extra)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self._route()

    def do_HEAD(self):
        self._route()

    def _route(self):
        if self.path == "/ok":
            self._send(200, b"hello")
        elif self.path == "/redirect":
            self._send(302, extra={"Location": "/redirect2"})
        elif self.path == "/redirect2":
            self._send(302, extra={"Location": "/ok"})
        elif self.path == "/loop":
            self._send(302, extra={"Location": "/loop"})
        elif self.path == "/notfound":
            self._send(404, b"nope")
        elif self.path == "/error":
            self._send(500, b"boom")
        elif self.path == "/slow":
            time.sleep(2)
            self._send(200, b"slow")
        elif self.path == "/nocontentlength":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(b"no length header")
        else:
            self._send(404, b"unknown")


class _Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # The timeout test closes the connection mid-response; that
        # BrokenPipeError on the server side is expected, not a failure.
        if isinstance(sys.exc_info()[1], BrokenPipeError):
            return
        super().handle_error(request, client_address)


class ServerMixin:
    @classmethod
    def setUpClass(cls):
        cls.server = _Server(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"


class TestCheckUrl(ServerMixin, unittest.TestCase):
    def test_ok_get_reports_status_type_length_and_time(self):
        result = check_url(self.url("/ok"))
        self.assertEqual(result.status, 200)
        self.assertEqual(result.reason, "OK")
        self.assertEqual(result.content_type, "text/plain")
        self.assertEqual(result.content_length, 5)
        self.assertTrue(result.ok)
        self.assertIsNone(result.error)
        self.assertEqual(result.final_url, self.url("/ok"))
        self.assertEqual(result.redirect_chain, [])
        self.assertIsNotNone(result.elapsed_ms)
        self.assertGreaterEqual(result.elapsed_ms, 0)

    def test_head_method_returns_status_without_body(self):
        result = check_url(self.url("/ok"), method="HEAD")
        self.assertEqual(result.status, 200)
        self.assertTrue(result.ok)
        self.assertEqual(result.content_length, 5)

    def test_get_and_head_differ_only_in_method(self):
        get = check_url(self.url("/ok"), method="GET")
        head = check_url(self.url("/ok"), method="HEAD")
        self.assertEqual(get.status, head.status)
        self.assertEqual(get.content_length, head.content_length)

    def test_redirect_chain_is_followed_and_recorded(self):
        result = check_url(self.url("/redirect"))
        self.assertEqual(result.status, 200)
        self.assertTrue(result.ok)
        self.assertEqual(result.final_url, self.url("/ok"))
        self.assertEqual(len(result.redirect_chain), 2)
        self.assertEqual(result.redirect_chain[0].status, 302)
        self.assertEqual(result.redirect_chain[0].url, self.url("/redirect"))
        self.assertEqual(result.redirect_chain[1].url, self.url("/redirect2"))

    def test_no_follow_reports_redirect_without_following(self):
        result = check_url(self.url("/redirect"), follow_redirects=False)
        self.assertEqual(result.status, 302)
        self.assertFalse(result.ok)
        self.assertEqual(result.final_url, self.url("/redirect"))
        self.assertEqual(len(result.redirect_chain), 1)
        self.assertEqual(result.redirect_chain[0].status, 302)

    def test_no_follow_on_final_url_returns_200(self):
        result = check_url(self.url("/ok"), follow_redirects=False)
        self.assertEqual(result.status, 200)
        self.assertTrue(result.ok)
        self.assertEqual(result.redirect_chain, [])

    def test_max_redirects_zero_stops_at_first_redirect(self):
        result = check_url(self.url("/redirect"), max_redirects=0)
        self.assertEqual(result.status, 302)
        self.assertFalse(result.ok)
        self.assertEqual(len(result.redirect_chain), 0)

    def test_redirect_loop_is_not_ok(self):
        result = check_url(self.url("/loop"), max_redirects=3)
        self.assertEqual(result.status, 302)
        self.assertFalse(result.ok)
        self.assertLessEqual(len(result.redirect_chain), 3)

    def test_404_is_reported_not_ok(self):
        result = check_url(self.url("/notfound"))
        self.assertEqual(result.status, 404)
        self.assertEqual(result.reason, "Not Found")
        self.assertFalse(result.ok)
        self.assertIsNone(result.error)

    def test_500_is_reported_not_ok(self):
        result = check_url(self.url("/error"))
        self.assertEqual(result.status, 500)
        self.assertFalse(result.ok)

    def test_timeout_sets_error_and_no_status(self):
        result = check_url(self.url("/slow"), timeout=0.2)
        self.assertIsNone(result.status)
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.error)
        self.assertIn("timed out", result.error.lower())

    def test_connection_refused_sets_error(self):
        result = check_url("http://127.0.0.1:1/unreachable")
        self.assertIsNone(result.status)
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.error)

    def test_missing_scheme_raises_value_error(self):
        with self.assertRaises(ValueError):
            check_url("example.com/ok")

    def test_unsupported_scheme_raises_value_error(self):
        with self.assertRaises(ValueError):
            check_url("ftp://example.com/file")

    def test_missing_content_length_header(self):
        result = check_url(self.url("/nocontentlength"))
        self.assertEqual(result.status, 200)
        self.assertIsNone(result.content_length)

    def test_to_dict_shape(self):
        result = check_url(self.url("/redirect"))
        data = result.to_dict()
        self.assertEqual(data["status"], 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["final_url"], self.url("/ok"))
        self.assertEqual(len(data["redirect_chain"]), 2)
        self.assertEqual(data["redirect_chain"][0]["status"], 302)
        self.assertIn("elapsed_ms", data)
        self.assertIn("content_type", data)


class TestCheckUrls(ServerMixin, unittest.TestCase):
    def test_multiple_urls_preserve_input_order(self):
        urls = [self.url("/ok"), self.url("/notfound"), self.url("/ok")]
        results = check_urls(urls, concurrency=3)
        self.assertEqual([r.status for r in results], [200, 404, 200])
        self.assertEqual([r.url for r in results], urls)

    def test_single_threaded_path(self):
        results = check_urls([self.url("/ok"), self.url("/error")], concurrency=1)
        self.assertEqual([r.status for r in results], [200, 500])


class TestFormatText(unittest.TestCase):
    def test_ok_result_text(self):
        text = format_text(
            CheckResult(
                url="http://x/ok",
                final_url="http://x/ok",
                status=200,
                reason="OK",
                content_type="text/plain",
                content_length=5,
                elapsed_ms=12.3,
            )
        )
        self.assertIn("status: 200 OK", text)
        self.assertIn("content-type: text/plain", text)
        self.assertIn("content-length: 5", text)
        self.assertIn("time: 12.3 ms", text)

    def test_error_result_text(self):
        text = format_text(
            CheckResult(url="http://x/down", error="connection refused")
        )
        self.assertIn("ERROR: connection refused", text)

    def test_redirect_result_text_lists_chain(self):
        from httpstat.cli import RedirectStep

        text = format_text(
            CheckResult(
                url="http://x/a",
                final_url="http://x/b",
                status=200,
                reason="OK",
                redirect_chain=[RedirectStep(url="http://x/a", status=302)],
                elapsed_ms=5.0,
            )
        )
        self.assertIn("redirects: 302 http://x/a", text)
        self.assertIn("final URL: http://x/b", text)


class TestMain(ServerMixin, unittest.TestCase):
    def _run_main(self, argv):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = main(argv)
        return code, buffer.getvalue()

    def test_exit_0_when_all_2xx(self):
        code, out = self._run_main([self.url("/ok")])
        self.assertEqual(code, 0)
        self.assertIn("status: 200 OK", out)

    def test_exit_1_when_any_4xx(self):
        code, _ = self._run_main([self.url("/ok"), self.url("/notfound")])
        self.assertEqual(code, 1)

    def test_exit_1_when_any_5xx(self):
        code, _ = self._run_main([self.url("/error")])
        self.assertEqual(code, 1)

    def test_exit_1_on_connection_error(self):
        code, out = self._run_main(["http://127.0.0.1:1/down"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR", out)

    def test_exit_2_with_no_urls(self):
        with self.assertRaises(SystemExit) as ctx:
            main([])
        self.assertEqual(ctx.exception.code, 2)

    def test_exit_2_with_non_positive_timeout(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["--timeout", "0", self.url("/ok")])
        self.assertEqual(ctx.exception.code, 2)

    def test_exit_2_with_bad_concurrency(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["--concurrency", "0", self.url("/ok")])
        self.assertEqual(ctx.exception.code, 2)

    def test_exit_2_with_bad_max_redirects(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["--max-redirects", "-1", self.url("/ok")])
        self.assertEqual(ctx.exception.code, 2)

    def test_json_output_shape(self):
        code, out = self._run_main(
            ["--json", self.url("/redirect"), self.url("/notfound")]
        )
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(len(data), 2)
        self.assertEqual(data[0]["status"], 200)
        self.assertTrue(data[0]["ok"])
        self.assertEqual(data[0]["final_url"], self.url("/ok"))
        self.assertEqual(len(data[0]["redirect_chain"]), 2)
        self.assertEqual(data[1]["status"], 404)
        self.assertFalse(data[1]["ok"])
        for item in data:
            for key in (
                "url",
                "final_url",
                "status",
                "reason",
                "redirect_chain",
                "content_type",
                "content_length",
                "elapsed_ms",
                "error",
                "ok",
            ):
                self.assertIn(key, item)

    def test_json_no_follow_shape(self):
        code, out = self._run_main(["--json", "--no-follow", self.url("/redirect")])
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(data[0]["status"], 302)
        self.assertFalse(data[0]["ok"])
        self.assertEqual(len(data[0]["redirect_chain"]), 1)

    def test_head_flag_via_cli(self):
        code, out = self._run_main(["--method", "HEAD", self.url("/ok")])
        self.assertEqual(code, 0)
        self.assertIn("status: 200 OK", out)

    def test_invalid_method_is_usage_error(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["--method", "POST", self.url("/ok")])
        self.assertEqual(ctx.exception.code, 2)

    def test_invalid_url_is_usage_error(self):
        # main() catches ValueError from check_urls and returns 2
        code, out = self._run_main(["example.com/no-scheme"])
        self.assertEqual(code, 2)

    def test_parser_defaults(self):
        args = build_parser().parse_args([self.url("/ok")])
        self.assertEqual(args.method, "GET")
        self.assertEqual(args.timeout, 10.0)
        self.assertFalse(args.no_follow)
        self.assertEqual(args.max_redirects, 10)
        self.assertFalse(args.json)
        self.assertEqual(args.concurrency, 5)


if __name__ == "__main__":
    unittest.main()
