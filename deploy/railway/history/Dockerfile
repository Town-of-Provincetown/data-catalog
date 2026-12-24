FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080
RUN python -m pip install --no-cache-dir --only-binary=:all: boto3==1.45.0 gunicorn==27.0.1
COPY app.py ./
USER 65534:65534
EXPOSE 8080
CMD ["sh", "-c", "exec gunicorn --no-control-socket --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 45 app:application"]
