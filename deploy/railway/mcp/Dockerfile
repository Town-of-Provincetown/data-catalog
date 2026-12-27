FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

COPY town_mcp/requirements.txt /app/town_mcp/requirements.txt
RUN pip install --no-cache-dir --only-binary=:all: -r /app/town_mcp/requirements.txt

COPY town_mcp/ /app/town_mcp/
COPY products/ /app/products/

USER nobody
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8080\")}/healthz', timeout=3)"

CMD ["python", "-m", "town_mcp.server"]
