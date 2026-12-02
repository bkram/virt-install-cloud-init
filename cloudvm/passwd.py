"""Generate a SHA-512 crypt hash for cloud-init's ``passwd`` field (bin/gen-passwd-hash).

Python 3.13 removed the ``crypt`` module, so the algorithm is implemented
here from the specification ("Unix crypt using SHA-256 and SHA-512",
Ulrich Drepper, 2007). The tests check it against hashes from
``openssl passwd -6`` and ``mkpasswd``.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import re
import secrets
import sys
from collections.abc import Sequence
from typing import TextIO

from cloudvm import CloudVMError, __version__, cli

_ALPHABET = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_SALT = re.compile(r"^[./0-9A-Za-z]{1,16}$")
DEFAULT_ROUNDS = 5000
_MIN_ROUNDS = 1000
_MAX_ROUNDS = 999_999_999
# Byte order of the final encoding, from the specification.
_ORDER = (
    (0, 21, 42),
    (22, 43, 1),
    (44, 2, 23),
    (3, 24, 45),
    (25, 46, 4),
    (47, 5, 26),
    (6, 27, 48),
    (28, 49, 7),
    (50, 8, 29),
    (9, 30, 51),
    (31, 52, 10),
    (53, 11, 32),
    (12, 33, 54),
    (34, 55, 13),
    (56, 14, 35),
    (15, 36, 57),
    (37, 58, 16),
    (59, 17, 38),
    (18, 39, 60),
    (40, 61, 19),
    (62, 20, 41),
)


def _b64(b2: int, b1: int, b0: int, count: int) -> str:
    word = (b2 << 16) | (b1 << 8) | b0
    chars: list[str] = []
    for _ in range(count):
        chars.append(_ALPHABET[word & 0x3F])
        word >>= 6
    return "".join(chars)


def _repeat(block: bytes, length: int) -> bytes:
    return (block * (length // len(block) + 1))[:length]


def sha512_crypt(password: str, salt: str | None = None, rounds: int = DEFAULT_ROUNDS) -> str:
    """Return the ``$6$`` crypt hash of ``password``.

    A random 16-character salt is used unless one is given. ``rounds`` is
    clamped to the range the specification allows and written into the hash
    only when it differs from the default, as glibc does.
    """
    if salt is None:
        salt = "".join(secrets.choice(_ALPHABET) for _ in range(16))
    if not _SALT.match(salt[:16]):
        raise CloudVMError("A salt is 1-16 characters from [./0-9A-Za-z].")
    salt = salt[:16]
    rounds = max(_MIN_ROUNDS, min(rounds, _MAX_ROUNDS))
    key = password.encode("utf-8")
    salt_bytes = salt.encode("ascii")

    digest_b = hashlib.sha512(key + salt_bytes + key).digest()
    ctx = hashlib.sha512(key + salt_bytes + _repeat(digest_b, len(key)))
    length = len(key)
    while length:
        ctx.update(digest_b if length & 1 else key)
        length >>= 1
    digest_a = ctx.digest()

    p_bytes = _repeat(hashlib.sha512(key * len(key)).digest(), len(key))
    s_bytes = _repeat(hashlib.sha512(salt_bytes * (16 + digest_a[0])).digest(), len(salt_bytes))

    current = digest_a
    for i in range(rounds):
        ctx = hashlib.sha512(p_bytes if i & 1 else current)
        if i % 3:
            ctx.update(s_bytes)
        if i % 7:
            ctx.update(p_bytes)
        ctx.update(current if i & 1 else p_bytes)
        current = ctx.digest()

    encoded = "".join(_b64(current[a], current[b], current[c], 4) for a, b, c in _ORDER)
    encoded += _b64(0, 0, current[63], 2)
    prefix = "$6$" if rounds == DEFAULT_ROUNDS else f"$6$rounds={rounds}$"
    return f"{prefix}{salt}${encoded}"


def read_password(source: str, value: str | None, stdin: TextIO) -> str:
    """Return the password from the chosen source; refuse an empty one."""
    if source == "arg":
        password = value or ""
    elif source == "stdin":
        password = stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("Password: ")
        if getpass.getpass("Confirm: ") != password:
            raise CloudVMError("Passwords do not match.")
    if not password:
        raise CloudVMError("The password is empty.")
    return password


def main(argv: Sequence[str] | None = None, stdin: TextIO | None = None) -> int:
    """Entry point for bin/gen-passwd-hash."""

    def run() -> None:
        parser = argparse.ArgumentParser(
            prog="gen-passwd-hash",
            description="Generate a SHA-512 password hash for cloud-init.",
            epilog="Example: echo 'secret' | gen-passwd-hash --stdin --raw",
        )
        group = parser.add_mutually_exclusive_group()
        group.add_argument(
            "--stdin", action="store_true", help="read the password from the first line of stdin"
        )
        group.add_argument(
            "--password",
            metavar="PW",
            help="take the password from the command line (visible in ps)",
        )
        parser.add_argument(
            "--raw", action="store_true", help="print only the hash, not a YAML line"
        )
        parser.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
        args = parser.parse_args(argv)
        if args.password is not None:
            source = "arg"
        elif args.stdin:
            source = "stdin"
        else:
            source = "interactive"
        password = read_password(source, args.password, stdin or sys.stdin)
        hashed = sha512_crypt(password)
        print(hashed if args.raw else f'passwd: "{hashed}"')

    return cli.run(run)
