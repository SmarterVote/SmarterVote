"""One lazily built GCS client that is None, not an error, when unavailable."""

from __future__ import annotations

import pytest

from pipeline_client.backend import gcs_client


@pytest.fixture(autouse=True)
def _reset():
    gcs_client.reset_gcs_client()
    yield
    gcs_client.reset_gcs_client()


def test_missing_library_returns_none_rather_than_raising(monkeypatch):
    """Local mode runs without GCS; every call site branches on a falsy client."""
    import builtins

    real_import = builtins.__import__

    def _no_storage(name, *args, **kwargs):
        if name == "google.cloud":
            raise ImportError("no google-cloud-storage")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_storage)
    assert gcs_client.get_gcs_client() is None


def test_credential_failure_returns_none_rather_than_raising(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def _bad_creds(name, *args, **kwargs):
        if name == "google.cloud":
            raise RuntimeError("could not determine credentials")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _bad_creds)
    assert gcs_client.get_gcs_client() is None


def test_client_is_built_once(monkeypatch):
    built = {"n": 0}

    class _FakeClient:
        def __init__(self):
            built["n"] += 1

    class _FakeStorage:
        Client = _FakeClient

    monkeypatch.setattr(gcs_client, "_client", None)
    import sys
    import types

    fake = types.ModuleType("google.cloud")
    fake.storage = _FakeStorage  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "google.cloud", fake)

    first = gcs_client.get_gcs_client()
    second = gcs_client.get_gcs_client()
    assert first is second
    assert built["n"] == 1
