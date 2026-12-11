"""Offline content and metadata extractors for common file types."""

from __future__ import annotations

import email
import email.policy
import html
import io
import json
import re
import struct
import tarfile
import zipfile
import zlib
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from organizer.models import ExtractedContent

try:
    import pypdf  # type: ignore

    HAS_PYPDF = True
except Exception:
    HAS_PYPDF = False

MAX_TEXT_READ_BYTES = 128 * 1024  # 128 KB sample per text file
MAX_ARCHIVE_ENTRIES = 60
MAX_SAMPLE_CHARS = 8000
SNIPPET_CHARS = 360

TEXT_EXTENSIONS = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".xml", ".html",
    ".htm", ".css", ".scss", ".less", ".js", ".jsx", ".ts", ".tsx", ".mjs",
    ".cjs", ".py", ".pyw", ".ipynb", ".java", ".c", ".h", ".cpp", ".hpp", ".cs",
    ".go", ".rs", ".rb", ".php", ".swift", ".kt", ".kts", ".sql", ".sh", ".bash",
    ".ps1", ".psm1", ".bat", ".cmd", ".r", ".tex", ".bib", ".srt", ".vtt",
}

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tiff", ".tif", ".ico", ".heic", ".svg",
}

AUDIO_EXTENSIONS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".wma", ".opus"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v"}
ARCHIVE_EXTENSIONS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".whl", ".jar"}

STOP_WORDS = {
    "the", "and", "for", "that", "this", "with", "from", "your", "have", "are",
    "was", "were", "will", "not", "but", "all", "can", "had", "has", "her",
    "his", "its", "our", "out", "use", "you", "one", "two", "more", "than",
    "into", "been", "also", "when", "what", "which", "who", "how", "each",
    "other", "some", "such", "only", "new", "time", "file", "files", "data",
    "page", "none", "true", "false", "null", "http", "https", "www", "com",
    "org", "net", "pdf", "docx", "xlsx", "pptx", "txt", "img", "image",
}

TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_'-]{2,}|[0-9]{4}")


def tokenize(text: str) -> list[str]:
    """Extract normalized meaningful tokens from text."""
    tokens: list[str] = []
    for raw in TOKEN_RE.findall(text.lower()):
        tok = raw.strip("'-_")
        if len(tok) < 3 or tok in STOP_WORDS:
            continue
        if tok.isdigit():
            year = int(tok)
            if 1990 <= year <= 2035:
                tokens.append(tok)
            continue
        tokens.append(tok)
    return tokens


def _clean_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _make_snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    cleaned = _clean_whitespace(text)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return html.unescape(text)


def _strip_rtf(raw_rtf: str) -> str:
    # Remove RTF destinations like {\fonttbl ...} and control words
    text = re.sub(r"\{\\\*?[^{}]*\}", " ", raw_rtf)
    text = re.sub(r"\\[a-zA-Z]+-?\d*\s?", " ", text)
    text = text.replace("{", " ").replace("}", " ")
    return _clean_whitespace(text)


def _extract_ipynb(raw_text: str) -> str:
    try:
        nb = json.loads(raw_text)
        parts: list[str] = []
        for cell in nb.get("cells", [])[:40]:
            src = cell.get("source", [])
            if isinstance(src, list):
                parts.append("".join(src))
            elif isinstance(src, str):
                parts.append(src)
        return "\n".join(parts)
    except Exception:
        return raw_text


def _extract_text_file(path: Path, ext: str) -> ExtractedContent:
    with path.open("rb") as fh:
        raw = fh.read(MAX_TEXT_READ_BYTES)
    if b"\x00" in raw[:4096] and not raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return ExtractedContent(extractor_used="binary_skip")

    text = _decode_bytes(raw)
    metadata: dict[str, Any] = {"char_count": len(text), "line_count": text.count("\n") + 1}

    if ext in {".html", ".htm", ".svg"}:
        title_match = re.search(r"(?is)<title[^>]*>(.*?)</title>", text)
        if title_match:
            metadata["title"] = _clean_whitespace(html.unescape(title_match.group(1)))
        text = _strip_html(text)
    elif ext == ".ipynb":
        text = _extract_ipynb(text)
        metadata["notebook"] = True
    elif ext == ".rtf":
        text = _strip_rtf(text)
    elif ext == ".json":
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                metadata["json_keys"] = list(parsed.keys())[:15]
        except Exception:
            pass

    sample = text[:MAX_SAMPLE_CHARS]
    return ExtractedContent(
        text_snippet=_make_snippet(sample),
        full_text_sample=sample,
        extractor_used="text",
        metadata=metadata,
        tokens=tokenize(f"{path.stem.replace('_', ' ')} {sample}"),
    )


