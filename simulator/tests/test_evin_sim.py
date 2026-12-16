import time

from fastapi.testclient import TestClient

import evin_sim


def test_evin_sim_generates_coldchain_telemetry_and_inject_endpoints():
    client = TestClient(evin_sim.app)
    evin_sim.do_clear("acme")
    t0 = time.time()

    # Baseline telemetry generation
    recs, _ = evin_sim.generate_tick("acme", t0)
    names = {r.get("name") for r in recs if r["kind"] == "metric"}
    assert {
        "ilr_temp_c", "freezer_temp_c", "compressor_duty_pct", "door_open_sec",
        "grid_power_up", "inverter_battery_pct", "modem_rssi_dbm", "wan_latency_ms",
        "wan_packet_loss_pct", "logger_heartbeat_age_sec", "gateway_cpu_mem",
    } <= names

    # Required 4 fault injection scenarios via POST /inject and /evin/inject
    for kind in ("feeder_power_drop", "cellular_blackout", "compressor_drift", "raw_patient_pii_injection"):
        r = client.post("/inject", json={"site": "acme", "kind": kind})
        assert r.status_code == 200 and r.json()["ok"]

    recs2, _ = evin_sim.generate_tick("acme", time.time() + 1.0)
    # raw_patient_pii_injection emits PII/SIM logs for Tier 1 redaction testing
    pii_msgs = [x["msg"] for x in recs2 if x.get("kind") == "log"]
    assert any("beneficiary=" in m or "apn_pass=" in m for m in pii_msgs)
    # feeder_power_drop drops grid_power_up on substation_feeder_b
    feeder_pwr = [x["value"] for x in recs2 if x.get("device") == "substation_feeder_b" and x.get("name") == "grid_power_up"]
    assert feeder_pwr and feeder_pwr[0] == 0.0
    # cellular_blackout spikes packet loss on cell_tower_block_c
    tower_loss = [x["value"] for x in recs2 if x.get("link") == "cell_tower_block_c" and x.get("name") == "wan_packet_loss_pct"]
    assert tower_loss and tower_loss[0] >= 35.0

    r_evin = client.post("/evin/inject", json={"site": "acme", "kind": "compressor_drift", "trigger_collector_outage": False})
    assert r_evin.status_code == 200 and r_evin.json()["ok"]
    assert set(client.get("/evin/scenarios").json()) >= {
        "feeder_power_drop", "cellular_blackout", "compressor_drift", "raw_patient_pii_injection",
    }
    evin_sim.do_clear("acme")
