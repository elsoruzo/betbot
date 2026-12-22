from __future__ import annotations

import base64
import io
import sqlite3
import time
import zipfile

import pytest

from betbot import hf_data


@pytest.fixture(autouse=True)
def _clean_storage_env(monkeypatch):
    """Keep developer machine credentials out of the storage tests."""
    for key in ("GITHUB_DATA_REPO", "GITHUB_DATA_TOKEN", "VERCEL"):
        monkeypatch.delenv(key, raising=False)


def _make_db(path, table, value):
    db = sqlite3.connect(path)
    db.execute(f"CREATE TABLE IF NOT EXISTS {table}(v TEXT)")
    db.execute(f"DELETE FROM {table}")
    db.execute(f"INSERT INTO {table} VALUES(?)", (value,))
    db.commit()
    db.close()


def _read_value(path, table):
    db = sqlite3.connect(path)
    try:
        return db.execute(f"SELECT v FROM {table}").fetchone()[0]
    finally:
        db.close()


def test_snapshot_and_restore_roundtrip(tmp_path):
    store = tmp_path / "events.db"
    ledger = tmp_path / "ledger.db"
    _make_db(store, "events", "sample")
    _make_db(ledger, "bets", "bet-1")

    created = time.time() - 10
    data, manifest = hf_data.build_snapshot(str(store), str(ledger), created_at=created)
    assert set(manifest["files"]) == {"store.db", "ledger.db"}
    with zipfile.ZipFile(__import__("io").BytesIO(data)) as zf:
        assert set(zf.namelist()) == {"store.db", "ledger.db", "manifest.json"}

    store.unlink()
    ledger.unlink()
    result = hf_data.restore_from_zip_bytes(data, str(store), str(ledger))
    assert result["restored"]["store.db"] > 0
    assert result["restored"]["ledger.db"] > 0
    assert _read_value(store, "events") == "sample"
    assert _read_value(ledger, "bets") == "bet-1"


def test_restore_keeps_newer_local_file(tmp_path):
    store = tmp_path / "events.db"
    ledger = tmp_path / "ledger.db"
    _make_db(store, "events", "old")
    _make_db(ledger, "bets", "old")
    data, _ = hf_data.build_snapshot(str(store), str(ledger), created_at=time.time() - 30)

    # local store becomes newer than the snapshot; ledger stays older/missing
    time.sleep(0.01)
    _make_db(tmp_path / "events-new.db", "events", "new")
    store.unlink()
    (tmp_path / "events-new.db").replace(store)
    ledger.unlink()

    result = hf_data.restore_from_zip_bytes(data, str(store), str(ledger))
    assert result["restored"]["store.db"] == "kept-local"
    assert _read_value(store, "events") == "new"
    assert _read_value(ledger, "bets") == "old"


def test_snapshot_skips_missing_database(tmp_path):
    store = tmp_path / "events.db"
    _make_db(store, "events", "only")
    data, manifest = hf_data.build_snapshot(str(store), str(tmp_path / "missing.db"))
    assert set(manifest["files"]) == {"store.db"}
    assert len(data) > 0


def test_snapshot_digests_are_stable_across_created_at(tmp_path):
    store = tmp_path / "events.db"
    ledger = tmp_path / "ledger.db"
    _make_db(store, "events", "same")
    _make_db(ledger, "bets", "same")
    _, m1 = hf_data.build_snapshot(str(store), str(ledger), created_at=100.0)
    _, m2 = hf_data.build_snapshot(str(store), str(ledger), created_at=200.0)
    assert m1["digests"] == m2["digests"]
    assert len(m1["digests"]) == 2


