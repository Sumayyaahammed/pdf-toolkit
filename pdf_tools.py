import subprocess
from pathlib import Path

import pdfplumber
import pymupdf
from openpyxl import Workbook
from pdf2docx import Converter
from PIL import Image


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

def pdf_to_excel(src, out):            # extracts tables only
    wb = Workbook()
    wb.remove(wb.active)
    with pdfplumber.open(src) as pdf:
        for p, page in enumerate(pdf.pages, 1):
            for t, table in enumerate(page.extract_tables(), 1):
                ws = wb.create_sheet(f"Page{p}_Table{t}")
                for row in table:
                    ws.append(row)
    if not wb.sheetnames:
        wb.create_sheet("No tables found")
    wb.save(out)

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

def office_to_pdf(src, out):           # Word / Excel, needs LibreOffice
    out = Path(out)
    subprocess.run(["soffice", "--headless", "--convert-to", "pdf",
                    "--outdir", str(out.parent), str(src)], check=True)
    (out.parent / (Path(src).stem + ".pdf")).replace(out)