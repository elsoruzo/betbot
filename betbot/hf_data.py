"""Back up the SQLite databases to a private remote repository.

Free cloud instances (Vercel, Render, Hugging Face Spaces) have an ephemeral
filesystem, so the database files would be lost on every restart or rebuild.
Two storage backends are supported:

* **Private GitHub repository** (preferred): when ``GITHUB_DATA_REPO`` and
  ``GITHUB_DATA_TOKEN`` are set, snapshots are read and written through the
  GitHub Contents API. Commits take about a second, unlike Hugging Face
  dataset commits which are throttled to roughly one per 30 seconds after a
  short burst.
* **Private Hugging Face Dataset** (fallback): ``HF_DATA_REPO`` + ``HF_TOKEN``
  with the ``betbot-data.zip`` file and periodic history squashing.

With either backend configured the app:

* restores the latest ``betbot-data.zip`` snapshot before opening SQLite
  (only for files that are missing or older than the snapshot);
* snapshots both databases with ``sqlite3.Connection.backup`` and uploads the
  zip when its content changed (synchronously inside the request on
  serverless hosts);
* pulls a newer snapshot written by another serverless instance before each
  API request when its commit changed.

All functions are safe no-ops when no backend is configured, so local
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
_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
_SNAPSHOT_COMMIT_RE = re.compile(r"snapshots[/\\]([0-9a-f]{40})[/\\]")

# Remote snapshot this process is known to match. Serverless hosts can run
# several instances at once; each one checks this revision before serving an
# API request and pulls a newer snapshot written by another instance.
_SYNC_LOCK = threading.Lock()
_LAST_REMOTE_SHA: str | None = None
_LAST_REMOTE_MANIFEST: dict | None = None
_LAST_CHECK = 0.0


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


def _gh_repo() -> str:
    return (os.getenv("GITHUB_DATA_REPO") or "").strip().strip("/")


def _gh_token() -> str:
    return (os.getenv("GITHUB_DATA_TOKEN") or "").strip()


def _gh_enabled() -> bool:
    return bool(_gh_repo() and _gh_token())


def _enabled() -> bool:
    return _gh_enabled() or bool(_repo() and _token())


def _backend_name() -> str:
    if _gh_enabled():
        return f"github:{_gh_repo()}"
    return f"hf:{_repo()}"


GITHUB_API = "https://api.github.com"


def _gh_request(method: str, path: str, *, body: dict | None = None,
                headers: dict | None = None, raw: bool = False,
                timeout: float = 30.0):
    """Call the GitHub REST API; ``path`` is relative to api.github.com.

    The token travels only in the Authorization header and is never included
    in exceptions or logs.
    """
    import httpx

    merged = {
        "Authorization": f"Bearer {_gh_token()}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "betbot-sync",
    }
    if headers:
        merged.update(headers)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.request(method, GITHUB_API + path, json=body, headers=merged)
    except httpx.HTTPError as ex:
        raise RuntimeError(f"GitHub request failed: {type(ex).__name__}") from None
    if resp.status_code >= 400:
        detail = ""
        try:
            payload = resp.json()
            if isinstance(payload, dict):
                detail = str(payload.get("message") or "")[:140]
        except ValueError:
            pass
        raise RuntimeError(
            f"GitHub API HTTP {resp.status_code} on {method} {path.split('?')[0]}: {detail}".strip())
    if raw:
        return resp.content
    return resp.json() if resp.content else {}


def _gh_revision() -> str:
    """Current commit SHA of the snapshot repository's default branch."""
    try:
        data = _gh_request("GET", f"/repos/{_gh_repo()}/commits/main", timeout=15)
    except RuntimeError as ex:
        # 409: empty repository, 404: branch does not exist yet.
        if "HTTP 409" in str(ex) or "HTTP 404" in str(ex):
            return ""
        raise
    return str((data or {}).get("sha") or "")


def _gh_download(revision: str | None = None) -> bytes:
    ref = revision or "main"
    return _gh_request(
        "GET",
        f"/repos/{_gh_repo()}/contents/{ZIP_NAME}?ref={ref}",
        headers={"Accept": "application/vnd.github.raw+json"},
        raw=True,
        timeout=30,
    )


