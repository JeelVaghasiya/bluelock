import asyncio
import json

import yaml
from pathlib import Path
from trustline_schema import PayloadEnvelope

from collector.models import CleanEvent, Counters, RawEvent
from collector.redact import redact
from collector.redact.egress_guard import scan
from collector.redact.pseudonym import Pseudonymizer
from collector.stages.s2_filter import Filter
from collector.stages.s4_aggregate import WindowAggregator
from collector.stages.s5_analyse import FastPath, SecurityL0
from collector.stages.s6_policy import Policy
from collector.stages.s7_transmit import Transmit
from collector.stores import open_stores

ROOT = Path(__file__).resolve().parents[2]
THRESH = yaml.safe_load((ROOT / "config" / "thresholds.yaml").read_text(encoding="utf-8"))
T0 = 1_800_000_000.0


def _th(metric: str):
    return (THRESH.get("signals") or {}).get(metric)


def _sample(ts: float, src: str, metric: str, val: float, unit: str = "°C") -> CleanEvent:
    return CleanEvent(rid=1, kind="sample", event_ts=ts, collect_ts=ts, src=src, metric=metric, value=val, unit=unit)


def test_filter_accepts_all_evin_metrics_and_poll_spoof():
    c = Counters()
    f = Filter(asyncio.Queue(), asyncio.Queue(), c, "+05:30")
    raw = RawEvent(
        source="sim",
        body="{}",
        collect_ts=T0,
        data={
            "kind": "evin_telemetry",
            "ccp": "ccp_phc_01",
            "ilr_temp_c": 4.5,
            "freezer_temp_c": -19.8,
            "compressor_duty_pct": 42.0,
            "door_open_sec": 0.0,
            "grid_power_up": 1.0,
            "inverter_battery_pct": 94.0,
            "modem_rssi_dbm": -76.0,
            "wan_latency_ms": 54.0,
            "wan_packet_loss_pct": 0.5,
            "logger_heartbeat_age_sec": 3.0,
            "gateway_cpu_mem": 21.0,
        },
    )
    parsed = f.parse_json(raw)
    assert {p.metric for p in parsed} == {
        "ilr_temp_c", "freezer_temp_c", "compressor_duty_pct", "door_open_sec",
        "grid_power_up", "inverter_battery_pct", "modem_rssi_dbm", "wan_latency_ms",
        "wan_packet_loss_pct", "logger_heartbeat_age_sec", "gateway_cpu_mem",
    }
    assert all(f.keep_sample(p, T0) for p in parsed)

    spoof_raw = RawEvent(
        source="sim",
        body="{}",
        collect_ts=T0,
        data={"kind": "poll_spoof", "host": "gateway_01", "src_ip": "203.0.113.7"},
    )
    spoof = f.parse_json(spoof_raw)
    assert len(spoof) == 1 and spoof[0].kind == "poll_spoof" and spoof[0].category == "security"


def test_patient_pii_sim_secrets_and_device_operator_pseudonyms():
    p = Pseudonymizer(b"evin-site-secret", {"ilr_unit_01": "dev", "ccp_phc_01": "h"})
    line = (
        "beneficiary=Aarav Sharma abha=27-4411-8822-1190 phone=+91-9876543210 "
        "apn_pass=VaxGprs#2026 device_serial=ILR-MH-90821"
    )
    r = redact(line, p)
    assert r.secrets == 3 and r.names == 1
    for sensitive in ("Aarav", "Sharma", "27-4411-8822-1190", "9876543210", "VaxGprs#2026", "ILR-MH-90821"):
        assert sensitive not in r.template
    assert "<dev:" in r.template

    line2 = "operator_id=OP-4412 inspected ilr_unit_01 at ccp_phc_01"
    r2 = redact(line2, p)
    assert "OP-4412" not in r2.template and "ccp_phc_01" not in r2.template
    assert "<op:" in r2.template and "<h:" in r2.template and "<dev:" in r2.template
    assert scan({"records": [{"template": r.template}, {"template": r2.template}]}) is None
    assert scan({"records": [{"template": "call +91 9876543210"}]}).startswith("raw_phone")


