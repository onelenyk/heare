FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY sasori/requirements.txt /tmp/requirements.txt
# pytest is the sandbox's own: puppets and self-verification run it, so it
# ships here even though it is not a runtime dependency of the brain itself.
RUN pip install --no-cache-dir -r /tmp/requirements.txt pytest==8.4.1

RUN useradd --create-home --shell /bin/bash sasori \
    && mkdir -p /workspace \
    && chown -R sasori:sasori /workspace

WORKDIR /app

COPY sasori/ ./sasori/

USER sasori

EXPOSE 8790

HEALTHCHECK --interval=15s --timeout=5s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health')"

CMD ["python", "-m", "sasori.runtime", "--target", "/workspace", "--host", "0.0.0.0", "--port", "8790", "--openrouter"]
