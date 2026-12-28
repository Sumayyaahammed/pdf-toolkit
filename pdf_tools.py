import re
import shutil
import subprocess
from datetime import datetime
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pdfplumber
import pymupdf
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from pdf2docx import Converter
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Pt


# ---------- Pages ----------
def merge(files, out):
    result = pymupdf.open()
    for f in files:
        with pymupdf.open(f) as src:
            result.insert_pdf(src)
    result.save(out)

def split(src, folder):
    with pymupdf.open(src) as doc:
        for i in range(len(doc)):
            part = pymupdf.open()
            part.insert_pdf(doc, from_page=i, to_page=i)
            part.save(Path(folder) / f"page_{i + 1}.pdf")

def arrange(src, out, order):          # delete + reorder, e.g. [2, 0] (0 = page 1)
    with pymupdf.open(src) as doc:
        doc.select(order)
        doc.save(out, garbage=3)

def rotate(src, out, page_no, degrees=90):
    with pymupdf.open(src) as doc:
        page = doc[page_no]
        page.set_rotation((page.rotation + degrees) % 360)
        doc.save(out)

def compress(src, out):
    with pymupdf.open(src) as doc:
        doc.rewrite_images(dpi_threshold=150, dpi_target=100, quality=70)
        doc.save(out, garbage=4, deflate=True)


# ---------- Editing ----------
def replace_text(src, out, old, new):
    with pymupdf.open(src) as doc:
        for page in doc:
            hits = page.search_for(old)
            if not hits:
                continue
            for r in hits:
                page.add_redact_annot(r)
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE)
            for r in hits:
                page.insert_text((r.x0, r.y1 - r.height * 0.2), new,
                                 fontsize=r.height * 0.75)
        doc.save(out, garbage=3)

def replace_image(src, out, page_no, new_image, index=0):
    with pymupdf.open(src) as doc:
        page = doc[page_no]
        xref = page.get_images(full=True)[index][0]
        page.replace_image(xref, filename=new_image)
        doc.save(out, garbage=3)

def stamp(src, out, image, page_no, x, y, w=150, h=60):   # signature or stamp
    with pymupdf.open(src) as doc:
        doc[page_no].insert_image(pymupdf.Rect(x, y, x + w, y + h), filename=image)
        doc.save(out)

def mark(src, out, text, style="highlight", comment=None):
    with pymupdf.open(src) as doc:
        for page in doc:
            hits = page.search_for(text)
            if not hits:
                continue
            add = page.add_underline_annot if style == "underline" else page.add_highlight_annot
            add(hits)
            if comment:
                page.add_text_annot(hits[0].tl, comment)
        doc.save(out)


# ---------- Security ----------
def protect(src, out, password):
    if not password:
        raise ValueError("Password required")
    with pymupdf.open(src) as doc:
        doc.save(out, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                 user_pw=password, owner_pw=password)

def unlock(src, out, password):
    with pymupdf.open(src) as doc:
        if doc.needs_pass and not doc.authenticate(password):
            raise ValueError("Wrong password")
        doc.save(out, encryption=pymupdf.PDF_ENCRYPT_NONE)


# ---------- Conversion ----------
def pdf_to_word(src, out):
    cv = Converter(str(src))
    try:
        cv.convert(str(out))
    finally:
        cv.close()

def pdf_to_excel(src, out):
    """Tables only, keeping merged cells, colours, borders, fonts and sizes."""
    with pymupdf.open(src) as doc:
        for page in doc:
            if page.rotation:
                page.remove_rotation()
        wb = Workbook()
        wb.remove(wb.active)
        with pdfplumber.open(BytesIO(doc.tobytes())) as pdf:
            for number, (page, plain) in enumerate(zip(doc, pdf.pages), 1):
                spans = [s for b in page.get_text("dict")["blocks"]
                         for line in b.get("lines", []) for s in line["spans"]
                         if s["text"].strip()]
                fills, rules = _shapes(page)
                for t, table in enumerate(plain.find_tables(), 1):
                    ws = wb.create_sheet(f"Page{number}_Table{t}")
                    _sheet(ws, page.rect, table, spans, fills, rules)
    if not wb.sheetnames:
        wb.create_sheet("No tables found")
    wb.save(out)

