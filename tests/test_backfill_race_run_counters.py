import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "services" / "races-api"))

from fakes import FakeFirestore  # noqa: E402

from scripts.backfill_race_run_counters import backfill  # noqa: E402


def test_counters_are_only_raised_and_only_when_asked():
    db = FakeFirestore()
    for index, (race_id, status) in enumerate(
        [("old", "completed"), ("old", "failed"), ("old", "cancelled"), ("old", "running"), ("pruned", "completed")]
    ):
        db.write(("pipeline_runs", f"run-{index}"), {"race_id": race_id, "status": status})
    db.write(("races", "old"), {"status": "published"})
    db.write(("races", "pruned"), {"total_runs": 7})
    db.write(("races", "new"), {})

    assert backfill(db) == [("old", 0, 2)]
    assert "total_runs" not in db.data("races", "old")

    assert backfill(db, apply=True) == [("old", 0, 2)]
    assert db.data("races", "old") == {"status": "published", "total_runs": 2}
    assert backfill(db, apply=True) == []
