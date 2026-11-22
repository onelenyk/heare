FROM python:3.12-slim

ENV DEBIAN_FRONTEND=noninteractive \
    BUN_INSTALL=/usr/local \
    UV_NO_CACHE=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    curl \
    ca-certificates \
    unzip \
    ripgrep \
    sqlite3 \
    procps \
    nodejs \
    npm \
    && rm -rf /var/lib/apt/lists/*

# Install uv cleanly to /usr/local/bin
RUN pip install --no-cache-dir uv

# Install Bun into /usr/local so all users can access bun and global packages
RUN curl -fsSL https://bun.sh/install | BUN_INSTALL=/usr/local bash

# Install oh-my-pi (omp) via bun with npm fallback
RUN (bun add -g @oh-my-pi/pi-coding-agent || npm install -g @oh-my-pi/pi-coding-agent) \
    && omp --version

# Install Python test and lint tooling
RUN pip install --no-cache-dir pytest pytest-asyncio ruff

# Create isolated non-root user sasori and workspace /work
RUN useradd -m -s /bin/bash sasori \
    && mkdir -p /work/sasori /work/research /work/fixtures \
    && chown -R sasori:sasori /work /home/sasori

USER sasori
WORKDIR /work
