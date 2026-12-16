import json
import logging
import os
import psycopg2
import re
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class RejectTriageReport(BaseModel):
    root_cause_summary: str = Field(
        description="Concise technical explanation of why these records failed validation."
    )
    affected_fields: list[str] = Field(
        description="List of column or JSON keys responsible for the validation errors."
    )
    severity: str = Field(
        description="Operational severity level: LOW, MEDIUM, or HIGH."
    )
    recommended_fix: str = Field(
        description="Actionable remediation step for config/sources.yml, clean.py, or upstream source."
    )


PII_KEYS = {"email", "phone", "phone_number", "first_name", "last_name", "full_name", "name", "ssn", "address"}


def redact_pii(record: dict[str, Any]) -> dict[str, Any]:
    """Mask sensitive customer PII fields before sending sample rows to an external LLM."""
    sanitized = {}
    for key, value in record.items():
        if key.lower() in PII_KEYS and value is not None:
            sanitized[key] = "[REDACTED]"
        elif isinstance(value, str):
            # Mask inline email addresses or phone patterns inside error strings
            masked = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[EMAIL_REDACTED]", value)
            masked = re.sub(r"\b\d{3}[-.\s]?\d{3}[-.\s]?\d{4}\b", "[PHONE_REDACTED]", masked)
            sanitized[key] = masked
        elif isinstance(value, dict):
            sanitized[key] = redact_pii(value)
        else:
            sanitized[key] = value
    return sanitized


def triage_rejected_records(
    rejected_records: list[dict[str, Any]],
    source_name: str = "unknown_source",
    max_samples: int = 10,
) -> dict[str, Any] | None:
    """Analyze a sample of quarantined records using Gemini with structured JSON output."""
    if not rejected_records:
        return None

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        logger.warning("GEMINI_API_KEY not set; skipping AI reject-record triage.")
        return None

    sanitized_samples = [redact_pii(row) for row in rejected_records[:max_samples]]

    prompt = (
        f"You are a senior Data Engineer diagnosing quarantined records from source '{source_name}'. "
        f"Total rejected rows in this batch: {len(rejected_records)}. "
        "Analyze the sample malformed records and validation error messages below, identify the primary "
        "schema or data-quality root cause, and recommend a concrete fix.\n\n"
        f"Sample Rejected Records:\n{json.dumps(sanitized_samples, indent=2, default=str)}"
    )

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=RejectTriageReport,
                temperature=0.0,
            ),
        )
        report = json.loads(response.text)
        logger.info(
            "AI Triage [%s] Severity=%s | Root Cause: %s | Fix: %s",
            source_name,
            report.get("severity"),
            report.get("root_cause_summary"),
            report.get("recommended_fix"),
        )
        return report
    except Exception as exc:
        # Graceful degradation: never fail the main ETL pipeline if the LLM API errors out
        logger.error("AI reject triage failed (non-blocking): %s", exc)
        return None



def save_triage_report(source_name: str, rejected_count: int, report: dict[str, Any]) -> None:
    """Persist AI triage diagnostics into PostgreSQL alongside the JSONB reject store."""
    if not report:
        return

    create_table_sql = """
    CREATE TABLE IF NOT EXISTS ai_reject_triage (
        triage_id SERIAL PRIMARY KEY,
        source_name VARCHAR(100) NOT NULL,
        rejected_count INT NOT NULL,
        severity VARCHAR(20) NOT NULL,
        root_cause_summary TEXT NOT NULL,
        affected_fields JSONB NOT NULL,
        recommended_fix TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );
    """
    insert_sql = """
    INSERT INTO ai_reject_triage (
        source_name, rejected_count, severity, root_cause_summary, affected_fields, recommended_fix
    ) VALUES (%s, %s, %s, %s, %s::jsonb, %s);
    """

    conn = psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "ingestion_db"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD"),
    )
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(create_table_sql)
                cur.execute(
                    insert_sql,
                    (
                        source_name,
                        rejected_count,
                        report["severity"],
                        report["root_cause_summary"],
                        json.dumps(report["affected_fields"]),
                        report["recommended_fix"],
                    ),
                )
    finally:
        conn.close()