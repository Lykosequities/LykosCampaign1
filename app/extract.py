"""Turns an uploaded PDF, Excel, Word or PowerPoint file into plain text for Claude to read."""
import io

MAX_BYTES = 25 * 1024 * 1024
MAX_CHARS = 300_000
KINDS = (".pdf", ".xlsx", ".xlsm", ".docx", ".pptx", ".txt", ".csv", ".md")


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader
    return "\n\n".join((page.extract_text() or "") for page in PdfReader(io.BytesIO(data)).pages)


def _excel(data: bytes) -> str:
    from openpyxl import load_workbook
    out = []
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    for ws in wb.worksheets:
        out.append(f"## Sheet: {ws.title}")
        for row in ws.iter_rows(max_row=600, max_col=40, values_only=True):
            cells = ["" if v is None else str(v) for v in row]
            if any(cells):
                out.append("\t".join(cells).rstrip())
    return "\n".join(out)


def _word(data: bytes) -> str:
    from docx import Document
    doc = Document(io.BytesIO(data))
    out = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            out.append("\t".join(c.text for c in row.cells))
    return "\n".join(out)


def _powerpoint(data: bytes) -> str:
    from pptx import Presentation
    out = []
    for i, slide in enumerate(Presentation(io.BytesIO(data)).slides, 1):
        out.append(f"## Slide {i}")
        for shape in slide.shapes:
            if shape.has_text_frame:
                out.append(shape.text_frame.text)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    out.append("\t".join(c.text for c in row.cells))
    return "\n".join(out)


def extract(filename: str, data: bytes) -> tuple[str, str]:
    """Return (text, warning). A warning means Claude will read little or nothing from this file."""
    name = filename.lower()
    try:
        if name.endswith(".pdf"):
            text = _pdf(data)
        elif name.endswith((".xlsx", ".xlsm")):
            text = _excel(data)
        elif name.endswith(".docx"):
            text = _word(data)
        elif name.endswith(".pptx"):
            text = _powerpoint(data)
        elif name.endswith((".txt", ".csv", ".md")):
            text = data.decode("utf-8", errors="replace")
        else:
            return "", "This file type can't be read. Use PDF, .xlsx, .docx or .pptx."
    except Exception as e:
        return "", f"Could not read this file ({type(e).__name__})"
    text = text.replace("\x00", "").strip()
    if len(text) < 200:
        return text, "Little or no readable text. If it is a scanned PDF, Claude can't read it."
    if len(text) > MAX_CHARS:
        return text[:MAX_CHARS], "Very long file; only the first part is read."
    return text, ""
