"""Data structures for scan results, content analysis, organization plans, and undo logs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ExtractedContent:
    """Content and metadata extracted from a single file."""

    text_snippet: str = ""
    full_text_sample: str = ""
    extractor_used: str = "metadata"
    metadata: dict[str, Any] = field(default_factory=dict)
    tokens: list[str] = field(default_factory=list)
    extraction_error: str | None = None


@dataclass
class ScannedFile:
    """Represents a file discovered during scanning along with its proposed placement."""

    id: str
    path: str
    source_root: str
    current_rel_path: str
    current_folder: str
    name: str
    stem: str
    extension: str
    size: int
    modified_ts: float
    modified_iso: str
    sha256: str | None = None
    duplicate_of: str | None = None
    duplicate_group: str | None = None
    analysis_tier: str = "filename"  # "folder_context" | "filename" | "content_inspection"
    extractor_used: str = "filename_only"
    text_snippet: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    keywords: list[str] = field(default_factory=list)
    material_type: str = "Other"
    subject_topic: str = "General"
    category: str = "Other"
    subgroup: str = "General"
    proposed_folder: str = "Other/General"
    proposed_path: str = ""
    reuses_existing_top: bool = False
    reuses_existing_sub: bool = False
    confidence: float = 0.0
    reason: str = ""
    approved: bool = True
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PlanOperation:
    """A single planned or executed file move/copy operation."""

    file_id: str
    source_path: str
    target_path: str
    resolved_target_path: str
    action: str  # "move" or "copy"
    status: str  # "ready", "conflict_rename", "conflict_skip", "conflict_overwrite", "already_in_place", "done", "skipped", "error"
    category: str
    subgroup: str
    reason: str = ""
    error: str | None = None
    size: int = 0
    existed_before: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
