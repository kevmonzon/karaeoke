#!/usr/bin/env python3
"""
test_serve_admin.py — the phone remote's admin unlock (CLAUDE.md §5.59).

tools/remote_admin.py (the hashes, the file, the CLI) and serve.py's side of it: the name check,
the login and its lockout, the room-bound token, the settings document, and the `admin` command
that only a token may send. Every secret here is a made-up TEST value with 1,000 PBKDF2 rounds, so
the suite stays fast; nothing here knows the real ones.
"""

import contextlib
import functools
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))

import remote_admin  # noqa: E402
import serve  # noqa: E402
import library_api  # noqa: E402
import relay  # noqa: E402

TEST_NAME = "Test Admin"
TEST_PASS = "test-pass-123"
FAST = 1000          # remote_admin.MIN_ITERATIONS
ROOM = "ABC123"
OTHER = "XYZ789"


def reset_admin_state():
    relay._admin_tokens.clear()
    relay._admin_fails.clear()
    relay._admin_hello_rate.clear()
    relay._admin_file_cache[0] = relay._admin_file_cache[1] = None


class FakeClock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, secs):
        self.t += secs


# ---------------------------------------------------------------------------
# tools/remote_admin.py
# ---------------------------------------------------------------------------
class TestHashes(unittest.TestCase):
    def test_format_and_round_trip(self):
        h = remote_admin.hash_secret("abc", iterations=FAST)
        algo, it, salt, dk = h.split("$")
        self.assertEqual((algo, it), ("pbkdf2_sha256", str(FAST)))
        self.assertTrue(remote_admin.verify_secret("abc", h))
        self.assertFalse(remote_admin.verify_secret("abd", h))
        self.assertFalse(remote_admin.verify_secret("ABC", h), "the hash itself is case-sensitive")

    def test_fresh_salt_every_time(self):
        a = remote_admin.hash_secret("same", iterations=FAST)
        b = remote_admin.hash_secret("same", iterations=FAST)
        self.assertNotEqual(a, b)
        self.assertTrue(remote_admin.verify_secret("same", a) and remote_admin.verify_secret("same", b))

    def test_the_hash_does_not_contain_the_secret(self):
        h = remote_admin.hash_secret(TEST_PASS, iterations=FAST)
        self.assertNotIn(TEST_PASS, h)

    def test_malformed_or_out_of_bounds_hashes_never_verify(self):
        good = remote_admin.hash_secret("x", iterations=FAST)
        _, _, salt, dk = good.split("$")
        for bad in (None, "", "x", "md5$1000$a$b", f"pbkdf2_sha256$999${salt}${dk}",
                    f"pbkdf2_sha256$10000001${salt}${dk}", f"pbkdf2_sha256$abc${salt}${dk}",
                    f"pbkdf2_sha256$1000$***${dk}", f"pbkdf2_sha256$1000${salt}$", good + "$extra", 12345):
            self.assertFalse(remote_admin.verify_secret("x", bad), bad)

    def test_bad_inputs_are_false_not_errors(self):
        h = remote_admin.hash_secret("x", iterations=FAST)
        for s in (None, "", 5, ["x"], "x" * (remote_admin.MAX_SECRET_CHARS + 1)):
            self.assertFalse(remote_admin.verify_secret(s, h))

    def test_set_refuses_empty_and_wild_iterations(self):
        with self.assertRaises(ValueError):
            remote_admin.hash_secret("", iterations=FAST)
        with self.assertRaises(ValueError):
            remote_admin.hash_secret("x", iterations=10)
        with self.assertRaises(ValueError):
            remote_admin.make_record("   ", "pw", iterations=FAST)
        with self.assertRaises(ValueError):
            remote_admin.make_record("name", "", iterations=FAST)

    def test_name_ignores_case_outer_spaces_and_width(self):
        n = remote_admin.norm_name
        self.assertEqual(n("  Test Admin "), "test admin")
        self.assertEqual(n("TEST ADMIN"), n("test admin"))
        self.assertEqual(n("ＴＥＳＴ"), "test")   # full-width letters (NFKC)
        self.assertEqual(n(None), "")
        self.assertNotEqual(n("test  admin"), n("test admin"), "inner spaces are kept")


