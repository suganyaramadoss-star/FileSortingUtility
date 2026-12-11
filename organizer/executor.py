"""Dry-run planner, safe file move/copy executor, and persistent undo manager."""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from organizer.models import PlanOperation


def _sanitize_segment(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", (name or "").strip()).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if cleaned in {"", ".", ".."}:
        return "General"
    return cleaned[:64]


def _next_available_path(target: Path, reserved: set[str]) -> Path:
    stem = target.stem
    suffix = target.suffix
    parent = target.parent
    idx = 1
    while True:
        candidate = parent / f"{stem} ({idx}){suffix}"
        key = str(candidate).lower()
        if not candidate.exists() and key not in reserved:
            return candidate
        idx += 1


def build_plan(
    files: list[dict[str, Any]],
    destination_root: str,
    mode: str = "move",
    conflict_policy: str = "rename",
) -> dict[str, Any]:
    """Generate a dry-run execution plan from user-verified file entries."""
    if not destination_root or not destination_root.strip():
        raise ValueError("Destination root folder is required")
    if mode not in {"move", "copy"}:
        raise ValueError(f"Unsupported mode: {mode}")
    if conflict_policy not in {"rename", "skip", "overwrite"}:
        raise ValueError(f"Unsupported conflict policy: {conflict_policy}")

    dest_root = Path(destination_root).expanduser().resolve()
    operations: list[PlanOperation] = []
    reserved_targets: set[str] = set()
    counts = {
        "total_approved": 0,
        "ready": 0,
        "conflict_rename": 0,
        "conflict_skip": 0,
        "conflict_overwrite": 0,
        "already_in_place": 0,
        "error": 0,
    }
    total_bytes = 0

    for item in files:
        if not item.get("approved", True):
            continue
        counts["total_approved"] += 1

        src = Path(item["path"])
        category = _sanitize_segment(item.get("category", "Other"))
        subgroup = _sanitize_segment(item.get("subgroup", "General"))
        file_name = Path(item.get("name") or src.name).name
        target = (dest_root / category / subgroup / file_name).resolve()

        if not src.exists() or not src.is_file():
            counts["error"] += 1
            operations.append(
                PlanOperation(
                    file_id=item.get("id", ""),
                    source_path=str(src),
                    target_path=str(target),
                    resolved_target_path=str(target),
                    action=mode,
                    status="error",
                    category=category,
                    subgroup=subgroup,
                    reason=item.get("reason", ""),
                    error="Source file no longer exists",
                    size=int(item.get("size", 0)),
                )
            )
            continue

        if src.resolve() == target:
            counts["already_in_place"] += 1
            operations.append(
                PlanOperation(
                    file_id=item.get("id", ""),
                    source_path=str(src.resolve()),
                    target_path=str(target),
                    resolved_target_path=str(target),
                    action=mode,
                    status="already_in_place",
                    category=category,
                    subgroup=subgroup,
                    reason=item.get("reason", ""),
                    size=int(item.get("size", 0)),
                )
            )
            continue

        target_key = str(target).lower()
        has_conflict = target.exists() or target_key in reserved_targets
        resolved = target
        status = "ready"
        existed_before = target.exists()

        if has_conflict:
            if conflict_policy == "rename":
                resolved = _next_available_path(target, reserved_targets)
                status = "conflict_rename"
                counts["conflict_rename"] += 1
            elif conflict_policy == "skip":
                status = "conflict_skip"
                counts["conflict_skip"] += 1
            elif conflict_policy == "overwrite":
                status = "conflict_overwrite"
                counts["conflict_overwrite"] += 1
        else:
            counts["ready"] += 1

        if status != "conflict_skip":
            reserved_targets.add(str(resolved).lower())
            total_bytes += int(item.get("size", 0))

        operations.append(
            PlanOperation(
                file_id=item.get("id", ""),
                source_path=str(src.resolve()),
                target_path=str(target),
                resolved_target_path=str(resolved),
                action=mode,
                status=status,
                category=category,
                subgroup=subgroup,
                reason=item.get("reason", ""),
                size=int(item.get("size", 0)),
                existed_before=existed_before,
            )
        )

    return {
        "destination_root": str(dest_root),
        "mode": mode,
        "conflict_policy": conflict_policy,
        "counts": counts,
        "total_bytes": total_bytes,
        "operations": [op.to_dict() for op in operations],
    }


def _track_created_dirs(target_dir: Path, dest_root: Path, created_dirs: list[str], seen: set[str]) -> None:
    """Create target_dir if missing and record newly created directories bottom-up."""
    if target_dir.exists():
        return
    to_create: list[Path] = []
    cur = target_dir
    while not cur.exists():
        to_create.append(cur)
        if cur == dest_root or cur.parent == cur:
            break
        cur = cur.parent
    target_dir.mkdir(parents=True, exist_ok=True)
    for d in to_create:
        s = str(d)
        if s not in seen:
            seen.add(s)
            created_dirs.append(s)


def execute_plan(
    plan: dict[str, Any],
    runs_dir: Path,
    source_roots: list[str] | None = None,
    cleanup_empty_dirs: bool = False,
) -> dict[str, Any]:
    """Execute a validated plan and persist an undo manifest."""
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    dest_root = Path(plan["destination_root"]).resolve()
    mode = plan["mode"]
    operations: list[dict[str, Any]] = plan["operations"]

    created_dirs: list[str] = []
    seen_dirs: set[str] = set()
    executed_ops: list[dict[str, Any]] = []
    summary = {"done": 0, "skipped": 0, "errors": 0}
    touched_source_parents: set[Path] = set()

    for op in operations:
        op_copy = dict(op)
        if op_copy["status"] in {"conflict_skip", "already_in_place", "error"}:
            if op_copy["status"] == "error":
                summary["errors"] += 1
            else:
                op_copy["status"] = "skipped"
                summary["skipped"] += 1
            executed_ops.append(op_copy)
            continue

        src = Path(op_copy["source_path"])
        dst = Path(op_copy["resolved_target_path"])

        if not src.exists():
            op_copy["status"] = "error"
            op_copy["error"] = "Source file disappeared before execution"
            summary["errors"] += 1
            executed_ops.append(op_copy)
            continue

        try:
            _track_created_dirs(dst.parent, dest_root, created_dirs, seen_dirs)
            if mode == "move":
                if op_copy["status"] == "conflict_overwrite" and dst.exists():
                    dst.unlink()
                shutil.move(str(src), str(dst))
                touched_source_parents.add(src.parent)
            else:
                shutil.copy2(str(src), str(dst))
            op_copy["status"] = "done"
            summary["done"] += 1
        except Exception as exc:
            op_copy["status"] = "error"
            op_copy["error"] = str(exc)
            summary["errors"] += 1

        executed_ops.append(op_copy)

    if mode == "move" and cleanup_empty_dirs:
        root_set = {Path(r).resolve() for r in (source_roots or [])}
        for folder in sorted(touched_source_parents, key=lambda p: len(p.parts), reverse=True):
            cur = folder
            while cur.exists() and cur not in root_set and cur != cur.parent:
                try:
                    if not any(cur.iterdir()):
                        cur.rmdir()
                        cur = cur.parent
                    else:
                        break
                except Exception:
                    break

    manifest = {
        "run_id": run_id,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": mode,
        "conflict_policy": plan.get("conflict_policy", "rename"),
        "destination_root": str(dest_root),
        "summary": summary,
        "created_dirs": created_dirs,
        "operations": executed_ops,
        "rolled_back": False,
        "rolled_back_at": None,
    }
    manifest_path = runs_dir / f"run_{run_id}.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def list_runs(runs_dir: Path) -> list[dict[str, Any]]:
    """Return past execution runs sorted newest-first."""
    if not runs_dir.exists():
        return []
    runs: list[dict[str, Any]] = []
    for path in sorted(runs_dir.glob("run_*.json"), reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            runs.append(
                {
                    "run_id": data["run_id"],
                    "created_at": data["created_at"],
                    "mode": data["mode"],
                    "destination_root": data["destination_root"],
                    "summary": data["summary"],
                    "rolled_back": data.get("rolled_back", False),
                    "rolled_back_at": data.get("rolled_back_at"),
                    "operation_count": len(data.get("operations", [])),
                }
            )
        except Exception:
            continue
    return runs


def undo_run(run_id: str, runs_dir: Path) -> dict[str, Any]:
    """Safely reverse a completed move or copy run using its manifest."""
    manifest_path = runs_dir / f"run_{run_id}.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Run '{run_id}' not found")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("rolled_back"):
        raise ValueError(f"Run '{run_id}' has already been rolled back")

    mode = manifest["mode"]
    restored = 0
    errors: list[str] = []

    for op in reversed(manifest.get("operations", [])):
        if op.get("status") != "done":
            continue
        src = Path(op["source_path"])
        dst = Path(op["resolved_target_path"])

        try:
            if mode == "move":
                if not dst.exists():
                    errors.append(f"Missing organized file to restore: {dst}")
                    continue
                if src.exists():
                    errors.append(f"Original path already occupied, skipped restore: {src}")
                    continue
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
                restored += 1
            elif mode == "copy":
                if dst.exists() and not op.get("existed_before", False):
                    dst.unlink()
                    restored += 1
        except Exception as exc:
            errors.append(f"{dst}: {exc}")

    # Clean up empty directories created during the run (deepest first)
    for d_str in sorted(manifest.get("created_dirs", []), key=len, reverse=True):
        d = Path(d_str)
        try:
            if d.exists() and d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except Exception:
            pass

    manifest["rolled_back"] = True
    manifest["rolled_back_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    manifest["rollback_result"] = {"restored": restored, "errors": errors}
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
