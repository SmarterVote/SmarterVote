import os
from pathlib import Path


def _default_data_dir() -> str:
    # The image keeps this file at /app, which has no parents[2]; its Dockerfile sets DATA_DIR.
    parents = Path(__file__).resolve().parents
    return str(parents[2] / "data" / "published") if len(parents) > 2 else "/app/data/published"


DATA_DIR = os.getenv("DATA_DIR") or _default_data_dir()
GCS_BUCKET = os.getenv("GCS_BUCKET") or os.getenv("GCS_BUCKET_NAME") or ""


def is_production() -> bool:
    """True on the deployed service.

    The deployed ``ENVIRONMENT`` is ``dev``, so the reliable signal is ``K_SERVICE``, which Cloud Run sets
    on every revision. Read at call time so tests can toggle it.
    """
    env = (os.getenv("ENVIRONMENT") or os.getenv("ENV") or "").strip().lower()
    return env in {"prod", "production"} or bool(os.getenv("K_SERVICE"))
