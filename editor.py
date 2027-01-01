"""Visual PDF editor: open a PDF, edit on the page, save."""
import base64
import html
import json
import os
import re
from functools import lru_cache
from io import BytesIO
from pathlib import Path

import pymupdf
from fontTools.ttLib import TTCollection, TTFont
from flask import Blueprint, jsonify, request, send_file

from translate import LANGUAGES, ask_gemini, saved_key, translate_all

bp = Blueprint("editor", __name__)
ZOOM = 2.5                                  # screen pixels per PDF point

FONTS = {"sans": ["helv", "hebo", "heit", "hebi"],
         "serif": ["tiro", "tibo", "tiit", "tibi"],
         "mono": ["cour", "cobo", "coit", "cobi"]}


# Every other font installed on this computer
FONT_DIR = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
SAME_AS_BUILT_IN = {"arial", "timesnewroman", "couriernew"}


def font_dirs():
    if FONT_DIR.exists():                   # Windows: for everyone, and just for you
        local = os.environ.get("LOCALAPPDATA")
        return [FONT_DIR] + ([Path(local) / "Microsoft" / "Windows" / "Fonts"] if local else [])
    return [Path(p).expanduser() for p in
            ("/usr/share/fonts", "/usr/local/share/fonts", "~/.fonts", "/Library/Fonts", "/System/Library/Fonts")]


def plain(name):
    return re.sub(r"[\W_]", "", name.lower())


@lru_cache(maxsize=1)
def catalogue():
    """id -> (name, [regular, bold, italic, bold italic]), each a (file, number inside the file)."""
    found = {}
    for folder in font_dirs():
        if not folder.is_dir():
            continue
        for path in sorted(folder.rglob("*")):
            kind = path.suffix.lower()
            if kind not in (".ttf", ".otf", ".ttc"):
                continue
            try:
                if kind == ".ttc":
                    with TTCollection(path, lazy=True) as pack:
                        faces = [describe(face) for face in pack.fonts]
                else:
                    with TTFont(path, lazy=True) as face:
                        faces = [describe(face)]
            except Exception:
                continue                    # a damaged font file is simply not listed
            for number, (family, style, weight) in enumerate(faces):
                key = plain(family)
                if not key or family.startswith((".", "@")) or key in SAME_AS_BUILT_IN:
                    continue
                key = "f-" + key if key in FONTS else key
                styles = found.setdefault(key, (family, {}))[1]
                wanted = 700 if style & 1 else 400
                if style not in styles or abs(weight - wanted) < styles[style][0]:
                    styles[style] = (abs(weight - wanted), str(path), number)
    result = {}
    for key, (family, styles) in found.items():
        files = []
        for style in range(4):              # a missing style borrows the nearest one
            best = next(s for s in (style, style & 1, style & 2, 0, 1, 2, 3) if s in styles)
            files.append(styles[best][1:])
        result[key] = (family, files)
    return result


def describe(face):
    names = face["name"]
    family = names.getDebugName(1) or names.getDebugName(16) or ""
    os2 = face["OS/2"] if "OS/2" in face else None
    mac = face["head"].macStyle
    chosen = os2.fsSelection if os2 else 0
    bold = bool(chosen & 32 or mac & 1)
    italic = bool(chosen & 1 or mac & 2)
    return family.strip(), bold + 2 * italic, os2.usWeightClass if os2 else 400


@lru_cache(maxsize=64)
def font_bytes(path, number):
    if not path.lower().endswith(".ttc"):
        return Path(path).read_bytes()
    out = BytesIO()                         # one font taken out of a collection
    with TTFont(path, fontNumber=number) as face:
        face.save(out)
    return out.getvalue()


def font_for(family, style):
    if family in FONTS:
        return pymupdf.Font(FONTS[family][style])
    if family in catalogue():
        return pymupdf.Font(fontbuffer=font_bytes(*catalogue()[family][1][style]))
    raise EditError("That font is not available on this computer.")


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


def family_of(name, flags):
    name = name.split("+")[-1].lower().replace(" ", "")
    known = [key for key in catalogue() if len(key) >= 4 and plain(name).startswith(key)]
    if known:                               # the PDF's own font is on this computer
        return max(known, key=len)
    if flags & 8 or "courier" in name or "mono" in name:
        return "mono"
    if any(w in name for w in ("sans", "arial", "helvetica", "calibri", "inter", "roboto", "glyphless")):
        return "sans"
    if any(w in name for w in ("times", "roman", "serif", "georgia", "cambria", "garamond", "tiro")):
        return "serif"
    return "serif" if flags & 4 else "sans"


