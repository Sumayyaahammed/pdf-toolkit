import hmac
import os
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from flask import Flask, request, send_file

import pdf_tools as t
from translate import saved_key, translate_pdf
from editor import bp

app = Flask(__name__)
app.register_blueprint(bp)


@app.before_request
def require_password():
    """Ask for a password when APP_PASSWORD is set (use this when hosted online)."""
    wanted = os.environ.get("APP_PASSWORD")
    if not wanted:
        return None
    auth = request.authorization
    given = (auth.password or "") if auth else ""
    if not hmac.compare_digest(given.encode(), wanted.encode()):
        return "Password required", 401, {"WWW-Authenticate": 'Basic realm="PDF Toolkit"'}


def zipped(action, src, out):
    """Run a tool that makes many files and put them in one ZIP."""
    folder = out.parent / "parts"
    folder.mkdir()
    action(src, folder)
    with ZipFile(out, "w") as z:
        for f in sorted(folder.iterdir()):
            z.write(f, f.name)


# id: (action(files, out, password), download name)
TOOLS = {
    "merge":      (lambda f, o, p: t.merge(f, o), "merged.pdf"),
    "split":      (lambda f, o, p: zipped(t.split, f[0], o), "pages.zip"),
    "compress":   (lambda f, o, p: t.compress(f[0], o), "compressed.pdf"),
    "protect":    (lambda f, o, p: t.protect(f[0], o, p), "protected.pdf"),
    "unlock":     (lambda f, o, p: t.unlock(f[0], o, p), "unlocked.pdf"),
    "pdf2word":   (lambda f, o, p: t.pdf_to_word(f[0], o), "converted.docx"),
    "pdf2excel":  (lambda f, o, p: t.pdf_to_excel(f[0], o), "converted.xlsx"),
    "pdf2jpg":    (lambda f, o, p: zipped(t.pdf_to_jpg, f[0], o), "images.zip"),
    "img2pdf":    (lambda f, o, p: t.images_to_pdf(f, o), "images.pdf"),
    "office2pdf": (lambda f, o, p: t.office_to_pdf(f[0], o), "converted.pdf"),
    "pdf2ppt":    (lambda f, o, p: t.pdf_to_ppt(f[0], o), "converted.pptx"),
    "ocr":        (lambda f, o, p: t.ocr(f[0], o, request.form.get("lang", "eng")), "searchable.pdf"),
    "translate":  (lambda f, o, p: translate_pdf(f[0], o, request.form.get("language", ""),
                                                 request.form.get("key", "")), "translated.pdf"),
}


@app.get("/translate/ready")
def translate_ready():
    return {"ready": bool(saved_key())}      # says yes or no, never the key itself


@app.post("/run")
def run():
    action, name = TOOLS[request.form["tool"]]
    with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        paths = []
        for i, f in enumerate(request.files.getlist("files")):
            path = Path(tmp) / f"input{i}{Path(f.filename).suffix.lower()}"
            f.save(path)
            paths.append(path)
        out = Path(tmp) / name
        try:
            action(paths, out, request.form.get("password", ""))
            data = BytesIO(out.read_bytes())
        except Exception as e:
            app.logger.exception("Tool failed")
            reason = str(e) if type(e) is RuntimeError else type(e).__name__
            return f"Failed: {reason.rstrip('.')}. See the terminal for details.", 400
    return send_file(data, as_attachment=True, download_name=name)


if __name__ == "__main__":
    app.run(debug=False)