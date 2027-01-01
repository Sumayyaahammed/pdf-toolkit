FROM python:3.13-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc libreoffice-impress fonts-liberation \
    tesseract-ocr tesseract-ocr-ara tesseract-ocr-hin tesseract-ocr-mal \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt gunicorn
COPY app.py editor.py pdf_tools.py translate.py ui.html ./
CMD gunicorn --bind 0.0.0.0:${PORT:-10000} --timeout 180 app:app