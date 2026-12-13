import hashlib
import io
import zipfile

import pytest

from gaia.multimodal.documents import (
    DOCUMENT_XML,
    MAX_BYTES,
    MAX_CHARACTERS,
    MAX_SEGMENTS,
    MAX_XML_BYTES,
    DocumentLimit,
    W,
    extract,
)


def _package(xml: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(DOCUMENT_XML, xml)
        archive.writestr("word/media/image.png", b"never read")
    return buf.getvalue()


def test_docx_preserves_source_and_selected_runs() -> None:
    data = _package(
        f'''<w:document xmlns:w="{W[1:-1]}"><w:body>
    <w:p><w:r><w:t>Field</w:t><w:tab/><w:t>notes</w:t></w:r>
    <w:hyperlink><w:r><w:t xml:space="preserve"> link</w:t></w:r></w:hyperlink></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Rain</w:t><w:br/><w:t>2 mm</w:t>
    <w:instrText>unexecuted instruction</w:instrText></w:r></w:p></w:tc></w:tr></w:tbl>
    </w:body></w:document>'''.encode()
    )
    receipt = extract("Notebook.DOCX", data)
    assert receipt.source_sha256 == hashlib.sha256(data).hexdigest()
    assert receipt.source_bytes == len(data)
    assert [(s.locator, s.text) for s in receipt.segments] == [
        ("word/document.xml#paragraph=1", "Field\tnotes link"),
        ("word/document.xml#paragraph=2", "Rain\n2 mm"),
    ]
    assert receipt.extracted_sha256 == hashlib.sha256(b"Field\tnotes link\nRain\n2 mm").hexdigest()


def test_markdown_preserves_bom_source_and_normalizes_newlines() -> None:
    data = "\ufeff# Notes\r\n\r\nΚαλημέρα\r".encode()
    receipt = extract("notes.md", data)
    assert receipt.segments[2].locator == "line=3"
    assert receipt.segments[2].text == "Καλημέρα"
    assert receipt.source_sha256 == hashlib.sha256(data).hexdigest()
    text = "\n".join(s.text for s in receipt.segments)
    assert text == "# Notes\n\nΚαλημέρα\n"
    assert receipt.extracted_sha256 == hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("book.pdf", b"%PDF"),
        ("../book.txt", b"hello"),
        ("C:\\book.txt", b"hello"),
        ("http://example.test/a.txt", b"hello"),
        ("data.txt", b"abc\0bin"),
        ("data.txt", b"\xff"),
        ("empty.md", b"\t\n "),
        ("x.docx", b"not a zip"),
        ("x.docx", _package(b"<other/>")),
        ("x.docx", _package(b"<oops")),
        ("x.docx", _package(b'<!DOCTYPE x [<!ENTITY a "bad">]><x>&a;</x>')),
    ],
)
def test_rejects_unsupported_or_malformed(name: str, data: bytes) -> None:
    with pytest.raises(ValueError):
        extract(name, data)


def test_docx_rejects_dtd_before_body_extraction() -> None:
    data = _package(
        f'''<!DOCTYPE x [<!ENTITY a "not document text">]>
        <w:document xmlns:w="{W[1:-1]}"><w:body><w:p><w:r><w:t>&a;</w:t></w:r></w:p>
        </w:body></w:document>'''.encode("utf-16")
    )
    with pytest.raises(ValueError, match="DOCTYPE"):
        extract("notes.docx", data)


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("big.txt", b"X" * (MAX_BYTES + 1)),
        ("big.md", b"a" * (MAX_CHARACTERS + 1)),
        ("many.txt", b"x\n" * MAX_SEGMENTS),
        ("heavy.docx", _package(b"a" * (MAX_XML_BYTES + 1))),
    ],
)
def test_bounded_without_truncating(name: str, data: bytes) -> None:
    with pytest.raises(DocumentLimit):
        extract(name, data)
