FROM python:3.14-slim@sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d

WORKDIR /app

# The digest pin freezes Debian packages at the base image's build date; take
# security updates so a newly published OS CVE doesn't fail the Trivy gate.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-constraints.txt .
COPY services/races-api/requirements.txt .
# The base image's pip vendors its own certifi; 26.2.2 carries the GHSA-6q48-6c7w-9gw2 fix.
RUN pip install --no-cache-dir --upgrade pip==26.2.2 \
    && pip install --no-cache-dir -c requirements-constraints.txt -r requirements.txt

COPY services/races-api/main.py .
COPY services/races-api/config.py .
COPY services/races-api/constants.py .
COPY services/races-api/schemas.py .
COPY services/races-api/simple_publish_service.py .
COPY services/races-api/analytics_middleware.py .
COPY services/races-api/analytics_store.py .
COPY services/races-api/cloudflare_analytics.py .
COPY services/races-api/chamber_narratives.py .
COPY services/races-api/gcp_costs.py .
COPY services/races-api/pipeline_diagnostics.py .
COPY services/races-api/auth.py .
COPY services/races-api/request_models.py .
COPY services/races-api/firestore_helpers.py .
COPY services/races-api/gcs_helpers.py .
COPY services/races-api/cloud_run_jobs.py .
COPY services/races-api/run_service.py .
COPY services/races-api/rate_limit.py .
COPY services/races-api/live_feeds.py .
COPY services/races-api/routers ./routers
COPY shared /app/shared
# Directory of sitting officials, to check and price research requests.
COPY web/src/lib/officials /app/officials_data
COPY pipeline_client/__init__.py /app/pipeline_client/__init__.py
COPY pipeline_client/logging_utils.py /app/pipeline_client/logging_utils.py
COPY pipeline_client/backend/__init__.py /app/pipeline_client/backend/__init__.py
COPY pipeline_client/backend/pipeline_metrics.py /app/pipeline_client/backend/pipeline_metrics.py

# data/published is not baked into the image; deployed instances read from GCS.
# For local development, mount or copy data/published manually.
RUN mkdir -p /app/data/published

RUN useradd --create-home --shell /usr/sbin/nologin app \
    && chown -R app:app /app
USER app

ENV PYTHONUNBUFFERED=1 \
    DATA_DIR=/app/data/published/ \
    OFFICIALS_DATA_DIR=/app/officials_data

EXPOSE 8080

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
