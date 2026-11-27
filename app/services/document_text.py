"""Reading uploaded documents and cutting them into chunks. Pure functions: no database, no network."""

import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ALLOWED_TYPES = ("pdf", "md", "txt", "docx")
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

CHUNK_TOKENS = 400
OVERLAP_TOKENS = 50
WORDS_PER_TOKEN = 0.75  # the usual rule of thumb for English/French prose. tiktoken is not used: its encodings are downloaded at
# first use, which would make chunk boundaries depend on the network; a word count is the same everywhere.

_PIECE = re.compile(r"\S+\s*")


class DocumentError(ValueError):
    """The document cannot be read (unsupported, empty, encrypted, corrupt)."""


@dataclass
class Page:
    """A run of text and where it came from ({"page": 3} for a PDF)."""

    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Chunk:
    index: int
    content: str
    tokens: int
    metadata: dict[str, Any]


def safe_filename(name: str) -> str:
    """The file name only (no directories), without characters that matter to a file system, never empty, at most 255 characters."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = unicodedata.normalize("NFC", base)
    base = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", base).strip(" .")
    return (base or "document")[:255]


def file_type_of(filename: str) -> str | None:
    """pdf | md | txt | docx from the extension, or None for anything else."""
    extension = Path(filename).suffix.lower().lstrip(".")
    extension = "md" if extension == "markdown" else extension
    return extension if extension in ALLOWED_TYPES else None


def validate_content(file_type: str, content: bytes) -> None:
    """Refuses an empty file, one that is too large, or one whose bytes are not what its extension says."""
    if not content:
        raise DocumentError("The file is empty")
    if len(content) > MAX_UPLOAD_BYTES:
        raise DocumentError(f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    if file_type == "pdf" and not content.lstrip()[:5] == b"%PDF-":
        raise DocumentError("This is not a PDF file")
    if file_type == "docx" and not content[:2] == b"PK":
        raise DocumentError("This is not a Word (.docx) file")
    if file_type in ("md", "txt") and b"\x00" in content[:4096]:
        raise DocumentError("This is not a text file")


def _decode(content: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return content.decode(encoding)
        except UnicodeError:
            continue
    return content.decode("cp1252", errors="replace")


def _pdf_pages(path: Path) -> list[Page]:
    try:
        from pypdf import PdfReader
    except ImportError:
        PdfReader = None  # noqa: N806
    if PdfReader is not None:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentError("The PDF is password protected")
        return [Page(page.extract_text() or "", {"page": number}) for number, page in enumerate(reader.pages, start=1)]
    try:
        from pdfminer.high_level import extract_pages
        from pdfminer.layout import LTTextContainer
    except ImportError:
        raise DocumentError("PDF support is not installed (pip install pypdf)") from None
    return [
        Page("".join(el.get_text() for el in layout if isinstance(el, LTTextContainer)), {"page": number})
        for number, layout in enumerate(extract_pages(str(path)), start=1)
    ]


def _docx_pages(path: Path) -> list[Page]:
    try:
        import docx
    except ImportError:
        raise DocumentError("Word support is not installed (pip install python-docx)") from None
    document = docx.Document(str(path))
    parts = [p.text for p in document.paragraphs]
    for table in document.tables:
        parts += [" | ".join(cell.text for cell in row.cells) for row in table.rows]
    return [Page("\n".join(parts))]


def extract_pages(path: Path, file_type: str) -> list[Page]:
    """The text of a stored file as pages. Raises DocumentError (never a library error) when it cannot be read or has no text."""
    try:
        if file_type in ("txt", "md"):
            pages = [Page(_decode(path.read_bytes()))]
        elif file_type == "pdf":
            pages = _pdf_pages(path)
        elif file_type == "docx":
            pages = _docx_pages(path)
        else:
            raise DocumentError(f"Unsupported file type: {file_type}")
    except DocumentError:
        raise
    except Exception as exc:  # noqa: BLE001 - a corrupt file makes pypdf/python-docx raise assorted errors
        raise DocumentError(f"The file could not be read ({type(exc).__name__})") from exc
    pages = [Page(p.text.replace("\x00", "").strip(), p.metadata) for p in pages if p.text and p.text.strip()]
    if not pages:
        raise DocumentError("No text could be extracted (a scanned document needs OCR)")
    return pages


def estimate_tokens(text: str) -> int:
    return max(1, math.ceil(len(text.split()) / WORDS_PER_TOKEN))


def chunk_text(text: str, max_tokens: int = CHUNK_TOKENS, overlap_tokens: int = OVERLAP_TOKENS) -> list[str]:
    """Windows of about `max_tokens` tokens, each starting `overlap_tokens` before the previous one ended. Cuts fall between
    words and the original spacing and line breaks are kept."""
    size = max(1, int(max_tokens * WORDS_PER_TOKEN))
    overlap = min(int(overlap_tokens * WORDS_PER_TOKEN), size - 1)
    pieces = _PIECE.findall(text)
    if not pieces:
        return []
    chunks, start = [], 0
    while True:
        window = pieces[start:start + size]
        chunks.append("".join(window).strip())
        if start + size >= len(pieces):
            return [c for c in chunks if c]
        start += size - overlap


def chunk_pages(pages: list[Page], max_tokens: int = CHUNK_TOKENS, overlap_tokens: int = OVERLAP_TOKENS, source: str = "") -> list[Chunk]:
    """Chunks of every page in order, numbered from 0, each carrying its page and the source file name."""
    chunks: list[Chunk] = []
    for page in pages:
        for content in chunk_text(page.text, max_tokens, overlap_tokens):
            metadata = {**page.metadata, **({"source": source} if source else {})}
            chunks.append(Chunk(len(chunks), content, estimate_tokens(content), metadata))
    return chunks
