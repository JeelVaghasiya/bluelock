import copy
import json
import math
import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError

from trustline_schema import MAX_RECORDS, Payload, code, new_payload_id
from vaxline_v1 import (
    SCHEMA,
    FindingRecord,
    HeartbeatRecord,
    MetricRecord,
    PayloadEnvelope,
)

FIX = Path(__file__).resolve().parent.parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def test_valid_fixture_passes():
    p = PayloadEnvelope.model_validate(load("payload_valid.json"))
    assert p.schema_ == "vaxline.v1" == SCHEMA
    assert Payload is PayloadEnvelope
    assert len(p.records) == 4


def test_evin_coldchain_records_accepted():
    p = PayloadEnvelope.model_validate({
        "schema": "vaxline.v1",
        "payload_id": str(new_payload_id()),
        "collector_id": "col-ac01",
        "seq": 1,
        "region": "ap-south",
        "sent_ts": "2026-11-21T04:12:10Z",
        "redactions": 0,
        "records": [
            {
                "type": "metric",
                "event_ts": "2026-11-21T04:12:00Z",
                "collect_ts": "2026-11-21T04:12:10.5Z",
                "win_s": 10,
                "rev": 0,
                "n": 10,
                "src_tz": "+05:30",
                "src": "dev:112233445566",
                "metric": "ilr_temp_c",
                "min": 3.8,
                "avg": 4.2,
                "p50": 4.2,
                "p95": 4.6,
                "max": 4.7,
                "unit": "°C",
            },
            {
                "type": "metric",
                "event_ts": "2026-11-21T04:12:00Z",
                "collect_ts": "2026-11-21T04:12:10.5Z",
                "win_s": 10,
                "rev": 0,
                "n": 10,
                "src_tz": "+05:30",
                "src": "dev:abcdef123456",
                "metric": "modem_rssi_dbm",
                "min": -89.0,
                "avg": -85.0,
                "p50": -85.0,
                "p95": -82.0,
                "max": -81.0,
                "unit": "dBm",
            },
            {
                "type": "finding",
                "finding_id": str(uuid.uuid4()),
                "event_ts": "2026-11-21T04:12:08Z",
                "breach_ts": "2026-11-21T04:12:05Z",
                "collect_ts": "2026-11-21T04:12:09Z",
                "src_tz": "+05:30",
                "src": "op:aabbccddeeff",
                "category": "security",
                "pattern": "poll_spoof",
                "severity": "high",
                "risk": 0.9,
                "layer": "L0",
                "fail_count": 12,
                "window_s": 60,
            },
            {
                "type": "heartbeat",
                "event_ts": "2026-11-21T04:12:10Z",
                "src_tz": "+05:30",
                "version": "1.0.0",
                "config_hash": "a41c00ff119e",
                "cpu": 4.2,
                "mem_mb": 148.0,
                "buffer_depth": 0,
                "buffer_bytes": 0,
                "last_acked_seq": 10,
                "last_assigned_seq": 10,
                "redactions_total": 3,
                "blocked_total": 0,
                "dup_source_events": 0,
                "late_beyond_horizon": 0,
                "uptime_s": 900,
                "saas_reachable": True,
                "gateway_cpu_mem": 14.5,
                "logger_heartbeat_age_sec": 2.0,
                "modem_rssi_dbm": -78.0,
            },
        ],
    })
    assert isinstance(p.records[0], MetricRecord)
    assert isinstance(p.records[2], FindingRecord)
    assert isinstance(p.records[3], HeartbeatRecord)


@pytest.mark.parametrize(
    "name, needle",
    [
        ("payload_extra_field.json", "extra_forbidden"),
        ("payload_raw_hostname.json", "string_pattern_mismatch"),
        ("payload_tenant_spoof.json", "extra_forbidden"),
        ("payload_non_utc.json", "timestamp must be UTC"),
    ],
)
def test_bad_fixtures_rejected(name, needle):
    with pytest.raises(ValidationError) as e:
        PayloadEnvelope.model_validate(load(name))
    assert needle in str(e.value)


def test_nan_rejected():
    d = load("payload_valid.json")
    d["records"][0]["avg"] = math.nan
    with pytest.raises(ValidationError):
        PayloadEnvelope.model_validate(d)


def test_uuid4_rejected():
    d = load("payload_valid.json")
    d["payload_id"] = str(uuid.uuid4())
    with pytest.raises(ValidationError, match="UUIDv7"):
        PayloadEnvelope.model_validate(d)


def test_too_many_records_rejected():
    d = load("payload_valid.json")
    d["records"] = [copy.deepcopy(d["records"][0]) for _ in range(MAX_RECORDS + 1)]
    with pytest.raises(ValidationError):
        PayloadEnvelope.model_validate(d)


def test_template_charset_and_length():
    d = load("payload_valid.json")
    d["records"][2]["template"] = "x" * 161
    with pytest.raises(ValidationError):
        PayloadEnvelope.model_validate(d)
    d["records"][2]["template"] = "newline\nnot allowed"
    with pytest.raises(ValidationError):
        PayloadEnvelope.model_validate(d)


def test_roundtrip_identical():
    p = PayloadEnvelope.model_validate(load("payload_valid.json"))
    again = PayloadEnvelope.model_validate_json(p.to_json_bytes())
    assert again == p
    assert again.to_json_bytes() == p.to_json_bytes()
    assert b'"schema":"vaxline.v1"' in p.to_json_bytes()


def test_hmac_code_deterministic_and_tenant_scoped():
    a1 = code("dev", b"key-acme", "ILR-SERIAL-001")
    a2 = code("dev", b"key-acme", "ilr-serial-001")
    b = code("dev", b"key-globex", "ILR-SERIAL-001")
    op = code("op", b"key-acme", "OP-991")
    assert a1 == a2 and a1 != b
    assert a1.startswith("dev:") and len(a1) == 16
    assert op.startswith("op:") and len(op) == 15


def test_new_payload_id_is_v7():
    assert new_payload_id().version == 7
