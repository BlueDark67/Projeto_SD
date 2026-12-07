FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    INVENTORY_DATABASE_PATH=/var/lib/inventory/inventory.db

WORKDIR /app

RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin appuser \
    && mkdir -p /var/lib/inventory \
    && chown appuser:appuser /var/lib/inventory

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY main.py ./
COPY controller/ ./controller/
COPY model/ ./model/
COPY services/ ./services/
COPY repositories/ ./repositories/
COPY monitoring/ ./monitoring/
COPY seeds/ ./seeds/

USER appuser

EXPOSE 8005

HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8005/metrics', timeout=2).close()"]

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8005", "--workers", "1"]
