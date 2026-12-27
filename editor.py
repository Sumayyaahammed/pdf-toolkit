"""Visual PDF editor: open a PDF, edit on the page, save."""
import base64
import json
from io import BytesIO
from pathlib import Path

import pymupdf
from flask import Blueprint, jsonify, request, send_file

bp = Blueprint("editor", __name__)
ZOOM = 1.5                                  # screen pixels per PDF point

FONTS = {"sans": ["helv", "hebo", "heit", "hebi"],
         "serif": ["tiro", "tibo", "tiit", "tibi"],
         "mono": ["cour", "cobo", "coit", "cobi"]}


class EditError(Exception):
    pass


def load(data):
    doc = pymupdf.open(stream=data, filetype="pdf")
    if doc.needs_pass:
        raise EditError("This PDF is password protected. Unlock it first.")
    for page in doc:
        if page.rotation:
            page.remove_rotation()          # keeps screen and PDF positions equal
    return doc


def lines_of(page):
    result = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            spans = [s for s in line["spans"] if s["text"].strip()]
            if not spans or line["dir"] != (1.0, 0.0):
                continue                    # sideways text is left alone
            s = max(spans, key=lambda x: len(x["text"]))
            flags = s["flags"]
            result.append({
                "text": "".join(x["text"] for x in line["spans"]),
                "bbox": list(line["bbox"]),
                "origin": list(line["spans"][0]["origin"]),
                "size": s["size"],
                "color": s["color"],
                "family": "mono" if flags & 8 else "serif" if flags & 4 else "sans",
                "style": (1 if flags & 16 else 0) + (2 if flags & 2 else 0),
            })
    return result


def crops(page):
    """Each picture on the page without the text and lines drawn over it."""
    boxes = [i["bbox"] for i in page.get_image_info()]
    if not boxes:
        return []
    page.add_redact_annot(page.rect, fill=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                          graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED)
    result = []
    for box in boxes:
        clip = pymupdf.Rect(box) & page.rect
        if clip.is_empty:
            result.append("")
            continue
        png = page.get_pixmap(clip=clip, dpi=200).tobytes("png")
        result.append("data:image/png;base64," + base64.b64encode(png).decode())
    return result


@bp.get("/")
def editor():
    return send_file(Path(__file__).with_name("ui.html"))


@bp.post("/editor/open")
def open_pdf():
    try:
        doc = load(request.files["pdf"].read())
    except EditError as e:
        return str(e), 400
    except Exception:
        return "This file could not be opened as a PDF.", 400
    pages = []
    for page in doc:
        png = page.get_pixmap(matrix=pymupdf.Matrix(ZOOM, ZOOM)).tobytes("png")
        pages.append({
            "width": page.rect.width, "height": page.rect.height,
            "png": base64.b64encode(png).decode(),
            "lines": lines_of(page),
            "images": [list(i["bbox"]) for i in page.get_image_info()],
        })
        pages[-1]["crops"] = crops(page)     # keep last: it changes this copy
    return jsonify(zoom=ZOOM, pages=pages)


def write(page, origin, text, size, color=0, family="sans", style=0):
    if not text:
        return
    font = pymupdf.Font(FONTS[family][style])
    missing = sorted({c for c in text if not font.has_glyph(ord(c))})
    if missing:
        raise EditError("The editor's font cannot write: " + " ".join(missing))
    room = page.rect.width - origin[0] - 4
    width = font.text_length(text, fontsize=size)
    if room > 0 and width > room:
        size *= room / width                # shrink so it stays on the page
    rgb = tuple(((color >> shift) & 255) / 255 for shift in (16, 8, 0))
    writer = pymupdf.TextWriter(page.rect, color=rgb)
    writer.append(origin, text, font=font, fontsize=size)
    writer.write_text(page)


def number(colour):                        # "#rrggbb" -> integer
    return int(colour.lstrip("#"), 16)


def picture(data_url):
    return base64.b64decode(data_url.split(",", 1)[1])


def apply(doc, ops):
    for key, p in ops["pages"].items():
        page = doc[int(key)]
        lines = lines_of(page)
        images = [list(i["bbox"]) for i in page.get_image_info()]

        # 1. remove old text
        for edit in p.get("text", []):
            x0, y0, x1, y1 = lines[edit["line"]]["bbox"]
            trim = (y1 - y0) * 0.25         # avoid touching the lines above/below
            page.add_redact_annot((x0, y0 + trim, x1, y1 - trim), fill=False)
        if p.get("text"):
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)

        # 2. remove old images (deleted or replaced)
        for edit in p.get("images", []):
            page.add_redact_annot(images[edit["image"]], fill=False)
        if p.get("images"):
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                  text=pymupdf.PDF_REDACT_TEXT_NONE)

        # 3. write the new content
        for edit in p.get("images", []):
            if edit.get("data"):
                page.insert_image(images[edit["image"]], stream=picture(edit["data"]))
        for edit in p.get("text", []):
            old = lines[edit["line"]]
            write(page, old["origin"], edit["value"], old["size"],
                  old["color"], old["family"], old["style"])
        hide = []                           # redact / erase boxes, applied last
        notes = []
        for item in p.get("added", []):
            kind, x, y = item["type"], item["x"], item["y"]
            box = pymupdf.Rect(x, y, x + item.get("w", 0), y + item.get("h", 0))
            rgb = pymupdf.sRGB_to_pdf(number(item.get("color", "#000000")))
            if kind == "text":
                write(page, (x, y + item["size"]), item["value"], item["size"],
                      number(item["color"]))
            elif kind == "stamp":
                page.draw_rect(box, color=rgb, width=2)
                write(page, (x + 8, y + box.height * 0.7), item["value"],
                      box.height * 0.55, number(item["color"]), "sans", 1)
            elif kind == "image":
                page.insert_image(box, stream=picture(item["data"]))
            elif kind == "rect":
                page.draw_rect(box, color=rgb, width=1.5)
            elif kind == "draw" and len(item["points"]) > 1:
                page.draw_polyline(item["points"], color=rgb, width=1.5)
            elif kind in ("redact", "erase"):
                hide.append((box, (0, 0, 0) if kind == "redact" else (1, 1, 1)))
            elif kind == "comment":
                notes.append(((x, y), item["value"]))
        for box, fill in hide:
            page.add_redact_annot(box, fill=fill)
        if hide:                            # removes what is underneath
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
        for point, value in notes:
            page.add_text_annot(point, value)
        for mark in p.get("marks", []):
            add = {"highlight": page.add_highlight_annot,
                   "underline": page.add_underline_annot,
                   "strikeout": page.add_strikeout_annot}[mark["style"]]
            add(pymupdf.Rect(lines[mark["line"]]["bbox"]))
        if p.get("rotate"):
            page.set_rotation(p["rotate"] % 360)

    if not ops["order"]:
        raise EditError("A PDF needs at least one page.")
    doc.select(ops["order"])


@bp.post("/editor/save")
def save():
    try:
        doc = load(request.files["pdf"].read())
        apply(doc, json.load(request.files["ops"]))
        data = doc.tobytes(garbage=3, deflate=True)
    except EditError as e:
        return str(e), 400
    return send_file(BytesIO(data), mimetype="application/pdf",
                     as_attachment=True, download_name="edited.pdf")