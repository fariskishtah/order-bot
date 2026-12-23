FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOST=0.0.0.0 PORT=8000 DATA_DIR=/data OMP_THREAD_LIMIT=1 ORT_DISABLE_TELEMETRY=1
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-ara && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-server.txt ./
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir --no-deps -r requirements-server.txt && pip check \
    && useradd --uid 10001 shop && install -d -o shop /data
COPY . .
# The folders on the server are closed to other users, and the copy keeps that; the shop runs as another user.
RUN chmod -R a+rX /srv
USER shop
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"
CMD ["python", "-m", "app", "--service"]
