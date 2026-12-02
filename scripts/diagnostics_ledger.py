from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _run_key(record: dict[str, Any]) -> str | None:
    run_id = record.get("id") or record.get("run_id")
    if run_id is None:
        return None
    attempt = record.get("run_attempt") or 1
    return f"{run_id}:{attempt}"


def load_diagnostics_ledger(
    ledger_path: Path,
    quarantine_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Load valid JSONL records and preserve malformed source lines verbatim.

    A malformed historical row must not block all future diagnostics, but it
    must never be silently discarded. The exact raw line is stored as a JSON
    string in a separate append-only quarantine ledger. The caller can then
    safely rewrite the main ledger from the valid records plus a quarantine
    summary event.
    """
    ledger_path = Path(ledger_path)
    quarantine_path = Path(
        quarantine_path
        if quarantine_path is not None
        else ledger_path.with_name("workflow_run_diagnostics.quarantine.jsonl")
    )
    records: dict[str, dict[str, Any]] = {}
    malformed_rows: list[dict[str, Any]] = []

    if not ledger_path.is_file():
        return records

    with ledger_path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            raw_line = line.rstrip("\r\n")
            try:
                record = json.loads(raw_line)
                if not isinstance(record, dict):
                    raise TypeError("JSONL records must be JSON objects")
                key = _run_key(record)
                if key is not None:
                    records[key] = record
                else:
                    records[f"non-run-diagnostic:{line_number}"] = record
            except (json.JSONDecodeError, TypeError) as exc:
                malformed_rows.append(
                    {
                        "source_file": ledger_path.name,
                        "source_line_number": line_number,
                        "raw_line": raw_line,
                        "parse_error_type": type(exc).__name__,
                        "parse_error": str(exc)[:500],
                    }
                )

    if not malformed_rows:
        return records

    # Read the existing quarantine first so a repeated recovery attempt does
    # not duplicate the same raw source line.
    quarantined_keys: set[tuple[str, str]] = set()
    existing_bytes = b""
    if quarantine_path.is_file():
        existing_bytes = quarantine_path.read_bytes()
        existing_text = existing_bytes.decode("utf-8")
        for line_number, line in enumerate(existing_text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    f"Existing diagnostics quarantine is invalid at line {line_number}; "
                    "refusing to append or overwrite it."
                ) from exc
            if not isinstance(entry, dict):
                raise RuntimeError(
                    f"Existing diagnostics quarantine record {line_number} is not an object."
                )
            quarantined_keys.add(
                (str(entry.get("source_file", "")), str(entry.get("raw_line", "")))
            )

    new_rows = [
        row for row in malformed_rows
        if (row["source_file"], row["raw_line"]) not in quarantined_keys
    ]
    if new_rows:
        captured_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        quarantine_path.parent.mkdir(parents=True, exist_ok=True)
        quarantine_records = [
            {
                **row,
                "quarantined_at_utc": captured_at,
                "quarantine_reason": "MALFORMED_LEGACY_JSONL_RECORD",
            }
            for row in new_rows
        ]
        appended = "".join(
            json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n"
            for row in quarantine_records
        ).encode("utf-8")
        temp_path = quarantine_path.with_suffix(quarantine_path.suffix + ".tmp")
        with temp_path.open("wb") as handle:
            handle.write(existing_bytes)
            handle.write(appended)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, quarantine_path)

        event = {
            "type": "malformed_ledger_rows_quarantined",
            "source_file": ledger_path.name,
            "quarantine_file": quarantine_path.name,
            "quarantined_count": len(new_rows),
            "quarantined_line_numbers": [
                row["source_line_number"] for row in new_rows
            ],
            "captured_at_utc": captured_at,
            "raw_evidence_preserved": True,
        }
        records[f"non-run-diagnostic:ledger-quarantine:{captured_at}"] = event

    return records
