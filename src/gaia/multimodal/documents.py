"""Bounded local extraction. No indexing, retention, URL loading or archive unpacking."""

from __future__ import annotations

import hashlib
import io
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

from pydantic import BaseModel

FORMATS = (".txt", ".md", ".docx")
MAX_BYTES = 1024 * 1024
MAX_CHARACTERS = 256 * 1024
MAX_SEGMENTS = 4096
MAX_XML_BYTES = 2 * MAX_BYTES
DOCUMENT_XML = "word/document.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DocumentLimit(ValueError):
    """A documented extraction limit was exceeded."""


class UnsupportedFormat(ValueError):
    """There is no extractor for the supplied extension."""


class Segment(BaseModel):
    locator: str
    text: str


class DocumentReceipt(BaseModel):
    extractor: str = "gaia-document-v1"
    source_name: str
    source_sha256: str
    source_bytes: int
    format: str
    extracted_sha256: str
    segments: list[Segment]


class _BoundedDocumentTree(ET.TreeBuilder):
    count: int = 0

    def start(self, tag: str, attrs: dict[str, str]) -> ET.Element:
        self.count += 1
        if self.count > 65536:
            raise DocumentLimit("DOCX exceeds 65536 XML elements")
        return super().start(tag, attrs)

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError("DOCTYPE is not supported in DOCX")


def _docx_paragraphs(data: bytes) -> list[Segment]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist()) > 256:
                raise DocumentLimit("DOCX exceeds 256 archive entries")
            parts = [part for part in archive.infolist() if part.filename == DOCUMENT_XML]
            if len(parts) != 1:
                raise ValueError("DOCX requires exactly one word/document.xml part")
            part = parts[0]
            if part.flag_bits & 1 or part.compress_type not in {
                zipfile.ZIP_STORED,
                zipfile.ZIP_DEFLATED,
            }:
                raise ValueError("unsupported DOCX encryption or compression")
            if part.file_size > MAX_XML_BYTES:
                raise DocumentLimit("DOCX document XML exceeds 2 MiB")
            with archive.open(part) as opened:
                xml = opened.read(MAX_XML_BYTES + 1)
            if len(xml) > MAX_XML_BYTES:
                raise DocumentLimit("DOCX document XML exceeds 2 MiB")
        root = ET.fromstring(xml, parser=ET.XMLParser(target=_BoundedDocumentTree()))
    except (
        zipfile.BadZipFile,
        zlib.error,
        ET.ParseError,
        EOFError,
        LookupError,
        NotImplementedError,
    ) as exc:
        raise ValueError("invalid DOCX archive or document XML") from exc
    body = root.find(W + "body")
    if root.tag != W + "document" or body is None:
        raise ValueError("expected a WordprocessingML main document with a body")

    segments = []
    characters = 0
    # Paragraph numbers refer to all w:p in the main body, including in tables.
    # Select text runs, not field instructions, URLs, embedded objects or markup.
    for i, para in enumerate(body.iter(W + "p"), 1):
        if i > MAX_SEGMENTS:
            raise DocumentLimit("too many document paragraphs")
        pieces: list[str] = []
        for child in para:
            if child.tag == W + "r":
                runs = [child]
            elif child.tag == W + "hyperlink":
                runs = child.findall(W + "r")
            else:
                continue
            for run in runs:
                for item in run:
                    if item.tag == W + "t" and item.text:
                        pieces.append(item.text)
                    elif item.tag == W + "tab":
                        pieces.append("\t")
                    elif item.tag in {W + "br", W + "cr"}:
                        pieces.append("\n")
        text = "".join(pieces)
        characters += len(text) + (i > 1)
        if characters > MAX_CHARACTERS:
            raise DocumentLimit("too many extracted characters")
        segments.append(Segment(locator=f"{DOCUMENT_XML}#paragraph={i}", text=text))
    return segments


def extract(name: str, data: bytes) -> DocumentReceipt:
    if (
        not name
        or len(name) > 255
        or any(c in name for c in "/\\:")
        or any(unicodedata.category(c).startswith("C") for c in name)
    ):
        raise ValueError("supply a filename only, not a path or URL")
    suffix = Path(name).suffix.lower()
    if suffix not in FORMATS:
        raise UnsupportedFormat(f"supported extensions: {', '.join(FORMATS)}")
    if len(data) > MAX_BYTES:
        raise DocumentLimit("source exceeds 1 MiB")
    if suffix == ".docx":
        segments = _docx_paragraphs(data)
    else:
        try:
            text = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError as exc:
            raise ValueError("text documents must be UTF-8") from exc
        if len(text) > MAX_CHARACTERS or text.count("\n") >= MAX_SEGMENTS:
            raise DocumentLimit("too many characters or lines")
        if any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in text):
            raise ValueError("control characters in text document")
        segments = [
            Segment(locator=f"line={i}", text=line) for i, line in enumerate(text.split("\n"), 1)
        ]
    joined = "\n".join(s.text for s in segments)
    if not joined.strip():
        raise ValueError("no supported text found in document")
    return DocumentReceipt(
        source_name=name,
        source_bytes=len(data),
        source_sha256=hashlib.sha256(data).hexdigest(),
        format=suffix[1:],
        extracted_sha256=hashlib.sha256(joined.encode()).hexdigest(),
        segments=segments,
    )