def _shapes(page):
    """Coloured boxes, and border lines as (horizontal, position, start, end, thickness)."""
    fills, rules = [], []
    for d in page.get_drawings():
        fill = d.get("fill")
        for item in d["items"]:
            if item[0] == "l":
                a, b = item[1], item[2]
                if abs(a.y - b.y) < 1:
                    rules.append((True, a.y, min(a.x, b.x), max(a.x, b.x), d["width"] or 0.5))
                elif abs(a.x - b.x) < 1:
                    rules.append((False, a.x, min(a.y, b.y), max(a.y, b.y), d["width"] or 0.5))
            elif item[0] == "re":
                r = item[1]
                if fill and r.height <= 3 and r.width > 3:
                    rules.append((True, (r.y0 + r.y1) / 2, r.x0, r.x1, r.height))
                elif fill and r.width <= 3 and r.height > 3:
                    rules.append((False, (r.x0 + r.x1) / 2, r.y0, r.y1, r.width))
                elif fill and min(fill) < 0.99:
                    fills.append((r, "".join(f"{round(c * 255):02X}" for c in fill[:3])))
    return fills, rules

def _side(rules, horizontal, position, start, end):
    """The Excel border for one edge of a cell, built from the PDF's lines."""
    covered, thickness = 0, 0
    for h, pos, a, b, width in rules:
        overlap = min(end, b) - max(start, a)
        if h == horizontal and abs(pos - position) <= 1.5 and overlap > 0:
            covered += overlap
            thickness = max(thickness, width)
    if covered < (end - start) * 0.6:
        return Side()
    return Side(style="medium" if thickness >= 1.2 else "thin")

def _rows_of_text(spans):
    rows = []
    for s in sorted(spans, key=lambda s: (s["bbox"][1] + s["bbox"][3])):
        middle = (s["bbox"][1] + s["bbox"][3]) / 2
        if rows and middle < rows[-1][0]["bbox"][3]:
            rows[-1].append(s)
        else:
            rows.append([s])
    return [sorted(r, key=lambda s: s["bbox"][0]) for r in rows]

def _value(text):
    """Real dates and numbers, displayed the way the PDF shows them."""
    if re.fullmatch(r"\d{2}-\d{2}-\d{4}", text):
        try:
            return datetime.strptime(text, "%d-%m-%Y"), "dd-mm-yyyy"
        except ValueError:
            pass
    if re.fullmatch(r"-?(0|[1-9]\d{0,11})(\.\d{1,4})?", text):
        places = len(text.partition(".")[2])
        return float(text), "0." + "0" * places if places else "0"
    if text.startswith("="):
        text = "'" + text                   # never turn PDF text into a formula
    return text, "General"

