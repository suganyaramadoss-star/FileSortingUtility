"""Offline tiered analyzer, existing-folder consolidator, and dual-strategy planner."""

from __future__ import annotations

import hashlib
import math
import os
import re
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from organizer.extractors import (
    ARCHIVE_EXTENSIONS,
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    extract_file_content,
    tokenize,
)
from organizer.models import ScannedFile

DEFAULT_IGNORED_DIRS = {
    "$recycle.bin",
    "system volume information",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "appdata",
    ".git",
    ".svn",
    ".hg",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    ".organizer_runs",
}

INSTALLER_EXTENSIONS = {".exe", ".msi", ".msix", ".appx", ".dmg", ".pkg", ".deb", ".rpm", ".iso"}
DATA_EXTENSIONS = {".csv", ".tsv", ".xlsx", ".ods", ".json", ".jsonl", ".parquet", ".sqlite", ".db", ".sql"}
CODE_EXTENSIONS = {
    ".py", ".pyw", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".java", ".c", ".h",
    ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".kt", ".kts", ".sh",
    ".ps1", ".bat", ".cmd", ".html", ".css", ".scss", ".yaml", ".yml", ".toml", ".ipynb",
}
SLIDE_EXTENSIONS = {".ppt", ".pptx", ".odp", ".key"}
DOC_EXTENSIONS = {".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".md", ".markdown", ".rst", ".eml"}
NON_PROGRAM_DOC_EXTENSIONS = {".pdf", ".docx", ".doc", ".odt", ".rtf", ".pptx", ".odp", ".key", ".epub", ".mobi", ".azw3"}
EBOOK_EXTENSIONS = {".epub", ".mobi", ".azw3"}
PROJECT_MARKER_FILES = {
    "package.json", "pyproject.toml", "requirements.txt", "setup.py", "setup.cfg",
    "cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts",
    "makefile", "cmakelists.txt", "tsconfig.json", "composer.json", "gemfile", "dockerfile",
}
PROJECT_MARKER_EXTS = {".sln", ".csproj", ".vbproj", ".vcxproj", ".fsproj"}

GENERIC_NOISE_DIRS = {
    "new folder", "misc", "miscellaneous", "general", "other", "others", "unsorted",
    "temp", "tmp", "downloads", "documents", "desktop", "files", "stuff", "backup",
    "organized", "all",
}

GENERIC_FILENAME_NOISE = {
    "final", "draft", "new", "copy", "old", "latest", "updated", "v1", "v2", "v3",
    "rev", "scan", "scanned", "doc", "document", "file", "img", "image", "untitled",
    "download", "part", "module", "unit", "ch", "chap", "chapter", "sem", "semester",
    "year", "solution", "solutions", "key", "ans", "answer", "answers", "with", "for",
    "the", "and", "all", "pdf", "docx", "pptx", "xlsx", "txt",
}

# Canonical material types with matching folder/filename/content patterns
MATERIAL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "canonical": "Question papers",
        "aliases": {"question paper", "question papers", "question_papers", "qp", "qps", "past papers", "exam papers", "exams", "test papers"},
        "name_patterns": [
            r"question[\s_-]*papers?", r"\bqps?\b", r"past[\s_-]*papers?", r"exam[\s_-]*papers?",
            r"mid[\s_-]*term", r"end[\s_-]*sem", r"sample[\s_-]*papers?", r"model[\s_-]*papers?",
            r"mock[\s_-]*tests?", r"previous[\s_-]*year", r"\bpyqs?\b", r"\bexam\b", r"\bquiz\b",
        ],
        "content_keywords": {
            "question": 2.2, "questions": 2.4, "marks": 2.8, "max": 1.6, "answer": 2.0,
            "attempt": 2.4, "section": 1.4, "duration": 2.0, "examination": 2.8,
            "midterm": 3.0, "semester": 1.8, "time": 1.2, "hours": 1.6,
        },
        "strip_words": {"question", "paper", "papers", "qp", "qps", "past", "exam", "exams", "midterm", "endsem", "sample", "model", "mock", "test", "quiz", "pyq", "previous"},
    },
    {
        "canonical": "Books",
        "aliases": {"book", "books", "textbook", "textbooks", "ebook", "ebooks", "e-books", "manuals", "guides"},
        "name_patterns": [
            r"\btext[\s_-]*books?\b", r"\be[\s_-]*books?\b", r"\bbooks?\b", r"\bhandbook\b",
            r"\bmanual\b", r"\bedition\b", r"\bguide\b",
        ],
        "content_keywords": {
            "isbn": 3.4, "edition": 2.8, "preface": 2.8, "chapter": 2.2, "publisher": 2.6,
            "copyright": 1.8, "bibliography": 2.2, "glossary": 2.4, "handbook": 2.6, "manual": 2.2,
        },
        "strip_words": {"book", "books", "textbook", "textbooks", "ebook", "ebooks", "handbook", "manual", "edition", "guide"},
    },
    {
        "canonical": "Presentations",
        "aliases": {"presentation", "presentations", "slides", "ppt", "ppts", "decks", "lectures", "lecture slides"},
        "name_patterns": [
            r"\bslides?\b", r"\bpresentation\b", r"\bpptx?\b", r"\bdeck\b", r"lecture[\s_-]*slides?",
        ],
        "content_keywords": {
            "slide": 2.6, "agenda": 2.0, "overview": 1.6, "objectives": 1.8, "presentation": 2.6,
        },
        "strip_words": {"slide", "slides", "presentation", "presentations", "ppt", "pptx", "deck", "lecture", "lectures"},
    },
    {
        "canonical": "Notes",
        "aliases": {"note", "notes", "study notes", "handouts", "revision", "cheatsheets", "summaries"},
        "name_patterns": [
            r"\bnotes?\b", r"\bhandouts?\b", r"\bsummar(y|ies)\b", r"cheat[\s_-]*sheet",
            r"\brevision\b", r"study[\s_-]*guide",
        ],
        "content_keywords": {
            "notes": 2.4, "summary": 1.8, "key": 1.2, "points": 1.6, "definition": 2.0,
            "formula": 2.2, "theorem": 2.2, "overview": 1.4, "revision": 2.4,
        },
        "strip_words": {"note", "notes", "handout", "handouts", "summary", "summaries", "cheatsheet", "revision"},
    },
    {
        "canonical": "Assignments & Labs",
        "aliases": {"assignment", "assignments", "lab", "labs", "homework", "practicals", "worksheets", "tutorials"},
        "name_patterns": [
            r"\bassignments?\b", r"\bhomework\b", r"\bhw\d*\b", r"\blabs?\b", r"\bpracticals?\b",
            r"\bworksheets?\b", r"\bexercises?\b", r"\btutorials?\b",
        ],
        "content_keywords": {
            "assignment": 3.0, "homework": 3.0, "lab": 2.2, "experiment": 2.2, "objective": 1.8,
            "submit": 2.0, "submission": 2.4, "exercise": 2.2, "task": 1.4,
        },
        "strip_words": {"assignment", "assignments", "homework", "lab", "labs", "practical", "practicals", "worksheet", "exercise", "tutorial"},
    },
    {
        "canonical": "Syllabus",
        "aliases": {"syllabus", "curriculum", "course outline"},
        "name_patterns": [r"\bsyllabus\b", r"\bcurriculum\b", r"course[\s_-]*outline"],
        "content_keywords": {"syllabus": 3.4, "credits": 2.4, "prerequisites": 2.8, "outcomes": 2.2, "grading": 2.4},
        "strip_words": {"syllabus", "curriculum", "outline"},
    },
    {
        "canonical": "Invoices & Receipts",
        "aliases": {"invoice", "invoices", "receipt", "receipts", "bills", "billing", "tax", "finance"},
        "name_patterns": [
            r"\binvoices?\b", r"\breceipts?\b", r"\bbills?\b", r"\bpayslips?\b",
            r"\btax\b", r"\bstatements?\b", r"\bexpenses?\b",
        ],
        "content_keywords": {
            "invoice": 3.2, "receipt": 3.2, "subtotal": 2.8, "gst": 2.8, "vat": 2.8,
            "tax": 2.6, "billing": 2.4, "payment": 2.0, "salary": 2.6, "payroll": 2.8,
        },
        "strip_words": {"invoice", "invoices", "receipt", "receipts", "bill", "bills", "payslip", "statement", "tax"},
    },
    {
        "canonical": "Legal & Contracts",
        "aliases": {"legal", "contract", "contracts", "agreements", "policies", "nda"},
        "name_patterns": [r"\bcontracts?\b", r"\bagreements?\b", r"\bnda\b", r"\blease\b", r"\bpolicy\b"],
        "content_keywords": {
            "agreement": 3.0, "contract": 3.0, "nda": 3.2, "liability": 2.8, "clause": 2.6, "hereby": 2.8,
        },
        "strip_words": {"contract", "contracts", "agreement", "agreements", "nda", "lease", "policy"},
    },
    {
        "canonical": "Reports & Proposals",
        "aliases": {"report", "reports", "proposals", "meetings", "minutes", "presentations & reports"},
        "name_patterns": [r"\breports?\b", r"\bproposals?\b", r"\broadmap\b", r"\bminutes\b", r"\bagenda\b"],
        "content_keywords": {
            "report": 2.2, "quarterly": 2.6, "proposal": 2.6, "executive": 2.4, "milestone": 2.4, "stakeholder": 2.6,
        },
        "strip_words": {"report", "reports", "proposal", "proposals", "roadmap", "minutes", "agenda"},
    },
    {
        "canonical": "Resumes & Personal",
        "aliases": {"resume", "resumes", "cv", "career", "certificates", "personal"},
        "name_patterns": [r"\bresumes?\b", r"\bcv\b", r"cover[\s_-]*letter", r"\bcertificates?\b", r"\bpassport\b"],
        "content_keywords": {
            "resume": 3.2, "curriculum": 2.8, "vitae": 2.8, "employment": 2.4, "experience": 1.8, "certificate": 2.6,
        },
        "strip_words": {"resume", "resumes", "cv", "certificate", "certificates"},
    },
    {
        "canonical": "Spreadsheets & Data",
        "aliases": {"data", "datasets", "spreadsheets", "tables", "csv", "excel"},
        "name_patterns": [r"\bdatasets?\b", r"\bspreadsheets?\b", r"\bmetrics\b", r"\binventory\b"],
        "content_keywords": {"dataset": 2.6, "columns": 2.2, "rows": 2.0, "analytics": 2.2, "inventory": 2.2},
        "strip_words": {"dataset", "datasets", "spreadsheet", "spreadsheets", "data"},
    },
    {
        "canonical": "Programs",
        "aliases": {"programs", "program", "programming", "code", "code & scripts", "scripts"},
        "name_patterns": [r"\bscripts?\b", r"\bprograms?\b"],
        "content_keywords": {"import": 2.0, "function": 2.2, "def": 2.2, "class": 1.8, "const": 2.2, "return": 1.6},
        "strip_words": {"script", "scripts", "code"},
    },
    {
        "canonical": "Photos & Images",
        "aliases": {"photo", "photos", "images", "pictures", "screenshots", "graphics"},
        "name_patterns": [r"screenshot", r"screen[\s_-]*shot", r"\bsnip\b", r"\bphoto", r"^img[_-]", r"^dsc[_-]", r"^pxl[_-]"],
        "content_keywords": {},
        "strip_words": {"screenshot", "capture", "snip", "photo", "image", "img"},
    },
    {
        "canonical": "Audio & Recordings",
        "aliases": {"audio", "music", "recordings", "podcasts"},
        "name_patterns": [r"\brecording\b", r"\bpodcast\b", r"\bvoice\b"],
        "content_keywords": {},
        "strip_words": {"recording", "podcast", "audio"},
    },
    {
        "canonical": "Videos",
        "aliases": {"video", "videos", "movies", "clips", "screen recordings"},
        "name_patterns": [r"\bvideo\b", r"\brecording\b", r"\bdemo\b"],
        "content_keywords": {},
        "strip_words": {"video", "demo"},
    },
    {
        "canonical": "Archives",
        "aliases": {"archive", "archives", "backups", "zip", "compressed"},
        "name_patterns": [r"\bbackup\b", r"\barchive\b"],
        "content_keywords": {},
        "strip_words": {"backup", "archive"},
    },
    {
        "canonical": "Installers",
        "aliases": {"installer", "installers", "setup", "packages", "software"},
        "name_patterns": [r"\bsetup\b", r"\binstaller\b"],
        "content_keywords": {},
        "strip_words": {"setup", "installer"},
    },
]