def _gh_upload(data: bytes, message: str) -> str:
    """Create or update the snapshot file; returns the new commit SHA.

    The Contents API needs the current blob SHA for updates. When two
    instances race, GitHub answers 409/422 and we refresh the SHA and retry.
    """
    import base64

    path = f"/repos/{_gh_repo()}/contents/{ZIP_NAME}"
    encoded = base64.b64encode(data).decode("ascii")
    last_ex: RuntimeError | None = None
    for attempt in range(3):
        file_sha = ""
        try:
            current = _gh_request("GET", path + "?ref=main", timeout=20)
            if isinstance(current, dict):
                file_sha = str(current.get("sha") or "")
        except RuntimeError as ex:
            if "HTTP 404" not in str(ex):
                raise
        payload: dict = {"message": message, "content": encoded, "branch": "main"}
        if file_sha:
            payload["sha"] = file_sha
        try:
            result = _gh_request("PUT", path, body=payload, timeout=45)
            return str(((result or {}).get("commit") or {}).get("sha") or "")
        except RuntimeError as ex:
            last_ex = ex
            if "HTTP 409" in str(ex) or "HTTP 422" in str(ex):
                time.sleep(0.2 + 0.25 * attempt)
                continue
            raise
    raise last_ex or RuntimeError("GitHub upload failed")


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


def _reset_sync_state() -> None:
    """Forget the remote revision seen by this process (used by tests)."""
    global _LAST_REMOTE_SHA, _LAST_REMOTE_MANIFEST, _LAST_CHECK
    with _SYNC_LOCK:
        _LAST_REMOTE_SHA = None
        _LAST_REMOTE_MANIFEST = None
        _LAST_CHECK = 0.0