def _sheet(ws, page, table, spans, fills, rules):
    left, _, right, _ = table.bbox
    cells = []                              # [x0, y0, x1, y1, rows of text]
    for x0, y0, x1, y1 in table.cells:
        inside = [s for s in spans
                  if x0 <= (s["bbox"][0] + s["bbox"][2]) / 2 < x1
                  and y0 <= (s["bbox"][1] + s["bbox"][3]) / 2 < y1]
        lines = _rows_of_text(inside)
        if len(lines) > 1 and x0 <= left + 1 and x1 >= right - 1:   # a title block
            cuts = [y0] + [line[0]["bbox"][1] for line in lines[1:]] + [y1]
            cells += [[x0, a, x1, b, [line]] for a, b, line in zip(cuts, cuts[1:], lines)]
        else:
            cells.append([x0, y0, x1, y1, lines])

    def edges(values):
        result = []
        for v in sorted(values):
            if not result or v - result[-1] > 2:
                result.append(v)
        return result

    xs = edges([c[0] for c in cells] + [c[2] for c in cells])
    ys = edges([c[1] for c in cells] + [c[3] for c in cells])
    nearest = lambda values, v: min(range(len(values)), key=lambda i: abs(values[i] - v))

    for i, (a, b) in enumerate(zip(xs, xs[1:]), 1):
        ws.column_dimensions[get_column_letter(i)].width = ((b - a) * 96 / 72) / 7
    for i, (a, b) in enumerate(zip(ys, ys[1:]), 1):
        ws.row_dimensions[i].height = b - a

    for x0, y0, x1, y1, lines in cells:
        c0, c1 = nearest(xs, x0) + 1, nearest(xs, x1)
        r0, r1 = nearest(ys, y0) + 1, nearest(ys, y1)
        if c1 < c0 or r1 < r0:
            continue
        cell = ws.cell(r0, c0)
        horizontal = "center"
        if lines:
            text = "\n".join(" ".join(s["text"].strip() for s in line) for line in lines)
            first = lines[0][0]
            gap_left = first["bbox"][0] - x0
            gap_right = x1 - lines[0][-1]["bbox"][2]
            if abs(gap_left - gap_right) > max(6, (x1 - x0) * 0.08):
                horizontal = "left" if gap_left < gap_right else "right"
            cell.value, cell.number_format = _value(text)
            name = first["font"].split("+")[-1].split("-")[0].split(",")[0]
            name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)       # BookAntiqua -> Book Antiqua
            if "Shadow" in first["font"] and "Shadow" not in name:
                name += " Shadow"
            cell.font = Font(name=name, size=round(first["size"] * 2) / 2,
                             bold=bool(first["flags"] & 16) or "Bold" in first["font"],
                             italic=bool(first["flags"] & 2),
                             color=f"{first['color']:06X}")
        cell.alignment = Alignment(horizontal=horizontal, vertical="center",
                                   wrap_text=len(lines) > 1)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        colour = None
        for rect, rgb in fills:             # the box painted last wins
            if rect.x0 <= cx <= rect.x1 and rect.y0 <= cy <= rect.y1:
                colour = rgb
        top = _side(rules, True, y0, x0, x1)
        bottom = _side(rules, True, y1, x0, x1)
        start = _side(rules, False, x0, y0, y1)
        end = _side(rules, False, x1, y0, y1)
        for r in range(r0, r1 + 1):
            for c in range(c0, c1 + 1):
                part = ws.cell(r, c)
                part.border = Border(top=top if r == r0 else Side(),
                                     bottom=bottom if r == r1 else Side(),
                                     left=start if c == c0 else Side(),
                                     right=end if c == c1 else Side())
                if colour and colour != "FFFFFF":
                    part.fill = PatternFill("solid", fgColor=colour)
        if (r1, c1) != (r0, c0):
            ws.merge_cells(start_row=r0, start_column=c0, end_row=r1, end_column=c1)

    # print like the original page
    ws.sheet_view.showGridLines = False
    ws.page_setup.paperSize = 1 if abs(page.width - 612) < 5 else 9     # Letter or A4
    ws.page_setup.orientation = "landscape" if page.width > page.height else "portrait"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_options.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.5

def pdf_to_jpg(src, folder):
    with pymupdf.open(src) as doc:
        for i, page in enumerate(doc, 1):
            page.get_pixmap(dpi=200).save(str(Path(folder) / f"page_{i}.jpg"))

def images_to_pdf(files, out):         # JPG and PNG
    pages = []
    for f in files:
        img = Image.open(f).convert("RGBA")
        white = Image.new("RGBA", img.size, "white")
        pages.append(Image.alpha_composite(white, img).convert("RGB"))
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:])

