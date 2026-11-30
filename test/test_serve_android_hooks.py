#!/usr/bin/env python3
"""
test_serve_android_hooks.py — the two names serve.py offers an app that embeds it (the Android app,
android/app/src/main/python/karaeoke_boot.py):

  * set_lan_ip_provider(fn): the address guests should use. On a phone that is itself the hotspot,
    _lan_ip()'s route lookup picks mobile data; the app knows the Wi-Fi/hotspot address. Checked
    through BOTH callers — GET /api/remote/info (what the QR code carries) and the start banner's
    _browser_urls() — plus every way the provider can fail, which must fall back, never raise.
  * flush_playcounts(): the public way to save play counts still inside the debounce window.

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`)
"""

import functools
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import serve  # noqa: E402

SENTINEL = "10.9.8.7"  # no real interface has it, so seeing it proves the provider was asked


class ProviderTestCase(unittest.TestCase):
    def setUp(self):
        self.addCleanup(serve.set_lan_ip_provider, None)
        serve.set_lan_ip_provider(None)
        self.route_answer = serve._lan_ip()  # what the route lookup gives on this machine


class TestLanIpProvider(ProviderTestCase):
    def test_the_provider_answer_wins(self):
        serve.set_lan_ip_provider(lambda: SENTINEL)
        self.assertEqual(serve._lan_ip(), SENTINEL)

    def test_no_answer_falls_back_to_the_route(self):
        for answer in (None, "", 0):
            with self.subTest(answer=answer):
                serve.set_lan_ip_provider(lambda a=answer: a)
                self.assertEqual(serve._lan_ip(), self.route_answer)

    def test_a_failing_provider_falls_back_and_never_raises(self):
        def broken():
            raise RuntimeError("the app's lookup failed")
        serve.set_lan_ip_provider(broken)
        self.assertEqual(serve._lan_ip(), self.route_answer)

    def test_none_removes_it(self):
        serve.set_lan_ip_provider(lambda: SENTINEL)
        serve.set_lan_ip_provider(None)
        self.assertEqual(serve._lan_ip(), self.route_answer)

    def test_only_a_callable(self):
        with self.assertRaises(TypeError):
            serve.set_lan_ip_provider(SENTINEL)

    def test_the_start_banner_follows_it(self):
        serve.set_lan_ip_provider(lambda: SENTINEL)
        self.assertEqual(serve._browser_urls("0.0.0.0", 52723),
                         ("http://127.0.0.1:52723/", "http://%s:52723/" % SENTINEL))


class TestRemoteInfoFollowsIt(ProviderTestCase):
    """GET /api/remote/info on a real loopback server: the address the host page puts in the QR code."""

    def setUp(self):
        super().setUp()
        self._root = tempfile.TemporaryDirectory()
        self.addCleanup(self._root.cleanup)
        handler = functools.partial(serve.Handler, directory=self._root.name)
        self.httpd = serve.ThreadingServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def lan_url(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            c.request("GET", "/api/remote/info")
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            return json.loads(r.read().decode("utf-8"))["lanUrl"]
        finally:
            c.close()

    def test_the_qr_address_is_the_providers(self):
        serve.set_lan_ip_provider(lambda: SENTINEL)
        self.assertEqual(self.lan_url(), "http://%s:%d" % (SENTINEL, self.port))

    def test_without_one_it_is_the_routes(self):
        self.assertEqual(self.lan_url(), "http://%s:%d" % (self.route_answer, self.port))


class TestFlushPlaycounts(unittest.TestCase):
    def test_it_is_the_debounced_write(self):
        with mock.patch.object(serve.playcounts, "_flush_playcounts", return_value=True) as flush:
            self.assertTrue(serve.flush_playcounts())
        flush.assert_called_once_with()

    def test_a_failed_write_is_reported(self):
        with mock.patch.object(serve.playcounts, "_flush_playcounts", return_value=False):
            self.assertFalse(serve.flush_playcounts())


if __name__ == "__main__":
    unittest.main()
