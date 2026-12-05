FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Copy project metadata and source code
COPY pyproject.toml ./
COPY src ./src
COPY config ./config

RUN pip install --upgrade pip && pip install .

# Ensure local SQLite data directory exists when using default DATABASE_URL
RUN mkdir -p /app/data

EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8501/_stcore/health')" || exit 1

CMD ["streamlit", "run", "src/myrentmonitor/dashboard/app.py", "--server.port=8501", "--server.address=0.0.0.0", "--server.headless=true"]