_ALL_MATERIAL_STRIP_WORDS = set().union(*(d["strip_words"] for d in MATERIAL_DEFINITIONS))


def _sanitize_folder_segment(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", (name or "").strip()).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:54] or "General"


def _norm_key(name: str) -> str:
    return re.sub(r"[\s_-]+", " ", (name or "").lower()).strip()


def _compute_sha256(path: Path) -> str | None:
    hasher = hashlib.sha256()
    try:
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()
    except Exception:
        return None


def _match_material_alias(folder_name: str) -> str | None:
    nk = _norm_key(folder_name)
    for mdef in MATERIAL_DEFINITIONS:
        if nk in mdef["aliases"] or nk == _norm_key(mdef["canonical"]):
            return mdef["canonical"]
    return None


def _inventory_existing_folders(
    discovered: list[tuple[Path, Path]],
) -> dict[str, Any]:
    """Build inventory of existing folder names to maximize reuse and detect scattered folders."""
    folder_counts: Counter[str] = Counter()
    folder_display_votes: dict[str, Counter[str]] = defaultdict(Counter)
    material_locations: dict[str, set[str]] = defaultdict(set)
    existing_material_names: dict[str, str] = {}
    existing_subject_names: dict[str, str] = {}

    for src_root, fpath in discovered:
        try:
            rel_parts = fpath.relative_to(src_root).parts[:-1]
        except ValueError:
            continue
        for idx, part in enumerate(rel_parts):
            nk = _norm_key(part)
            if not nk or nk in GENERIC_NOISE_DIRS:
                continue
            folder_counts[nk] += 1
            folder_display_votes[nk][part] += 1
            mat = _match_material_alias(part)
            if mat:
                parent_sig = "/".join(rel_parts[:idx]) or "<root>"
                material_locations[mat].add(parent_sig)
                # Keep the most frequent exact spelling user already has!
                best_spelling = folder_display_votes[nk].most_common(1)[0][0]
                existing_material_names.setdefault(mat, best_spelling)
            else:
                best_spelling = folder_display_votes[nk].most_common(1)[0][0]
                existing_subject_names[nk] = best_spelling

    # Resolve dominant user spelling for each material folder
    for mat, locs in material_locations.items():
        # Find most common user folder spelling matching this material
        best_count = -1
        best_name = mat
        for mdef in MATERIAL_DEFINITIONS:
            if mdef["canonical"] != mat:
                continue
            for alias in (*mdef["aliases"], _norm_key(mat)):
                if alias in folder_display_votes:
                    top_spell, cnt = folder_display_votes[alias].most_common(1)[0]
                    if cnt > best_count:
                        best_count = cnt
                        best_name = top_spell
        existing_material_names[mat] = best_name

    return {
        "existing_material_names": existing_material_names,  # canonical_mat -> user's exact folder name
        "existing_subject_names": existing_subject_names,    # norm_key -> user's exact folder name
        "material_locations": {k: len(v) for k, v in material_locations.items()},
        "folder_counts": dict(folder_counts),
    }


def _detect_project_roots(discovered: list[tuple[Path, Path]]) -> dict[Path, str]:
    """Identify software project directories (by marker files or majority source code)."""
    dir_files: dict[Path, list[Path]] = defaultdict(list)
    for src_root, fpath in discovered:
        if fpath.parent != src_root:
            dir_files[fpath.parent].append(fpath)

    marker_roots: set[Path] = set()
    for folder, flist in dir_files.items():
        has_marker = any(
            f.name.lower() in PROJECT_MARKER_FILES or f.suffix.lower() in PROJECT_MARKER_EXTS
            for f in flist
        )
        code_cnt = sum(1 for f in flist if f.suffix.lower() in CODE_EXTENSIONS)
        if has_marker or (len(flist) >= 2 and code_cnt / len(flist) >= 0.5):
            marker_roots.add(folder)

    # Collapse nested project subfolders (e.g. MyApp/src) under the highest detected project root
    project_roots: dict[Path, str] = {}
    for folder in sorted(marker_roots, key=lambda p: len(p.parts)):
        ancestor = next((p for p in folder.parents if p in project_roots), None)
        if ancestor is None:
            project_roots[folder] = folder.name
    return project_roots


def _find_project_for_file(fpath: Path, project_roots: dict[Path, str]) -> str | None:
    for parent in fpath.parents:
        if parent in project_roots:
            return project_roots[parent]
    return None


def _detect_material_from_name_and_ext(stem: str, ext: str) -> tuple[str | None, float, str]:
    """Tier 2: Identify material type from filename and extension."""
    stem_clean = re.sub(r"[_.-]+", " ", stem).lower()
    is_doc_format = ext in NON_PROGRAM_DOC_EXTENSIONS

    for mdef in MATERIAL_DEFINITIONS:
        # Never classify PDF/DOCX/PPTX documents as Programs just because filename contains 'programs'
        if mdef["canonical"] == "Programs" and is_doc_format:
            continue
        for pat in mdef["name_patterns"]:
            if re.search(pat, stem_clean, flags=re.IGNORECASE):
                return (mdef["canonical"], 0.9, f"Filename matches '{mdef['canonical']}' pattern")

    if ext in SLIDE_EXTENSIONS:
        return ("Presentations", 0.92, f"Presentation format ({ext})")
    if ext in EBOOK_EXTENSIONS:
        return ("Books", 0.92, f"E-book format ({ext})")
    if ext in DATA_EXTENSIONS:
        return ("Spreadsheets & Data", 0.88, f"Structured data format ({ext})")
    if ext in CODE_EXTENSIONS:
        return ("Programs", 0.88, f"Source/config format ({ext})")
    if ext in IMAGE_EXTENSIONS:
        return ("Photos & Images", 0.88, f"Image format ({ext})")
    if ext in AUDIO_EXTENSIONS:
        return ("Audio & Recordings", 0.9, f"Audio format ({ext})")
    if ext in VIDEO_EXTENSIONS:
        return ("Videos", 0.9, f"Video format ({ext})")
    if ext in ARCHIVE_EXTENSIONS:
        return ("Archives", 0.86, f"Archive format ({ext})")
    if ext in INSTALLER_EXTENSIONS:
        return ("Installers", 0.94, f"Installer/package format ({ext})")
    return (None, 0.0, "")


def _extract_subject_from_filename(
    stem: str,
    existing_subject_names: dict[str, str],
) -> tuple[str | None, float, str]:
    """Extract subject/topic from filename tokens, matching existing subject folders first."""
    cleaned = re.sub(r"[_.\-]+", " ", stem)
    # Remove bracketed noise or trailing version markers
    cleaned_lower = cleaned.lower()

    # 1) Direct substring/token match against existing subject folders (longest match wins)
    sorted_subjects = sorted(existing_subject_names.items(), key=lambda kv: len(kv[0]), reverse=True)
    for norm_subj, exact_subj in sorted_subjects:
        if len(norm_subj) < 2:
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(norm_subj)}(?![a-z0-9])", cleaned_lower):
            return (exact_subj, 0.92, f"Filename matches existing folder '{exact_subj}'")

    # 2) Strip material keywords, noise words, and standalone numbers/dates
    raw_words = re.findall(r"[A-Za-z][A-Za-z0-9&']*", cleaned)
    meaningful: list[str] = []
    for w in raw_words:
        wl = w.lower()
        if wl in _ALL_MATERIAL_STRIP_WORDS or wl in GENERIC_FILENAME_NOISE:
            continue
        if re.fullmatch(r"(?:20\d{2}|19\d{2}|\d+)", wl):
            continue
        if len(wl) < 2:
            continue
        meaningful.append(w)

    if not meaningful:
        return (None, 0.0, "")

    # Preserve uppercase acronyms (DBMS, OS, AI, ML), title-case normal words
    formatted = [w if (w.isupper() and len(w) <= 6) else w.capitalize() for w in meaningful[:3]]
    candidate = _sanitize_folder_segment(" ".join(formatted))
    return (candidate, 0.72, f"Subject inferred from filename tokens ({candidate})")