def test_backup_upload_deduplicates_unchanged_content(tmp_path, monkeypatch):
    store = tmp_path / "events.db"
    ledger = tmp_path / "ledger.db"
    _make_db(store, "events", "v1")
    _make_db(ledger, "bets", "v1")
    monkeypatch.setenv("HF_DATA_REPO", "user/data")
    monkeypatch.setenv("HF_TOKEN", "test-token")
    uploads = []

    class FakeApi:
        def __init__(self, token=None):
            pass

        def upload_file(self, **kwargs):
            uploads.append(kwargs)

        def super_squash_history(self, **kwargs):
            pass

    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "HfApi", FakeApi)
    worker = hf_data.BackupWorker(str(store), str(ledger))
    assert worker._upload(ignore_min_interval=True) is True
    assert worker._upload(ignore_min_interval=True) is False
    assert len(uploads) == 1

    _make_db(store, "events", "v2")
    assert worker._upload(ignore_min_interval=True) is True
    assert len(uploads) == 2


def test_sync_backup_uploads_inside_request(tmp_path, monkeypatch):
    store = tmp_path / "events.db"
    ledger = tmp_path / "ledger.db"
    _make_db(store, "events", "v1")
    _make_db(ledger, "bets", "v1")
    monkeypatch.setenv("HF_DATA_REPO", "user/data")
    monkeypatch.setenv("HF_TOKEN", "test-token")
    monkeypatch.setenv("HF_SYNC_BACKUP", "1")
    uploads = []

    class FakeApi:
        def __init__(self, token=None):
            pass

        def upload_file(self, **kwargs):
            uploads.append(kwargs)

        def super_squash_history(self, **kwargs):
            pass

    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "HfApi", FakeApi)
    worker = hf_data.start_backup_thread(str(store), str(ledger))
    assert worker is not None
    assert not worker.is_alive()
    try:
        hf_data.request_backup()
        assert len(uploads) == 1
        hf_data.request_backup()
        assert len(uploads) == 1
        _make_db(store, "events", "v2")
        hf_data.request_backup()
        assert len(uploads) == 2
        hf_data.stop_backup_thread(worker)
        assert len(uploads) == 2
    finally:
        hf_data.stop_backup_thread(worker)


def test_worker_seeded_from_manifest_skips_identical_upload(tmp_path, monkeypatch):
    store = tmp_path / "events.db"
    ledger = tmp_path / "ledger.db"
    _make_db(store, "events", "same")
    _make_db(ledger, "bets", "same")
    data, manifest = hf_data.build_snapshot(str(store), str(ledger), created_at=time.time() - 10)
    restored_store = tmp_path / "restored-events.db"
    restored_ledger = tmp_path / "restored-ledger.db"
    hf_data.restore_from_zip_bytes(data, str(restored_store), str(restored_ledger))
    monkeypatch.setenv("HF_DATA_REPO", "user/data")
    monkeypatch.setenv("HF_TOKEN", "test-token")
    uploads = []

    class FakeApi:
        def __init__(self, token=None):
            pass

        def upload_file(self, **kwargs):
            uploads.append(kwargs)

    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "HfApi", FakeApi)
    worker = hf_data.BackupWorker(str(restored_store), str(restored_ledger),
                                  seed_manifest=manifest)
    assert worker._upload(ignore_min_interval=True) is False
    assert uploads == []
    _make_db(restored_store, "events", "changed")
    assert worker._upload(ignore_min_interval=True) is True
    assert len(uploads) == 1


def test_safe_error_hides_urls():
    text = hf_data._safe_error(RuntimeError("failed at https://example.test/path?token=secret more"))
    assert "example.test" not in text and "secret" not in text
    assert text.startswith("RuntimeError:")


def test_disabled_without_env(monkeypatch):
    monkeypatch.delenv("HF_DATA_REPO", raising=False)
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_DATA_REPO", raising=False)
    monkeypatch.delenv("GITHUB_DATA_TOKEN", raising=False)
    assert hf_data.restore_if_configured("a", "b") == {"skipped": "disabled"}
    assert hf_data.start_backup_thread("a", "b") is None
    hf_data.request_backup()  # no-op


