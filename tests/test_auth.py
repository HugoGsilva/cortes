import base64

from app.main import _basic_ok, _same


def test_same_secret_matches_only_the_exact_value(monkeypatch):
    assert _same("abc", "abc")
    assert not _same("abc", "abcd")
    assert not _same("abc", "")


def test_basic_password_opens_the_gate(monkeypatch):
    monkeypatch.setenv("BASIC_USER", "cortes")
    monkeypatch.setenv("BASIC_PASSWORD", "uma-senha-bem-longa")
    good = base64.b64encode(b"cortes:uma-senha-bem-longa").decode()
    bad = base64.b64encode(b"cortes:outra-senha-bem-longa").decode()
    assert _basic_ok("Basic " + good)
    assert not _basic_ok("Basic " + bad)
    assert not _basic_ok("Bearer token")
