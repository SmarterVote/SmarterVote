"""Raise each race's ``total_runs`` to the number of finished runs stored for it.

Prints what would change; pass --apply to write.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import Any, List, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from shared.config import FIRESTORE_RACES_COLLECTION, FIRESTORE_RUNS_COLLECTION


def backfill(db: Any, apply: bool = False) -> List[Tuple[str, int, int]]:
    """Return (race_id, stored count, new count) for every race whose counter is too low."""
    runs = db.collection(FIRESTORE_RUNS_COLLECTION).select(["race_id", "status"]).stream()
    # The worker counts the same outcomes: cancelled runs are left out.
    counts = Counter(
        run.get("race_id") for run in (doc.to_dict() for doc in runs) if run.get("status") in ("completed", "failed")
    )
    changes = []
    for doc in db.collection(FIRESTORE_RACES_COLLECTION).select(["total_runs"]).stream():
        stored = int((doc.to_dict() or {}).get("total_runs") or 0)
        # Never lowered: finished runs get pruned.
        if counts[doc.id] > stored:
            changes.append((doc.id, stored, counts[doc.id]))
            if apply:
                # Fails if a run finished on this race meanwhile; rerun the script then.
                option = db.write_option(last_update_time=doc.update_time)
                doc.reference.update({"total_runs": counts[doc.id]}, option=option)
    return changes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, help="GCP project holding the Firestore database")
    parser.add_argument("--apply", action="store_true", help="Write the counters instead of only listing them")
    args = parser.parse_args()

    from google.cloud import firestore

    changes = backfill(firestore.Client(project=args.project), apply=args.apply)
    for race_id, stored, count in changes:
        print(f"{race_id}: {stored} -> {count}")
    print(f"{len(changes)} races {'updated' if args.apply else 'would change (dry run)'}")


if __name__ == "__main__":
    main()
