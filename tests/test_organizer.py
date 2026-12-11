"""End-to-end tests for unlimited tiered analysis, folder reuse, dual strategies, in-place execution, undo, and HTTP API."""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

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
from organizer.server import create_server


def _make_minimal_docx(path: Path, text: str) -> None:
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)


def test_scattered_question_papers_reuse_and_strategy_recommendation(tmp_path: Path) -> None:
    root = tmp_path / "study"
    (root / "Physics" / "Question papers").mkdir(parents=True)
    (root / "Physics" / "Books").mkdir(parents=True)
    (root / "DBMS" / "Question papers").mkdir(parents=True)
    (root / "DBMS" / "Presentations").mkdir(parents=True)

    # Clear folder/filename files (should NOT need content inspection)
    (root / "Physics" / "Question papers" / "midterm_2024.txt").write_text("dummy", encoding="utf-8")
    (root / "DBMS" / "Question papers" / "endsem_2023.txt").write_text("dummy", encoding="utf-8")
    (root / "Calculus_QP_2022.txt").write_text("dummy", encoding="utf-8")
    (root / "Physics" / "Books" / "halliday_resnick.txt").write_text("dummy", encoding="utf-8")
    (root / "DBMS" / "Presentations" / "lecture1_slides.pptx").write_bytes(b"PK\x03\x04")

    # Ambiguous filename lying outside folders -> must fall back to content inspection
    (root / "scan_0042.txt").write_text(
        "Examination 2025. Max Marks: 100. Answer all questions on DBMS normalization and SQL.",
        encoding="utf-8",
    )

    res = scan_and_analyze([str(root)], in_place=True, analysis_mode="smart_tiered")
    assert res["total_files"] == 6
    assert res["in_place"] is True
    assert res["recommendation"]["recommended_strategy"] == "material_first"
    assert "Question papers" in res["recommendation"]["scattered_material_folders"]

    by_name = {f["name"]: f for f in res["files"]}

    # Verify tiered analysis: folder/filename resolved first; ambiguous file used content_inspection
    assert by_name["midterm_2024.txt"]["analysis_tier"] in {"folder_context", "filename"}
    assert by_name["Calculus_QP_2022.txt"]["analysis_tier"] == "filename"
    assert by_name["scan_0042.txt"]["analysis_tier"] == "content_inspection"

    # Verify existing folder name "Question papers" (exact casing) is reused!
    assert by_name["midterm_2024.txt"]["category"] == "Question papers"
    assert by_name["midterm_2024.txt"]["subgroup"] == "Physics"
    assert by_name["midterm_2024.txt"]["reuses_existing_top"] is True
    assert by_name["midterm_2024.txt"]["reuses_existing_sub"] is True

    assert by_name["endsem_2023.txt"]["category"] == "Question papers"
    assert by_name["endsem_2023.txt"]["subgroup"] == "DBMS"

    assert by_name["Calculus_QP_2022.txt"]["category"] == "Question papers"
    assert by_name["Calculus_QP_2022.txt"]["subgroup"] == "Calculus"

    # Content-inspected ambiguous file resolved to Question papers / DBMS
    assert by_name["scan_0042.txt"]["category"] == "Question papers"
    assert by_name["scan_0042.txt"]["subgroup"] == "DBMS"

    # Verify switching to subject_first flips hierarchy cleanly
    inv = res["existing_inventory"]
    switched = apply_strategy_to_files(
        res["files"],
        strategy="subject_first",
        destination_root=str(root),
        existing_material_names=inv["existing_material_names"],
        existing_subject_names=inv["existing_subject_names"],
    )
    sw_by_name = {f["name"]: f for f in switched}
    assert sw_by_name["midterm_2024.txt"]["category"] == "Physics"
    assert sw_by_name["midterm_2024.txt"]["subgroup"] == "Question papers"
    assert sw_by_name["halliday_resnick.txt"]["category"] == "Physics"
    assert sw_by_name["halliday_resnick.txt"]["subgroup"] == "Books"


def test_unlimited_scan_and_ambiguous_content_clustering(tmp_path: Path) -> None:
    src = tmp_path / "unlimited_src"
    src.mkdir()

    # Create 30 files (> small batch) + verify no artificial cap
    for i in range(28):
        (src / f"item_{i:02d}.py").write_text(f"x = {i}\n", encoding="utf-8")

    # Two ambiguous documents on kitchen renovation -> TF-IDF content cluster
    _make_minimal_docx(
        src / "doc_1.docx",
        "Kitchen renovation contractor quote cabinets quartz countertop plumbing schedule.",
    )
    (src / "doc_2.txt").write_text(
        "Kitchen renovation lighting layout contractor cabinets quartz measurements.",
        encoding="utf-8",
    )
    # Exact duplicate of doc_2.txt
    (src / "doc_2_dup.txt").write_text(
        "Kitchen renovation lighting layout contractor cabinets quartz measurements.",
        encoding="utf-8",
    )

    res = scan_and_analyze([str(src)], max_files=None, in_place=True)
    assert res["total_files"] == 31
    assert res["duplicate_files"] == 1

    by_name = {f["name"]: f for f in res["files"]}
    assert by_name["doc_1.docx"]["analysis_tier"] == "content_inspection"
    assert by_name["doc_1.docx"]["subject_topic"] == by_name["doc_2.txt"]["subject_topic"]


