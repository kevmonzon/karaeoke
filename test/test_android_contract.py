#!/usr/bin/env python3
"""
test_android_contract.py — what the Android app (android/) needs from tools/, checked in the same
commit that could break it.

The app runs tools/serve.py unchanged inside the APK (Chaquopy, Python 3.11, no extra packages):
android/app/src/main/python/karaeoke_boot.py starts it, and KaraeokeServer.kt talks to it. A rename
here would not fail the web app's tests — it would fail on the phone, quietly. So these tests read
what the app USES straight from its source, and check that tools/ still provides it:

  * every command-line flag karaeoke_boot.py passes is one serve.py's main() accepts
  * every KARAEOKE_* variable it sets is one tools/ reads
  * every serve.<name> it touches exists (and is callable when it calls it)
  * every /api/... path KaraeokeServer.kt requests is one tools/ answers, on the port it expects
  * tools/*.py and karaeoke_boot.py import only the standard library or each other (Python 3.10+:
    sys.stdlib_module_names), and parse as Python 3.11 (3.11+; partial — ast catches grammar such
    as a `type` statement, not every newer construct)

Run with:  python3 -m unittest discover -s test -p 'test_*.py' -t test   (or `npm test`);
the Android build runs this file directly before every APK (`npm run android`).
"""

import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
APP_SRC = os.path.join(ROOT, "android", "app", "src", "main")
BOOT = os.path.join(APP_SRC, "python", "karaeoke_boot.py")
SERVER_KT = os.path.join(APP_SRC, "java", "com", "rae", "karaeoke", "KaraeokeServer.kt")
sys.path.insert(0, TOOLS)

import serve  # noqa: E402


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def tools_sources():
    """{file name: source} for every top-level tools/*.py — exactly what the APK carries."""
    return {n: read(os.path.join(TOOLS, n)) for n in sorted(os.listdir(TOOLS)) if n.endswith(".py")}


def serve_attributes(source):
    """({names used}, {names called}) on the serve module in code — `serve.x` or the boot's `_serve.x`
    (read from the syntax tree, so docstrings and comments that mention "serve.py" do not count)."""
    used, called = set(), set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ("serve", "_serve"):
            used.add(node.attr)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and isinstance(node.func.value, ast.Name) and node.func.value.id in ("serve", "_serve"):
            called.add(node.func.attr)
    return used, called


def top_level_imports(source, filename):
    """(module, line) for every absolute import, at any depth of the file."""
    for node in ast.walk(ast.parse(source, filename=filename)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0], node.lineno
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.module.split(".")[0], node.lineno


