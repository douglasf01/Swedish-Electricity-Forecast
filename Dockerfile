# One image for the web service and for the daily routine on a SQLite file.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /usr/local/bin/uv
# LightGBM needs the OpenMP runtime.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH" \
    DATA_DIR=/tmp/data PYTHONUNBUFFERED=1

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache

COPY elforecast ./elforecast
COPY results ./results
RUN uv sync --frozen --no-dev --no-cache

RUN useradd --create-home app
USER app
EXPOSE 8080
CMD ["sh", "-c", "uvicorn elforecast.app:create_app --factory --host 0.0.0.0 --port ${PORT:-8080}"]