def _detect_material_from_content(tokens: list[str], ext: str, metadata: dict[str, Any]) -> tuple[str, float, str]:
    """Tier 3 fallback: infer material type from extracted file content."""
    if ext in ARCHIVE_EXTENSIONS:
        inner = metadata.get("inner_extensions", {})
        if inner:
            total = max(1, sum(inner.values()))
            code_hits = sum(c for e, c in inner.items() if e in CODE_EXTENSIONS)
            img_hits = sum(c for e, c in inner.items() if e in IMAGE_EXTENSIONS)
            if code_hits / total >= 0.45:
                return ("Programs", 0.85, "Archive contents are primarily source code")
            if img_hits / total >= 0.45:
                return ("Photos & Images", 0.85, "Archive contents are primarily images")
        return ("Archives", 0.78, "Compressed archive")

    tf = Counter(tokens)
    best_mat = "Notes" if ext in DOC_EXTENSIONS else "Other"
    best_score = 0.0
    best_hits: list[str] = []

    for mdef in MATERIAL_DEFINITIONS:
        # Documents (.pdf, .docx, etc.) with programming notes must stay Notes/Books, never Programs
        if mdef["canonical"] == "Programs" and ext not in CODE_EXTENSIONS:
            continue
        ckw: dict[str, float] = mdef["content_keywords"]
        if not ckw:
            continue
        score = 0.0
        hits: list[str] = []
        for tok, cnt in tf.items():
            w = ckw.get(tok)
            if w:
                score += w * (1.0 + math.log1p(cnt))
                hits.append(tok)
        if score > best_score:
            best_score = score
            best_mat = mdef["canonical"]
            best_hits = hits[:4]

    if best_score >= 2.2:
        conf = round(min(0.95, 0.62 + best_score / 25.0), 2)
        return (best_mat, conf, f"Content matched '{best_mat}' (keywords: {', '.join(best_hits)})")

    if ext in DOC_EXTENSIONS:
        return ("Notes", 0.58, "General document content")
    return ("Other", 0.45, "Unclassified file type/content")


