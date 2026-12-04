# MedEquiDocSearch container image (runs on any Docker host).
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    HOST=0.0.0.0 \
    PORT=7860

WORKDIR /app

# PDF tools plus the browser dependencies used by live search.
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && python -m playwright install --with-deps chromium \
 && python -m patchright install chromium \
 && chmod -R a+rX /ms-playwright

# Run as an unprivileged user (uid 1000).
RUN useradd -m -u 1000 user
COPY --chown=user . .
USER user

EXPOSE 7860
CMD ["python", "docsearch/server.py"]
