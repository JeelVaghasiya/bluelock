from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import yaml

from workers.aiops.baseline import BaselineBank
from workers.aiops.engine import TenantEngine
from workers.health import SourceHealth, classify, merged_thresholds

ROOT = Path(__file__).resolve().parents[3]
PLAYBOOK = yaml.safe_load((ROOT / "config" / "playbook.yaml").read_text(encoding="utf-8"))
THRESH = yaml.safe_load((ROOT / "config" / "thresholds.yaml").read_text(encoding="utf-8"))
T0 = datetime(2026, 12, 13, 4, 0, tzinfo=timezone.utc)

FEEDER = "dev:feede0000001"
TOWER = "link:70ae00000001"
ILR = "dev:112233445566"
DVS = "h:d15700000001"
CCP1, CCP2, CCP3 = "h:cc0100000001", "h:cc0200000002", "h:cc0300000003"
CCP4, CCP5, CCP6 = "h:cc0400000004", "h:cc0500000005", "h:cc0600000006"

EVIN_TOPO = {
    "nodes": [
        {"src": FEEDER, "kind": "device", "role": "feeder"},
        {"src": TOWER, "kind": "link", "role": "cell_tower"},
        {"src": DVS, "kind": "host", "role": "district_store"},
        {"src": CCP1, "kind": "host", "role": "ccp"},
        {"src": CCP2, "kind": "host", "role": "ccp"},
        {"src": CCP3, "kind": "host", "role": "ccp"},
        {"src": CCP4, "kind": "host", "role": "ccp"},
        {"src": CCP5, "kind": "host", "role": "ccp"},
        {"src": CCP6, "kind": "host", "role": "ccp"},
        {"src": ILR, "kind": "device", "role": "ilr"},
    ],
    "edges": [
        {"dependent": CCP1, "dependency": FEEDER, "kind": "powered_by"},
        {"dependent": CCP2, "dependency": FEEDER, "kind": "powered_by"},
        {"dependent": CCP3, "dependency": FEEDER, "kind": "powered_by"},
        {"dependent": DVS, "dependency": FEEDER, "kind": "powered_by"},
        {"dependent": ILR, "dependency": DVS, "kind": "runs_on"},
        {"dependent": CCP4, "dependency": TOWER, "kind": "routes_via"},
        {"dependent": CCP5, "dependency": TOWER, "kind": "routes_via"},
        {"dependent": CCP6, "dependency": TOWER, "kind": "routes_via"},
    ],
}


def iso(t):
    return t.isoformat().replace("+00:00", "Z")


def mrec(i: int, src: str, metric: str, val: float, unit: str = "°C") -> dict:
    return {
        "type": "metric", "event_ts": iso(T0 + timedelta(seconds=10 * i)),
        "src": src, "metric": metric, "min": val, "avg": val, "p50": val, "p95": val, "max": val,
        "rev": 0, "unit": unit,
    }


def test_two_sided_thermal_health_classification():
    th = merged_thresholds(THRESH, "acme")
    assert classify(4.5, th["ilr_temp_c"]) == "excellent"
    assert classify(7.0, th["ilr_temp_c"]) == "good"
    assert classify(7.8, th["ilr_temp_c"]) == "fair"
    assert classify(8.4, th["ilr_temp_c"]) == "poor"
    assert classify(1.5, th["ilr_temp_c"]) == "poor"
    assert classify(-19.0, th["freezer_temp_c"]) == "excellent"
    assert classify(-14.0, th["freezer_temp_c"]) == "poor"
    assert classify(-26.0, th["freezer_temp_c"]) == "poor"

    hs = SourceHealth(ILR)
    hs.update("ilr_temp_c", {"max": 8.5, "avg": 8.2, "event_ts": iso(T0), "unit": "°C"}, th["ilr_temp_c"])
    assert hs.evaluate()[0] == "poor"


def test_persistence_3_of_5_windows():
    bank = BaselineBank(warmup_windows=20, z_threshold=3.0, need=3, recent_win=5)
    rng = np.random.default_rng(7)
    for i in range(30):
        bank.observe(ILR, "ilr_temp_c", mrec(i, ILR, "ilr_temp_c", 4.3 + rng.normal(0, 0.05)))
    # 2 blips in 5 windows must NOT raise; 3rd raises
    assert not bank.observe(ILR, "ilr_temp_c", mrec(30, ILR, "ilr_temp_c", 7.2)).raised
    assert not bank.observe(ILR, "ilr_temp_c", mrec(31, ILR, "ilr_temp_c", 7.3)).raised
    assert not bank.observe(ILR, "ilr_temp_c", mrec(32, ILR, "ilr_temp_c", 4.3)).raised
    assert bank.observe(ILR, "ilr_temp_c", mrec(33, ILR, "ilr_temp_c", 7.4)).raised


