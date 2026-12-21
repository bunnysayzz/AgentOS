FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    POETRY_VIRTUALENVS_CREATE=false

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies from the pinned lockfile (same file
# the root Dockerfile uses; refresh via the Release image workflow).
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

# Copy application
COPY . .
RUN chmod +x entrypoint.sh

# Run
EXPOSE 8000
ENTRYPOINT ["./entrypoint.sh"]