def style_runs(spans):
    """Bold labels and the like: the parts of a line that are not all the same."""
    looks = [(bool(x["flags"] & 16), bool(x["flags"] & 2), x["color"], round(x["size"], 1)) for x in spans]
    if len({look for look, x in zip(looks, spans) if x["text"].strip()}) < 2:
        return None
    main = max(zip(spans, looks), key=lambda pair: len(pair[0]["text"]))[1]
    runs = []
    for x, (bold, italic, color, size) in zip(spans, looks):
        run = {"t": x["text"], "b": bold, "i": italic}
        if color != main[2]:
            run["c"] = "#%06x" % color
        if size != main[3]:
            run["z"] = size
        runs.append(run)
    return runs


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
                "family": family_of(s["font"], flags),
                "runs": style_runs(line["spans"]),
                "style": (1 if flags & 16 else 0) + (2 if flags & 2 else 0),
            })
    return result


def rules_of(page):
    """The ruled lines (under headings and so on), with touching pieces joined."""
    pieces = []
    for d in page.get_drawings():
        r = d["rect"]
        colour = d.get("color") or d.get("fill")
        if r.height <= 2.5 and r.width > 0.4 and colour and min(colour) < 0.95:
            thick = d.get("width") if d.get("color") else r.height
            pieces.append([r.x0, (r.y0 + r.y1) / 2, r.x1, max(thick or 0.5, 0.4), list(colour)])
    joined = []
    for p in sorted(pieces, key=lambda p: (round(p[1]), p[0])):
        last = joined[-1] if joined else None
        if last and abs(last[1] - p[1]) < 0.7 and p[0] - last[2] < 1.5 and last[4] == p[4]:
            last[2] = max(last[2], p[2])
        else:
            joined.append(p)
    return [{"x0": x0, "y": y, "x1": x1, "thick": t, "color": "#%02x%02x%02x" % tuple(round(v * 255) for v in c[:3])}
            for x0, y, x1, t, c in joined if x1 - x0 > 30]


def mark_justified(lines, width):
    """Long lines that reach the right margin were justified: keep them that way."""
    long_ones = [l for l in lines if l["bbox"][2] - l["bbox"][0] > width * 0.6 and l["text"].strip().count(" ") > 3]
    for l in long_ones:
        near = [o for o in long_ones if abs(o["bbox"][2] - l["bbox"][2]) < 1.5]
        if len(near) >= 3:
            end_space = len(l["text"]) - len(l["text"].rstrip())    # not visible
            l["justify"] = l["bbox"][2] - l["bbox"][0] - end_space * l["size"] * 0.25
    return lines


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


@bp.get("/editor/fonts")
def fonts():
    listed = [["sans", "Arial"], ["serif", "Times New Roman"], ["mono", "Courier New"]]
    others = sorted(catalogue().items(), key=lambda item: item[1][0].lower())
    return jsonify(listed + [[key, label] for key, (label, _) in others])


@bp.get("/editor/font/<key>/<int:style>")
def font_file(key, style):                  # only fonts from the list above can be asked for
    if key not in catalogue() or not 0 <= style < 4:
        return "No such font", 404
    return send_file(BytesIO(font_bytes(*catalogue()[key][1][style])), mimetype="font/ttf", max_age=86400)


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
            "lines": mark_justified(lines_of(page), page.rect.width),
            "rules": rules_of(page),
            "images": [list(i["bbox"]) for i in page.get_image_info()],
        })
        pages[-1]["crops"] = crops(page)     # keep last: it changes this copy
    return jsonify(zoom=ZOOM, pages=pages)


