# PDF Toolkit

A web-based PDF editor and document converter built with Python and Flask. Run it on your own computer or host it with Docker.

## Features

**Editor**
- Edit existing text and add new text
- Add, replace and delete images
- Remove or change the background of signatures and images
- Draw or upload a signature
- Stamp, highlight, underline, strikeout and comment
- Shapes, freehand drawing, redaction and eraser
- Find and replace, undo and redo
- Reorder, rotate and delete pages

**Convert**
- PDF to Word, Excel, PowerPoint and JPG
- Word, Excel, PowerPoint, JPG and PNG to PDF
- OCR for scanned PDFs (English, Arabic, Hindi, Malayalam)

**Organize**
- Merge, split and compress
- Password protect and unlock (with the known password)

## Requirements

- Python 3
- [LibreOffice](https://www.libreoffice.org/download/) for Word, Excel and PowerPoint to PDF (`soffice` must be on PATH)
- [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) for OCR, with the language data you need

## Run locally (Windows PowerShell)

```powershell
git clone https://github.com/Sumayyaahammed/pdf-toolkit.git
cd pdf-toolkit
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python app.py
```

Then open http://127.0.0.1:5000

On macOS or Linux, activate with `source .venv/bin/activate`.

## Deploy

The included `Dockerfile` installs LibreOffice and Tesseract.

1. Create a Docker web service on a host such as [Render](https://render.com).
2. Connect this repository.
3. Set the environment variable `APP_PASSWORD`. **Without it, anyone with the link can use the app.**

Sign in with any username and that password.

## Project structure

| File | Purpose |
|---|---|
| `app.py` | Web server, password check and tool routes |
| `editor.py` | Opens and saves PDFs for the editor |
| `pdf_tools.py` | Conversion, organizing and OCR functions |
| `ui.html` | User interface |
| `Dockerfile` | Container setup for hosting |

## Limitations

- Text is edited one line at a time and paragraphs do not reflow.
- Edited text uses a standard font that may differ from the original.
- The editor does not properly support writing Hindi, Arabic, Malayalam and some symbols.
- Conversions may not keep the exact layout. PDF to Excel copies tables only and works best with ruled tables.
- OCR makes scanned text searchable, not editable, and can contain mistakes.
- Added signatures are images, not certificate-based digital signatures.

## Credits and licence

Built with Flask, PyMuPDF, pdf2docx, pdfplumber, openpyxl, python-pptx, Pillow, LibreOffice and Tesseract.

PyMuPDF is available under the AGPL-3.0 or a commercial licence. If you host or distribute this app, follow those terms.