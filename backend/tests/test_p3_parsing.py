import io
import zipfile

import pytest
from docx import Document

from app.modules.knowledge.parsing import DocumentError, chunk_blocks, parse_document, validate_file


def word_bytes():
    document = Document()
    document.add_heading("企业制度", level=1)
    document.add_paragraph("入职后应阅读相关制度。")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "部门"
    table.cell(0, 1).text = "职责"
    output = io.BytesIO()
    document.save(output)
    return output.getvalue()


def test_docx_paragraphs_tables_heading_and_source_locations():
    blocks = parse_document("policy.docx", word_bytes(), 20 * 1024 * 1024)
    assert blocks[0]["heading_path"] == ["企业制度"]
    assert any("部门 | 职责" == row["text"] for row in blocks)
    assert any("table_row" in row["locator"] for row in blocks)
    assert all(row["locator"]["kind"] == "docx" for row in blocks)


def test_markdown_code_unicode_locations_and_bounded_chunk_overlap():
    data = "# 制度\n\n第一段内容。\n\n```python\nprint('hello')\n```\n".encode()
    blocks = parse_document("policy.md", data, 1024)
    assert blocks[0]["heading_path"] == ["制度"]
    assert any(row["text"] == "print('hello')" for row in blocks)
    chunks = chunk_blocks([dict(blocks[0], text="甲" * 1500)], size=200, overlap=50)
    assert all(len(row["text_body"]) <= 200 for row in chunks)
    assert chunks[1]["locator"]["char_start"] == 150


@pytest.mark.parametrize(
    "name,data,code",
    [
        ("../x.md", b"hello", "INVALID_FILENAME"),
        ("a.doc", b"binary", "DOC_REQUIRES_CONVERTER"),
        ("a.docx", b"not a zip", "UNSUPPORTED_FORMAT"),
        ("a.md", b"\xff", "MARKDOWN_MUST_BE_UTF8"),
        ("a.md", b"\x00hello", "INVALID_MARKDOWN"),
        ("a.exe", b"hello", "UNSUPPORTED_FORMAT"),
        ("a.md", b"", "INVALID_FILE"),
    ],
)
def test_bad_uploads_are_rejected(name, data, code):
    with pytest.raises(DocumentError, match=code):
        validate_file(name, data, 1024)


def test_zip_bomb_entities_and_embedded_objects_are_rejected():
    for name, content in [
        ("word/document.xml", b"<!DOCTYPE x [<!ENTITY x SYSTEM 'file:///etc/passwd'>]><x/>"),
        ("word/embeddings/object.bin", b"unsafe"),
        ("word/document.xml", b"x" * 2_000_000),
    ]:
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr(name, content)
        with pytest.raises(DocumentError):
            validate_file("unsafe.docx", output.getvalue(), 20 * 1024 * 1024)


def test_maximum_extracted_text_is_enforced():
    with pytest.raises(DocumentError, match="EXTRACTED_TEXT_TOO_LARGE"):
        parse_document("large.md", b"x" * 2000, 3000, max_chars=1000)
