from __future__ import annotations

import sqlite3
import time
import zipfile

from betbot import hf_data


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
    assert hf_data.restore_if_configured("a", "b") == {"skipped": "disabled"}
    assert hf_data.start_backup_thread("a", "b") is None
    hf_data.request_backup()  # no-op