def test_feeder_b_outage_correlates_ccps_and_dispatches_cold_box_when_battery_low():
    eng = TenantEngine("acme", PLAYBOOK, warmup_windows=15)
    eng.on_topology(EVIN_TOPO)
    rng = np.random.default_rng(11)
    for i in range(25):
        now = T0 + timedelta(seconds=10 * i)
        for src in (FEEDER, CCP1, CCP2, CCP3, DVS):
            eng.on_metric(mrec(i, src, "grid_power_up", 1.0, "ratio"), now)
            eng.on_metric(mrec(i, src, "inverter_battery_pct", 94.0 + rng.normal(0, 0.2), "%"), now)
        eng.on_metric(mrec(i, DVS, "ilr_temp_c", 4.3 + rng.normal(0, 0.05), "°C"), now)

    outs = []
    for i in range(25, 34):
        now = T0 + timedelta(seconds=10 * i)
        for src in (FEEDER, CCP1, CCP2, CCP3, DVS):
            outs += eng.on_metric(mrec(i, src, "grid_power_up", 0.0, "ratio"), now)
            outs += eng.on_metric(mrec(i, src, "inverter_battery_pct", 16.0, "%"), now)
        outs += eng.on_metric(mrec(i, DVS, "ilr_temp_c", 7.8, "°C"), now)

    incs = [o for o in outs if o.kind == "incident"]
    assert len({o.incident.incident_id for o in incs}) == 1
    ev = incs[-1].evidence
    assert ev["root_cause"] == FEEDER
    assert ev["action"]["key"] == "dispatch_mobile_cold_box"
    assert "Cold Chain Points" in ev["why"] and "outage rather than individual refrigerator faults" in ev["why"]


def test_cell_tower_degradation_triggers_apn_failover():
    eng = TenantEngine("acme", PLAYBOOK, warmup_windows=15)
    eng.on_topology(EVIN_TOPO)
    rng = np.random.default_rng(12)
    for i in range(25):
        now = T0 + timedelta(seconds=10 * i)
        for src in (TOWER, CCP4, CCP5, CCP6):
            eng.on_metric(mrec(i, src, "wan_packet_loss_pct", 0.2 + abs(rng.normal(0, 0.05)), "%"), now)

    outs = []
    for i in range(25, 33):
        now = T0 + timedelta(seconds=10 * i)
        for src in (TOWER, CCP4, CCP5, CCP6):
            outs += eng.on_metric(mrec(i, src, "wan_packet_loss_pct", 42.0, "%"), now)

    incs = [o for o in outs if o.kind == "incident"]
    assert len({o.incident.incident_id for o in incs}) == 1
    ev = incs[-1].evidence
    assert ev["root_cause"] == TOWER
    assert ev["action"]["key"] == "alert_telecom_apn_failover"
    assert "SQLite outbox" in ev["why"]


def test_compressor_drift_triggers_schedule_compressor_maintenance():
    eng = TenantEngine("acme", PLAYBOOK, warmup_windows=15)
    eng.on_topology(EVIN_TOPO)
    rng = np.random.default_rng(13)
    for i in range(25):
        now = T0 + timedelta(seconds=10 * i)
        eng.on_metric(mrec(i, ILR, "ilr_temp_c", 4.3 + rng.normal(0, 0.05), "°C"), now)
        eng.on_metric(mrec(i, ILR, "compressor_duty_pct", 36.0 + rng.normal(0, 0.5), "%"), now)

    outs = []
    for i in range(25, 33):
        now = T0 + timedelta(seconds=10 * i)
        outs += eng.on_metric(mrec(i, ILR, "ilr_temp_c", 6.8 + (i - 25) * 0.15, "°C"), now)
        outs += eng.on_metric(mrec(i, ILR, "compressor_duty_pct", 84.0, "%"), now)

    incs = [o for o in outs if o.kind == "incident"]
    assert len({o.incident.incident_id for o in incs}) == 1
    ev = incs[-1].evidence
    assert ev["root_cause"] == ILR
    assert ev["action"]["key"] == "schedule_compressor_maintenance"
