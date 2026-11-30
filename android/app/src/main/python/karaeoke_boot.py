"""Starts Ka-Rae-oke's own server (tools/serve.py) inside the Android app.

The Kotlin side extracts the repo's tools/ and src/ to a real folder on the device (APP_DIR) and
finds the user's "karaeoke" folder (DATA_DIR). serve.py already honours KARAEOKE_APP_DIR and
KARAEOKE_DATA_DIR, so it runs unchanged. This module sets those, builds argv, makes one
phone-specific substitution (the LAN address, below) and calls serve.main().

Nothing here is copied into the repo: the repo's serve.py stays the single source.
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


def _android_lan_ip(fallback):
    """The address other phones should use: Wi-Fi or the phone's own hotspot.

    serve.py finds its LAN address by routing a UDP socket towards 8.8.8.8. On a phone that is
    the hotspot, that route is the MOBILE DATA interface, so the QR code would carry an address
    no guest can reach. Android knows the Wi-Fi / hotspot address; ask it, fall back to serve.py.
    """
    last = [None]

    def lan_ip():
        source, ip = "serve.py", None
        try:
            from java import jclass  # Chaquopy's Java bridge
            found = jclass("com.rae.karaeoke.Net").lanAddress()
            if found:
                source, ip = "Android", str(found)
        except Exception as exc:  # noqa: BLE001 — any failure means "use serve.py's own answer"
            source = f"serve.py ({type(exc).__name__}: {exc})"
        if ip is None:
            ip = fallback()
        if (source, ip) != last[0]:  # log each change once, for debugging a guest who can't connect
            last[0] = (source, ip)
            print(f"karaeoke_boot: LAN address {ip} from {source}", flush=True)
        return ip
    return lan_ip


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
    serve._lan_ip = _android_lan_ip(serve._lan_ip)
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
        return bool(_serve._flush_playcounts())
    except Exception:  # noqa: BLE001
        return False
