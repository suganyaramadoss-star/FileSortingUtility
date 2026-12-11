"""Local HTTP server and JSON API for the Content File Organizer."""

from __future__ import annotations

import json
import mimetypes
import os
import string
import threading
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from organizer.analyzer import apply_strategy_to_files, scan_and_analyze
from organizer.executor import build_plan, execute_plan, list_runs, undo_run
from organizer.profiles import (
    apply_profile_to_scan,
    build_profile_from_state,
    delete_profile,
    list_profiles,
    load_profile_for_sources,
    save_profile,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = PROJECT_ROOT / "static"
RUNS_DIR = PROJECT_ROOT / ".organizer_runs"
PROFILES_DIR = PROJECT_ROOT / ".organizer_profiles"

_JOBS_LOCK = threading.Lock()
_SCAN_JOBS: dict[str, dict[str, Any]] = {}


def get_folder_presets() -> dict[str, Any]:
    """Return common user directories on this PC that currently exist."""
    home = Path.home()
    candidates = [
        ("Downloads", home / "Downloads"),
        ("Documents", home / "Documents"),
        ("Desktop", home / "Desktop"),
        ("Pictures", home / "Pictures"),
        ("Music", home / "Music"),
        ("Videos", home / "Videos"),
    ]
    presets = [{"label": label, "path": str(p)} for label, p in candidates if p.exists() and p.is_dir()]
    return {
        "home": str(home),
        "default_destination": str(home / "Organized"),
        "presets": presets,
    }


def browse_directory(target_path: str | None = None) -> dict[str, Any]:
    """List drives or subdirectories for the in-browser folder picker."""
    presets = get_folder_presets()
    if not target_path or not target_path.strip():
        drives: list[dict[str, str]] = []
        if os.name == "nt":
            for letter in string.ascii_uppercase:
                drive = Path(f"{letter}:\\")
                if drive.exists():
                    drives.append({"name": f"{letter}:\\", "path": str(drive)})
        else:
            drives.append({"name": "/", "path": "/"})
        return {
            "current_path": "",
            "parent_path": None,
            "is_root_list": True,
            "shortcuts": presets["presets"],
            "directories": drives,
        }

    resolved = Path(target_path).expanduser().resolve()
    if not resolved.exists() or not resolved.is_dir():
        raise FileNotFoundError(f"Folder not found: {target_path}")

    parent = resolved.parent
    parent_path = str(parent) if parent != resolved else ""

    dirs: list[dict[str, str]] = []
    file_count = 0
    try:
        with os.scandir(resolved) as entries:
            for entry in entries:
                if entry.name.startswith(".") or entry.name.lower() in {"$recycle.bin", "system volume information"}:
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        dirs.append({"name": entry.name, "path": entry.path})
                    elif entry.is_file(follow_symlinks=False):
                        file_count += 1
                except OSError:
                    continue
    except PermissionError as exc:
        raise PermissionError(f"Permission denied opening {resolved}") from exc

    dirs.sort(key=lambda d: d["name"].lower())
    return {
        "current_path": str(resolved),
        "parent_path": parent_path,
        "is_root_list": False,
        "file_count": file_count,
        "shortcuts": presets["presets"],
        "directories": dirs,
    }


def start_scan_job(payload: dict[str, Any]) -> str:
    """Start scanning and content analysis in a background thread."""
    job_id = uuid.uuid4().hex[:10]
    with _JOBS_LOCK:
        _SCAN_JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "processed": 0,
            "current_file": "Discovering files…",
            "result": None,
            "error": None,
        }

    def _run() -> None:
        def _progress(count: int, fname: str) -> None:
            with _JOBS_LOCK:
                if job_id in _SCAN_JOBS:
                    _SCAN_JOBS[job_id]["processed"] = count
                    _SCAN_JOBS[job_id]["current_file"] = fname

        try:
            source_dirs = [s.strip() for s in payload.get("source_dirs", []) if s and s.strip()]
            if not source_dirs:
                raise ValueError("Please select at least one source folder to scan.")
            in_place = bool(payload.get("in_place", True))
            dest_root = (payload.get("destination_root") or "").strip()
            if in_place or not dest_root:
                dest_root = source_dirs[0]

            raw_max = payload.get("max_files")
            max_files = int(raw_max) if raw_max not in (None, "", 0, "0") else None

            result = scan_and_analyze(
                source_dirs=source_dirs,
                destination_root=dest_root,
                recursive=bool(payload.get("recursive", True)),
                max_files=max_files,
                include_hidden=bool(payload.get("include_hidden", False)),
                in_place=in_place,
                analysis_mode=str(payload.get("analysis_mode") or "smart_tiered"),
                detect_duplicates=bool(payload.get("detect_duplicates", True)),
                progress_cb=_progress,
            )
            if payload.get("use_saved_profile", True):
                profile = load_profile_for_sources(source_dirs, PROFILES_DIR)
                if profile:
                    apply_profile_to_scan(result, profile)
            with _JOBS_LOCK:
                _SCAN_JOBS[job_id]["status"] = "completed"
                _SCAN_JOBS[job_id]["processed"] = result["total_files"]
                _SCAN_JOBS[job_id]["result"] = result
        except Exception as exc:
            with _JOBS_LOCK:
                _SCAN_JOBS[job_id]["status"] = "failed"
                _SCAN_JOBS[job_id]["error"] = str(exc)

    threading.Thread(target=_run, daemon=True).start()
    return job_id


class OrganizerRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler serving the web dashboard and organizer REST API."""

    server_version = "ContentOrganizer/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Keep console output clean
        return

    def _send_json(self, status: int, data: Any) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_file(self, file_path: Path) -> None:
        if not file_path.exists() or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        ctype, _ = mimetypes.guess_type(str(file_path))
        if file_path.suffix == ".js":
            ctype = "application/javascript; charset=utf-8"
        elif file_path.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif file_path.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)

        if path == "/" or path == "/index.html":
            self._serve_file(STATIC_DIR / "index.html")
            return
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            target = (STATIC_DIR / rel).resolve()
            if STATIC_DIR.resolve() not in target.parents:
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            self._serve_file(target)
            return

        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return

        if path == "/api/presets":
            self._send_json(HTTPStatus.OK, get_folder_presets())
            return

        if path == "/api/browse":
            qs = parse_qs(parsed.query)
            target = qs.get("path", [""])[0]
            try:
                self._send_json(HTTPStatus.OK, browse_directory(target))
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return

        if path.startswith("/api/scan/"):
            job_id = path[len("/api/scan/"):]
            with _JOBS_LOCK:
                job = _SCAN_JOBS.get(job_id)
            if not job:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Scan job not found"})
                return
            self._send_json(HTTPStatus.OK, job)
            return

        if path == "/api/runs":
            self._send_json(HTTPStatus.OK, {"runs": list_runs(RUNS_DIR)})
            return

        if path == "/api/profiles":
            self._send_json(HTTPStatus.OK, {"profiles": list_profiles(PROFILES_DIR)})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        try:
            payload = self._read_json()
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Invalid JSON: {exc}"})
            return

        try:
            if path == "/api/mkdir":
                parent = Path(str(payload.get("parent") or "")).expanduser().resolve()
                name = str(payload.get("name") or "").strip()
                if not name or any(c in name for c in '<>:"/\\|?*') or name in {".", ".."}:
                    raise ValueError("Invalid folder name")
                if not parent.exists() or not parent.is_dir():
                    raise FileNotFoundError("Parent folder does not exist")
                new_dir = parent / name
                new_dir.mkdir(parents=True, exist_ok=True)
                self._send_json(HTTPStatus.OK, {"path": str(new_dir)})
                return

            if path == "/api/scan":
                job_id = start_scan_job(payload)
                self._send_json(HTTPStatus.ACCEPTED, {"job_id": job_id})
                return

            if path == "/api/apply-strategy":
                files = payload.get("files", [])
                strategy = str(payload.get("strategy") or "material_first")
                dest_root = str(payload.get("destination_root") or "")
                inv = payload.get("existing_inventory") or {}
                updated = apply_strategy_to_files(
                    files,
                    strategy=strategy,
                    destination_root=dest_root,
                    existing_material_names=inv.get("existing_material_names"),
                    existing_subject_names=inv.get("existing_subject_names"),
                )
                self._send_json(HTTPStatus.OK, {"strategy": strategy, "files": updated})
                return

            if path == "/api/dry-run":
                plan = build_plan(
                    files=payload.get("files", []),
                    destination_root=payload["destination_root"],
                    mode=payload.get("mode", "move"),
                    conflict_policy=payload.get("conflict_policy", "rename"),
                )
                self._send_json(HTTPStatus.OK, plan)
                return

            if path == "/api/profiles":
                source_dirs = [s.strip() for s in payload.get("source_dirs", []) if s and s.strip()]
                if not source_dirs:
                    raise ValueError("source_dirs required to save a profile")
                existing = load_profile_for_sources(source_dirs, PROFILES_DIR)
                profile = build_profile_from_state(
                    source_dirs=source_dirs,
                    files=payload.get("files", []),
                    active_strategy=str(payload.get("active_strategy") or "material_first"),
                    name=payload.get("name"),
                    existing_profile=existing,
                )
                save_profile(profile, PROFILES_DIR)
                self._send_json(HTTPStatus.OK, {"profile": profile})
                return

            if path == "/api/execute":
                plan = build_plan(
                    files=payload.get("files", []),
                    destination_root=payload["destination_root"],
                    mode=payload.get("mode", "move"),
                    conflict_policy=payload.get("conflict_policy", "rename"),
                )
                manifest = execute_plan(
                    plan=plan,
                    runs_dir=RUNS_DIR,
                    source_roots=payload.get("source_dirs", []),
                    cleanup_empty_dirs=bool(payload.get("cleanup_empty_dirs", False)),
                )
                if payload.get("save_profile", True) and payload.get("source_dirs"):
                    src_dirs = [s.strip() for s in payload.get("source_dirs", []) if s and s.strip()]
                    existing = load_profile_for_sources(src_dirs, PROFILES_DIR)
                    profile = build_profile_from_state(
                        source_dirs=src_dirs,
                        files=payload.get("files", []),
                        active_strategy=str(payload.get("active_strategy") or "material_first"),
                        existing_profile=existing,
                    )
                    save_profile(profile, PROFILES_DIR)
                    manifest["profile_saved"] = profile["profile_id"]
                self._send_json(HTTPStatus.OK, manifest)
                return

            if path.startswith("/api/runs/") and path.endswith("/undo"):
                run_id = path[len("/api/runs/") : -len("/undo")]
                manifest = undo_run(run_id, RUNS_DIR)
                self._send_json(HTTPStatus.OK, manifest)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path.startswith("/api/profiles/"):
            pid = path[len("/api/profiles/"):]
            deleted = delete_profile(pid, PROFILES_DIR)
            self._send_json(HTTPStatus.OK if deleted else HTTPStatus.NOT_FOUND, {"deleted": deleted})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})


def create_server(host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer instance."""
    return ThreadingHTTPServer((host, port), OrganizerRequestHandler)
