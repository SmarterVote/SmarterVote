from unittest.mock import MagicMock, patch

from pipeline_client.agent.utils import make_logger
from pipeline_client.backend.firestore_logger import FirestoreLogger
from pipeline_client.logging_utils import sanitize_log_data, sanitize_log_message

EXPOSED_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/test:generateContent"
    "?key=AIzaSyB19AzqiLp9thAUp6ZqDMXRmy6dLcmUkLo&mode=fast"
)


def test_sanitize_log_message_redacts_credentials() -> None:
    message = (
        f"provider failed for {EXPOSED_URL}; "
        "Authorization: Bearer secret-token-value; "
        "X-API-Key=sk-exampleSecretKey123456789"
    )

    sanitized = sanitize_log_message(message)

    assert "AIzaSy" not in sanitized
    assert "secret-token-value" not in sanitized
    assert "sk-exampleSecretKey" not in sanitized
    assert "key=[REDACTED]" in sanitized
    assert "mode=fast" in sanitized
    assert "Authorization: [REDACTED]" in sanitized


def test_sanitize_log_data_recurses() -> None:
    sanitized = sanitize_log_data({"message": EXPOSED_URL, "nested": ["Bearer abc.def.ghi"]})

    assert "AIzaSy" not in sanitized["message"]
    assert sanitized["nested"] == ["Bearer [REDACTED]"]


def test_make_logger_sanitizes_callback_message() -> None:
    callback = MagicMock()

    make_logger(callback)("warning", f"request failed: {EXPOSED_URL}")

    callback.assert_called_once()
    assert "AIzaSy" not in callback.call_args.args[1]


def test_firestore_logger_sanitizes_before_write() -> None:
    log_doc = MagicMock()
    logs_collection = MagicMock()
    logs_collection.document.return_value = log_doc
    run_doc = MagicMock()
    run_doc.collection.return_value = logs_collection
    runs_collection = MagicMock()
    runs_collection.document.return_value = run_doc
    db = MagicMock()
    db.collection.return_value = runs_collection

    with patch("pipeline_client.backend.firestore_logger._get_db", return_value=db):
        logger = FirestoreLogger("run-1")
        logger.log("error", EXPOSED_URL, extra={"authorization": "Bearer abc.def.ghi"})
        logger.flush()

    entry = db.batch.return_value.set.call_args.args[1]
    assert "AIzaSy" not in entry["message"]
    assert entry["extra"]["authorization"] == "Bearer [REDACTED]"
