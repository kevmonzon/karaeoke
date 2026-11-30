"""Starts Ka-Rae-oke's own server (tools/serve.py) inside the Android app.

The Kotlin side extracts this repo's tools/ and src/ (copied into the APK at build time) to a real
folder on the device (APP_DIR) and finds the user's "karaeoke" folder (DATA_DIR). serve.py honours
KARAEOKE_APP_DIR and KARAEOKE_DATA_DIR, so it runs unchanged. This module sets those, builds argv,
gives serve.py the phone's LAN address (serve.set_lan_ip_provider) and calls serve.main().

It uses only serve.py's public names; test/test_android_contract.py checks every one of them.
"""
import collections
import io
import os
import sys
import threading

_serve = None  # the imported serve module, once main() is running
_tail = collections.deque(maxlen=80)  # the server's last output lines, for the app's error screen


class _Tee(io.TextIOBase):
    """Passes writes through to Chaquopy's stream (→ logcat) and keeps the last lines."""

    def __init__(self, stream):
        self._stream = stream
        self._partial = ""
        self._lock = threading.Lock()  # the server's handler threads all log here

    def write(self, text):
        self._stream.write(text)
        with self._lock:
            self._partial += text
            *lines, self._partial = self._partial.split("\n")
            _tail.extend(lines)
        return len(text)

    def flush(self):
        self._stream.flush()

    @property
    def encoding(self):
        return getattr(self._stream, "encoding", "utf-8")


def log_tail(lines: int = 25) -> str:
    """The last [lines] lines the server printed (stdout and stderr together)."""
    return "\n".join(list(_tail)[-int(lines):])


def _android_lan_ip_provider():
    """The address other phones should use: Wi-Fi or the phone's own hotspot.

    serve.py finds its LAN address by routing a UDP socket towards 8.8.8.8. On a phone that is
    the hotspot, that route is the MOBILE DATA interface, so the QR code would carry an address
    no guest can reach. Android knows the Wi-Fi / hotspot address. Returning None lets serve.py's
    own lookup decide (it does the same when this raises).
    """
    last = [None]

    def provider():
        source, ip = "serve.py's route lookup", None
        try:
            from java import jclass  # Chaquopy's Java bridge
            found = jclass("com.rae.karaeoke.Net").lanAddress()
            if found:
                source, ip = "Android", str(found)
        except Exception as exc:  # noqa: BLE001 — any failure means "let serve.py decide"
            source = f"serve.py's route lookup ({type(exc).__name__}: {exc})"
        if (source, ip) != last[0]:  # log each change once, for debugging a guest who can't connect
            last[0] = (source, ip)
            print(f"karaeoke_boot: LAN address from {source}" + (f": {ip}" if ip else ""), flush=True)
        return ip
    return provider


def run(app_dir: str, data_dir: str, port: int) -> int:
    """Runs serve.py's main() until the server stops. Returns its exit code."""
    global _serve
    if not isinstance(sys.stdout, _Tee):
        sys.stdout, sys.stderr = _Tee(sys.stdout), _Tee(sys.stderr)
    os.environ["KARAEOKE_APP_DIR"] = app_dir
    os.environ["KARAEOKE_DATA_DIR"] = data_dir   # read when serve.py is imported
    tools = os.path.join(app_dir, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)  # serve.py imports its sibling modules (pack, song_index, ...)
    sys.argv = [
        os.path.join(tools, "serve.py"),
        "--host", "0.0.0.0",  # other phones on the same Wi-Fi join as remotes
        "--port", str(int(port)),
        "--no-open",          # the app's own WebView is the browser
        "--no-setup",         # never download anything on the phone; the folder is the library
        "--kiosk",            # this screen gets an Exit button (POST /api/quit, loopback only)
    ]
    print(f"karaeoke_boot: Python {sys.version.split()[0]}, app={app_dir}, data={data_dir}", flush=True)

    import serve  # noqa: E402 — after sys.path and the environment are set
    _serve = serve
    serve.set_lan_ip_provider(_android_lan_ip_provider())
    try:
        code = serve.main()
    except SystemExit as exc:
        code = exc.code
    return code if isinstance(code, int) else (0 if code is None else 1)


def flush() -> bool:
    """Writes play counts still inside serve.py's debounce window (called when the app is hidden,
    because Android may end the process without warning after that)."""
    if _serve is None:
        return False
    try:
        return bool(_serve.flush_playcounts())
    except Exception:  # noqa: BLE001
        return False
