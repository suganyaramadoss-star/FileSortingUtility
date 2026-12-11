"""Persistent organization profiles to store learned folder rules and strategy preferences."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from organizer.analyzer import apply_strategy_to_files


def _profile_id_for_sources(source_dirs: list[str]) -> str:
    norm = sorted(str(Path(s).expanduser().resolve()).lower() for s in source_dirs if s.strip())
    joined = "|".join(norm)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]


def _default_profile_name(source_dirs: list[str]) -> str:
    names = [Path(s).name or s for s in source_dirs if s.strip()]
    return " + ".join(names[:3]) or "Default Profile"


def build_profile_from_state(
    source_dirs: list[str],
    files: list[dict[str, Any]],
    active_strategy: str,
    name: str | None = None,
    existing_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract reusable strategy, folder rename, filename, and keyword rules from verified files."""
    pid = _profile_id_for_sources(source_dirs)
    profile_name = (name or "").strip() or (existing_profile or {}).get("name") or _default_profile_name(source_dirs)

    folder_renames: dict[str, str] = dict((existing_profile or {}).get("folder_renames", {}))
    filename_rules: dict[str, dict[str, str]] = dict((existing_profile or {}).get("filename_rules", {}))
    keyword_rules: list[dict[str, Any]] = list((existing_profile or {}).get("keyword_rules", []))

    existing_kw_sigs = {(tuple(r.get("tokens", [])), r.get("category"), r.get("subgroup")) for r in keyword_rules}

    for f in files:
        cat = str(f.get("category") or "Other").strip()
        sub = str(f.get("subgroup") or "General").strip()
        mat = str(f.get("material_type") or "Other").strip()
        subj = str(f.get("subject_topic") or "General").strip()

        expected_top = subj if active_strategy == "subject_first" else mat
        expected_sub = mat if active_strategy == "subject_first" else subj

        # Detect if the user changed/customized this file's placement relative to initial classification
        customized = (
            cat.lower() != expected_top.lower()
            or sub.lower() != expected_sub.lower()
            or f.get("user_edited", False)
        )
        if not customized:
            continue

        # If top changed while subgroup stayed the same, record folder rename hint
        if cat.lower() != expected_top.lower() and sub.lower() == expected_sub.lower():
            folder_renames[expected_top.lower()] = cat
        if sub.lower() != expected_sub.lower() and cat.lower() == expected_top.lower():
            folder_renames[f"{expected_top.lower()}/{expected_sub.lower()}"] = sub

        fname_key = str(f.get("name") or "").lower()
        if fname_key:
            filename_rules[fname_key] = {
                "category": cat,
                "subgroup": sub,
                "strategy": active_strategy,
            }

        # Learn distinctive tokens from customized file so future similar files follow the rule
        stem_tokens = [
            t.lower()
            for t in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", str(f.get("stem") or ""))
            if t.lower() not in {"final", "copy", "draft", "new", "scan", "doc", "file", "pdf"}
        ]
        kws = list(dict.fromkeys([*stem_tokens[:3], *[str(k).lower() for k in f.get("keywords", [])[:2]]]))[:4]
        if len(kws) >= 2:
            sig = (tuple(sorted(kws)), cat, sub)
            if sig not in existing_kw_sigs:
                existing_kw_sigs.add(sig)
                keyword_rules.append({
                    "tokens": sorted(kws),
                    "category": cat,
                    "subgroup": sub,
                })

    return {
        "profile_id": pid,
        "name": profile_name,
        "source_dirs": [str(Path(s).expanduser().resolve()) for s in source_dirs if s.strip()],
        "preferred_strategy": active_strategy,
        "folder_renames": folder_renames,
        "filename_rules": filename_rules,
        "keyword_rules": keyword_rules[:200],
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }


def save_profile(profile: dict[str, Any], profiles_dir: Path) -> Path:
    profiles_dir.mkdir(parents=True, exist_ok=True)
    path = profiles_dir / f"profile_{profile['profile_id']}.json"
    path.write_text(json.dumps(profile, indent=2), encoding="utf-8")
    return path


