FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN python -m pip install --no-cache-dir --only-binary=:all: boto3==1.45.0 jsonschema==4.26.0 rfc3339-validator==0.1.4
COPY forecast/ forecast/
COPY scripts/ scripts/
COPY deploy/railway/catalog/ deploy/railway/catalog/
USER 65534:65534
CMD ["timeout", "180", "python", "-m", "deploy.railway.catalog.dispatch"]