def test_in_place_reorganization_cleanup_and_undo(tmp_path: Path) -> None:
    root = tmp_path / "my_pc_docs"
    (root / "Physics" / "Question papers").mkdir(parents=True)
    (root / "DBMS" / "Question papers").mkdir(parents=True)
    runs_dir = tmp_path / "runs"

    f1 = root / "Physics" / "Question papers" / "phy_qp.txt"
    f2 = root / "DBMS" / "Question papers" / "dbms_qp.txt"
    f3 = root / "Math_QP_2025.txt"
    f1.write_text("Physics exam", encoding="utf-8")
    f2.write_text("DBMS exam", encoding="utf-8")
    f3.write_text("Math exam", encoding="utf-8")

    scan = scan_and_analyze([str(root)], in_place=True)
    plan = build_plan(scan["files"], str(root), mode="move", conflict_policy="rename")
    manifest = execute_plan(plan, runs_dir, source_roots=[str(root)], cleanup_empty_dirs=True)

    assert manifest["summary"]["done"] == 3
    # Consolidated under Question papers/<Subject>
    assert (root / "Question papers" / "Physics" / "phy_qp.txt").exists()
    assert (root / "Question papers" / "DBMS" / "dbms_qp.txt").exists()
    assert (root / "Question papers" / "Math" / "Math_QP_2025.txt").exists()
    # Old empty scattered folders cleaned up
    assert not (root / "Physics").exists()
    assert not (root / "DBMS").exists()

    # Undo restores original paths & cleans up newly created Question papers dir
    undo_res = undo_run(manifest["run_id"], runs_dir)
    assert undo_res["rollback_result"]["restored"] == 3
    assert f1.exists() and f2.exists() and f3.exists()
    assert not (root / "Question papers").exists()


