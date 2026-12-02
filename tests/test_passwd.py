from __future__ import annotations

import io
import re

import pytest

from cloudvm import CloudVMError
from cloudvm.passwd import main, sha512_crypt

# Expected values were produced with `openssl passwd -6 -salt ...` and
# `mkpasswd -m sha-512 [-R rounds] -S ...`; two are also in Drepper's spec.
VECTORS = [
    (
        "Hello world!",
        "saltstring",
        5000,
        "$6$saltstring$svn8UoSVapNtMuq1ukKS4tPQd8iKwSMHWjl/O817G3uBnIFNjnQJuesI68u4OTL"
        "iBFdcbYEdFCoEOfaS35inz1",
    ),
    (
        "Hello world!",
        "saltstringsaltst",
        10000,
        "$6$rounds=10000$saltstringsaltst$OW1/O6BYHV6BcXZu8QVeXbDWra3Oeqh0sbHbbMCVNSnCM/"
        "UrjmM0Dp8vOuZeHBy/YTBmSK6H9qs/y3RnOaw5v.",
    ),
    (
        "a very much longer text to encrypt.  This one even stretches over morethan one line.",
        "toolongsaltstrin",
        5000,
        "$6$toolongsaltstrin$d83lI1f8Dmg5G54BIEUCk.d1wzcvMvHiDIygj5z1mZBp8sK1sb1wb5GVvQ7hgyX"
        "szzhH1BdryFoyDxA5CIFdb1",
    ),
    (
        "x" * 200,
        "abc",
        5000,
        "$6$abc$9bIqFS3gcEah7ONB5aYjFczb7Fkaut01.W86FsbxH3PnKOS.T6QNYs7qzjm/MziNMzBBXqOaoSN"
        "Uc4PtFnUj0.",
    ),
    (
        "pässwörd",
        "cloud",
        5000,
        "$6$cloud$wv0npKynk.bfe9be.xzCaN8caGpYfD5pklW8qn5lr3drExXojaMRi1nYs7efP3l364r9ZB6fQkA"
        "GFt/mnNt8q/",
    ),
]


@pytest.mark.parametrize(("password", "salt", "rounds", "expected"), VECTORS)
def test_matches_reference_implementations(
    password: str, salt: str, rounds: int, expected: str
) -> None:
    assert sha512_crypt(password, salt, rounds) == expected


def test_salt_longer_than_16_is_truncated() -> None:
    assert sha512_crypt("Hello world!", "saltstringsaltstringXX", 10000) == VECTORS[1][3]


def test_random_salt_has_glibc_format() -> None:
    hashed = sha512_crypt("secret")
    assert re.fullmatch(r"\$6\$[./0-9A-Za-z]{16}\$[./0-9A-Za-z]{86}", hashed)
    assert sha512_crypt("secret") != hashed


@pytest.mark.parametrize("salt", ["bad$salt", "", "spa ce"])
def test_invalid_salt_is_refused(salt: str) -> None:
    with pytest.raises(CloudVMError):
        sha512_crypt("secret", salt)


def test_stdin_raw_prints_only_the_hash(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--stdin", "--raw"], stdin=io.StringIO("secret\n")) == 0
    assert re.fullmatch(r"\$6\$\S+\n", capsys.readouterr().out)


def test_default_output_is_a_yaml_line(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--password", "secret"]) == 0
    assert capsys.readouterr().out.startswith('passwd: "$6$')


def test_password_without_value_is_a_usage_error() -> None:
    """--password as the last argument used to exit 1 without a message."""
    with pytest.raises(SystemExit) as exc:
        main(["--password"])
    assert exc.value.code == 2


def test_empty_stdin_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--stdin"], stdin=io.StringIO("")) == 1
    assert "empty" in capsys.readouterr().err


def test_interactive_passwords_must_match(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answers = iter(["first", "second"])
    monkeypatch.setattr("cloudvm.passwd.getpass.getpass", lambda _prompt: next(answers))
    assert main([]) == 1
    assert "do not match" in capsys.readouterr().err


def test_interactive_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("cloudvm.passwd.getpass.getpass", lambda _prompt: "secret")
    assert main(["--raw"]) == 0
    assert capsys.readouterr().out.startswith("$6$")