def test_10s_tumbling_window_aggregation():
    agg = WindowAggregator("+05:30", win_s=10)
    src = "dev:112233445566"
    for i, temp in enumerate([4.1, 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8, 4.9, 5.0]):
        agg.add(_sample(T0 + i, src, "ilr_temp_c", temp), T0 + i)
    recs = agg.close_due(T0 + 11)
    assert len(recs) == 1
    r = recs[0]
    assert r["win_s"] == 10 and r["src_tz"] == "+05:30" and r["n"] == 10
    assert r["min"] == 4.1 and r["max"] == 5.0 and r["avg"] == 4.55


def test_door_open_suppression_and_thermal_excursion():
    fp = FastPath(_th)
    src = "dev:112233445566"
    # Transient +1°C spike during <120s door opening -> suppressed if recovers within 2 windows
    fp.check(_sample(T0, src, "door_open_sec", 45.0, "s"), "+05:30")
    assert fp.check(_sample(T0 + 1, src, "ilr_temp_c", 8.6), "+05:30") is None
    assert fp.check(_sample(T0 + 11, src, "ilr_temp_c", 5.2), "+05:30") is None
    assert fp.door_suppressed == 1

    # Excursion without door opening -> immediate alert
    fp2 = FastPath(_th)
    f = fp2.check(_sample(T0, src, "ilr_temp_c", 8.7), "+05:30")
    assert f is not None and f["category"] == "thermal" and f["pattern"] == "thermal_excursion"

    # Low-temp freeze excursion (< 2.0°C) -> immediate alert
    fp3 = FastPath(_th)
    f_low = fp3.check(_sample(T0, src, "ilr_temp_c", 1.4), "+05:30")
    assert f_low is not None and f_low["pattern"] == "thermal_excursion"


def test_gradual_thermal_drift_and_poll_spoof():
    fp = FastPath(_th)
    src = "dev:112233445566"
    findings = []
    for i in range(8):
        fp.check(_sample(T0 + i * 10, src, "door_open_sec", 0.0, "s"), "+05:30")
        fp.check(_sample(T0 + i * 10, src, "compressor_duty_pct", 55.0 + i * 4.5, "%"), "+05:30")
        out = fp.check(_sample(T0 + i * 10, src, "ilr_temp_c", 5.6 + i * 0.25), "+05:30")
        if out:
            findings.append(out)
    assert any(f["pattern"] == "thermal_drift" and f["category"] == "thermal" and f["value"] < 8.0 for f in findings)

    sec = SecurityL0(poll_spoof_threshold=4)
    spoof_findings = []
    for i in range(5):
        ce = CleanEvent(rid=i, kind="poll_spoof", event_ts=T0 + i, collect_ts=T0 + i,
                        src="h:000000000001", ip_code="ip:aabbccddeeff", category="security")
        f = sec.observe_poll_spoof(ce, "+05:30")
        if f:
            spoof_findings.append(f)
    assert len(spoof_findings) == 1
    assert spoof_findings[0]["category"] == "security" and spoof_findings[0]["pattern"] == "poll_spoof"


def test_policy_seals_vaxline_v1_and_blocks_extra_field(tmp_path):
    stores = open_stores(tmp_path)
    c = Counters()
    tx = Transmit(stores, c, ingest_base="https://127.0.0.1:1", ca_file="", cert=("", ""))
    pol = Policy(asyncio.Queue(), tx, stores, c, collector_id="col-ac01", region="ap-south", batch_ms=1000)

    agg = WindowAggregator("+05:30", win_s=10)
    agg.add(_sample(T0, "dev:112233445566", "ilr_temp_c", 4.4), T0)
    rec = agg.close_due(T0 + 11)[0]
    asyncio.run(pol.flush([rec]))
    row = stores.outbox.oldest_pending()
    sealed = stores.egress.by_payload(row["payload_id"])[0]
    PayloadEnvelope.model_validate_json(sealed["json_text"])
    assert json.loads(sealed["json_text"])["schema"] == "vaxline.v1"

    # Unapproved field fails closed and logs as blocked
    bad = {**rec, "patient_name": "Aarav"}
    asyncio.run(pol.flush([bad]))
    assert c.blocked_total == 1
    assert stores.egress.list(status="blocked")[0]["detail"].startswith("extra_forbidden")
    assert stores.egress.verify()["ok"]
