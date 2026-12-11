# FileSortingUtility (ContentSort) — Offline Content-Based PC File Organizer

ContentSort scans folders on your PC, inspects file contents and metadata **100% offline**, groups files by topic and content similarity, lets you inspect, edit, and verify every proposed change in a local web UI, and then safely moves or copies them with a full **Undo** history.

## Features
- **Local Content Inspection (Zero External APIs):**
  - Reads text, Markdown, code, CSV/JSON, HTML, RTF, and emails (`.eml`).
  - Extracts text and metadata from Office files (`.docx`, `.xlsx`, `.pptx`, `.odt`, `.ods`, `.odp`), `.epub`, and `.pdf` (via `pypdf` with a built-in pure-Python fallback).
  - Inspects archive contents (`.zip`, `.tar`, `.gz`) to distinguish code, photo, and document archives.
  - Reads image dimensions/EXIF camera metadata and MP3 ID3 tags.
- **Offline Topic Categorization & TF-IDF Clustering:**
  - Categorizes files by actual content (Finance & Tax, Legal & Contracts, Work & Projects, Education & Research, Code & Engineering, Career & Identity, Photos & Images, etc.).
  - Runs TF-IDF cosine clustering within categories to automatically group related documents (e.g., files sharing a specific project or subject) and explains its reasoning for every file.
- **Exact Duplicate Detection:**
  - Flags exact SHA-256 duplicates across folders so you can skip or review them before organizing.
- **Human-in-the-Loop Verification & Dry-Run:**
  - Interactive folder tree, inline group renaming, bulk reassignment, content snippet inspector, and a full source → target dry-run diff with collision handling (`auto-rename`, `skip`, or `overwrite`).
- **Move or Copy + One-Click Undo:**
  - Every execution records a persistent JSON undo manifest under `.organizer_runs/` so you can roll back any run.

## Quick Start

Double-click `start.bat`, or run from a terminal:

```powershell
.venv\Scripts\python.exe app.py
```

Then open `http://127.0.0.1:8765` (it opens automatically by default).

## Running Tests

```powershell
.venv\Scripts\python.exe -m pytest -v
```