def _extract_subject_from_content(
    tokens: list[str],
    metadata: dict[str, Any],
    existing_subject_names: dict[str, str],
    text_sample: str,
) -> tuple[str | None, float, str]:
    """Tier 3 fallback: infer subject from content against existing folders or title/keywords."""
    sample_lower = text_sample.lower()
    for norm_subj, exact_subj in sorted(existing_subject_names.items(), key=lambda kv: len(kv[0]), reverse=True):
        if len(norm_subj) < 3:
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(norm_subj)}(?![a-z0-9])", sample_lower):
            return (exact_subj, 0.84, f"File content mentions existing folder '{exact_subj}'")

    title = str(metadata.get("title") or metadata.get("subject") or "").strip()
    if title:
        subj, conf, _ = _extract_subject_from_filename(title, existing_subject_names)
        if subj:
            return (subj, max(0.75, conf), f"Subject inferred from document metadata title '{title[:40]}'")

    filtered = [
        t for t in tokens
        if t not in _ALL_MATERIAL_STRIP_WORDS and t not in GENERIC_FILENAME_NOISE and not t.isdigit() and len(t) >= 3
    ]
    if filtered:
        top = [w.capitalize() for w, _ in Counter(filtered).most_common(2)]
        label = _sanitize_folder_segment(" ".join(top))
        return (label, 0.6, f"Subject inferred from content top terms ({', '.join(top)})")
    return (None, 0.0, "")