def _sync_env(monkeypatch):
    monkeypatch.setenv("HF_DATA_REPO", "user/data")
    monkeypatch.setenv("HF_TOKEN", "test-token")
    monkeypatch.setenv("HF_SYNC_BACKUP", "1")
    hf_data._reset_sync_state()


def _open_wal_db(path, table, value):
    import threading

    con = sqlite3.connect(path, check_same_thread=False)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute(f"CREATE TABLE IF NOT EXISTS {table}(v TEXT)")
    con.execute(f"INSERT INTO {table} VALUES(?)", (value,))
    con.commit()
    return con, threading.RLock()


def test_sync_applies_newer_remote_snapshot_to_open_connections(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _sync_env(monkeypatch)
    store_conn, store_lock = _open_wal_db(tmp_path / "live-store.db", "events", "old")
    ledger_conn, ledger_lock = _open_wal_db(tmp_path / "live-ledger.db", "bets", "old")
    store = SimpleNamespace(db=store_conn, lock=store_lock)
    ledger = SimpleNamespace(db=ledger_conn, lock=ledger_lock)

    _make_db(tmp_path / "remote-store.db", "events", "remote-event")
    _make_db(tmp_path / "remote-ledger.db", "bets", "remote-bet")
    data, _ = hf_data.build_snapshot(str(tmp_path / "remote-store.db"),
                                     str(tmp_path / "remote-ledger.db"))
    zip_path = tmp_path / "snapshot.zip"
    zip_path.write_bytes(data)
    downloads = []
    monkeypatch.setattr(hf_data, "_remote_revision", lambda: "a" * 40)
    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "hf_hub_download",
                        lambda **kw: (downloads.append(kw), str(zip_path))[1])

    result = hf_data.sync_if_configured(store, ledger, force=True)
    assert result["revision"] == "a" * 40
    assert result["applied"][hf_data.STORE_ARC] > 0
    assert result["applied"][hf_data.LEDGER_ARC] > 0
    assert store_conn.execute("SELECT v FROM events").fetchall() == [("remote-event",)]
    assert ledger_conn.execute("SELECT v FROM bets").fetchall() == [("remote-bet",)]
    # The open connections stay writable after the in-place restore.
    ledger_conn.execute("INSERT INTO bets VALUES('local-after-sync')")
    ledger_conn.commit()
    assert [r[0] for r in ledger_conn.execute("SELECT v FROM bets ORDER BY rowid")] == [
        "remote-bet", "local-after-sync"]
    # Same remote revision: no second download.
    assert hf_data.sync_if_configured(store, ledger, force=True) == {"unchanged": True}
    assert len(downloads) == 1
    ledger_conn.close()
    store_conn.close()


def test_sync_skips_archives_with_unchanged_digest(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _sync_env(monkeypatch)
    remote_store = tmp_path / "remote-store.db"
    remote_ledger = tmp_path / "remote-ledger.db"
    _make_db(remote_store, "events", "remote-event")
    _make_db(remote_ledger, "bets", "remote-bet-1")
    data1, _ = hf_data.build_snapshot(str(remote_store), str(remote_ledger))
    first = tmp_path / "first.zip"
    first.write_bytes(data1)

    store_conn, store_lock = _open_wal_db(tmp_path / "live-store.db", "events", "old")
    ledger_conn, ledger_lock = _open_wal_db(tmp_path / "live-ledger.db", "bets", "old")
    store = SimpleNamespace(db=store_conn, lock=store_lock)
    ledger = SimpleNamespace(db=ledger_conn, lock=ledger_lock)

    revisions = iter(["1" * 40, "2" * 40])
    zip_path = {"current": first}
    monkeypatch.setattr(hf_data, "_remote_revision", lambda: next(revisions))
    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "hf_hub_download",
                        lambda **kw: str(zip_path["current"]))
    assert hf_data.sync_if_configured(store, ledger, force=True)["revision"] == "1" * 40

    # Local store diverges (e.g. another local write); only the ledger changes remotely.
    store_conn.execute("INSERT INTO events VALUES('local-only')")
    store_conn.commit()
    _make_db(remote_ledger, "bets", "remote-bet-2")
    data2, _ = hf_data.build_snapshot(str(remote_store), str(remote_ledger))
    second = tmp_path / "second.zip"
    second.write_bytes(data2)
    zip_path["current"] = second

    result = hf_data.sync_if_configured(store, ledger, force=True)
    assert result["revision"] == "2" * 40
    assert result["applied"][hf_data.STORE_ARC] == "unchanged"
    assert result["applied"][hf_data.LEDGER_ARC] > 0
    assert [r[0] for r in store_conn.execute("SELECT v FROM events ORDER BY rowid")] == [
        "remote-event", "local-only"]
    assert ledger_conn.execute("SELECT v FROM bets").fetchall() == [("remote-bet-2",)]
    ledger_conn.close()
    store_conn.close()


