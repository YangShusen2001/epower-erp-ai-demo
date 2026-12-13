FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY apps/ai_service/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY apps/ai_service/ai_service /app/ai_service

RUN mkdir -p /app/data/rag /app/data/audit

EXPOSE 8100

CMD ["uvicorn", "ai_service.main:app", "--host", "0.0.0.0", "--port", "8100"]
