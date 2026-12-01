# MedEquiDocSearch container (used by Hugging Face Spaces, works on any Docker host).
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    HOST=0.0.0.0 \
    PORT=7860

WORKDIR /app

# Python packages + headless Chromium (Playwright for scrapling, Patchright for its stealth session).
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && python -m playwright install --with-deps chromium \
 && python -m patchright install chromium \
 && chmod -R a+rX /ms-playwright

# Hugging Face Spaces runs containers as uid 1000.
RUN useradd -m -u 1000 user
COPY --chown=user . .
USER user

EXPOSE 7860
CMD ["python", "docsearch/server.py"]