def _extract_xml_text(xml_bytes: bytes) -> str:
    try:
        root = ET.fromstring(xml_bytes)
        parts = [elem.text.strip() for elem in root.iter() if elem.text and elem.text.strip()]
        return " ".join(parts)
    except Exception:
        return ""


def _read_ooxml_core_props(zf: zipfile.ZipFile) -> dict[str, Any]:
    props: dict[str, Any] = {}
    if "docProps/core.xml" not in zf.namelist():
        return props
    try:
        root = ET.fromstring(zf.read("docProps/core.xml"))
        for elem in root.iter():
            tag = elem.tag.split("}")[-1].lower()
            if tag in {"title", "subject", "creator", "keywords", "description"} and elem.text:
                props[tag] = elem.text.strip()
    except Exception:
        pass
    return props


def _extract_ooxml(path: Path, ext: str) -> ExtractedContent:
    parts: list[str] = []
    metadata: dict[str, Any] = {}
    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        metadata.update(_read_ooxml_core_props(zf))

        if ext == ".docx":
            for target in ("word/document.xml", "word/header1.xml", "word/footer1.xml"):
                if target in names:
                    parts.append(_extract_xml_text(zf.read(target)))
        elif ext == ".xlsx":
            if "xl/workbook.xml" in names:
                try:
                    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                    sheets = [
                        e.attrib.get("name", "")
                        for e in wb_root.iter()
                        if e.tag.endswith("sheet") and e.attrib.get("name")
                    ]
                    if sheets:
                        metadata["sheets"] = sheets[:20]
                        parts.append(" ".join(sheets))
                except Exception:
                    pass
            if "xl/sharedStrings.xml" in names:
                parts.append(_extract_xml_text(zf.read("xl/sharedStrings.xml")[:512_000]))
        elif ext == ".pptx":
            slides = sorted(n for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))
            metadata["slide_count"] = len(slides)
            for s in slides[:20]:
                parts.append(_extract_xml_text(zf.read(s)))
        elif ext in {".odt", ".ods", ".odp"}:
            if "content.xml" in names:
                parts.append(_extract_xml_text(zf.read("content.xml")[:512_000]))

    combined = " ".join(p for p in parts if p)
    header_info = " ".join(str(v) for v in metadata.values() if isinstance(v, str))
    sample = f"{header_info} {combined}".strip()[:MAX_SAMPLE_CHARS]
    return ExtractedContent(
        text_snippet=_make_snippet(sample),
        full_text_sample=sample,
        extractor_used=f"office_{ext.lstrip('.')}",
        metadata=metadata,
        tokens=tokenize(f"{path.stem.replace('_', ' ')} {sample}"),
    )


def _extract_epub(path: Path) -> ExtractedContent:
    parts: list[str] = []
    metadata: dict[str, Any] = {}
    with zipfile.ZipFile(path, "r") as zf:
        names = zf.namelist()
        opf_files = [n for n in names if n.endswith(".opf")]
        if opf_files:
            try:
                root = ET.fromstring(zf.read(opf_files[0]))
                for elem in root.iter():
                    tag = elem.tag.split("}")[-1].lower()
                    if tag in {"title", "creator", "subject", "description"} and elem.text:
                        metadata[tag] = _clean_whitespace(elem.text)
            except Exception:
                pass
        html_files = [n for n in names if n.endswith((".xhtml", ".html", ".htm"))][:6]
        for hf in html_files:
            parts.append(_strip_html(_decode_bytes(zf.read(hf)[:65536])))

    combined = " ".join(parts)
    header = " ".join(str(v) for v in metadata.values() if isinstance(v, str))
    sample = f"{header} {combined}".strip()[:MAX_SAMPLE_CHARS]
    return ExtractedContent(
        text_snippet=_make_snippet(sample),
        full_text_sample=sample,
        extractor_used="epub",
        metadata=metadata,
        tokens=tokenize(f"{path.stem.replace('_', ' ')} {sample}"),
    )


