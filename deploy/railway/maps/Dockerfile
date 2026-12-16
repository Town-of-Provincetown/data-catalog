FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

# Pure Python 3.12 stdlib service: zero external pip dependencies required.
COPY maps/storage/ /app/maps/storage/
COPY maps/server/ /app/maps/server/

RUN chmod -R a+rX /app

USER 65534:65534

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD python -B -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8080\")}/healthz', timeout=3)"

CMD ["python", "-B", "-m", "maps.server"]
