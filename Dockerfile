FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data

# Liberation Serif/Sans: fonts for the gift tag picture (giftstash/tag_image.py).
RUN apt-get update \
    && apt-get install -y --no-install-recommends fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY giftstash ./giftstash
COPY wsgi.py .

RUN useradd --system --uid 10001 --home /app giftstash \
    && mkdir -p /data && chown giftstash /data
USER giftstash
VOLUME /data
EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=5s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"

# One worker on purpose: SQLite + the in-memory login throttle. Threads handle concurrency.
# --no-control-socket: gunicorn 27+ otherwise tries to create $HOME/.gunicorn, which fails
# when compose runs the container as another uid (HOME is then /). The app doesn't use it.
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--threads", "4", "--no-control-socket", "--access-logfile", "-", "wsgi:app"]
