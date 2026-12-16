import json
from unittest.mock import MagicMock, patch

from src.ai_triage import redact_pii, triage_rejected_records


def test_redact_pii_masks_sensitive_fields_and_inline_patterns():
    raw_record = {
        "customer_id": 1042,
        "email": "jane.doe@example.com",
        "phone": "732-555-0199",
        "name": "Jane Doe",
        "error_reason": "Invalid signup_date for jane.doe@example.com (732-555-0199)",
    }

    cleaned = redact_pii(raw_record)

    assert cleaned["customer_id"] == 1042
    assert cleaned["email"] == "[REDACTED]"
    assert cleaned["phone"] == "[REDACTED]"
    assert cleaned["name"] == "[REDACTED]"
    assert "[EMAIL_REDACTED]" in cleaned["error_reason"]
    assert "[PHONE_REDACTED]" in cleaned["error_reason"]


def test_triage_rejected_records_empty_returns_none():
    assert triage_rejected_records([], source_name="customers_csv") is None


@patch("src.ai_triage.genai.Client")
def test_triage_rejected_records_structured_output(mock_client_cls, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-key")

    mock_response = MagicMock()
    mock_response.text = json.dumps(
        {
            "root_cause_summary": "signup_date does not match YYYY-MM-DD format",
            "affected_fields": ["signup_date"],
            "severity": "MEDIUM",
            "recommended_fix": "Add multi-format date parsing in src/clean.py",
        }
    )
    mock_client_cls.return_value.models.generate_content.return_value = mock_response

    sample_rejects = [
        {"customer_id": 101, "email": "test@test.com", "signup_date": "12/31/2026", "error": "Invalid date"}
    ]
    result = triage_rejected_records(sample_rejects, source_name="customers_csv")

    assert result is not None
    assert result["severity"] == "MEDIUM"
    assert "signup_date" in result["affected_fields"]