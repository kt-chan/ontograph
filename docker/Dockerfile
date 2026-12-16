FROM python:3.11-slim

WORKDIR /app

# Install PostgreSQL and MySQL client CLIs for /reload
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client \
    default-mysql-client \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY config ./config
COPY scripts ./scripts

EXPOSE 8000

CMD ["uvicorn", "app.backend:app", "--host", "0.0.0.0", "--port", "8000"]