def write(page, origin, text, size, color=0, family="sans", style=0, runs=None, justify=None, shade=None):
    """Write one line. "runs" are its parts when some words have their own style."""
    if not text:
        return
    if not runs or "".join(r["t"] for r in runs) != text:
        runs = [{"t": text}]
    if justify and text != text.rstrip():       # a space at the end must not take width
        spare = len(text) - len(text.rstrip())
        text = text.rstrip()
        runs = [dict(r) for r in runs]
        while spare and runs:
            cut = min(spare, len(runs[-1]["t"]) - len(runs[-1]["t"].rstrip()))
            runs[-1]["t"] = runs[-1]["t"][:len(runs[-1]["t"]) - cut]
            spare -= cut
            if runs[-1]["t"] == "":
                runs.pop()
            elif not cut:
                break
    if text.strip() == "\u2022":               # a moved bullet keeps its usual size
        x, y = origin
        page.draw_circle((x + size * 0.23, y - size * 0.3), size * 0.17, color=None,
                         fill=pymupdf.sRGB_to_pdf(color))
        return size * 0.46
    # Malayalam, Hindi, Arabic and so on need their letters joined, which only the HTML writer does
    for run in runs:
        bold = run.get("b", bool(style & 1))
        italic = run.get("i", bool(style & 2))
        font = font_for(run.get("f", family), bold + 2 * italic)
        if any(0x590 <= ord(c) <= 0x109F or not font.has_glyph(ord(c)) for c in run["t"]):
            return write_shaped(page, origin, text, size, color, style, shade)
    parts = []
    for run in runs:
        bold = run.get("b", bool(style & 1))
        italic = run.get("i", bool(style & 2))
        font = font_for(run.get("f", family), bold + 2 * italic)
        missing = sorted({c for c in run["t"] if not font.has_glyph(ord(c))})
        if missing:
            raise EditError("The editor's font cannot write: " + " ".join(missing))
        parts.append((run["t"], font, number(run["c"]) if "c" in run else color,
                      run.get("z", size)))
    room = page.rect.width - origin[0] - 4
    width = sum(font.text_length(t, fontsize=z) for t, font, _, z in parts)
    shrink = room / width if room > 0 and width > room else 1     # stay on the page
    extra = 0                               # justify: widen the spaces to fill the width
    if justify and text.count(" ") and (justify - width) / text.count(" ") > -size * 0.1:
        extra, shrink = (justify - width) / text.count(" "), 1
        parts = [(piece, font, colour, z) for part, font, colour, z in parts
                 for piece in re.split("( )", part) if piece]
    x, y = origin
    total = sum(font.text_length(t, fontsize=z * shrink) + (extra if t == " " else 0)
                for t, font, _, z in parts)
    if shade is not None:           # coloured band behind the words, as wide as they are now
        tall = max(z for _, _, _, z in parts) * shrink
        page.draw_rect((x, y - tall * 0.9, x + total, y + tall * 0.25), color=None,
                       fill=pymupdf.sRGB_to_pdf(shade))
    for part, font, colour, z in parts:
        rgb = tuple(((colour >> shift) & 255) / 255 for shift in (16, 8, 0))
        writer = pymupdf.TextWriter(page.rect, color=rgb)
        writer.append((x, y), part, font=font, fontsize=z * shrink)
        writer.write_text(page)
        x += font.text_length(part, fontsize=z * shrink) + (extra if part == " " else 0)
    return total


def write_shaped(page, origin, text, size, color, style, shade):
    """One line in any script. It is shrunk if it would run off the page."""
    x, y = origin
    box = pymupdf.Rect(x, y - size * 1.02, page.rect.width - 4, y + size * 0.75)
    css = ("* {{margin:0;padding:0;font-family:sans-serif;font-size:{}px;line-height:1.15;"
           "color:#{:06x};font-weight:{};font-style:{}}}").format(
        size, color, "bold" if style & 1 else "normal", "italic" if style & 2 else "normal")
    if shade is not None:
        page.draw_rect((x, y - size * 0.9, min(box.x1, x + len(text) * size * 0.55), y + size * 0.3),
                       color=None, fill=pymupdf.sRGB_to_pdf(shade))
    page.insert_htmlbox(box, "<p>" + html.escape(text) + "</p>", css=css)


