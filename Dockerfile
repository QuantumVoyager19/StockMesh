# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY pyproject.toml ./
COPY src ./src
COPY db/migrations ./db/migrations
COPY data/sample ./data/sample

RUN --mount=type=cache,id=stockmesh-core-pypi,target=/root/.cache/pip \
    python -m pip install --timeout 300 --retries 10 \
        --index-url https://pypi.org/simple . \
    && useradd --create-home --uid 10001 stockmesh \
    && mkdir -p /app/data /app/artifacts/models \
    && chown -R stockmesh:stockmesh /app

USER stockmesh
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["uvicorn", "stockmesh.api.app:app", "--host", "0.0.0.0", "--port", "8000"]
