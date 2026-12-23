FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY keys.py main.py starknet_deploy.py schema.sql ./
RUN useradd -m runner
USER runner
EXPOSE 8000
# One worker: request limits are counted in memory. PIN limits are in the database.
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