class TestFileAndCli(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.path = remote_admin.secrets_path(self.dir)

    def test_save_load_round_trip_holds_hashes_only(self):
        remote_admin.save(self.path, TEST_NAME, TEST_PASS, iterations=FAST)
        rec = remote_admin.load(self.path)
        self.assertEqual(rec["format"], 1)
        self.assertTrue(remote_admin.verify_secret(remote_admin.norm_name(TEST_NAME), rec["name"]))
        self.assertTrue(remote_admin.verify_secret(TEST_PASS, rec["password"]))
        text = open(self.path, encoding="utf-8").read()
        for secret in (TEST_NAME, TEST_NAME.lower(), TEST_PASS):
            self.assertNotIn(secret, text)
        self.assertEqual([f for f in os.listdir(self.dir) if f.endswith(".tmp")], [], "no temp file left")

    @unittest.skipIf(os.name != "posix", "file modes are POSIX")
    def test_file_is_readable_by_its_owner_only(self):
        remote_admin.save(self.path, TEST_NAME, TEST_PASS, iterations=FAST)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)

    def test_the_file_is_git_ignored(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".gitignore"), encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh]
        self.assertIn("/data/" + remote_admin.FILE_NAME, lines)
        self.assertIn("/data/.remote-admin-*.tmp", lines)

    def test_load_refuses_a_broken_file(self):
        self.assertIsNone(remote_admin.load(self.path), "no file")
        for body in ("not json", "[]", json.dumps({"format": 2, "name": "x", "password": "y"}),
                     json.dumps({"format": 1, "name": "x", "password": "y"})):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(body)
            self.assertIsNone(remote_admin.load(self.path), body)

    def run_cli(self, *args, stdin=""):
        out = io.StringIO()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = remote_admin.main([*args, "--data-dir", self.dir], stdin=io.StringIO(stdin), out=out)
        return code, out.getvalue() + err.getvalue()

    def test_cli_set_status_clear(self):
        self.assertEqual(self.run_cli("status")[0], 0)
        code, text = self.run_cli("set", "--stdin", "--iterations", str(FAST), stdin=f"{TEST_NAME}\n{TEST_PASS}\n")
        self.assertEqual(code, 0)
        self.assertNotIn(TEST_PASS, text)
        self.assertIsNotNone(remote_admin.load(self.path))
        code, text = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertIn("on", text)
        self.assertNotIn("pbkdf2", text, "status never prints a hash")
        self.assertEqual(self.run_cli("clear")[0], 0)
        self.assertFalse(os.path.exists(self.path))

    def test_cli_set_refuses_half_input(self):
        code, _ = self.run_cli("set", "--stdin", "--iterations", str(FAST), stdin=f"{TEST_NAME}\n")
        self.assertEqual(code, 1)
        code, _ = self.run_cli("set", "--stdin", "--iterations", str(FAST), stdin=f"{TEST_NAME}\n\n")
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists(self.path))


# ---------------------------------------------------------------------------
# serve.py, pure (a fake clock, no socket)
# ---------------------------------------------------------------------------
class AdminLogicCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(serve, "DATA_DIR", tmp.name)
        p.start()
        self.addCleanup(p.stop)
        remote_admin.save(remote_admin.secrets_path(tmp.name), TEST_NAME, TEST_PASS, iterations=FAST)
        relay._rooms.clear()
        reset_admin_state()
        self.clock = FakeClock()
        real = serve.time.time
        serve.time.time = self.clock
        self.addCleanup(setattr, serve.time, "time", real)
        self.addCleanup(relay._rooms.clear)
        self.addCleanup(reset_admin_state)
        self.push(ROOM)
        self.push(OTHER)

    def push(self, room, **kw):
        return relay._room_host_sync({"room": room, "ackSeq": 0, "now": None, "queue": [], "settings": {}, **kw})

    def login(self, room=ROOM, name=TEST_NAME, pw=TEST_PASS, client="10.0.0.2"):
        return relay._admin_login(room, name, pw, client)


