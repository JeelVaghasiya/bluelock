"""Fault catalogue and per-site fault state for BlueLock eVIN Cold-Chain & Network Simulator."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

# kind -> (target type, default magnitude, default duration_s, description)
CATALOGUE: dict[str, tuple[str | None, float, int, str]] = {
    # ---- Primary eVIN cold-chain & backhaul scenarios ----
    "feeder_power_drop": (
        "device", 1.0, 300,
        "Substation Feeder B power outage: multi-site grid_power_up=0, inverter battery drain, and gradual ILR warming",
    ),
    "cellular_blackout": (
        "link", 1.0, 90,
        "Cell Tower Block-C WAN blackout: 45-100% packet loss, stale heartbeats, SQLite outbox buffering & replay",
    ),
    "compressor_drift": (
        "device", 0.04, 300,
        "Gradual ILR thermal creep alongside rising compressor duty cycle, caught by ML baseline before 8.0°C",
    ),
    "raw_patient_pii_injection": (
        None, 1.0, 0,
        "Inject raw patient/beneficiary names, Aadhaar/ABHA IDs, staff phones, and SIM/APN tokens to test Tier 1 scrubbing",
    ),
    "door_open_spike": (
        "device", 45.0, 30,
        "Transient stock-handling door opening (<120s) causing a brief +1°C spike that recovers without false alert",
    ),
    "poll_spoof": (
        None, 8.0, 30,
        "Repeated unauthorized local Modbus/HTTP polling attempts against the cold-chain gateway",
    ),
    # ---- Legacy / underlying infrastructure faults ----
    "cpu_spike": ("host", 45.0, 180, "CPU +magnitude points on a gateway/host"),
    "mem_leak": ("host", 0.12, 900, "memory grows magnitude %/s on a host"),
    "disk_fill": ("host", 0.15, 600, "disk fills magnitude %/s on a host"),
    "latency_ramp": ("link", 9.0, 900, "link RTT ramps to magnitude x over 60 s; dependents error after ~75 s"),
    "packet_loss": ("link", 6.0, 300, "link loss +magnitude %"),
    "link_down": ("link", 1.0, 120, "link probes fail; dependent services error"),
    "service_errors": ("svc", 0.10, 300, "service error rate +magnitude"),
    "storage_latency": ("device", 12.0, 300, "storage I/O latency x magnitude; databases and apps on it slow down"),
    "nic_errors": ("device", 40.0, 240, "interface errors/s on a network device; services behind it error"),
    "repl_lag": ("svc", 4000.0, 300, "database replication lag climbs towards magnitude ms"),
    "cache_miss_storm": ("svc", 0.45, 240, "cache hit ratio falls by magnitude; misses fall through to the database"),
    "queue_backlog": ("svc", 0.6, 300, "queue consumers lose magnitude of their capacity; depth and lag grow"),
    "login_spray": (None, 1.0, 40, "one attacker IP tries many usernames (1/s)"),
    "brute_force": (None, 2.0, 30, "one attacker IP hammers one account (magnitude/s)"),
    "login_flood": (None, 150.0, 45, "botnet: magnitude failed logins/s spread over 64 IPs and many accounts"),
    "success_after_failures": (None, 1.0, 10, "8 failures then a successful login"),
    "secret_in_log": (None, 1.0, 0, "one app log line containing a secret (target = rule name)"),
    "dup_burst": (None, 2.0, 0, "re-send the last tick magnitude times with identical event ids"),
    "out_of_order": (None, 1.0, 30, "shuffle and delay records by 2-8 s"),
    "clock_skew": (None, 8.0, 120, "source timestamps run magnitude seconds fast"),
}

DEFAULT_TARGETS = {"host": "district_store_01", "link": "cell_tower_block_c", "svc": "api", "device": "ilr_unit_01"}
KIND_TARGETS = {
    "feeder_power_drop": "substation_feeder_b",
    "cellular_blackout": "cell_tower_block_c",
    "compressor_drift": "ilr_unit_01",
    "door_open_spike": "ilr_unit_01",
    "nic_errors": "core-sw-01",
    "repl_lag": "db",
    "cache_miss_storm": "cache",
    "queue_backlog": "queue",
}


@dataclass
class Fault:
    kind: str
    target: str | None
    magnitude: float
    start: float
    duration: float
    id: str = ""

    def active(self, now: float) -> bool:
        return self.duration <= 0 or now < self.start + self.duration

    def elapsed(self, now: float) -> float:
        return now - self.start


@dataclass
class FaultBook:
    faults: list[Fault] = field(default_factory=list)
    failed_over: set[str] = field(default_factory=set)
    blocked_ips: set[str] = field(default_factory=set)
    auth_rate_limited: bool = False  # gateway login rate-limit (remediation for login_flood)
    cold_boxes_dispatched: set[str] = field(default_factory=set)
    maintenance_scheduled: set[str] = field(default_factory=set)

    def add(self, f: Fault) -> None:
        self.faults.append(f)

    def prune(self, now: float) -> None:
        self.faults = [f for f in self.faults if f.duration > 0 and f.active(now)]

    def of(self, kind: str, now: float) -> list[Fault]:
        return [f for f in self.faults if f.kind == kind and f.active(now)]

    def clear(self, kind: str | None = None, target: str | None = None) -> int:
        before = len(self.faults)
        self.faults = [
            f for f in self.faults
            if not ((kind is None or f.kind == kind) and (target is None or f.target == target))
        ]
        return before - len(self.faults)

    def summary(self, now: float) -> list[dict]:
        return [
            {"kind": f.kind, "target": f.target, "magnitude": f.magnitude,
             "elapsed_s": round(f.elapsed(now)), "remaining_s": round(f.start + f.duration - now)}
            for f in self.faults if f.active(now)
        ]


def now() -> float:
    return time.time()
