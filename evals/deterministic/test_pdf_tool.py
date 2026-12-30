"""DETERMINISTIC EVAL — read_pdf, the PDF reader behind the [pdf] extra (issue #471)."""

from __future__ import annotations

import sys
from io import BytesIO
from pathlib import Path

from evals.helpers import ScriptedClient, make_waku
from waku.config import Settings
from waku.db import connect
from waku.tools import build_registry, pdf


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _pdf_bytes(page_texts: list[str], image_pages: set[int] | None = None) -> bytes:
    """A minimal valid PDF, built from bytes: one text line per page.

    Pages in image_pages get a 1x1 image and no text instead, so they read
    the way a scanned page does.
    """
    image_pages = image_pages or set()
    count = len(page_texts)
    next_obj = 4 + 2 * count
    image_obj = {}
    for i in range(count):
        if i in image_pages:
            image_obj[i] = next_obj
            next_obj += 1
    objs: dict[int, bytes] = {}
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(count))
    objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode()
    objs[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    for i, text in enumerate(page_texts):
        page_no, content_no = 4 + 2 * i, 5 + 2 * i
        if i in image_pages:
            resources = f"<< /XObject << /Im1 {image_obj[i]} 0 R >> >>"
            content = b"q 100 0 0 100 72 720 cm /Im1 Do Q"
        else:
            resources = "<< /Font << /F1 3 0 R >> >>"
            content = f"BT /F1 24 Tf 72 720 Td ({_escape(text)}) Tj ET".encode()
        objs[page_no] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources {resources} /Contents {content_no} 0 R >>"
        ).encode()
        objs[content_no] = (
            b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream"
        )
    for num in image_obj.values():
        objs[num] = (
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 "
            b"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Length 3 >>\nstream\n"
            b"\x01\x02\x03\nendstream"
        )
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for num in sorted(objs):
        offsets[num] = len(out)
        out += f"{num} 0 obj\n".encode() + objs[num] + b"\nendobj\n"
    xref_pos = len(out)
    size = max(objs) + 1
    out += f"xref\n0 {size}\n".encode()
    out += b"0000000000 65535 f \n"
    for num in range(1, size):
        out += f"{offsets[num]:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    return bytes(out)


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_page_range_and_next_page_hint(tmp_path):
    path = _write(tmp_path, "report.pdf",
                  _pdf_bytes(["Alpha one", "Beta two", "Gamma three"]))
    result = pdf.read_pdf(str(path), first_page=2, last_page=3)
    assert "Beta two" in result and "Gamma three" in result
    assert "Alpha one" not in result
    assert "pages 2–3 of 3" in result
    assert "ask for pages" not in result  # end of document


def test_twenty_page_cap(tmp_path):
    path = _write(tmp_path, "long.pdf", _pdf_bytes([f"Page {i}" for i in range(1, 26)]))
    result = pdf.read_pdf(str(path), first_page=1, last_page=25)
    assert "Page 20" in result
    assert "Page 21" not in result
    assert "ask for pages 21–25" in result


def test_character_cap_stops_at_a_page_boundary(tmp_path):
    pages = ["word " * 1000, "word " * 1000, "word " * 1000]  # ~5000 chars each
    path = _write(tmp_path, "wide.pdf", _pdf_bytes(pages))
    result = pdf.read_pdf(str(path), first_page=1, last_page=3)
    assert "ask for pages 3–3" in result
    assert result.count("word") <= 2000 + 5  # two pages of ~1000 words, plus framing words


def test_missing_file_not_a_pdf_and_encrypted(tmp_path):
    assert pdf.read_pdf(str(tmp_path / "gone.pdf")) == f"No file at '{tmp_path / 'gone.pdf'}'."
    text_file = tmp_path / "notes.txt"
    text_file.write_text("not a pdf", encoding="utf-8")
    assert pdf.read_pdf(str(text_file)) == f"'{text_file}' is not a PDF file."
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(612, 792)
    writer.encrypt("secret")
    buf = BytesIO()
    writer.write(buf)
    locked = _write(tmp_path, "locked.pdf", buf.getvalue())
    assert pdf.read_pdf(str(locked)) == f"'{locked}' needs a password to open."