def test_skip_and_overwrite_policies(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    dest = tmp_path / "dest"
    target_dir = dest / "Notes" / "General"
    target_dir.mkdir(parents=True)

    existing = target_dir / "note.txt"
    existing.write_text("old target content", encoding="utf-8")
    source_file = src / "note.txt"
    source_file.write_text("new source content", encoding="utf-8")

    entries = [{
        "id": "1",
        "path": str(source_file),
        "name": "note.txt",
        "category": "Notes",
        "subgroup": "General",
        "size": source_file.stat().st_size,
        "approved": True,
    }]

    skip_plan = build_plan(entries, str(dest), mode="copy", conflict_policy="skip")
    assert skip_plan["counts"]["conflict_skip"] == 1

    overwrite_plan = build_plan(entries, str(dest), mode="copy", conflict_policy="overwrite")
    assert overwrite_plan["counts"]["conflict_overwrite"] == 1
    execute_plan(overwrite_plan, tmp_path / "runs")
    assert existing.read_text(encoding="utf-8") == "new source content"


def test_http_api_end_to_end(tmp_path: Path) -> None:
    src = tmp_path / "api_src"
    src.mkdir()
    (src / "invoice_may.txt").write_text("Invoice total due $450.00 billing statement", encoding="utf-8")

    server = create_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/") as resp:
            assert resp.status == 200
            assert b"ContentSort" in resp.read()

        with urllib.request.urlopen(f"{base}/api/browse?path={urllib.parse.quote(str(tmp_path))}") as resp:
            browse_data = json.loads(resp.read().decode("utf-8"))
        assert any(d["name"] == "api_src" for d in browse_data["directories"])

        req = urllib.request.Request(
            f"{base}/api/scan",
            data=json.dumps({"source_dirs": [str(src)], "in_place": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            job_id = json.loads(resp.read().decode("utf-8"))["job_id"]

        result = None
        for _ in range(30):
            with urllib.request.urlopen(f"{base}/api/scan/{job_id}") as resp:
                job = json.loads(resp.read().decode("utf-8"))
            if job["status"] == "completed":
                result = job["result"]
                break
            time.sleep(0.1)

        assert result is not None
        assert result["total_files"] == 1
        assert result["in_place"] is True

        strat_req = urllib.request.Request(
            f"{base}/api/apply-strategy",
            data=json.dumps({
                "files": result["files"],
                "strategy": "subject_first",
                "destination_root": result["destination_root"],
                "existing_inventory": result["existing_inventory"],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(strat_req) as resp:
            sw = json.loads(resp.read().decode("utf-8"))
        assert sw["strategy"] == "subject_first"

        dry_req = urllib.request.Request(
            f"{base}/api/dry-run",
            data=json.dumps({
                "files": sw["files"],
                "destination_root": result["destination_root"],
                "mode": "move",
                "conflict_policy": "rename",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(dry_req) as resp:
            plan = json.loads(resp.read().decode("utf-8"))
        assert plan["counts"]["ready"] == 1
    finally:
        server.shutdown()
        server.server_close()


def test_saved_organization_profile_learning_and_reuse(tmp_path: Path) -> None:
    src = tmp_path / "study_saved"
    src.mkdir()
    profiles_dir = tmp_path / "profiles"

    (src / "Thermodynamics_Quiz_1.txt").write_text("heat entropy enthalpy", encoding="utf-8")
    (src / "unknown_scan.txt").write_text("random notes without clear folder", encoding="utf-8")

    scan1 = scan_and_analyze([str(src)], in_place=True)
    # User switches to subject_first, renames a file's target, and saves profile
    for f in scan1["files"]:
        if f["name"] == "unknown_scan.txt":
            f["category"] = "Calculus"
            f["subgroup"] = "Exam Prep"
            f["user_edited"] = True
        elif f["name"] == "Thermodynamics_Quiz_1.txt":
            f["category"] = "Thermo Archive"
            f["subgroup"] = "Quizzes"
            f["user_edited"] = True

    profile = build_profile_from_state(
        source_dirs=[str(src)],
        files=scan1["files"],
        active_strategy="subject_first",
        name="My Study Rules",
    )
    save_profile(profile, profiles_dir)
    assert len(list_profiles(profiles_dir)) == 1

    # Add a new similar file and re-scan
    (src / "Thermodynamics_Quiz_2.txt").write_text("second thermodynamics quiz", encoding="utf-8")
    scan2 = scan_and_analyze([str(src)], in_place=True)
    loaded = load_profile_for_sources([str(src)], profiles_dir)
    assert loaded is not None
    apply_profile_to_scan(scan2, loaded)

    assert scan2["active_strategy"] == "subject_first"
    assert scan2["applied_profile"]["rules_applied_to_files"] >= 2
    by_name = {f["name"]: f for f in scan2["files"]}
    assert by_name["unknown_scan.txt"]["category"] == "Calculus"
    assert by_name["unknown_scan.txt"]["subgroup"] == "Exam Prep"
    assert by_name["Thermodynamics_Quiz_2.txt"]["category"] == "Thermo Archive"
    assert by_name["Thermodynamics_Quiz_2.txt"]["subgroup"] == "Quizzes"

    assert delete_profile(profile["profile_id"], profiles_dir) is True
    assert list_profiles(profiles_dir) == []


def test_project_files_go_to_programs_and_doc_notes_stay_out_of_programs(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    proj = root / "CalculatorApp"
    (proj / "src").mkdir(parents=True)
    (proj / "package.json").write_text('{"name":"calc"}', encoding="utf-8")
    (proj / "src" / "main.js").write_text("export function add(a,b){ return a+b; }", encoding="utf-8")
    (proj / "README.md").write_text("# CalculatorApp", encoding="utf-8")

    # DOCX & PDF-like/text notes with programming terms or "Programs" in filename
    _make_minimal_docx(
        root / "Python_Programs_Notes.docx",
        "import math def class function return lecture notes on Python programming.",
    )
    _make_minimal_docx(
        proj / "OOP_Class_Notes.docx",
        "class inheritance polymorphism function import return study notes",
    )

    res = scan_and_analyze([str(root)], in_place=True, analysis_mode="deep_content")
    by_name = {f["name"]: f for f in res["files"]}

    # Project files go to Programs / CalculatorApp
    assert by_name["package.json"]["material_type"] == "Programs"
    assert by_name["package.json"]["subject_topic"] == "CalculatorApp"
    assert by_name["main.js"]["material_type"] == "Programs"
    assert by_name["main.js"]["subject_topic"] == "CalculatorApp"
    assert by_name["README.md"]["material_type"] == "Programs"
    assert by_name["README.md"]["subject_topic"] == "CalculatorApp"

    # Word/PDF note docs NEVER go to Programs even with deep_content & 'Programs' in filename
    assert by_name["Python_Programs_Notes.docx"]["material_type"] == "Notes"
    assert by_name["OOP_Class_Notes.docx"]["material_type"] == "Notes"
