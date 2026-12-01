FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.2 /uv /uvx /bin/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
WORKDIR /srv/backend
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra ocr --no-cache && useradd --uid 10001 --create-home coffeeup
COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./
RUN mkdir -p storage/private && chown -R coffeeup:coffeeup /srv/backend
USER coffeeup
ENV PATH="/srv/backend/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
