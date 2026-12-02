from __future__ import annotations

import json

from scripts.diagnostics_ledger import load_diagnostics_ledger


def test_malformed_legacy_row_is_quarantined_without_losing_valid_records(tmp_path):
    ledger = tmp_path / "workflow_run_diagnostics.jsonl"
    quarantine = tmp_path / "workflow_run_diagnostics.quarantine.jsonl"
    valid_before = json.dumps({
        "run_id": 1001,
        "run_attempt": 1,
        "conclusion": "success",
        "event": "schedule",
    }, separators=(",", ":"))
    malformed = (
        '{"run_id":41211944987","schema_version":1,'
        '"event":"state-delta-check","branch":"main"}'
    )
    valid_after = json.dumps({
        "run_id": 1002,
        "run_attempt": 2,
        "conclusion": "failure",
        "event": "push",
    }, separators=(",", ":"))
    original = "\n".join((valid_before, malformed, valid_after)) + "\n"
    ledger.write_text(original, encoding="utf-8")

    records = load_diagnostics_ledger(ledger, quarantine)

    assert "1001:1" in records
    assert "1002:2" in records
    event = next(
        value for value in records.values()
        if value.get("type") == "malformed_ledger_rows_quarantined"
    )
    assert event["quarantined_count"] == 1
    assert event["quarantined_line_numbers"] == [2]
    assert event["raw_evidence_preserved"] is True

    quarantined = [
        json.loads(line)
        for line in quarantine.read_text(encoding="utf-8").splitlines()
    ]
    assert len(quarantined) == 1
    assert quarantined[0]["raw_line"] == malformed
    assert quarantined[0]["source_line_number"] == 2
    assert "Expecting" in quarantined[0]["parse_error"]
    # The loader does not rewrite its source; the workflow commits the clean
    # main ledger only after the quarantine has been persisted.
    assert ledger.read_text(encoding="utf-8") == original


def test_repeated_recovery_does_not_duplicate_quarantined_raw_line(tmp_path):
    ledger = tmp_path / "workflow_run_diagnostics.jsonl"
    quarantine = tmp_path / "workflow_run_diagnostics.quarantine.jsonl"
    malformed = '{"run_id":123","event":"state-delta-check"}'
    ledger.write_text(malformed + "\n", encoding="utf-8")

    load_diagnostics_ledger(ledger, quarantine)
    load_diagnostics_ledger(ledger, quarantine)

    rows = quarantine.read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1
    assert json.loads(rows[0])["raw_line"] == malformed


def test_non_run_diagnostic_records_are_retained(tmp_path):
    ledger = tmp_path / "workflow_run_diagnostics.jsonl"
    ledger.write_text(
        json.dumps({"type": "existing_diagnostic", "message": "keep me"}) + "\n",
        encoding="utf-8",
    )

    records = load_diagnostics_ledger(ledger)

    assert any(
        item.get("type") == "existing_diagnostic"
        for item in records.values()
    )