def test_sync_checks_are_throttled(monkeypatch):
    _sync_env(monkeypatch)
    calls = []
    monkeypatch.setattr(hf_data, "_remote_revision", lambda: calls.append(1) or "")
    assert hf_data.sync_if_configured(None, None) == {"unchanged": True}
    assert hf_data.sync_if_configured(None, None) == {"skipped": "recent"}
    assert len(calls) == 1


def test_sync_check_error_is_safe(monkeypatch):
    _sync_env(monkeypatch)

    def boom():
        raise RuntimeError("failed at https://example.test/path?token=secret")

    monkeypatch.setattr(hf_data, "_remote_revision", boom)
    result = hf_data.sync_if_configured(None, None, force=True)
    assert result["error"].startswith("RuntimeError:")
    assert "secret" not in result["error"]
    assert hf_data._LAST_REMOTE_SHA is None


def test_sync_never_overwrites_unuploaded_local_changes(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _sync_env(monkeypatch)
    store = tmp_path / "events.db"
    ledger = tmp_path / "ledger.db"
    _make_db(store, "events", "v1")
    _make_db(ledger, "bets", "v1")
    state = {"fail": True, "uploads": 0}
    imports = []

    class FakeApi:
        def __init__(self, token=None):
            pass

        def upload_file(self, **kwargs):
            if state["fail"]:
                raise RuntimeError("offline")
            state["uploads"] += 1
            return SimpleNamespace(oid="c" * 40, commit_url="u", commit_message="m",
                                   commit_description="", pr_url=None, pr_revision=None,
                                   pr_num=None, oid_before=None)

        def super_squash_history(self, **kwargs):
            pass

    import huggingface_hub
    monkeypatch.setattr(huggingface_hub, "HfApi", FakeApi)
    check = lambda: imports.append(1)  # noqa: E731
    monkeypatch.setattr(hf_data, "_remote_revision", check)
    worker = hf_data.start_backup_thread(str(store), str(ledger))
    try:
        _make_db(store, "events", "local-edit")
        hf_data.request_backup()
        assert worker.dirty is True
        assert state["uploads"] == 0
        assert hf_data.sync_if_configured(None, None, force=True) == {
            "deferred": "local changes not uploaded"}
        assert imports == []  # remote state was not even consulted
        state["fail"] = False
        result = hf_data.sync_if_configured(None, None, force=True)
        assert result["uploaded"] is True
        assert state["uploads"] == 1
        assert worker.dirty is False
        assert hf_data._LAST_REMOTE_SHA == "c" * 40
        assert _read_value(store, "events") == "local-edit"
        assert imports == []
    finally:
        hf_data.stop_backup_thread(worker)


class _FakeGitHub:
    """In-memory stand-in for the GitHub Contents API calls used by hf_data."""

    def __init__(self):
        self.content: bytes | None = None
        self.blob_sha = ""
        self.branch_sha = "a" * 40
        self.revision = 0
        self.calls: list[tuple[str, str]] = []
        self.puts = 0

    def publish(self, store_path, ledger_path):
        data, _ = hf_data.build_snapshot(str(store_path), str(ledger_path))
        self.content = data
        self.blob_sha = f"blob{len(data)}"
        self.revision += 1
        self.branch_sha = f"{self.revision + 100:040x}"

    def __call__(self, method, path, *, body=None, headers=None, raw=False, timeout=30.0):
        self.calls.append((method, path))
        if method == "GET" and path.endswith("/commits/main"):
            if self.content is None:
                raise RuntimeError("GitHub API HTTP 409 on GET /commits/main: empty")
            return {"sha": self.branch_sha}
        if method == "GET" and "/contents/betbot-data.zip" in path:
            if self.content is None:
                raise RuntimeError("GitHub API HTTP 404 on GET /contents/betbot-data.zip")
            if raw:
                return self.content
            return {"sha": self.blob_sha}
        if method == "PUT" and "/contents/betbot-data.zip" in path:
            if self.content is not None and body.get("sha") != self.blob_sha:
                raise RuntimeError("GitHub API HTTP 409 on PUT /contents/betbot-data.zip: conflict")
            self.content = base64.b64decode(body["content"])
            self.puts += 1
            self.blob_sha = f"blob-{self.puts}"
            self.revision += 1
            self.branch_sha = f"{self.revision + 100:040x}"
            return {"commit": {"sha": self.branch_sha}}
        raise AssertionError(f"unexpected GitHub call: {method} {path}")


def test_github_backend_restore_upload_and_sync(tmp_path, monkeypatch):
    from types import SimpleNamespace

    _sync_env(monkeypatch)
    monkeypatch.setenv("HF_DATA_REPO", "user/hf-fallback")
    monkeypatch.setenv("HF_TOKEN", "hf-token")
    monkeypatch.setenv("GITHUB_DATA_REPO", "user/betbot-data")
    monkeypatch.setenv("GITHUB_DATA_TOKEN", "ghp-test")
    fake = _FakeGitHub()
    monkeypatch.setattr(hf_data, "_gh_request", fake)
    hf_data._reset_sync_state()

    remote_store = tmp_path / "remote-store.db"
    remote_ledger = tmp_path / "remote-ledger.db"
    _make_db(remote_store, "events", "remote-v1")
    _make_db(remote_ledger, "bets", "bet-v1")
    fake.publish(remote_store, remote_ledger)
    assert hf_data._backend_name() == "github:user/betbot-data"

    store = tmp_path / "events.db"
    ledger = tmp_path / "ledger.db"
    restored = hf_data.restore_if_configured(str(store), str(ledger))
    assert restored["restored"] == {
        hf_data.STORE_ARC: len(zipfile.ZipFile(io.BytesIO(fake.content)).read(hf_data.STORE_ARC)),
        hf_data.LEDGER_ARC: len(zipfile.ZipFile(io.BytesIO(fake.content)).read(hf_data.LEDGER_ARC)),
    }
    assert _read_value(store, "events") == "remote-v1"
    assert _read_value(ledger, "bets") == "bet-v1"
    assert hf_data._LAST_REMOTE_SHA == fake.branch_sha

    worker = hf_data.start_backup_thread(str(store), str(ledger),
                                         seed_manifest=restored["manifest"])
    assert worker is not None and not worker.is_alive()
    try:
        # Seeded worker does not re-upload the snapshot it just restored.
        hf_data.request_backup()
        assert fake.puts == 0

        _make_db(store, "events", "local-v2")
        hf_data.request_backup()
        assert fake.puts == 1
        assert worker.dirty is False
        assert hf_data._LAST_REMOTE_SHA == fake.branch_sha
        uploaded = io.BytesIO(fake.content)
        with zipfile.ZipFile(uploaded) as zf:
            with __import__("tempfile").TemporaryDirectory() as td:
                zf.extract(hf_data.STORE_ARC, td)
                assert _read_value(f"{td}/{hf_data.STORE_ARC}", "events") == "local-v2"

        # A second serverless instance (stale revision, old manifest) pulls
        # the commit uploaded above and only replaces the changed archive.
        hf_data._LAST_REMOTE_SHA = "e" * 40
        hf_data._LAST_REMOTE_MANIFEST = restored["manifest"]
        hf_data._LAST_CHECK = 0.0
        live_store, store_lock = _open_wal_db(tmp_path / "live-store.db", "events", "stale")
        live_ledger, ledger_lock = _open_wal_db(tmp_path / "live-ledger.db", "bets", "stale")
        store_obj = SimpleNamespace(db=live_store, lock=store_lock)
        ledger_obj = SimpleNamespace(db=live_ledger, lock=ledger_lock)
        synced = hf_data.sync_if_configured(store_obj, ledger_obj, force=True)
        assert synced["revision"] == fake.branch_sha
        assert synced["applied"][hf_data.STORE_ARC] > 0
        assert synced["applied"][hf_data.LEDGER_ARC] == "unchanged"
        assert live_store.execute("SELECT v FROM events").fetchall() == [("local-v2",)]
        # The ledger archive digest did not change, so it was not replaced.
        assert live_ledger.execute("SELECT v FROM bets").fetchall() == [("stale",)]
        live_store.close()
        live_ledger.close()
    finally:
        hf_data.stop_backup_thread(worker)


def test_github_upload_retries_after_sha_conflict(monkeypatch):
    monkeypatch.setenv("GITHUB_DATA_REPO", "user/betbot-data")
    monkeypatch.setenv("GITHUB_DATA_TOKEN", "ghp-test")
    monkeypatch.setattr(hf_data.time, "sleep", lambda _seconds: None)
    calls = []
    state = {"gets": 0, "puts": 0, "puts_with_fresh_sha": 0}

    def fake_request(method, path, *, body=None, headers=None, raw=False, timeout=30.0):
        calls.append((method, path, (body or {}).get("sha")))
        if method == "GET":
            state["gets"] += 1
            # The first GET sees a stale blob SHA; the retry sees the fresh one.
            return {"sha": "old-blob" if state["gets"] == 1 else "fresh-blob"}
        if method == "PUT":
            state["puts"] += 1
            if state["puts"] == 1:
                raise RuntimeError("GitHub API HTTP 409 on PUT: conflict")
            assert body["sha"] == "fresh-blob"
            assert base64.b64decode(body["content"]) == b"payload"
            state["puts_with_fresh_sha"] += 1
            return {"commit": {"sha": "f" * 40}}
        raise AssertionError(method)

    monkeypatch.setattr(hf_data, "_gh_request", fake_request)
    sha = hf_data._gh_upload(b"payload", "test backup")
    assert sha == "f" * 40
    assert [c[0] for c in calls] == ["GET", "PUT", "GET", "PUT"]
    assert state["puts_with_fresh_sha"] == 1


def test_github_revision_empty_repository(monkeypatch):
    monkeypatch.setenv("GITHUB_DATA_REPO", "user/betbot-data")
    monkeypatch.setenv("GITHUB_DATA_TOKEN", "ghp-test")

    def empty(method, path, **kwargs):
        raise RuntimeError("GitHub API HTTP 409 on GET /repos/user/betbot-data/commits/main: empty")

    monkeypatch.setattr(hf_data, "_gh_request", empty)
    assert hf_data._gh_revision() == ""

    def missing(method, path, **kwargs):
        raise RuntimeError("GitHub API HTTP 404 on GET /repos/user/betbot-data/commits/main")

    monkeypatch.setattr(hf_data, "_gh_request", missing)
    assert hf_data._gh_revision() == ""
