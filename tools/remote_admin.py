#!/usr/bin/env python3
"""
remote_admin.py — the phone remote's admin unlock: a secret NAME and a PASSWORD, kept only as
one-way hashes.

A phone that types the secret name where it is asked for a name is asked for the password; with
both right, serve.py gives it a token for that room and the phone gets a Host tab that shows and
changes the TV's Settings (CLAUDE.md §5.59). Neither secret is ever stored: this file keeps a salted
PBKDF2-HMAC-SHA256 hash of each, and serve.py compares hashes.

The hashes live in DATA_DIR/remote-admin.json, which is git-ignored and never served over HTTP.
A one-way hash cannot be reversed, but a guessable secret can still be found by trying guesses
against it, so the file stays off anything public. No file → no admin: nobody is ever asked for
a password.

Usage (from the project root):
  python3 tools/remote_admin.py set              # asks for the name, then the password (hidden, twice)
  python3 tools/remote_admin.py set --stdin      # reads two lines: the name, then the password
  python3 tools/remote_admin.py status           # is admin set? (never prints a secret or a hash)
  python3 tools/remote_admin.py clear            # turn admin off (deletes the file)

KARAEOKE_DATA_DIR moves the file with the rest of the data, as it does for serve.py.
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import sys
import tempfile
import unicodedata

ALGO = "pbkdf2_sha256"
ITERATIONS = 600_000          # OWASP's 2023 figure for PBKDF2-HMAC-SHA256
MIN_ITERATIONS = 1_000        # a hand-edited file below this is refused, not trusted
MAX_ITERATIONS = 10_000_000   # …and above this too: one check must not pin the server for minutes
SALT_BYTES = 16
FILE_NAME = "remote-admin.json"
FORMAT = 1
MAX_SECRET_CHARS = 200        # longer input is refused before any hashing (a cheap DoS otherwise)


def norm_name(name) -> str:
    """The secret name as compared: Unicode-normalised, outer spaces dropped, case folded.

    Phone keyboards capitalise the first letter ("Stagehand" for "stagehand"), so the name ignores case; the
    password never does (it is hashed exactly as typed)."""
    return unicodedata.normalize("NFKC", str(name or "")).strip().casefold()


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def hash_secret(secret: str, *, iterations: int = ITERATIONS, salt: bytes | None = None) -> str:
    """`pbkdf2_sha256$<iterations>$<salt b64>$<hash b64>` — a fresh random salt each call."""
    if not isinstance(secret, str) or not secret:
        raise ValueError("an empty secret cannot be set")
    if not MIN_ITERATIONS <= int(iterations) <= MAX_ITERATIONS:
        raise ValueError(f"iterations must be {MIN_ITERATIONS}..{MAX_ITERATIONS}")
    salt = os.urandom(SALT_BYTES) if salt is None else salt
    dk = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, int(iterations))
    return f"{ALGO}${int(iterations)}${_b64(salt)}${_b64(dk)}"


def _parse(encoded):
    """(iterations, salt, digest) of a stored hash, or None when it is not one we accept."""
    if not isinstance(encoded, str):
        return None
    parts = encoded.split("$")
    if len(parts) != 4 or parts[0] != ALGO:
        return None
    try:
        iterations = int(parts[1])
        salt = base64.b64decode(parts[2], validate=True)
        digest = base64.b64decode(parts[3], validate=True)
    except (ValueError, TypeError):
        return None
    if not MIN_ITERATIONS <= iterations <= MAX_ITERATIONS or len(salt) < 8 or len(digest) < 16:
        return None
    return iterations, salt, digest


def verify_secret(secret, encoded) -> bool:
    """Does `secret` hash to `encoded`? Constant-time compare; False for anything malformed."""
    parsed = _parse(encoded)
    if parsed is None or not isinstance(secret, str) or not secret or len(secret) > MAX_SECRET_CHARS:
        return False
    iterations, salt, digest = parsed
    dk = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, iterations, len(digest))
    return hmac.compare_digest(dk, digest)


def valid_record(data) -> bool:
    """Is this the file's shape: {format: 1, name: <hash>, password: <hash>}?"""
    return (isinstance(data, dict) and data.get("format") == FORMAT
            and _parse(data.get("name")) is not None and _parse(data.get("password")) is not None)


def secrets_path(data_dir: str) -> str:
    return os.path.join(data_dir, FILE_NAME)


def load(path: str):
    """The stored record, or None when there is no file or it is not a valid one."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if valid_record(data) else None


def make_record(name: str, password: str, *, iterations: int = ITERATIONS) -> dict:
    name_n = norm_name(name)
    if not name_n:
        raise ValueError("the name is empty")
    if not password:
        raise ValueError("the password is empty")
    if len(name_n) > MAX_SECRET_CHARS or len(password) > MAX_SECRET_CHARS:
        raise ValueError(f"at most {MAX_SECRET_CHARS} characters each")
    return {"format": FORMAT,
            "name": hash_secret(name_n, iterations=iterations),
            "password": hash_secret(password, iterations=iterations)}


def save(path: str, name: str, password: str, *, iterations: int = ITERATIONS) -> None:
    """Write the two hashes atomically. mkstemp creates the file readable by its owner only."""
    record = make_record(name, password, iterations=iterations)
    d = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".remote-admin-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=1)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _default_data_dir() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    app = os.path.abspath(os.environ.get("KARAEOKE_APP_DIR") or os.path.dirname(here))
    return os.path.abspath(os.environ.get("KARAEOKE_DATA_DIR") or os.path.join(app, "data"))


def _read_secrets(use_stdin: bool, stdin=None):
    if use_stdin:
        lines = (stdin or sys.stdin).read().splitlines()
        if len(lines) < 2:
            raise ValueError("--stdin needs two lines: the name, then the password")
        return lines[0], lines[1]
    name = input("Secret name: ")
    pw = getpass.getpass("Password: ")
    if getpass.getpass("Password again: ") != pw:
        raise ValueError("the two passwords differ")
    return name, pw


def main(argv=None, *, stdin=None, out=None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description="Set, check or clear the phone remote's admin unlock.")
    ap.add_argument("command", choices=("set", "status", "clear"))
    ap.add_argument("--stdin", action="store_true", help="set: read the name and the password from stdin")
    ap.add_argument("--iterations", type=int, default=ITERATIONS, help=argparse.SUPPRESS)
    ap.add_argument("--data-dir", default=None, help="the data folder (default: KARAEOKE_DATA_DIR or ./data)")
    args = ap.parse_args(argv)
    path = secrets_path(os.path.abspath(args.data_dir) if args.data_dir else _default_data_dir())

    if args.command == "status":
        if not os.path.exists(path):
            print(f"Admin is off (no {FILE_NAME}).", file=out)
            return 0
        if load(path) is None:
            print(f"{path} is not a valid admin file — admin is off until it is set again.", file=out)
            return 1
        print(f"Admin is on: {path} holds the name and password hashes.", file=out)
        return 0

    if args.command == "clear":
        if os.path.exists(path):
            os.remove(path)
            print(f"Admin is off: removed {path}.", file=out)
        else:
            print("Admin was already off.", file=out)
        return 0

    try:
        name, pw = _read_secrets(args.stdin, stdin)
        save(path, name, pw, iterations=args.iterations)
    except (ValueError, EOFError, KeyboardInterrupt) as exc:
        print(f"Not set: {exc}", file=sys.stderr)
        return 1
    print(f"Admin is on: wrote the hashes to {path}. Restart is not needed.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
