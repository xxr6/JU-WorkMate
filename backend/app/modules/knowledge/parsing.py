"""Bounded, source-located parsing. No embedded links or assets are fetched."""

import io
import re
import zipfile
from pathlib import PurePosixPath

from docx import Document
from docx.table import Table
from markdown_it import MarkdownIt


class DocumentError(ValueError):
    pass


def validate_file(filename: str, data: bytes, max_bytes: int):
    if not filename or len(filename) > 255 or any(char in filename for char in ("/", "\\", "\x00")):
        raise DocumentError("INVALID_FILENAME")
    if any(ord(char) < 32 for char in filename) or not data:
        raise DocumentError("INVALID_FILE")
    if len(data) > max_bytes:
        raise DocumentError("FILE_TOO_LARGE")
    extension = PurePosixPath(filename).suffix.lower()
    if extension == ".doc":
        raise DocumentError("DOC_REQUIRES_CONVERTER")
    if extension in {".md", ".markdown"}:
        if data.startswith(b"PK\x03\x04") or b"\x00" in data:
            raise DocumentError("INVALID_MARKDOWN")
        try:
            data.decode("utf-8-sig")
        except UnicodeError:
            raise DocumentError("MARKDOWN_MUST_BE_UTF8") from None
        return "text/markdown"
    if extension != ".docx" or not data.startswith(b"PK\x03\x04"):
        raise DocumentError("UNSUPPORTED_FORMAT")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            names = set(archive.namelist())
            if len(names) != len(entries) or len(entries) > 1500:
                raise DocumentError("UNSAFE_DOCX")
            total = 0
            for entry in entries:
                path = PurePosixPath(entry.filename)
                total += entry.file_size
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or "\\" in entry.filename
                    or entry.flag_bits & 1
                    or total > 80 * 1024 * 1024
                    or entry.file_size > max(1024 * 1024, entry.compress_size * 200)
                    or any(
                        part in entry.filename.lower()
                        for part in ("vbaproject", "embeddings/", "activex/")
                    )
                ):
                    raise DocumentError("UNSAFE_DOCX")
                if entry.filename.endswith((".xml", ".rels")):
                    content = archive.read(entry).replace(b"\x00", b"").lower()
                    if b"<!doctype" in content or b"<!entity" in content:
                        raise DocumentError("UNSAFE_DOCX_XML")
            if not {"[Content_Types].xml", "word/document.xml"}.issubset(names):
                raise DocumentError("INVALID_DOCX")
            if b"macroenabled" in archive.read("[Content_Types].xml").lower():
                raise DocumentError("UNSAFE_DOCX")
    except (zipfile.BadZipFile, RuntimeError, KeyError):
        raise DocumentError("INVALID_DOCX") from None
    return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def parse_document(filename, data, max_bytes, max_chars=2_000_000):
    mime = validate_file(filename, data, max_bytes)
    blocks, headings, total = [], [], 0

    def append(text, locator, level=None):
        nonlocal total, headings
        text = text.strip()
        if not text:
            return
        if level:
            headings = headings[: level - 1] + [text]
        total += len(text)
        if total > max_chars:
            raise DocumentError("EXTRACTED_TEXT_TOO_LARGE")
        blocks.append({"text": text, "locator": locator, "heading_path": list(headings)})

    if mime == "text/markdown":
        text = data.decode("utf-8-sig")
        pending_level = None
        for token in MarkdownIt("commonmark", {"html": False}).parse(text):
            if token.type == "heading_open":
                pending_level = int(token.tag[1:])
            elif token.type in {"inline", "fence", "code_block"} and token.map:
                content = token.content
                if token.children:
                    content = "".join(
                        child.content if child.type != "image" else "" for child in token.children
                    )
                append(
                    content,
                    {"kind": "markdown", "start_line": token.map[0] + 1, "end_line": token.map[1]},
                    pending_level,
                )
                pending_level = None
    else:
        try:
            document = Document(io.BytesIO(data))
            for index, item in enumerate(document.iter_inner_content()):
                if isinstance(item, Table):
                    for row_index, row in enumerate(item.rows):
                        seen = set()
                        cells = []
                        for cell in row.cells:
                            if cell._tc not in seen:
                                seen.add(cell._tc)
                                cells.append(cell.text)
                        append(
                            " | ".join(cells),
                            {"kind": "docx", "block": index, "table_row": row_index},
                        )
                else:
                    style = item.style.name if item.style else ""
                    match = re.search(r"(?:Heading|标题)\s*([1-9])", style, re.I)
                    append(
                        item.text,
                        {"kind": "docx", "block": index},
                        int(match[1]) if match else None,
                    )
        except DocumentError:
            raise
        except Exception:
            raise DocumentError("DOCX_PARSE_FAILED") from None
    if not blocks:
        raise DocumentError("NO_EXTRACTABLE_TEXT")
    return blocks


def chunk_blocks(blocks, size=1600, overlap=150):
    chunks = []
    for block in blocks:
        start = 0
        while start < len(block["text"]):
            end = min(start + size, len(block["text"]))
            chunks.append(
                {
                    "text_body": block["text"][start:end],
                    "locator": {**block["locator"], "char_start": start, "char_end": end},
                    "heading_path": block["heading_path"],
                }
            )
            if end == len(block["text"]):
                break
            start = end - overlap
    return chunks
