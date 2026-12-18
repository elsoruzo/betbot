"""Back up the SQLite databases to a private Hugging Face Dataset.

Free cloud instances (Render, Hugging Face Spaces) have an ephemeral
filesystem, so the database files would be lost on every restart or rebuild.
When ``HF_DATA_REPO`` and ``HF_TOKEN`` are set, the app:

* restores the latest ``betbot-data.zip`` snapshot before opening SQLite
  (only for files that are missing or older than the snapshot);
* periodically snapshots both databases with ``sqlite3.Connection.backup``
  and uploads the zip to the dataset when its content changed;
* squashes the dataset history from time to time so old snapshots do not pile
  up in git/LFS storage.

All functions are safe no-ops when the dataset is not configured, so local
development and tests do not touch the network.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ZIP_NAME = "betbot-data.zip"
STORE_ARC = "store.db"
LEDGER_ARC = "ledger.db"
_ALLOWED = {STORE_ARC, LEDGER_ARC, "manifest.json"}
_TRUE = ("1", "true", "yes", "on")


def _prepare_hf_home() -> None:
    """Point huggingface_hub at a writable cache on read-only serverless systems."""
    # Keep hub logs/telemetry/progress bars quiet: request URLs and bars are
    # noisy in cloud logs and freezes cannot rely on an interactive terminal.
    for key, value in (("HF_HUB_DISABLE_TELEMETRY", "1"),
                       ("HF_HUB_DISABLE_PROGRESS_BARS", "1"),
                       ("HF_HUB_VERBOSITY", "error")):
        os.environ.setdefault(key, value)
    if os.getenv("HF_HOME"):
        return
    try:
        home_ok = os.access(Path.home(), os.W_OK)
    except OSError:
        home_ok = False
    if os.getenv("VERCEL") or not home_ok:
        base = os.path.join(tempfile.gettempdir(), "hf-home")
        os.environ["HF_HOME"] = base
        os.environ.setdefault("HF_HUB_CACHE", os.path.join(base, "hub"))


_prepare_hf_home()

_URL_RE = re.compile(r"https?://\S+")


def _safe_error(ex: BaseException) -> str:
    """Error summary for logs without URLs that may carry signed query strings."""
    return f"{type(ex).__name__}: {_URL_RE.sub('<url>', str(ex))[:200]}"


def _manifest_signature(manifest: dict | None) -> str:
    """Stable content hash of a snapshot manifest (empty when unavailable)."""
    if not isinstance(manifest, dict):
        return ""
    payload = manifest.get("digests") or manifest.get("files") or {}
    return json.dumps(payload, sort_keys=True) if payload else ""


def _repo() -> str:
    return (os.getenv("HF_DATA_REPO") or "").strip()


def _token() -> str:
    return (os.getenv("HF_TOKEN") or "").strip()


def _enabled() -> bool:
    return bool(_repo() and _token())


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in _TRUE


def _float_env(name: str, default: float, minimum: float = 0.0) -> float:
    try:
        return max(minimum, float(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _sync_enabled() -> bool:
    """Upload inside the request on serverless hosts (Vercel freezes threads)."""
    return _bool_env("HF_SYNC_BACKUP", bool((os.getenv("VERCEL") or "").strip()))


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _sqlite_backup(src: str, dst: str) -> bool:
    """Consistent copy of a live SQLite database (includes WAL contents)."""
    if not src or not os.path.exists(src):
        return False
    source = sqlite3.connect(src, timeout=30)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()
    return True


def build_snapshot(store_path: str, db_path: str,
                   created_at: float | None = None) -> tuple[bytes, dict]:
    """Return ``(zip_bytes, manifest)`` with both SQLite databases.

    Files are copied via SQLite's online backup API, so WAL contents are
    included and concurrent writers are safe.  Missing files are skipped.
    """
    created_at = time.time() if created_at is None else float(created_at)
    files: dict[str, str] = {}
    digests: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="betbot-snap-") as tmp:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for arc, src in ((STORE_ARC, store_path), (LEDGER_ARC, db_path)):
                dst = os.path.join(tmp, arc)
                if _sqlite_backup(src, dst):
                    files[arc] = os.path.basename(src)
                    digests[arc] = hashlib.sha256(Path(dst).read_bytes()).hexdigest()
                    zf.write(dst, arc)
            manifest = {"version": 1, "created_at": created_at,
                        "files": files, "digests": digests}
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        return buf.getvalue(), manifest


def restore_from_zip_bytes(data: bytes, store_path: str, db_path: str) -> dict:
    """Extract a snapshot over the configured paths.

    A local file newer than the snapshot's ``created_at`` is kept, so a
    container restart never rolls back writes that happened after the last
    successful upload.
    """
    result: dict = {"manifest": {}, "restored": {}}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        if "manifest.json" in names:
            try:
                result["manifest"] = json.loads(zf.read("manifest.json").decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                result["manifest"] = {}
        created = 0.0
        try:
            created = float(result["manifest"].get("created_at") or 0.0)
        except (TypeError, ValueError, AttributeError):
            pass

        for arc, target in ((STORE_ARC, store_path), (LEDGER_ARC, db_path)):
            if arc not in names or arc not in _ALLOWED:
                continue
            dest = Path(target)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() and dest.stat().st_size > 0 and created and dest.stat().st_mtime > created:
                result["restored"][arc] = "kept-local"
                continue
            payload = zf.read(arc)
            tmp = dest.with_name(dest.name + ".restore.tmp")
            tmp.write_bytes(payload)
            for suffix in ("-wal", "-shm"):
                side = Path(str(dest) + suffix)
                if side.exists():
                    side.unlink()
            os.replace(tmp, dest)
            result["restored"][arc] = len(payload)
    return result


def restore_if_configured(store_path: str, db_path: str) -> dict:
    """Download and apply the latest dataset snapshot when configured."""
    if not _enabled() or not _bool_env("HF_RESTORE", True):
        return {"skipped": "disabled"}
    try:
        from huggingface_hub import hf_hub_download
        from huggingface_hub.errors import EntryNotFoundError

        import logging as _logging
        for _name in ("httpx", "httpcore", "httpx2", "httpcore2"):
            _lg = _logging.getLogger(_name)
            _lg.setLevel(_logging.WARNING)
            _lg.propagate = False
            _lg.disabled = True
        try:
            path = hf_hub_download(repo_id=_repo(), filename=ZIP_NAME,
                                   repo_type="dataset", token=_token())
        except EntryNotFoundError:
            print(f"[hf_data] no snapshot in {_repo()} yet (first run)", flush=True)
            return {"empty": True}
        data = Path(path).read_bytes()
        result = restore_from_zip_bytes(data, store_path, db_path)
        restored = result.get("restored", {})
        manifest = result.get("manifest") or {}
        print(f"[hf_data] restore from {_repo()}: {restored} "
              f"(snapshot created_at={manifest.get('created_at')})", flush=True)
        return result
    except Exception as ex:  # noqa: BLE001 - startup must survive a missing backup
        print(f"[hf_data] restore FAILED ({_safe_error(ex)[:200]})", flush=True)
        return {"error": _safe_error(ex)}


class BackupWorker:
    """Background uploader: snapshots on change and squashes old commits."""

    def __init__(self, store_path: str, db_path: str,
                 seed_manifest: dict | None = None):
        self.store_path = store_path
        self.db_path = db_path
        self.interval = _float_env("HF_BACKUP_INTERVAL", 60.0, minimum=10.0)
        self.squash_every = _int_env("HF_SQUASH_EVERY", 24, minimum=1)
        self.squash_seconds = _float_env("HF_SQUASH_SECONDS", 86400.0, minimum=60.0)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        # A fresh serverless instance starts from the snapshot it just
        # restored; seeding avoids re-uploading identical contents on the
        # first request unless SQLite actually changed.
        self._last_hash = _manifest_signature(seed_manifest)
        self._last_upload = 0.0
        self._uploads_since_squash = 0
        self._last_squash = time.time()
        self._thread: threading.Thread | None = None

    def start(self) -> "BackupWorker":
        self._thread = threading.Thread(target=self._run, name="hf-data-backup", daemon=True)
        self._thread.start()
        print(f"[hf_data] backup worker started: repo={_repo()} "
              f"interval={self.interval:.0f}s", flush=True)
        return self

    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def trigger(self) -> None:
        self._wake.set()

    def flush(self) -> bool:
        """Upload immediately when the database contents changed (synchronous)."""
        if not _enabled():
            return False
        try:
            return self._upload(ignore_min_interval=True)
        except Exception as ex:  # noqa: BLE001 - a backup failure must not break the request
            print(f"[hf_data] sync backup failed: {_safe_error(ex)[:250]}", flush=True)
            return False

    def stop(self) -> None:
        if not _sync_enabled():
            try:
                self._upload(ignore_min_interval=True)
            except Exception as ex:  # noqa: BLE001
                print(f"[hf_data] final backup failed: {_safe_error(ex)}", flush=True)
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=15)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._upload()
            except Exception as ex:  # noqa: BLE001
                print(f"[hf_data] backup failed: {_safe_error(ex)[:250]}", flush=True)
            self._wake.wait(self.interval)
            self._wake.clear()

    def _upload(self, ignore_min_interval: bool = False) -> bool:
        if not _enabled():
            return False
        with self._lock:
            if not ignore_min_interval and self._last_upload and time.time() - self._last_upload < 5.0:
                return False
            data, manifest = build_snapshot(self.store_path, self.db_path)
            if not manifest.get("files"):
                return False
            # Hash database contents from the manifest, not the zip bytes:
            # each snapshot has a fresh created_at/zlib timestamp.
            signature = _manifest_signature(manifest)
            if signature == self._last_hash:
                return False
            from huggingface_hub import HfApi

            api = HfApi(token=_token())
            api.upload_file(
                path_or_fileobj=data,
                path_in_repo=ZIP_NAME,
                repo_id=_repo(),
                repo_type="dataset",
                commit_message=f"Auto-backup {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} UTC",
            )
            self._last_hash = signature
            self._last_upload = time.time()
            self._uploads_since_squash += 1
            digest = hashlib.sha256(data).hexdigest()
            print(f"[hf_data] backup uploaded ({len(data)} bytes, sha256={digest[:12]})", flush=True)
            now = time.time()
            if (self._uploads_since_squash >= self.squash_every
                    or (self._uploads_since_squash > 0 and now - self._last_squash >= self.squash_seconds)):
                self._squash(api)
            return True

    def _squash(self, api) -> None:
        squash = getattr(api, "super_squash_history", None)
        if not callable(squash):
            return
        try:
            squash(repo_id=_repo(), repo_type="dataset",
                   commit_message="Squash automatic database backups")
            self._uploads_since_squash = 0
            self._last_squash = time.time()
            print("[hf_data] dataset history squashed", flush=True)
        except Exception as ex:  # noqa: BLE001 - squashing is optional housekeeping
            print(f"[hf_data] squash skipped: {_safe_error(ex)}", flush=True)


_WORKER: BackupWorker | None = None
_WORKER_LOCK = threading.Lock()


def start_backup_thread(store_path: str, db_path: str,
                        seed_manifest: dict | None = None) -> BackupWorker | None:
    global _WORKER
    if not _enabled():
        return None
    with _WORKER_LOCK:
        if _WORKER is not None and (_WORKER.is_alive() or _sync_enabled()):
            return _WORKER
        worker = BackupWorker(store_path, db_path, seed_manifest=seed_manifest)
        if not _sync_enabled():
            worker.start()
        else:
            print(f"[hf_data] synchronous backups enabled: repo={_repo()}", flush=True)
        _WORKER = worker
        return _WORKER


def request_backup() -> None:
    """Snapshot soon (synchronous on serverless hosts; no-op when disabled)."""
    worker = _WORKER
    if worker is None:
        return
    if _sync_enabled():
        worker.flush()
    else:
        worker.trigger()


def stop_backup_thread(worker: BackupWorker | None = None) -> None:
    global _WORKER
    target = worker or _WORKER
    if target is not None:
        target.stop()
    with _WORKER_LOCK:
        if _WORKER is target:
            _WORKER = None
