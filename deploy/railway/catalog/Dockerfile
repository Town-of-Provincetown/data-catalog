FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
COPY scripts/catalog/requirements.txt scripts/catalog/
COPY deploy/railway/catalog/requirements.txt deploy/railway/catalog/
RUN python -m pip install --no-cache-dir --only-binary=:all: -r deploy/railway/catalog/requirements.txt \
    && python -c "import boto3, eccodes, scipy.spatial"
COPY forecast/ forecast/
COPY scripts/health/ scripts/health/
COPY releases/v1/index.json releases/v1/
COPY migrations/v2/baseline/matrix.json migrations/v2/baseline/
COPY browser/data/forecasts/ browser/data/forecasts/
COPY deploy/railway/catalog/worker.py deploy/railway/catalog/
RUN chmod -R a+rX /app
USER 65534:65534
CMD ["python", "-m", "deploy.railway.catalog.worker", "--help"]