class TestAdminLogic(AdminLogicCase):
    def test_hello_says_only_whether_the_name_is_the_secret(self):
        for name, want in ((TEST_NAME, True), ("test admin", True), ("  TEST ADMIN  ", True),
                           ("Test", False), ("", False), (None, False), (7, False)):
            res, code = relay._admin_hello(ROOM, name, "10.0.0.2")
            self.assertEqual((code, res.get("admin")), (200, want), name)

    def test_hello_needs_a_live_room(self):
        res, code = relay._admin_hello("NOROOM", TEST_NAME, "10.0.0.2")
        self.assertEqual((code, res["error"]), (403, "no-room"))

    def test_no_file_means_no_admin_and_no_hashing(self):
        os.remove(remote_admin.secrets_path(serve.DATA_DIR))
        with mock.patch.object(remote_admin, "verify_secret", side_effect=AssertionError("hashed")):
            res, code = relay._admin_hello(ROOM, TEST_NAME, "10.0.0.2")
        self.assertEqual((code, res["admin"]), (200, False))
        res, code = self.login()
        self.assertEqual((code, res["error"]), (404, "off"))

    def test_hello_is_rate_limited_per_client(self):
        for _ in range(relay.ADMIN_HELLO_MAX):
            self.assertEqual(relay._admin_hello(ROOM, "Kai", "10.0.0.2")[1], 200)
        self.assertEqual(relay._admin_hello(ROOM, "Kai", "10.0.0.2")[1], 429)
        self.assertEqual(relay._admin_hello(ROOM, "Kai", "10.0.0.3")[1], 200, "another client is not held up")
        self.clock.advance(relay.ADMIN_HELLO_WINDOW)
        self.push(ROOM)
        self.assertEqual(relay._admin_hello(ROOM, "Kai", "10.0.0.2")[1], 200)

    def test_login_needs_both_secrets(self):
        for name, pw in ((TEST_NAME, "wrong"), ("someone", TEST_PASS), (TEST_NAME, ""), ("", TEST_PASS),
                         (TEST_NAME, TEST_PASS.upper()), (None, None)):
            res, code = self.login(name=name, pw=pw, client=f"10.1.{len(str(name))}.{len(str(pw))}")
            self.assertEqual((code, res["error"]), (401, "denied"), (name, pw))
            self.assertNotIn("token", res)
        res, code = self.login(name="  test ADMIN ")
        self.assertEqual(code, 200)
        self.assertRegex(res["token"], r"^[A-Za-z0-9_-]{40,}$")

    def test_five_wrong_logins_lock_the_client_even_for_the_right_password(self):
        for i in range(relay.ADMIN_FAIL_MAX):
            res, code = self.login(pw="nope")
            self.assertEqual((code, res["left"]), (401, relay.ADMIN_FAIL_MAX - i - 1))
        res, code = self.login()
        self.assertEqual((code, res["error"]), (429, "locked"))
        self.assertGreater(res["retryIn"], 0)
        self.assertEqual(self.login(client="10.0.0.9")[1], 200, "the lock is per client")
        self.clock.advance(relay.ADMIN_FAIL_WINDOW + 1)
        self.push(ROOM)
        self.assertEqual(self.login()[1], 200)

    def test_a_success_clears_the_failures(self):
        for _ in range(relay.ADMIN_FAIL_MAX - 1):
            self.login(pw="nope")
        self.assertEqual(self.login()[1], 200)
        self.assertEqual(self.login(pw="nope")[0]["left"], relay.ADMIN_FAIL_MAX - 1)

    def test_a_token_is_for_one_room(self):
        token = self.login()[0]["token"]
        self.assertTrue(relay._admin_token_ok(token, ROOM))
        self.assertTrue(relay._admin_token_ok(token, ROOM.lower()))
        self.assertFalse(relay._admin_token_ok(token, OTHER))
        for bad in (None, "", "short", token + "!", token[:-1] + ("A" if token[-1] != "A" else "B")):
            self.assertFalse(relay._admin_token_ok(bad, ROOM), bad)

    def test_a_token_expires_when_idle_and_a_use_keeps_it(self):
        token = self.login()[0]["token"]
        self.clock.advance(relay.ADMIN_TOKEN_IDLE - 10)
        self.assertTrue(relay._admin_token_ok(token, ROOM))
        self.clock.advance(relay.ADMIN_TOKEN_IDLE - 10)
        self.assertTrue(relay._admin_token_ok(token, ROOM), "the use above restarted the idle clock")
        self.clock.advance(relay.ADMIN_TOKEN_IDLE + 1)
        self.assertFalse(relay._admin_token_ok(token, ROOM))
        self.assertNotIn(token, relay._admin_tokens)

    def test_logout_and_the_token_cap(self):
        token = self.login()[0]["token"]
        relay._admin_logout(token)
        self.assertFalse(relay._admin_token_ok(token, ROOM))
        first = self.login()[0]["token"]
        for _ in range(relay.ADMIN_TOKENS_MAX):
            self.clock.advance(1)
            self.login()
        self.assertEqual(len(relay._admin_tokens), relay.ADMIN_TOKENS_MAX)
        self.assertFalse(relay._admin_token_ok(first, ROOM), "the oldest token went")

    def test_an_admin_command_needs_the_flag(self):
        self.assertEqual(relay._room_add_command(ROOM, {"type": "admin", "id": "set-theme", "value": "light"}), 0)
        self.assertEqual(relay._room_add_command(ROOM, {"type": "admin", "id": "x"}, admin_ok=1), 0, "only True")
        seq = relay._room_add_command(ROOM, {"type": "admin", "id": "set-theme", "value": "light",
                                             "token": "abc"}, admin_ok=True)
        self.assertGreater(seq, 0)
        cmds = self.push(ROOM)["commands"]
        self.assertEqual([c["type"] for c in cmds], ["admin"])
        self.assertNotIn("token", cmds[0])

    def test_the_settings_document(self):
        self.assertEqual(relay._room_get_admin(ROOM), {"ok": True, "adminRev": 0, "doc": None})
        rev_before = relay._rooms[ROOM]["rev"]
        self.assertEqual(relay._room_put_admin(ROOM, {"v": 1, "cats": []}), {"ok": True, "adminRev": 1})
        self.assertGreater(relay._rooms[ROOM]["rev"], rev_before, "the guests' streams wake")
        self.assertEqual(relay._room_get_admin(ROOM)["doc"], {"v": 1, "cats": []})
        self.assertEqual(relay._room_state(ROOM, None)["adminRev"], 1)
        self.assertEqual(relay._room_put_admin(ROOM, ["not", "a", "dict"])["error"], "doc")
        self.assertEqual(relay._room_put_admin("NOROOM", {})["error"], "no-room")
        self.assertEqual(relay._room_get_admin("NOROOM")["error"], "no-room")
        self.assertEqual(relay._room_get_admin(OTHER)["doc"], None, "one document per room")

    def test_the_file_is_read_again_when_it_changes(self):
        path = remote_admin.secrets_path(serve.DATA_DIR)
        self.assertEqual(relay._admin_hello(ROOM, TEST_NAME, "10.0.0.2")[0]["admin"], True)
        remote_admin.save(path, "Another Name", TEST_PASS, iterations=FAST)
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))   # a coarse-mtime filesystem
        self.assertEqual(relay._admin_hello(ROOM, TEST_NAME, "10.0.0.2")[0]["admin"], False)
        self.assertEqual(relay._admin_hello(ROOM, "another name", "10.0.0.2")[0]["admin"], True)