def _cluster_ambiguous_subjects_tfidf(
    scanned: list[ScannedFile],
    token_lists: dict[str, list[str]],
    existing_subject_names: dict[str, str],
    similarity_threshold: float = 0.27,
) -> None:
    """Cluster files whose subject was only content-inferred (or General) using TF-IDF."""
    eligible = [
        sf for sf in scanned
        if sf.analysis_tier == "content_inspection"
        and len(token_lists.get(sf.id, [])) >= 6
        and _norm_key(sf.subject_topic) not in existing_subject_names
    ]
    if len(eligible) < 2:
        return

    df: Counter[str] = Counter()
    for sf in eligible:
        df.update(set(token_lists[sf.id]))

    n_docs = len(eligible)
    vectors: dict[str, dict[str, float]] = {}
    for sf in eligible:
        tf = Counter(token_lists[sf.id])
        vec: dict[str, float] = {}
        for tok, count in tf.items():
            if tok in _ALL_MATERIAL_STRIP_WORDS or tok in GENERIC_FILENAME_NOISE:
                continue
            if n_docs >= 5 and df[tok] < 2:
                continue
            if n_docs >= 4 and df[tok] > n_docs * 0.85:
                continue
            idf = math.log((n_docs + 1.0) / (df[tok] + 1.0)) + 1.0
            vec[tok] = (1.0 + math.log(count)) * idf
        norm = math.sqrt(sum(v * v for v in vec.values()))
        if norm > 0:
            vectors[sf.id] = {k: v / norm for k, v in vec.items()}

    clusters: list[dict[str, Any]] = []
    for sf in eligible:
        vec = vectors.get(sf.id)
        if not vec:
            continue
        best_idx = -1
        best_sim = similarity_threshold
        for idx, cl in enumerate(clusters):
            c_vec = cl["centroid"]
            sim = sum(val * c_vec.get(k, 0.0) for k, val in vec.items())
            if sim >= best_sim:
                best_sim = sim
                best_idx = idx
        if best_idx == -1:
            clusters.append({"members": [sf], "sum_vec": dict(vec), "centroid": dict(vec)})
        else:
            cl = clusters[best_idx]
            cl["members"].append(sf)
            for k, v in vec.items():
                cl["sum_vec"][k] = cl["sum_vec"].get(k, 0.0) + v
            norm = math.sqrt(sum(v * v for v in cl["sum_vec"].values()))
            if norm > 0:
                cl["centroid"] = {k: v / norm for k, v in cl["sum_vec"].items()}

    for cl in clusters:
        members: list[ScannedFile] = cl["members"]
        if len(members) < 2:
            continue
        top_terms = [
            term for term, _ in sorted(cl["centroid"].items(), key=lambda kv: kv[1], reverse=True)
            if len(term) >= 3 and not term.isdigit()
        ][:2]
        if not top_terms:
            continue
        cluster_label = _sanitize_folder_segment(" ".join(t.capitalize() for t in top_terms))
        for sf in members:
            sf.subject_topic = cluster_label
            sf.keywords = list(dict.fromkeys([*top_terms, *sf.keywords]))[:6]
            sf.confidence = round(max(sf.confidence, 0.78), 2)
            sf.reason = f"{sf.reason} • Content-clustered with {len(members) - 1} related file(s) ({cluster_label})"


def _resolve_folder_name(
    canonical_or_name: str,
    existing_map: dict[str, str],
) -> tuple[str, bool]:
    """Return (folder_name, reuses_existing) preferring existing folder names."""
    if canonical_or_name in existing_map:
        return (existing_map[canonical_or_name], True)
    nk = _norm_key(canonical_or_name)
    if nk in existing_map:
        return (existing_map[nk], True)
    return (_sanitize_folder_segment(canonical_or_name), False)