def load_profile_for_sources(source_dirs: list[str], profiles_dir: Path) -> dict[str, Any] | None:
    if not source_dirs or not profiles_dir.exists():
        return None
    pid = _profile_id_for_sources(source_dirs)
    path = profiles_dir / f"profile_{pid}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_profiles(profiles_dir: Path) -> list[dict[str, Any]]:
    if not profiles_dir.exists():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(profiles_dir.glob("profile_*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            out.append({
                "profile_id": data["profile_id"],
                "name": data.get("name", data["profile_id"]),
                "source_dirs": data.get("source_dirs", []),
                "preferred_strategy": data.get("preferred_strategy", "material_first"),
                "rule_count": (
                    len(data.get("folder_renames", {}))
                    + len(data.get("filename_rules", {}))
                    + len(data.get("keyword_rules", []))
                ),
                "updated_at": data.get("updated_at"),
            })
        except Exception:
            continue
    return out


def delete_profile(profile_id: str, profiles_dir: Path) -> bool:
    path = profiles_dir / f"profile_{profile_id}.json"
    if path.exists():
        path.unlink()
        return True
    return False


def apply_profile_to_scan(scan_result: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    """Apply saved strategy, folder renames, filename rules, and learned keyword rules to a scan result."""
    files = scan_result.get("files", [])
    dest_root = scan_result.get("destination_root", "")
    inv = scan_result.get("existing_inventory") or {}

    pref_strat = profile.get("preferred_strategy")
    if pref_strat in {"material_first", "subject_first"} and pref_strat != scan_result.get("active_strategy"):
        apply_strategy_to_files(
            files,
            strategy=pref_strat,
            destination_root=dest_root,
            existing_material_names=inv.get("existing_material_names"),
            existing_subject_names=inv.get("existing_subject_names"),
        )
        scan_result["active_strategy"] = pref_strat

    folder_renames: dict[str, str] = profile.get("folder_renames", {})
    filename_rules: dict[str, dict[str, str]] = profile.get("filename_rules", {})
    keyword_rules: list[dict[str, Any]] = profile.get("keyword_rules", [])

    applied_count = 0
    dest_path = Path(dest_root)

    for f in files:
        applied_reason: str | None = None
        fname_key = str(f.get("name") or "").lower()

        # 1) Exact filename override rule
        if fname_key in filename_rules:
            rule = filename_rules[fname_key]
            f["category"] = rule["category"]
            f["subgroup"] = rule["subgroup"]
            applied_reason = f"Matched saved profile filename rule → {rule['category']}/{rule['subgroup']}"
        else:
            # 2) Folder rename rules
            cur_cat_key = str(f.get("category") or "").lower()
            cur_pair_key = f"{cur_cat_key}/{str(f.get('subgroup') or '').lower()}"
            if cur_cat_key in folder_renames:
                f["category"] = folder_renames[cur_cat_key]
                applied_reason = f"Applied saved folder rename → {f['category']}"
            if cur_pair_key in folder_renames:
                f["subgroup"] = folder_renames[cur_pair_key]
                applied_reason = f"Applied saved subfolder rename → {f['category']}/{f['subgroup']}"

            # 3) Learned keyword rules (require >=2 overlapping tokens or >=50% match)
            if not applied_reason and keyword_rules:
                file_tokens = {
                    t.lower()
                    for t in [
                        *re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", str(f.get("stem") or "")),
                        *[str(k) for k in f.get("keywords", [])],
                    ]
                }
                best_rule = None
                best_overlap = 0
                for kr in keyword_rules:
                    kr_tokens = set(kr.get("tokens", []))
                    if not kr_tokens:
                        continue
                    overlap = len(file_tokens & kr_tokens)
                    if overlap >= 2 and overlap / len(kr_tokens) >= 0.5 and overlap > best_overlap:
                        best_overlap = overlap
                        best_rule = kr
                if best_rule:
                    f["category"] = best_rule["category"]
                    f["subgroup"] = best_rule["subgroup"]
                    applied_reason = f"Matched learned profile keywords ({', '.join(best_rule['tokens'])})"

        if applied_reason:
            applied_count += 1
            f["proposed_folder"] = f"{f['category']}/{f['subgroup']}"
            f["proposed_path"] = str(dest_path / f["category"] / f["subgroup"] / f["name"])
            f["reason"] = f"{f.get('reason', '')} • {applied_reason}".strip(" •")
            f["profile_applied"] = True

    scan_result["applied_profile"] = {
        "profile_id": profile["profile_id"],
        "name": profile.get("name"),
        "rules_applied_to_files": applied_count,
    }
    return scan_result
