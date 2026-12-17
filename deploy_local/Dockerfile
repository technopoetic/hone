FROM ghcr.io/astral-sh/uv:0.12.18 AS uv
FROM node:22-bookworm AS node
FROM python:3.12-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    git \
    ripgrep \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /uvx /bin/
COPY --from=node /usr/local/ /usr/local/

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --frozen

COPY package.json package-lock.json ./
RUN npm ci

RUN useradd --create-home --uid 1000 hone \
    && mkdir -p /data \
    && chown -R hone:hone /app /data

USER hone
EXPOSE 8420

CMD ["uv", "run", "--frozen", "hone", "serve"]
