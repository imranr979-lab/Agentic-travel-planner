FROM python:3.11-slim

WORKDIR /app

# Prevent Python cache files and enable immediate container logs
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# build-essential supports packages that require compilation
# apt-get upgrade pulls the Debian security fixes published after the base image was built (openssl, zstd, shadow)
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    build-essential \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first for Docker build caching
COPY requirements.txt .

# Install Python dependencies
COPY requirements-oidc.txt requirements-cloud.txt ./
ARG WITH_OIDC=0
ARG WITH_CLOUD_GUARDRAILS=0
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && if [ "$WITH_OIDC" = "1" ]; then pip install --no-cache-dir -r requirements-oidc.txt; fi \
    && if [ "$WITH_CLOUD_GUARDRAILS" = "1" ]; then pip install --no-cache-dir -r requirements-cloud.txt; fi \
    && pip uninstall -y setuptools wheel   # build tools are not needed at run time; their vendored copies carry HIGH CVEs

# Copy the complete project
COPY . .

# Render sets PORT at runtime; default to 8000 for local runs
ENV PORT=8000
EXPOSE 8000

# Run as a non-root user
RUN useradd --create-home --uid 10001 appuser && chown -R appuser /app
USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s \
  CMD curl -fsS http://127.0.0.1:${PORT}/health || exit 1

# Shell form so ${PORT} is expanded at runtime
# --timeout-graceful-shutdown: on SIGTERM finish in-flight plans (up to 30 s) before exiting; pair with ECS stopTimeout / k8s terminationGracePeriodSeconds
CMD uvicorn app:app --host 0.0.0.0 --port ${PORT} --timeout-graceful-shutdown 30 --no-server-header --proxy-headers --forwarded-allow-ips='*'
