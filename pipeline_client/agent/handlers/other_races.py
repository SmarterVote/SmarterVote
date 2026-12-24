"""Look up who is running elsewhere in the state, to catch candidates added to the wrong race."""

from __future__ import annotations

import json
import logging

logger = logging.getLogger("pipeline")


def _get_other_state_candidates(race_id: str, state: str | None) -> set[str]:
    """Retrieve candidate names from other races in the same state/cycle to detect contamination."""
    other_names = set()
    if not state:
        return other_names

    # Determine storage mode from settings
    try:
        from pipeline_client.backend.settings import settings

        storage_mode = settings.storage_mode
        project = settings.firestore_project
    except Exception:
        storage_mode = "local"
        project = None

    if storage_mode == "gcp":
        try:
            from google.cloud import firestore

            from shared.config import FIRESTORE_RACES_COLLECTION

            db = firestore.Client(project=project) if project else firestore.Client()
            races_ref = db.collection(FIRESTORE_RACES_COLLECTION).where("state", "==", state).stream()
            for doc in races_ref:
                other_race_id = doc.id
                if other_race_id == race_id:
                    continue
                data = doc.to_dict() or {}
                for cand in data.get("candidates", []):
                    if isinstance(cand, dict) and cand.get("name") and cand.get("withdrawn") is not True:
                        other_names.add(cand["name"].strip())
        except Exception as exc:
            # Fails open: the cross-race contamination guard runs without
            # other-race names. Log so a broken Firestore read is visible.
            logger.warning(
                "Cross-race contamination guard disabled for %s: could not load other %s races from Firestore: %s",
                race_id,
                state,
                exc,
            )
    else:
        try:
            from shared.config import FIRESTORE_RACES_COLLECTION, local_paths

            prefix = race_id.split("-")[0].lower() if "-" in race_id else ""
            if not prefix:
                return other_names

            for directory in (local_paths.drafts_dir, local_paths.published_dir):
                if not directory.exists():
                    continue
                for path in directory.glob(f"{prefix}-*.json"):
                    if path.stem == race_id:
                        continue
                    try:
                        with path.open("r", encoding="utf-8") as f:
                            data = json.load(f)
                        if data.get("state") == state:
                            for cand in data.get("candidates", []):
                                if isinstance(cand, dict) and cand.get("name") and cand.get("withdrawn") is not True:
                                    other_names.add(cand["name"].strip())
                    except Exception as exc:
                        logger.warning("Contamination guard skipped unreadable race file %s: %s", path, exc)
                        continue
        except Exception as exc:
            logger.warning(
                "Cross-race contamination guard disabled for %s: could not load other %s races locally: %s",
                race_id,
                state,
                exc,
            )

    return other_names