def _endpoint() -> str:
    return (os.getenv("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")


def _remote_revision() -> str:
    """Current revision of the snapshot (one cheap request, no download)."""
    if _gh_enabled():
        return _gh_revision()
    from huggingface_hub import get_hf_file_metadata

    url = f"{_endpoint()}/datasets/{_repo()}/resolve/main/{ZIP_NAME}"
    meta = get_hf_file_metadata(url, token=_token(), timeout=10)
    return str(getattr(meta, "commit_hash", "") or getattr(meta, "etag", "") or "")


def _download_snapshot(revision: str | None = None) -> bytes:
    """Fetch the snapshot bytes for a known remote revision."""
    if _gh_enabled():
        return _gh_download(revision)
    from huggingface_hub import hf_hub_download

    path = hf_hub_download(repo_id=_repo(), filename=ZIP_NAME,
                           repo_type="dataset", token=_token(), force_download=True)
    return Path(path).read_bytes()


def _apply_snapshot_to_connections(data: bytes, targets: list,
                                   previous_manifest: dict | None = None) -> tuple[dict, dict]:
    """Copy snapshot databases into already-open SQLite connections.

    ``targets`` is a list of ``(archive_name, connection, lock)``. The online
    backup API replaces the database content in place, so open connections
    (and their WAL files) stay valid. Archives whose digest did not change
    since ``previous_manifest`` are skipped to avoid needless replacements.
    """
    applied: dict = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        manifest: dict = {}
        if "manifest.json" in names:
            try:
                manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                manifest = {}
        prev_digests = (previous_manifest or {}).get("digests") or {}
        new_digests = manifest.get("digests") or {}
        with tempfile.TemporaryDirectory(prefix="betbot-sync-") as tmp:
            for arc, conn, lock in targets:
                if arc not in names or arc not in _ALLOWED:
                    continue
                if arc in prev_digests and new_digests.get(arc) == prev_digests.get(arc):
                    applied[arc] = "unchanged"
                    continue
                payload = zf.read(arc)
                dst = os.path.join(tmp, arc)
                Path(dst).write_bytes(payload)
                src = sqlite3.connect(dst)
                try:
                    with lock:
                        src.backup(conn)
                finally:
                    src.close()
                applied[arc] = len(payload)
    return manifest, applied


def sync_if_configured(store=None, ledger=None, *, force: bool = False) -> dict:
    """Pull a newer snapshot from the dataset before serving a request.

    Only active with synchronous backups enabled (serverless hosts). The
    check is cheap (HEAD) and throttled by ``HF_SYNC_CHECK_INTERVAL`` seconds;
    a download happens only when another instance published a new commit.
    Local changes that have not been uploaded yet are never overwritten.
    """
    global _LAST_REMOTE_SHA, _LAST_REMOTE_MANIFEST, _LAST_CHECK
    if not _enabled() or not _bool_env("HF_RESTORE", True):
        return {"skipped": "disabled"}
    if not _sync_enabled():
        return {"skipped": "async"}
    interval = _float_env("HF_SYNC_CHECK_INTERVAL", 1.0, minimum=0.0)
    if not force and _LAST_CHECK and time.time() - _LAST_CHECK < interval:
        return {"skipped": "recent"}
    with _SYNC_LOCK:
        now = time.time()
        if not force and _LAST_CHECK and now - _LAST_CHECK < interval:
            return {"skipped": "recent"}
        _LAST_CHECK = now
        worker = _WORKER
        if worker is not None and getattr(worker, "dirty", False):
            # Never roll back local edits that have not reached the dataset yet.
            if worker.flush():
                return {"uploaded": True, "revision": _LAST_REMOTE_SHA}
            if getattr(worker, "dirty", False):
                return {"deferred": "local changes not uploaded"}
        try:
            revision = _remote_revision()
        except Exception as ex:  # noqa: BLE001 - a sync hiccup must not break requests
            print(f"[hf_data] sync check failed: {_safe_error(ex)[:200]}", flush=True)
            return {"error": _safe_error(ex)}
        if not revision:
            return {"unchanged": True}
        if revision == _LAST_REMOTE_SHA:
            return {"unchanged": True}
        try:
            data = _download_snapshot(revision)
        except Exception as ex:  # noqa: BLE001
            # GitHub returns 404 when no snapshot file exists; Hugging Face
            # raises EntryNotFoundError (also matched by the 404 text check).
            if "HTTP 404" in str(ex) or type(ex).__name__ == "EntryNotFoundError":
                return {"empty": True}
            print(f"[hf_data] sync download failed: {_safe_error(ex)[:200]}", flush=True)
            return {"error": _safe_error(ex)}
        targets = []
        if store is not None:
            targets.append((STORE_ARC, store.db, store.lock))
        if ledger is not None:
            targets.append((LEDGER_ARC, ledger.db, ledger.lock))
        try:
            manifest, applied = _apply_snapshot_to_connections(
                data, targets, _LAST_REMOTE_MANIFEST)
        except Exception as ex:  # noqa: BLE001 - keep local data on a failed apply
            print(f"[hf_data] sync apply failed: {_safe_error(ex)[:200]}", flush=True)
            return {"error": _safe_error(ex)}
        _LAST_REMOTE_SHA = revision
        _LAST_REMOTE_MANIFEST = manifest
        if worker is not None:
            worker.adopt(manifest)
        print(f"[hf_data] synced remote snapshot {revision[:12]}: {applied}", flush=True)
        return {"revision": revision, "manifest": manifest, "applied": applied}


def restore_if_configured(store_path: str, db_path: str) -> dict:
    """Download and apply the latest snapshot when a backend is configured."""
    global _LAST_REMOTE_SHA, _LAST_REMOTE_MANIFEST, _LAST_CHECK
    if not _enabled() or not _bool_env("HF_RESTORE", True):
        return {"skipped": "disabled"}
    if _gh_enabled():
        try:
            revision = _gh_revision()
            if not revision:
                print(f"[hf_data] no snapshot in {_gh_repo()} yet (first run)", flush=True)
                return {"empty": True}
            try:
                data = _gh_download(revision)
            except RuntimeError as ex:
                if "HTTP 404" in str(ex):
                    print(f"[hf_data] no snapshot in {_gh_repo()} yet (first run)", flush=True)
                    return {"empty": True}
                raise
            result = restore_from_zip_bytes(data, store_path, db_path)
            manifest = result.get("manifest") or {}
            with _SYNC_LOCK:
                _LAST_REMOTE_SHA = revision
                _LAST_REMOTE_MANIFEST = manifest
                _LAST_CHECK = time.time()
            print(f"[hf_data] restore from github:{_gh_repo()}: {result.get('restored', {})} "
                  f"(snapshot created_at={manifest.get('created_at')})", flush=True)
            return result
        except Exception as ex:  # noqa: BLE001 - startup must survive a missing backup
            print(f"[hf_data] restore FAILED ({_safe_error(ex)[:200]})", flush=True)
            return {"error": _safe_error(ex)}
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
        with _SYNC_LOCK:
            match = _SNAPSHOT_COMMIT_RE.search(str(path))
            _LAST_REMOTE_SHA = match.group(1) if match else None
            _LAST_REMOTE_MANIFEST = manifest
            _LAST_CHECK = time.time()
        print(f"[hf_data] restore from {_repo()}: {restored} "
              f"(snapshot created_at={manifest.get('created_at')})", flush=True)
        return result
    except Exception as ex:  # noqa: BLE001 - startup must survive a missing backup
        print(f"[hf_data] restore FAILED ({_safe_error(ex)[:200]})", flush=True)
        return {"error": _safe_error(ex)}


class BackupWorker:
    """Uploader that snapshots SQLite on change.

    Runs in a background thread locally; on serverless hosts ``flush()`` is
    called synchronously inside the request. Hugging Face history is squashed
    periodically to keep the dataset small.
    """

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
        # True between a local mutation and its successful upload, so a
        # request-level sync never overwrites un-uploaded local edits.
        self.dirty = False

    def adopt(self, manifest: dict | None) -> None:
        """Use a remote snapshot manifest as the dedupe baseline after a sync."""
        with self._lock:
            self._last_hash = _manifest_signature(manifest)

    def start(self) -> "BackupWorker":
        self._thread = threading.Thread(target=self._run, name="hf-data-backup", daemon=True)
        self._thread.start()
        print(f"[hf_data] backup worker started: {_backend_name()} "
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
            self.dirty = True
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
        global _LAST_REMOTE_SHA, _LAST_REMOTE_MANIFEST, _LAST_CHECK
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
                self.dirty = False
                return False
            message = f"Auto-backup {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} UTC"
            api = None
            if _gh_enabled():
                commit = _gh_upload(data, message)
            else:
                from huggingface_hub import HfApi

                api = HfApi(token=_token())
                result = api.upload_file(
                    path_or_fileobj=data,
                    path_in_repo=ZIP_NAME,
                    repo_id=_repo(),
                    repo_type="dataset",
                    commit_message=message,
                )
                commit = str(getattr(result, "oid", "") or "")
            self._last_hash = signature
            self._last_upload = time.time()
            self._uploads_since_squash += 1
            self.dirty = False
            # Remember which remote commit now holds our data, so the request
            # that follows does not pull our own upload back down.
            if _COMMIT_RE.match(commit):
                _LAST_REMOTE_SHA = commit
                _LAST_REMOTE_MANIFEST = manifest
                _LAST_CHECK = time.time()
            digest = hashlib.sha256(data).hexdigest()
            print(f"[hf_data] backup uploaded to {_backend_name()} "
                  f"({len(data)} bytes, sha256={digest[:12]})", flush=True)
            now = time.time()
            if api is not None and (
                    self._uploads_since_squash >= self.squash_every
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
            print(f"[hf_data] synchronous backups enabled: {_backend_name()}", flush=True)
        _WORKER = worker
        return _WORKER


def request_backup() -> None:
    """Snapshot soon (synchronous on serverless hosts; no-op when disabled)."""
    worker = _WORKER
    if worker is None:
        return
    if _sync_enabled():
        worker.dirty = True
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