class WhatTheAppUses(unittest.TestCase):
    """Read from the app's own source, so a new dependency there is covered without editing this test."""

    @classmethod
    def setUpClass(cls):
        cls.boot = read(BOOT)
        cls.server_kt = read(SERVER_KT)
        cls.serve_src = read(os.path.join(TOOLS, "serve.py"))
        cls.tools_text = "\n".join(tools_sources().values())

    def test_the_sources_are_where_this_test_expects(self):
        self.assertIn("def run(", self.boot)
        self.assertIn("object KaraeokeServer", self.server_kt)

    def test_every_flag_the_app_passes_is_accepted(self):
        flags = sorted(set(re.findall(r'"(--[a-z][a-z-]*)"', self.boot)))
        self.assertIn("--kiosk", flags)  # sanity: the extraction found the argv list
        for flag in flags:
            with self.subTest(flag=flag):
                self.assertRegex(self.serve_src, r'add_argument\(\s*"%s"' % re.escape(flag),
                                 "karaeoke_boot.py passes %s, which serve.py's main() no longer accepts" % flag)

    def test_every_environment_variable_the_app_sets_is_read(self):
        names = sorted(set(re.findall(r'os\.environ\["(KARAEOKE_[A-Z_]+)"\]', self.boot)))
        self.assertIn("KARAEOKE_DATA_DIR", names)
        for name in names:
            with self.subTest(name=name):
                self.assertRegex(self.tools_text, r'os\.environ\.get\(\s*"%s"' % name,
                                 "karaeoke_boot.py sets %s, which nothing in tools/ reads" % name)

    def test_the_server_uses_the_folders_the_app_gives_it(self):
        """Behaviour, not text: six tools read KARAEOKE_DATA_DIR, so searching tools/ for it would
        still pass if serve.py alone stopped reading it — and serve.py is what runs on the phone."""
        with tempfile.TemporaryDirectory() as app_dir, tempfile.TemporaryDirectory() as data_dir:
            code = ("import sys; sys.path.insert(0, %r); import serve; "
                    "print(serve.APP_DIR); print(serve.SRC); print(serve.DATA_DIR)" % TOOLS)
            env = dict(os.environ, KARAEOKE_APP_DIR=app_dir, KARAEOKE_DATA_DIR=data_dir)
            out = subprocess.run([sys.executable, "-I", "-c", code], env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
            self.assertEqual(out.returncode, 0, out.stderr[-2000:])
            self.assertEqual(out.stdout.splitlines(),
                             [os.path.abspath(app_dir), os.path.join(os.path.abspath(app_dir), "src"),
                              os.path.abspath(data_dir)],
                             "serve.py no longer takes its code folder and data folder from the app")

    def test_every_serve_name_the_app_touches_exists(self):
        used, called = serve_attributes(self.boot)
        self.assertIn("main", called)
        for name in sorted(used):
            with self.subTest(name=name):
                self.assertTrue(hasattr(serve, name), "karaeoke_boot.py uses serve.%s, which is gone" % name)
        for name in sorted(called):
            with self.subTest(called=name):
                self.assertTrue(callable(getattr(serve, name, None)), "serve.%s is no longer callable" % name)

    def test_the_app_uses_only_public_serve_names(self):
        """A private name (serve._x) can move or change in any refactor; the public ones
        (set_lan_ip_provider, flush_playcounts, main) are the promise, with their own tests."""
        used, _ = serve_attributes(self.boot)
        self.assertEqual(sorted(n for n in used if n.startswith("_")), [],
                         "karaeoke_boot.py reaches into serve.py's private names")

    def test_every_endpoint_the_app_requests_is_answered(self):
        paths = sorted(set(re.findall(r'(api/[a-z][a-z/-]*)', self.server_kt)))
        self.assertIn("api/quit", paths)
        for path in paths:
            with self.subTest(path=path):
                self.assertIn('"/%s"' % path, self.tools_text,
                              "KaraeokeServer.kt requests /%s, which nothing in tools/ answers" % path)

    def test_the_app_and_the_server_agree_on_the_port(self):
        m = re.search(r"const val PORT = (\d+)", self.server_kt)
        self.assertIsNotNone(m, "KaraeokeServer.kt has no PORT")
        self.assertEqual(int(m.group(1)), serve.DEFAULT_PORT,
                         "the page's origin (and its saved settings) depends on this port")


class PythonOnThePhone(unittest.TestCase):
    """The APK ships Chaquopy's Python 3.11 and nothing else."""

    @unittest.skipUnless(sys.version_info >= (3, 10), "sys.stdlib_module_names needs Python 3.10+")
    def test_only_the_standard_library_or_siblings(self):
        sources = tools_sources()
        siblings = {name[:-3] for name in sources}
        allowed = set(sys.stdlib_module_names) | {"__future__"} | siblings
        files = dict(("tools/" + n, s) for n, s in sources.items())
        files["karaeoke_boot.py"] = read(BOOT)
        for name, source in files.items():
            extra = {"java"} if name == "karaeoke_boot.py" else set()  # Chaquopy's bridge to Kotlin
            for module, line in top_level_imports(source, name):
                with self.subTest(file=name, module=module):
                    self.assertIn(module, allowed | extra,
                                  "%s:%d imports %r, which the app's Python does not have" % (name, line, module))

    @unittest.skipUnless(sys.version_info >= (3, 11), "ast feature_version (3, 11) needs Python 3.11+")
    def test_parses_as_python_3_11(self):
        files = dict(("tools/" + n, s) for n, s in tools_sources().items())
        files["karaeoke_boot.py"] = read(BOOT)
        for name, source in files.items():
            with self.subTest(file=name):
                try:
                    ast.parse(source, filename=name, feature_version=(3, 11))
                except SyntaxError as exc:
                    self.fail("%s:%s does not parse as Python 3.11: %s" % (name, exc.lineno, exc.msg))


if __name__ == "__main__":
    unittest.main()