def ocr(src, out, language="eng"):     # scanned pages become searchable
    program = shutil.which("tesseract") or r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    if not Path(program).exists():
        raise RuntimeError("Tesseract OCR is not installed.")
    if language not in ("eng", "ara", "hin", "mal"):
        raise RuntimeError("Unknown OCR language.")
    with pymupdf.open(src) as doc, TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        result = pymupdf.open()
        for i, page in enumerate(doc):
            if page.rotation:
                page.remove_rotation()
            result.insert_pdf(doc, from_page=i, to_page=i)
            if page.get_text().strip():          # already has text: nothing to do
                continue
            image, base = Path(tmp) / f"{i}.png", Path(tmp) / f"{i}"
            # grey reads better than colour; the page you get back keeps its colours
            page.get_pixmap(dpi=300, colorspace=pymupdf.csGRAY).save(str(image))
            done = subprocess.run([program, str(image), str(base), "-l", language,
                                   "--dpi", "300", "-c", "textonly_pdf=1", "pdf"],
                                  capture_output=True)
            if done.returncode:
                raise RuntimeError(f"OCR failed. Is the '{language}' language installed?")
            # Read it into memory: opened by name, Windows keeps the file locked.
            data = Path(f"{base}.pdf").read_bytes()
            with pymupdf.open(stream=data, filetype="pdf") as words:   # invisible text
                result[-1].show_pdf_page(result[-1].rect, words, 0)
        result.save(out, garbage=3, deflate=True)

def pdf_to_ppt(src, out):
    """One slide per page: the page artwork as a picture, its text as text boxes."""
    deck = Presentation()
    with pymupdf.open(src) as doc:
        for page in doc:
            if page.rotation:
                page.remove_rotation()
        width, height = doc[0].rect.width, doc[0].rect.height
        deck.slide_width, deck.slide_height = Pt(width), Pt(height)
        for page in doc:
            lines = []
            for block in page.get_text("dict")["blocks"]:
                for line in block.get("lines", []):
                    spans = [s for s in line["spans"] if s.get("alpha", 255)]
                    if line["dir"] == (1.0, 0.0) and any(s["text"].strip() for s in spans):
                        lines.append(spans)
            for spans in lines:                  # take the text off the picture
                for s in spans:
                    x0, y0, x1, y1 = s["bbox"]
                    trim = (y1 - y0) * 0.25
                    page.add_redact_annot((x0, y0 + trim, x1, y1 - trim), fill=False)
            if lines:
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                      graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)

            scale = min(width / page.rect.width, height / page.rect.height)
            left = (width - page.rect.width * scale) / 2
            top = (height - page.rect.height * scale) / 2
            slide = deck.slides.add_slide(deck.slide_layouts[6])     # blank
            slide.shapes.add_picture(
                BytesIO(page.get_pixmap(dpi=150).tobytes("png")),
                Pt(left), Pt(top), Pt(page.rect.width * scale), Pt(page.rect.height * scale))
            for spans in lines:
                x0 = min(s["bbox"][0] for s in spans)
                y0 = min(s["bbox"][1] for s in spans)
                x1 = max(s["bbox"][2] for s in spans)
                y1 = max(s["bbox"][3] for s in spans)
                frame = slide.shapes.add_textbox(
                    Pt(left + x0 * scale), Pt(top + y0 * scale),
                    Pt((x1 - x0) * scale), Pt((y1 - y0) * scale)).text_frame
                frame.word_wrap = False
                frame.margin_left = frame.margin_right = 0
                frame.margin_top = frame.margin_bottom = 0
                for s in spans:
                    run = frame.paragraphs[0].add_run()
                    run.text = s["text"]
                    name = s["font"].split("+")[-1].split("-")[0].split(",")[0]
                    run.font.name = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)
                    run.font.size = Pt(max(1, round(s["size"] * scale, 1)))
                    run.font.bold = bool(s["flags"] & 16) or "Bold" in s["font"]
                    run.font.italic = bool(s["flags"] & 2)
                    run.font.color.rgb = RGBColor.from_string(f"{s['color']:06X}")
    deck.save(out)

def office_to_pdf(src, out):           # Word / Excel / PowerPoint, needs LibreOffice
    out = Path(out)
    program = shutil.which("soffice") or r"C:\Program Files\LibreOffice\program\soffice.exe"
    subprocess.run([program, "--headless", "--convert-to", "pdf",
                    "--outdir", str(out.parent), str(src)], check=True)
    (out.parent / (Path(src).stem + ".pdf")).replace(out)