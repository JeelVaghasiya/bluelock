"""BlueLock eVIN Cold-Chain & Network Simulator (simulator/evin_sim.py).

Generates realistic Tier 1 eVIN telemetry (ILR temperatures +2..+8°C, deep freezers -25..-15°C,
compressor duty cycle, door-open seconds, mains grid power, inverter battery %, cellular modem RSSI,
WAN latency/packet loss, logger heartbeat age, and gateway CPU/mem) and exposes one-click
fault injection endpoints (POST /inject) for:
  - feeder_power_drop         : multi-site power loss + gradual ILR warming
  - cellular_blackout         : WAN disconnect -> local SQLite buffering -> reconnect replay
  - compressor_drift          : slow thermal creep caught by ML baseline before crossing 8°C
  - raw_patient_pii_injection : patient/staff names, phones, Aadhaar/ABHA, and SIM/APN tokens
  - door_open_spike           : transient door opening (<120s) suppressed as non-excursion
  - poll_spoof                : unauthorized local Modbus/HTTP polling attempts
"""
from __future__ import annotations

import os
import time

import httpx
from fastapi import HTTPException
from pydantic import BaseModel

from simulator.faults import CATALOGUE
from simulator.main import (
    RUNTIMES,
    STATS,
    TIMELINE,
    app,
    do_clear,
    do_inject,
    rt_for,
)
from simulator.sites import SITES

COLLECTOR_LOCAL = os.environ.get("COLLECTOR_LOCAL", "http://127.0.0.1:9090")

EVIN_SCENARIOS = {
    "feeder_power_drop",
    "cellular_blackout",
    "compressor_drift",
    "raw_patient_pii_injection",
    "door_open_spike",
    "poll_spoof",
}


class EvinInjectRequest(BaseModel):
    site: str = "acme"
    kind: str
    target: str | None = None
    magnitude: float | None = None
    duration_s: int | None = None
    trigger_collector_outage: bool = True


def generate_tick(site: str = "acme", now: float | None = None) -> tuple[list[dict], list[str]]:
    """Generate one 1-second batch of eVIN telemetry records and syslog lines."""
    ts = now if now is not None else time.time()
    rt = rt_for(site)
    return rt.tick(ts)


def _trigger_collector_outage(seconds: int) -> bool:
    """Best-effort trigger of Tier 1 local outage mode so SQLite WAL store-and-forward runs live."""
    try:
        with httpx.Client(base_url=COLLECTOR_LOCAL, timeout=1.0) as client:
            r = client.post("/local/debug/outage", params={"seconds": seconds})
            return r.status_code == 200
    except Exception:
        return False


@app.post("/evin/inject")
def evin_inject(req: EvinInjectRequest) -> dict:
    """One-click eVIN fault injection endpoint supporting all BlueLock cold-chain scenarios."""
    if req.kind not in CATALOGUE:
        raise HTTPException(400, f"unknown fault kind {req.kind!r}; expected one of {sorted(EVIN_SCENARIOS)}")
    res = do_inject(
        site=req.site,
        kind=req.kind,
        target=req.target,
        magnitude=req.magnitude,
        duration_s=req.duration_s,
        source="evin_sim",
    )
    if req.kind == "cellular_blackout" and req.trigger_collector_outage:
        dur = req.duration_s if req.duration_s is not None else CATALOGUE["cellular_blackout"][2]
        res["collector_outage_triggered"] = _trigger_collector_outage(dur)
    return res


@app.get("/evin/scenarios")
def evin_scenarios() -> dict:
    return {
        k: {"target_type": t, "default_magnitude": m, "default_duration_s": d, "description": desc}
        for k, (t, m, d, desc) in CATALOGUE.items()
        if k in EVIN_SCENARIOS
    }


# Ensure /evin/* routes match ahead of the catch-all SPA route in simulator.main
app.router.routes.sort(key=lambda r: getattr(r, "path", "") == "/{path:path}")


__all__ = [
    "app",
    "EVIN_SCENARIOS",
    "EvinInjectRequest",
    "RUNTIMES",
    "SITES",
    "STATS",
    "TIMELINE",
    "do_clear",
    "do_inject",
    "generate_tick",
]