def _extract_pdf_pure(raw: bytes) -> tuple[str, dict[str, Any]]:
    """Lightweight pure-Python PDF text & metadata extractor as fallback."""
    metadata: dict[str, Any] = {}
    info_text = raw[:65536].decode("latin-1", errors="ignore")
    for field in ("Title", "Author", "Subject", "Keywords", "Creator"):
        m = re.search(rf"/{field}\s*\(([^)]{{1,200}})\)", info_text)
        if m:
            metadata[field.lower()] = _clean_whitespace(m.group(1))

    chunks: list[str] = []
    for stream_match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw[:2_000_000], re.DOTALL):
        stream_data = stream_match.group(1)
        decompressed = None
        if b"BT" in stream_data and b"Tj" in stream_data:
            decompressed = stream_data
        else:
            try:
                decompressed = zlib.decompress(stream_data)
            except Exception:
                continue
        if not decompressed:
            continue
        decoded = decompressed.decode("latin-1", errors="ignore")
        for lit in re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", decoded):
            chunks.append(lit.replace(r"\(", "(").replace(r"\)", ")"))
        for arr in re.findall(r"\[(.*?)\]\s*TJ", decoded, re.DOTALL):
            sub = re.findall(r"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr)
            if sub:
                chunks.append("".join(sub))
        if sum(len(c) for c in chunks) > MAX_SAMPLE_CHARS:
            break

    return " ".join(chunks), metadata


def _extract_pdf(path: Path) -> ExtractedContent:
    metadata: dict[str, Any] = {}
    text = ""
    if HAS_PYPDF:
        try:
            reader = pypdf.PdfReader(str(path), strict=False)
            metadata["pages"] = len(reader.pages)
            if reader.metadata:
                for key in ("/Title", "/Author", "/Subject", "/Keywords"):
                    val = reader.metadata.get(key)
                    if val:
                        metadata[key.lstrip("/").lower()] = str(val).strip()
            pages_text: list[str] = []
            for page in reader.pages[:8]:
                page_txt = page.extract_text() or ""
                if page_txt.strip():
                    pages_text.append(page_txt)
                if sum(len(p) for p in pages_text) >= MAX_SAMPLE_CHARS:
                    break
            text = "\n".join(pages_text)
        except Exception:
            text = ""

    if not text.strip():
        raw = path.read_bytes()[:2_500_000]
        pure_text, pure_meta = _extract_pdf_pure(raw)
        metadata.update({k: v for k, v in pure_meta.items() if k not in metadata})
        text = pure_text

    header = " ".join(str(v) for v in metadata.values() if isinstance(v, str))
    sample = f"{header} {text}".strip()[:MAX_SAMPLE_CHARS]
    return ExtractedContent(
        text_snippet=_make_snippet(sample),
        full_text_sample=sample,
        extractor_used="pdf_pypdf" if HAS_PYPDF else "pdf_builtin",
        metadata=metadata,
        tokens=tokenize(f"{path.stem.replace('_', ' ')} {sample}"),
    )


def _extract_email(path: Path) -> ExtractedContent:
    raw = path.read_bytes()[:MAX_TEXT_READ_BYTES]
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    metadata = {
        "subject": str(msg.get("subject", "") or ""),
        "from": str(msg.get("from", "") or ""),
        "to": str(msg.get("to", "") or ""),
        "date": str(msg.get("date", "") or ""),
    }
    body_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                try:
                    body_parts.append(part.get_content())
                except Exception:
                    pass
    else:
        try:
            body_parts.append(str(msg.get_content()))
        except Exception:
            pass
    sample = f"{metadata['subject']} {metadata['from']} {' '.join(body_parts)}".strip()[:MAX_SAMPLE_CHARS]
    return ExtractedContent(
        text_snippet=_make_snippet(sample),
        full_text_sample=sample,
        extractor_used="email",
        metadata={k: v for k, v in metadata.items() if v},
        tokens=tokenize(f"{path.stem.replace('_', ' ')} {sample}"),
    )


def _extract_archive(path: Path, ext: str) -> ExtractedContent:
    entries: list[str] = []
    total_count = 0
    if ext in {".zip", ".whl", ".jar"}:
        with zipfile.ZipFile(path, "r") as zf:
            all_names = [n for n in zf.namelist() if not n.endswith("/")]
            total_count = len(all_names)
            entries = all_names[:MAX_ARCHIVE_ENTRIES]
    elif ext in {".tar", ".tgz", ".gz", ".bz2", ".xz"} and tarfile.is_tarfile(path):
        with tarfile.open(path, "r:*") as tf:
            members = [m.name for m in tf.getmembers() if m.isfile()]
            total_count = len(members)
            entries = members[:MAX_ARCHIVE_ENTRIES]

    inner_exts: dict[str, int] = {}
    for entry in entries:
        e_ext = Path(entry).suffix.lower() or "(none)"
        inner_exts[e_ext] = inner_exts.get(e_ext, 0) + 1

    summary = f"Archive containing {total_count} files: " + ", ".join(entries[:12])
    return ExtractedContent(
        text_snippet=_make_snippet(summary),
        full_text_sample=" ".join(entries),
        extractor_used="archive",
        metadata={"entry_count": total_count, "sample_entries": entries[:20], "inner_extensions": inner_exts},
        tokens=tokenize(f"{path.stem.replace('_', ' ')} {' '.join(entries)}"),
    )


def _parse_jpeg_exif(data: bytes) -> dict[str, Any]:
    """Minimal pure-Python JPEG dimensions & EXIF metadata reader."""
    meta: dict[str, Any] = {}
    idx = 2
    length = len(data)
    while idx + 4 < length:
        if data[idx] != 0xFF:
            break
        marker = data[idx + 1]
        if marker == 0xD9 or marker == 0xDA:
            break
        if marker in {0xD0, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0x01}:
            idx += 2
            continue
        seg_len = struct.unpack(">H", data[idx + 2 : idx + 4])[0]
        seg = data[idx + 4 : idx + 2 + seg_len]
        if marker in {0xC0, 0xC1, 0xC2} and len(seg) >= 5:
            h, w = struct.unpack(">HH", seg[1:5])
            meta["width"] = w
            meta["height"] = h
        elif marker == 0xE1 and seg.startswith(b"Exif\x00\x00"):
            exif_bytes = seg[6:]
            text_ascii = exif_bytes.decode("latin-1", errors="ignore")
            date_m = re.search(r"(20\d{2}|19\d{2}):(\d{2}):(\d{2})\s+(\d{2}:\d{2}:\d{2})", text_ascii)
            if date_m:
                meta["date_taken"] = f"{date_m.group(1)}-{date_m.group(2)}-{date_m.group(3)}"
            meta["has_exif"] = True
            for brand in ("Apple", "Samsung", "Google", "Canon", "Nikon", "Sony", "Fujifilm", "Xiaomi", "OnePlus"):
                if brand.lower() in text_ascii.lower():
                    meta["camera_brand"] = brand
                    break
        idx += 2 + seg_len
    return meta


def _extract_image(path: Path, ext: str) -> ExtractedContent:
    if ext == ".svg":
        return _extract_text_file(path, ext)

    metadata: dict[str, Any] = {}
    with path.open("rb") as fh:
        head = fh.read(65536)

    if ext == ".png" and head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 24:
        w, h = struct.unpack(">II", head[16:24])
        metadata["width"] = w
        metadata["height"] = h
        txt_chunks = re.findall(rb"tEXt([A-Za-z0-9 _-]+)\x00([^\x00-\x1f]{2,120})", head)
        for k, v in txt_chunks[:8]:
            metadata[k.decode("latin-1", errors="ignore")] = v.decode("latin-1", errors="ignore")
    elif ext in {".jpg", ".jpeg"} and head.startswith(b"\xff\xd8"):
        metadata.update(_parse_jpeg_exif(head))
    elif ext == ".gif" and head[:6] in (b"GIF87a", b"GIF89a") and len(head) >= 10:
        w, h = struct.unpack("<HH", head[6:10])
        metadata["width"] = w
        metadata["height"] = h

    meta_text = " ".join(f"{k} {v}" for k, v in metadata.items())
    snippet = f"Image ({metadata.get('width', '?')}x{metadata.get('height', '?')})"
    if metadata.get("camera_brand"):
        snippet += f" • {metadata['camera_brand']}"
    if metadata.get("date_taken"):
        snippet += f" • Taken {metadata['date_taken']}"
    return ExtractedContent(
        text_snippet=snippet,
        full_text_sample=meta_text,
        extractor_used="image_header",
        metadata=metadata,
        tokens=tokenize(f"{path.stem.replace('_', ' ')} {meta_text}"),
    )


def _extract_audio(path: Path, ext: str) -> ExtractedContent:
    metadata: dict[str, Any] = {}
    if ext == ".mp3":
        size = path.stat().st_size
        with path.open("rb") as fh:
            head = fh.read(4096)
            if head.startswith(b"ID3"):
                # Scan common ID3v2 text frames
                for tag_id, label in ((b"TIT2", "title"), (b"TPE1", "artist"), (b"TALB", "album"), (b"TCON", "genre")):
                    pos = head.find(tag_id)
                    if pos != -1 and pos + 10 < len(head):
                        frame_size = struct.unpack(">I", head[pos + 4 : pos + 8])[0]
                        if 1 < frame_size < 256:
                            raw_val = head[pos + 11 : pos + 10 + frame_size]
                            val = _clean_whitespace(raw_val.decode("latin-1", errors="ignore").replace("\x00", ""))
                            if val:
                                metadata[label] = val
            if not metadata and size >= 128:
                fh.seek(-128, io.SEEK_END)
                tail = fh.read(128)
                if tail.startswith(b"TAG"):
                    title = tail[3:33].decode("latin-1", errors="ignore").strip("\x00 ")
                    artist = tail[33:63].decode("latin-1", errors="ignore").strip("\x00 ")
                    album = tail[63:93].decode("latin-1", errors="ignore").strip("\x00 ")
                    if title:
                        metadata["title"] = title
                    if artist:
                        metadata["artist"] = artist
                    if album:
                        metadata["album"] = album

    meta_text = " ".join(str(v) for v in metadata.values())
    snippet = f"Audio • {meta_text}" if meta_text else f"Audio file ({ext.lstrip('.').upper()})"
    return ExtractedContent(
        text_snippet=_make_snippet(snippet),
        full_text_sample=meta_text,
        extractor_used="audio_tags",
        metadata=metadata,
        tokens=tokenize(f"{path.stem.replace('_', ' ')} {meta_text}"),
    )


def extract_file_content(path: Path) -> ExtractedContent:
    """Inspect a file's content and metadata using an appropriate offline extractor."""
    ext = path.suffix.lower()
    try:
        if ext in TEXT_EXTENSIONS:
            return _extract_text_file(path, ext)
        if ext == ".rtf":
            return _extract_text_file(path, ext)
        if ext in {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}:
            return _extract_ooxml(path, ext)
        if ext == ".epub":
            return _extract_epub(path)
        if ext == ".pdf":
            return _extract_pdf(path)
        if ext == ".eml":
            return _extract_email(path)
        if ext in ARCHIVE_EXTENSIONS:
            return _extract_archive(path, ext)
        if ext in IMAGE_EXTENSIONS:
            return _extract_image(path, ext)
        if ext in AUDIO_EXTENSIONS:
            return _extract_audio(path, ext)
        if ext in VIDEO_EXTENSIONS:
            return ExtractedContent(
                text_snippet=f"Video file ({ext.lstrip('.').upper()})",
                extractor_used="video_meta",
                tokens=tokenize(path.stem.replace("_", " ")),
            )
        return ExtractedContent(
            text_snippet=f"{ext.lstrip('.').upper() or 'Binary'} file",
            extractor_used="metadata",
            tokens=tokenize(path.stem.replace("_", " ")),
        )
    except Exception as exc:
        return ExtractedContent(
            text_snippet=f"Metadata only ({type(exc).__name__})",
            extractor_used="metadata_fallback",
            extraction_error=str(exc),
            tokens=tokenize(path.stem.replace("_", " ")),
        )