def test_image_only_page_has_no_readable_text(tmp_path):
    path = _write(tmp_path, "scan.pdf", _pdf_bytes(["Cover", "Photo"], image_pages={1}))
    result = pdf.read_pdf(str(path), first_page=2, last_page=2)
    assert "Page 2" in result and "no readable text" in result and "scanned image" in result
    mixed = pdf.read_pdf(str(path), first_page=1, last_page=2)
    assert "Cover" in mixed and "no readable text" in mixed


def test_blank_first_pages_name_total_and_next_range(tmp_path):
    path = _write(tmp_path, "blank-first.pdf",
                  _pdf_bytes(["", "", "", "", "", "Readable sixth page"],
                             image_pages={0, 1, 2, 3, 4}))
    result = pdf.read_pdf(str(path), first_page=1, last_page=5)
    assert "Pages 1–5" in result and "no readable text" in result
    assert "The file has 6 pages" in result
    assert "ask for pages 6–6" in result
    assert "Readable sixth page" in pdf.read_pdf(str(path), first_page=6, last_page=6)
    # A blank range at the end of the file names no next range.
    all_blank = _write(tmp_path, "all-blank.pdf",
                       _pdf_bytes(["", ""], image_pages={0, 1}))
    end = pdf.read_pdf(str(all_blank), first_page=1, last_page=2)
    assert "Pages 1–2" in end and "The file has 2 pages." in end
    assert "ask for pages" not in end
    single = pdf.read_pdf(str(path), first_page=1, last_page=1)
    assert "Page 1" in single and "The file has 6 pages" in single
    assert "ask for pages 2–6" in single


def test_blank_tail_pages_advance_the_continuation(tmp_path):
    path = _write(tmp_path, "blank-tail.pdf",
                  _pdf_bytes(["Alpha one", "", "", "Gamma four"],
                             image_pages={1, 2}))
    result = pdf.read_pdf(str(path), first_page=1, last_page=3)
    assert "Alpha one" in result and "Gamma four" not in result
    assert "pages 1–3 of 4" in result
    assert "page 2, 3 had no readable text" in result
    # Pages 2-3 were already inspected, so continuation starts at page 4.
    assert "ask for pages 4–4" in result


def test_windows_paths_quotes_tilde_and_uppercase_pdf(tmp_path, monkeypatch):
    assert str(pdf._normalize_path('"C:\\Users\\ada\\report.pdf"')) == "C:\\Users\\ada\\report.pdf"
    monkeypatch.setenv("HOME", str(tmp_path))
    assert str(pdf._normalize_path("~/report.pdf")) == str(tmp_path / "report.pdf")
    path = _write(tmp_path, "REPORT.PDF", _pdf_bytes(["Uppercase suffix works"]))
    assert "Uppercase suffix works" in pdf.read_pdf(str(path))


def test_missing_extra_is_an_install_hint(tmp_path, monkeypatch):
    # The file must exist: a missing file answers before the import is tried.
    path = _write(tmp_path, "report.pdf", _pdf_bytes(["Alpha one"]))
    monkeypatch.setitem(sys.modules, "pypdf", None)
    result = pdf.read_pdf(str(path))
    assert "install with pip install -e '.[pdf]'" in result


def test_pdf_settings_are_opt_in(monkeypatch):
    monkeypatch.delenv("WAKU_PDF_TOOLS", raising=False)
    assert Settings().pdf_tools is False
    monkeypatch.setenv("WAKU_PDF_TOOLS", "yes")
    assert Settings().pdf_tools is True


def test_read_pdf_registers_only_when_enabled(tmp_path):
    conn = connect(tmp_path)
    off = Settings(home=tmp_path, pdf_tools=False)
    assert "read_pdf" not in build_registry(conn, off, None)._tools
    on = Settings(home=tmp_path, pdf_tools=True)
    assert "read_pdf" in build_registry(conn, on, None)._tools
    conn.close()


def test_eval_factory_disables_pdf_even_when_environment_enables_it(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKU_PDF_TOOLS", "1")
    app = make_waku(tmp_path, client=ScriptedClient([]))
    try:
        assert app.settings.pdf_tools is False
    finally:
        app.close()