def watermark(page, text, rgb):
    """Large, faint text running diagonally across the middle of the page."""
    font = pymupdf.Font("hebo")
    missing = sorted({c for c in text if not font.has_glyph(ord(c))})
    if missing:
        raise EditError("The watermark font cannot write: " + " ".join(missing))
    size = min(80, page.rect.width * 0.9 / font.text_length(text, fontsize=1))
    middle = pymupdf.Point(page.rect.width / 2, page.rect.height / 2)
    writer = pymupdf.TextWriter(page.rect, color=rgb, opacity=0.25)
    writer.append((middle.x - font.text_length(text, fontsize=size) / 2, middle.y + size / 3),
                  text, font=font, fontsize=size)
    writer.write_text(page, morph=(middle, pymupdf.Matrix(45)))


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
        looks = []                  # how each edited line looks before its text is removed
        for edit in p.get("text", []):
            box = pymupdf.Rect(lines[edit["line"]]["bbox"])
            area = box + (-1, -0.2 * box.height, 1, 0.12 * box.height)
            looks.append((area, page.get_pixmap(clip=area, dpi=100, annots=False)))
        for edit in p.get("text", []):
            x0, y0, x1, y1 = lines[edit["line"]]["bbox"]
            trim = (y1 - y0) * 0.25         # avoid touching the lines above/below
            page.add_redact_annot((x0, y0 + trim, x1, y1 - trim), fill=False)
        if p.get("text"):
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        # Scanned pages: the letters you see are part of a picture, so removing the
        # text changes nothing. Paint the paper colour over them first.
        for area, before in looks:
            now = page.get_pixmap(clip=area, dpi=100, annots=False)
            if now.samples == before.samples and not now.is_unicolor:
                paper = now.color_topusage()[1]
                page.draw_rect(area, color=None, fill=[v / 255 for v in paper[:3]])

        # 2. remove old images (deleted or replaced)
        for edit in p.get("images", []):
            page.add_redact_annot(images[edit["image"]], fill=False)
        if p.get("images"):
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                  text=pymupdf.PDF_REDACT_TEXT_NONE)

        # ruled lines that were moved, resized or deleted
        rules = rules_of(page) if p.get("rules") else []
        for edit in p.get("rules", []):
            r = rules[edit["rule"]]
            page.add_redact_annot((r["x0"] - 1, r["y"] - 1.5, r["x1"] + 1, r["y"] + 1.5), fill=False)
        if p.get("rules"):
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                  graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                                  text=pymupdf.PDF_REDACT_TEXT_NONE)
        for edit in p.get("rules", []):
            if edit.get("gone"):
                continue
            r = rules[edit["rule"]]
            x, y = r["x0"] + edit.get("dx", 0), r["y"] + edit.get("dy", 0)
            length = edit.get("w", r["x1"] - r["x0"])
            page.draw_line((x, y), (x + length, y), width=r["thick"],
                           color=pymupdf.sRGB_to_pdf(number(r["color"])))

        # 3. write the new content
        for edit in p.get("images", []):
            if edit.get("data"):
                page.insert_image(images[edit["image"]], stream=picture(edit["data"]))
        widths = {}                 # how long each rewritten line ended up
        for edit in p.get("text", []):
            old = lines[edit["line"]]
            bold = edit.get("bold", bool(old["style"] & 1))
            italic = edit.get("italic", bool(old["style"] & 2))
            origin = (old["origin"][0] + edit.get("dx", 0), old["origin"][1] + edit.get("dy", 0))
            widths[edit["line"]] = write(page, origin, edit["value"], edit.get("size", old["size"]),
                  number(edit["color"]) if "color" in edit else old["color"],
                  edit.get("family", old["family"]), bold + 2 * italic, edit.get("runs"), edit.get("justify"),
                  number(edit["shade"]) if "shade" in edit else None)
        # redact / erase first, so anything typed over the box is kept
        hide = [item for item in p.get("added", []) if item["type"] in ("redact", "erase")]
        for item in hide:
            x, y = item["x"], item["y"]
            page.add_redact_annot((x, y, x + item["w"], y + item["h"]),
                                  fill=(0, 0, 0) if item["type"] == "redact" else (1, 1, 1))
        if hide:                            # removes what is underneath
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
        notes = []
        for item in p.get("added", []):
            kind, x, y = item["type"], item["x"], item["y"]
            box = pymupdf.Rect(x, y, x + item.get("w", 0), y + item.get("h", 0))
            rgb = pymupdf.sRGB_to_pdf(number(item.get("color", "#000000")))
            if kind == "text":
                write(page, (x, y + item["size"]), item["value"], item["size"],
                      number(item["color"]), item.get("family", "sans"),
                      bool(item.get("bold")) + 2 * bool(item.get("italic")), item.get("runs"))
            elif kind == "watermark":
                watermark(page, item["value"], rgb)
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
            elif kind == "comment":
                notes.append(((x, y), item["value"]))
        for point, value in notes:
            page.add_text_annot(point, value)
        for mark in p.get("marks", []):
            add = {"highlight": page.add_highlight_annot,
                   "underline": page.add_underline_annot,
                   "strikeout": page.add_strikeout_annot}[mark["style"]]
            moved = next((e for e in p.get("text", []) if e["line"] == mark["line"]), {})
            dx, dy = moved.get("dx", 0), moved.get("dy", 0)
            box = pymupdf.Rect(lines[mark["line"]]["bbox"]) + (dx, dy, dx, dy)
            if widths.get(mark["line"]):
                box.x1 = box.x0 + widths[mark["line"]]
            add(box)
        if p.get("rotate"):
            page.set_rotation(p["rotate"] % 360)

    if not ops["order"]:
        raise EditError("A PDF needs at least one page.")
    doc.select(ops["order"])


@bp.post("/editor/translate")
def translate_selection():
    data = request.get_json()
    texts, language = data.get("texts") or [], data.get("language")
    key = saved_key() or str(data.get("key", "")).strip()
    if language not in LANGUAGES or not texts:
        return "Select some text and a language first.", 400
    if not key:
        return "Type your Gemini API key first.", 400
    try:
        return jsonify(texts=translate_all(texts, language, key, ask_gemini))
    except RuntimeError as e:
        return str(e), 400


@bp.post("/editor/save")
def save():
    try:
        doc = load(request.files["pdf"].read())
        apply(doc, json.load(request.files["ops"]))
        doc.subset_fonts()                  # embed only the letters used
        data = doc.tobytes(garbage=3, deflate=True)
    except EditError as e:
        return str(e), 400
    return send_file(BytesIO(data), mimetype="application/pdf",
                     as_attachment=True, download_name="edited.pdf")