# ---------------------------------------------------------------------------
# serve.py over HTTP (a real loopback server, the real clock)
# ---------------------------------------------------------------------------
class TestAdminHttp(unittest.TestCase):
    def setUp(self):
        cm = contextlib.redirect_stderr(io.StringIO())
        self.stderr = cm.__enter__()
        self.addCleanup(cm.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = os.path.join(tmp.name, "data")
        self.app = os.path.join(tmp.name, "app")
        os.makedirs(self.data)
        os.makedirs(self.app)
        with open(os.path.join(self.app, "index.html"), "w") as fh:
            fh.write("<!doctype html><title>t</title>")
        for target, name, value in ((serve, "DATA_DIR", self.data), (library_api, "SONG_INDEX", None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        remote_admin.save(remote_admin.secrets_path(self.data), TEST_NAME, TEST_PASS, iterations=FAST)
        relay._rooms.clear()
        relay._sse_slots.clear()
        reset_admin_state()
        self.addCleanup(relay._rooms.clear)
        self.addCleanup(relay._sse_slots.clear)
        self.addCleanup(reset_admin_state)
        handler = functools.partial(serve.Handler, directory=self.app)
        self.httpd = serve.ThreadingServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(self.conn.close)
        self.post("/api/remote/host", {"room": ROOM, "ackSeq": 0, "now": None, "queue": [], "settings": {}})
        self.post("/api/remote/host", {"room": OTHER, "ackSeq": 0, "now": None, "queue": [], "settings": {}})

    def call(self, path, method="GET", body=None, headers=None):
        h = {"Content-Type": "application/json", **(headers or {})}
        self.conn.request(method, path, body=None if body is None else json.dumps(body).encode(), headers=h)
        r = self.conn.getresponse()
        raw = r.read()
        try:
            data = json.loads(raw)
        except ValueError:
            data = raw
        return r.status, data

    def post(self, path, body, headers=None):
        return self.call(path, "POST", body, headers)

    def token(self):
        status, d = self.post("/api/remote/admin/login", {"room": ROOM, "name": TEST_NAME, "password": TEST_PASS})
        self.assertEqual(status, 200)
        return d["token"]

    def test_the_whole_flow(self):
        self.assertEqual(self.post("/api/remote/admin/hello", {"room": ROOM, "name": "test admin"}),
                         (200, {"ok": True, "admin": True}))
        self.assertEqual(self.post("/api/remote/admin/hello", {"room": ROOM, "name": "Kai"}),
                         (200, {"ok": True, "admin": False}))
        token = self.token()
        auth = {serve.ADMIN_HEADER: token}
        # The host publishes its settings; the guests' view carries the revision.
        self.assertEqual(self.post("/api/remote/admin/doc", {"room": ROOM, "doc": {"v": 1, "cats": []}}),
                         (200, {"ok": True, "adminRev": 1}))
        self.assertEqual(self.call(f"/api/remote/state?room={ROOM}")[1]["adminRev"], 1)
        # Reading it needs the room's token.
        self.assertEqual(self.call(f"/api/remote/admin/doc?room={ROOM}")[0], 401)
        self.assertEqual(self.call(f"/api/remote/admin/doc?room={OTHER}", headers=auth)[0], 401)
        status, d = self.call(f"/api/remote/admin/doc?room={ROOM}", headers=auth)
        self.assertEqual((status, d["doc"]), (200, {"v": 1, "cats": []}))
        # An admin command needs it too; the token never reaches the host.
        cmd = {"room": ROOM, "type": "admin", "id": "set-theme", "value": "light", "by": "Kai"}
        self.assertEqual(self.post("/api/remote/command", cmd)[0], 401)
        self.assertEqual(self.post("/api/remote/command", {**cmd, "room": OTHER}, auth)[0], 401)
        self.assertEqual(self.post("/api/remote/command", {**cmd, "token": token})[0], 401, "a body token is not a header")
        status, d = self.post("/api/remote/command", {**cmd, "token": token}, auth)
        self.assertEqual(status, 200)
        _, host = self.post("/api/remote/host", {"room": ROOM, "ackSeq": 0, "now": None, "queue": [], "settings": {}})
        self.assertEqual([c["type"] for c in host["commands"]], ["admin"])
        self.assertNotIn("token", host["commands"][0])
        self.assertNotIn(token, json.dumps(host))
        # Guests' commands are unchanged.
        self.assertEqual(self.post("/api/remote/command", {"room": ROOM, "type": "play", "by": "Kai"})[0], 200)
        # Lock.
        self.assertEqual(self.post("/api/remote/admin/logout", {}, auth), (200, {"ok": True}))
        self.assertEqual(self.call(f"/api/remote/admin/doc?room={ROOM}", headers=auth)[0], 401)
        self.assertEqual(self.post("/api/remote/command", cmd, auth)[0], 401)

    def test_wrong_password_then_lockout(self):
        body = {"room": ROOM, "name": TEST_NAME, "password": "nope"}
        for i in range(relay.ADMIN_FAIL_MAX):
            status, d = self.post("/api/remote/admin/login", body)
            self.assertEqual((status, d["error"], d["left"]), (401, "denied", relay.ADMIN_FAIL_MAX - i - 1))
        status, d = self.post("/api/remote/admin/login", {**body, "password": TEST_PASS})
        self.assertEqual((status, d["error"]), (429, "locked"))

    def test_bodies_and_rooms(self):
        self.assertEqual(self.post("/api/remote/admin/hello", {"room": "NOROOM", "name": TEST_NAME})[0], 403)
        self.assertEqual(self.post("/api/remote/admin/login", {"room": "NOROOM", "name": TEST_NAME,
                                                               "password": TEST_PASS})[0], 403)
        self.conn.request("POST", "/api/remote/admin/hello", body=b"[1,2]", headers={"Content-Type": "application/json"})
        r = self.conn.getresponse(); r.read()
        self.assertEqual(r.status, 400)
        self.assertEqual(self.post("/api/remote/admin/nope", {})[0], 404)
        big = {"room": ROOM, "doc": {"x": "a" * (relay.ADMIN_DOC_MAX + 10)}}
        self.assertEqual(self.post("/api/remote/admin/doc", big)[0], 413)

    def test_a_cross_site_page_cannot_log_in(self):
        status, _ = self.post("/api/remote/admin/login", {"room": ROOM, "name": TEST_NAME, "password": TEST_PASS},
                              {"Origin": "http://elsewhere.example", "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        self.assertEqual(relay._admin_tokens, {})

    def test_the_hash_file_is_never_served(self):
        for path in ("/remote-admin.json", "/data/remote-admin.json", "/bgv/../remote-admin.json",
                     "/bgv/%2e%2e/remote-admin.json", "/bgphoto/..%2fremote-admin.json"):
            status, body = self.call(path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(b"pbkdf2", body if isinstance(body, bytes) else json.dumps(body).encode(), path)

    def test_the_secrets_are_never_logged(self):
        self.post("/api/remote/admin/hello", {"room": ROOM, "name": TEST_NAME})
        self.post("/api/remote/admin/login", {"room": ROOM, "name": TEST_NAME, "password": "wrong-one"})
        token = self.token()
        self.call(f"/api/remote/admin/doc?room={ROOM}", headers={serve.ADMIN_HEADER: token})
        log = self.stderr.getvalue()
        for secret in (TEST_NAME, TEST_PASS, "wrong-one", token):
            self.assertNotIn(secret, log)


if __name__ == "__main__":
    unittest.main()
