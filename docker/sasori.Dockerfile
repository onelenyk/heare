FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN pip install --no-cache-dir \
    fastapi==0.165.0 \
    uvicorn==0.54.0 \
    langgraph==1.2.24 \
    langgraph-checkpoint-sqlite==3.1.3 \
    langchain-core==1.8.5 \
    langchain-openai==1.8.5 \
    aiosqlite==0.22.1 \
    mcp==2.3.0 \
    redis==5.3.1 \
    arq==0.28.0 \
    "psycopg[binary]==3.3.9" \
    psycopg-pool==3.3.3 \
    langfuse==5.2.0 \
    prometheus-client==0.26.0 \
    httpx==0.29.0

COPY sasori/ ./sasori/

EXPOSE 8790

HEALTHCHECK --interval=15s --timeout=5s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8790/health')"