def _evaluate_strategies(
    scanned: list[ScannedFile],
    inventory: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate Material-wise vs Subject-wise hierarchies and recommend the best fit."""
    existing_mat = inventory["existing_material_names"]
    existing_subj = inventory["existing_subject_names"]
    mat_locations = inventory["material_locations"]

    strategies: dict[str, dict[str, Any]] = {}
    for strat_key in ("material_first", "subject_first"):
        top_folders: set[str] = set()
        full_folders: set[str] = set()
        reused_folders: set[str] = set()
        new_folders: set[str] = set()
        files_to_move = 0
        already_in_place = 0
        sub_per_top: dict[str, set[str]] = defaultdict(set)

        for sf in scanned:
            mat_name, mat_reused = _resolve_folder_name(sf.material_type, existing_mat)
            subj_name, subj_reused = _resolve_folder_name(sf.subject_topic, existing_subj)

            if strat_key == "material_first":
                top, top_reused = mat_name, mat_reused
                sub, sub_reused = subj_name, subj_reused
            else:
                top, top_reused = subj_name, subj_reused
                sub, sub_reused = mat_name, mat_reused

            top_folders.add(top)
            full_path = f"{top}/{sub}"
            full_folders.add(full_path)
            sub_per_top[top].add(sub)

            if top_reused:
                reused_folders.add(top)
            else:
                new_folders.add(top)
            if sub_reused:
                reused_folders.add(f"{top}/{sub}")
            else:
                new_folders.add(f"{top}/{sub}")

            target_rel = f"{top}/{sub}/{sf.name}".replace("\\", "/")
            if sf.current_rel_path.replace("\\", "/").lower() == target_rel.lower():
                already_in_place += 1
            else:
                files_to_move += 1

        avg_subfolders = round(sum(len(v) for v in sub_per_top.values()) / max(1, len(top_folders)), 2)
        strategies[strat_key] = {
            "key": strat_key,
            "label": "Material-wise → Subject" if strat_key == "material_first" else "Subject-wise → Material",
            "top_folder_count": len(top_folders),
            "total_folder_count": len(full_folders),
            "avg_subfolders_per_top": avg_subfolders,
            "reused_count": len(reused_folders),
            "new_count": len(new_folders),
            "files_to_move": files_to_move,
            "already_in_place": already_in_place,
        }

    # Decide recommendation intelligently
    distinct_materials = {sf.material_type for sf in scanned}
    distinct_subjects = {sf.subject_topic for sf in scanned if sf.subject_topic != "General"}
    scattered_mats = [m for m, loc_cnt in mat_locations.items() if loc_cnt >= 2]
    loose_files = sum(1 for sf in scanned if sf.current_folder == "(root)")

    mat_score = 0.0
    subj_score = 0.0
    reasons: list[str] = []

    if scattered_mats:
        mat_score += 3.0 * len(scattered_mats)
        reasons.append(
            f"consolidates scattered material folders ({', '.join(scattered_mats[:3])}) found across multiple locations"
        )

    if loose_files > 0 and len(distinct_materials) <= max(1, len(distinct_subjects)):
        mat_score += 1.5

    m_stats = strategies["material_first"]
    s_stats = strategies["subject_first"]

    if len(distinct_materials) < len(distinct_subjects) and len(distinct_materials) >= 2:
        mat_score += 2.0
        reasons.append(f"creates a cleaner top level ({m_stats['top_folder_count']} material groups vs {s_stats['top_folder_count']} subjects)")
    elif len(distinct_subjects) >= 2 and len(distinct_subjects) <= len(distinct_materials):
        subj_score += 2.0

    # Reward keeping existing well-structured folders intact (fewer moves & fewer new folders)
    if s_stats["files_to_move"] + 2 < m_stats["files_to_move"] and not scattered_mats:
        subj_score += 2.5
    if s_stats["new_count"] < m_stats["new_count"] and not scattered_mats:
        subj_score += 1.5
    elif m_stats["new_count"] <= s_stats["new_count"]:
        mat_score += 1.0

    # When subjects are mostly unknown ("General"), material_first is clearly better
    general_ratio = sum(1 for sf in scanned if sf.subject_topic == "General") / max(1, len(scanned))
    if general_ratio > 0.45:
        mat_score += 2.5
        reasons.append("many files share clear material types without distinct subject folders")

    recommended = "material_first" if mat_score >= subj_score else "subject_first"

    if recommended == "material_first":
        summary_reason = (
            "Recommended Material-wise → Subject: "
            + ("; ".join(reasons) if reasons else "organizes shared resource types cleanly at top level with subject subfolders")
            + f". Reuses {m_stats['reused_count']} existing folder name(s) and creates {m_stats['new_count']} new folder(s)."
        )
    else:
        summary_reason = (
            f"Recommended Subject-wise → Material: your files are strongly anchored around {len(distinct_subjects)} distinct subject/topic folder(s) "
            f"with minimal material fragmentation. Reuses {s_stats['reused_count']} existing folder name(s) and minimizes moves ({s_stats['files_to_move']} files moved)."
        )

    return {
        "recommended_strategy": recommended,
        "reason": summary_reason,
        "scattered_material_folders": scattered_mats,
        "strategies": strategies,
    }


def apply_strategy_to_files(
    files: list[dict[str, Any]],
    strategy: str,
    destination_root: str,
    existing_material_names: dict[str, str] | None = None,
    existing_subject_names: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Assign category/subgroup/proposed_folder on file dicts for the chosen strategy."""
    mat_map = existing_material_names or {}
    subj_map = existing_subject_names or {}
    dest_root = Path(destination_root)

    for f in files:
        mat_name, mat_reused = _resolve_folder_name(f.get("material_type", "Other"), mat_map)
        subj_name, subj_reused = _resolve_folder_name(f.get("subject_topic", "General"), subj_map)
        if strategy == "subject_first":
            top, top_reused = subj_name, subj_reused
            sub, sub_reused = mat_name, mat_reused
        else:
            top, top_reused = mat_name, mat_reused
            sub, sub_reused = subj_name, subj_reused

        f["category"] = top
        f["subgroup"] = sub
        f["reuses_existing_top"] = top_reused
        f["reuses_existing_sub"] = sub_reused
        f["proposed_folder"] = f"{top}/{sub}"
        f["proposed_path"] = str(dest_root / top / sub / f["name"])
    return files


def scan_and_analyze(
    source_dirs: list[str],
    destination_root: str | None = None,
    recursive: bool = True,
    max_files: int | None = None,
    ignored_dirs: set[str] | None = None,
    include_hidden: bool = False,
    in_place: bool = True,
    analysis_mode: str = "smart_tiered",
    detect_duplicates: bool = True,
    progress_cb: Callable[[int, str], None] | None = None,
) -> dict[str, Any]:
    """Scan all files (no cap by default), classify via Folder/Filename -> Content fallback, and recommend hierarchy."""
    ignore_set = {d.lower() for d in (ignored_dirs or DEFAULT_IGNORED_DIRS)}
    valid_sources = [Path(s).expanduser().resolve() for s in source_dirs if Path(s).expanduser().is_dir()]
    if not valid_sources:
        raise ValueError("No valid source folders found to scan.")

    if in_place or not destination_root or not destination_root.strip():
        dest_path_resolved = valid_sources[0]
        in_place_mode = True
    else:
        dest_path_resolved = Path(destination_root).expanduser().resolve()
        in_place_mode = dest_path_resolved in valid_sources

    discovered: list[tuple[Path, Path]] = []
    seen_resolved: set[str] = set()
    scan_warnings: list[str] = []
    effective_cap = max_files if (max_files is not None and max_files > 0) else None

    for root in valid_sources:
        if not recursive:
            try:
                for entry in root.iterdir():
                    if entry.is_file():
                        if not include_hidden and entry.name.startswith("."):
                            continue
                        res = str(entry.resolve())
                        if res not in seen_resolved:
                            seen_resolved.add(res)
                            discovered.append((root, entry))
            except PermissionError:
                scan_warnings.append(f"Permission denied reading: {root}")
            continue

        for dirpath, dirnames, filenames in os.walk(root):
            current_dir = Path(dirpath)
            # Only skip destination_root if organizing into a separate output directory
            if not in_place_mode and (
                current_dir.resolve() == dest_path_resolved
                or dest_path_resolved in current_dir.resolve().parents
            ):
                dirnames[:] = []
                continue

            filtered_dirs: list[str] = []
            for d in dirnames:
                if d.lower() in ignore_set:
                    continue
                if not include_hidden and d.startswith("."):
                    continue
                candidate = (current_dir / d).resolve()
                if not in_place_mode and candidate == dest_path_resolved:
                    continue
                filtered_dirs.append(d)
            dirnames[:] = filtered_dirs

            for fname in filenames:
                if not include_hidden and fname.startswith("."):
                    continue
                fpath = current_dir / fname
                try:
                    res = str(fpath.resolve())
                except Exception:
                    continue
                if res not in seen_resolved:
                    seen_resolved.add(res)
                    discovered.append((root, fpath))
                if effective_cap and len(discovered) >= effective_cap:
                    scan_warnings.append(f"Stopped at optional limit of {effective_cap} files.")
                    break
            if effective_cap and len(discovered) >= effective_cap:
                break

    # Build inventory of existing folders & detect software project folders BEFORE classifying files
    inventory = _inventory_existing_folders(discovered)
    project_roots = _detect_project_roots(discovered)
    existing_mat_names = inventory["existing_material_names"]
    existing_subj_names = inventory["existing_subject_names"]

    scanned_files: list[ScannedFile] = []
    token_lists: dict[str, list[str]] = {}
    size_buckets: dict[int, list[ScannedFile]] = defaultdict(list)

    for idx, (src_root, fpath) in enumerate(discovered):
        if progress_cb and idx % 20 == 0:
            progress_cb(idx + 1, fpath.name)

        try:
            st = fpath.stat()
        except Exception as exc:
            scan_warnings.append(f"Could not stat {fpath}: {exc}")
            continue

        ext = fpath.suffix.lower()
        rel_path_obj = fpath.relative_to(src_root)
        rel_parts = rel_path_obj.parts[:-1]
        current_folder = "/".join(rel_parts) if rel_parts else "(root)"
        current_rel_path = "/".join(rel_path_obj.parts)

        # Tier 0: Software project folder cohesion (excludes PDF/Word/Slide study docs)
        project_name = _find_project_for_file(fpath, project_roots)
        if project_name and ext not in NON_PROGRAM_DOC_EXTENSIONS:
            file_id = uuid.uuid4().hex[:12]
            mod_iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
            kw_list = tokenize(f"{project_name} {fpath.stem.replace('_', ' ')}")[:6]
            token_lists[file_id] = kw_list
            sf = ScannedFile(
                id=file_id,
                path=str(fpath.resolve()),
                source_root=str(src_root),
                current_rel_path=current_rel_path,
                current_folder=current_folder,
                name=fpath.name,
                stem=fpath.stem,
                extension=ext,
                size=st.st_size,
                modified_ts=st.st_mtime,
                modified_iso=mod_iso,
                analysis_tier="folder_context",
                extractor_used="project_detector",
                text_snippet=f"Project file inside '{project_name}' ({current_rel_path})",
                metadata={"project_folder": project_name},
                keywords=kw_list,
                material_type="Programs",
                subject_topic=project_name,
                confidence=0.95,
                reason=f"Project file inside detected project folder '{project_name}'",
                approved=True,
                warnings=[],
            )
            scanned_files.append(sf)
            if detect_duplicates and st.st_size > 0:
                size_buckets[st.st_size].append(sf)
            continue

        # Tier 1: Folder context
        folder_mat: str | None = None
        folder_subj: str | None = None
        for part in rel_parts:
            nk = _norm_key(part)
            if not nk or nk in GENERIC_NOISE_DIRS:
                continue
            mat_match = _match_material_alias(part)
            if mat_match:
                if not (mat_match == "Programs" and ext in NON_PROGRAM_DOC_EXTENSIONS):
                    folder_mat = mat_match
            elif nk in existing_subj_names:
                folder_subj = existing_subj_names[nk]

        # Tier 2: Filename & extension signals
        name_mat, name_mat_conf, name_mat_reason = _detect_material_from_name_and_ext(fpath.stem, ext)
        name_subj, name_subj_conf, name_subj_reason = _extract_subject_from_filename(fpath.stem, existing_subj_names)

        # Combine Tier 1 + Tier 2
        resolved_mat = name_mat if (name_mat and name_mat_conf >= 0.85) else (folder_mat or name_mat)
        resolved_subj = name_subj if (name_subj and name_subj_conf >= 0.85) else (folder_subj or name_subj)

        reasons: list[str] = []
        if folder_mat and folder_mat == resolved_mat:
            reasons.append(f"Existing folder context '{existing_mat_names.get(folder_mat, folder_mat)}'")
        elif name_mat_reason and resolved_mat == name_mat:
            reasons.append(name_mat_reason)

        if folder_subj and folder_subj == resolved_subj:
            reasons.append(f"Existing subject folder '{folder_subj}'")
        elif name_subj_reason and resolved_subj == name_subj:
            reasons.append(name_subj_reason)

        tier_used = "folder_context" if (folder_mat or folder_subj) and not (name_mat_reason and not folder_mat) else "filename"
        extractor_used = "filename_folder"
        text_snippet = ""
        metadata: dict[str, Any] = {}
        keywords: list[str] = tokenize(f"{' '.join(rel_parts)} {fpath.stem.replace('_', ' ')}")[:6]
        warnings_list: list[str] = []
        confidence = 0.86 if (resolved_mat and resolved_subj) else 0.65

        # Tier 3: Content inspection only when needed (or if deep_content explicitly requested)
        needs_content = (
            analysis_mode == "deep_content"
            or resolved_mat is None
            or resolved_subj is None
            or (ext in ARCHIVE_EXTENSIONS and resolved_subj is None)
        )
        if needs_content:
            extracted = extract_file_content(fpath)
            extractor_used = extracted.extractor_used
            text_snippet = extracted.text_snippet
            metadata = extracted.metadata
            if extracted.extraction_error:
                warnings_list.append(f"Extraction note: {extracted.extraction_error}")

            file_id_temp_tokens = extracted.tokens
            if resolved_mat is None or analysis_mode == "deep_content":
                c_mat, c_mat_conf, c_mat_reason = _detect_material_from_content(extracted.tokens, ext, metadata)
                if resolved_mat is None or c_mat_conf > 0.82:
                    resolved_mat = c_mat
                    reasons.append(c_mat_reason)
                    confidence = max(confidence, c_mat_conf)
            if resolved_subj is None:
                c_subj, c_subj_conf, c_subj_reason = _extract_subject_from_content(
                    extracted.tokens, metadata, existing_subj_names, extracted.full_text_sample
                )
                if c_subj:
                    resolved_subj = c_subj
                    reasons.append(c_subj_reason)
                    confidence = max(confidence, c_subj_conf)

            if extracted.tokens:
                keywords = [w for w, _ in Counter(extracted.tokens).most_common(6)]
            tier_used = "content_inspection"
        else:
            file_id_temp_tokens = keywords

        final_mat = resolved_mat or "Other"
        final_subj = resolved_subj or "General"
        if not text_snippet:
            text_snippet = f"Resolved from {tier_used.replace('_', ' ')}: {current_rel_path}"

        file_id = uuid.uuid4().hex[:12]
        token_lists[file_id] = file_id_temp_tokens
        mod_iso = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")

        sf = ScannedFile(
            id=file_id,
            path=str(fpath.resolve()),
            source_root=str(src_root),
            current_rel_path=current_rel_path,
            current_folder=current_folder,
            name=fpath.name,
            stem=fpath.stem,
            extension=ext,
            size=st.st_size,
            modified_ts=st.st_mtime,
            modified_iso=mod_iso,
            analysis_tier=tier_used,
            extractor_used=extractor_used,
            text_snippet=text_snippet,
            metadata=metadata,
            keywords=keywords,
            material_type=final_mat,
            subject_topic=final_subj,
            confidence=round(min(0.99, confidence), 2),
            reason=" • ".join(reasons) if reasons else f"Classified as {final_mat} / {final_subj}",
            approved=True,
            warnings=warnings_list,
        )
        scanned_files.append(sf)
        if detect_duplicates and st.st_size > 0:
            size_buckets[st.st_size].append(sf)

    # Cluster ambiguous content-inspected files by TF-IDF
    _cluster_ambiguous_subjects_tfidf(scanned_files, token_lists, existing_subj_names)

    # Exact duplicate detection via size buckets + SHA-256
    dup_groups = 0
    dup_files = 0
    if detect_duplicates:
        for size, bucket in size_buckets.items():
            if len(bucket) < 2:
                continue
            by_hash: dict[str, list[ScannedFile]] = defaultdict(list)
            for sf in bucket:
                digest = _compute_sha256(Path(sf.path))
                if digest:
                    sf.sha256 = digest
                    by_hash[digest].append(sf)
            for digest, same in by_hash.items():
                if len(same) < 2:
                    continue
                dup_groups += 1
                same_sorted = sorted(same, key=lambda x: (x.modified_ts, len(x.path)))
                primary = same_sorted[0]
                group_tag = digest[:10]
                primary.duplicate_group = group_tag
                for dup in same_sorted[1:]:
                    dup_files += 1
                    dup.duplicate_group = group_tag
                    dup.duplicate_of = primary.path
                    dup.warnings.append(f"Exact duplicate of {primary.name}")

    # Evaluate Material-wise vs Subject-wise strategies and apply recommended default
    strategy_eval = _evaluate_strategies(scanned_files, inventory)
    recommended_strategy = strategy_eval["recommended_strategy"]

    file_dicts = [sf.to_dict() for sf in scanned_files]
    apply_strategy_to_files(
        file_dicts,
        strategy=recommended_strategy,
        destination_root=str(dest_path_resolved),
        existing_material_names=existing_mat_names,
        existing_subject_names=existing_subj_names,
    )

    tier_counts = Counter(f["analysis_tier"] for f in file_dicts)
    total_size = sum(f["size"] for f in file_dicts)

    return {
        "scan_id": uuid.uuid4().hex[:10],
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_dirs": [str(s) for s in valid_sources],
        "destination_root": str(dest_path_resolved),
        "in_place": in_place_mode,
        "analysis_mode": analysis_mode,
        "total_files": len(file_dicts),
        "total_size": total_size,
        "duplicate_groups": dup_groups,
        "duplicate_files": dup_files,
        "tier_counts": dict(tier_counts),
        "existing_inventory": inventory,
        "recommendation": strategy_eval,
        "active_strategy": recommended_strategy,
        "warnings": scan_warnings,
        "files": file_dicts,
    }
