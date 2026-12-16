"""Realistic signal models (seeded numpy).

CPU   : daily sine + AR(1) noise          mem  : slow drift (+ leak on demand)
disk  : linear fill + rotation drops      net  : diurnal + backup spikes
rtt   : log-normal                        loss : Gilbert-Elliott two-state bursts

DAY_S compresses the daily cycle for demos (the "large" profile runs a full day every 40 min, so the
1-hour charts show real load waves instead of a flat line). 86400 = real time.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np


DAY_S = 86400.0


def diurnal(t: float, tz_hours: float, peak_hour: float = 14.0) -> float:
    """0..1 daily cycle in the site's local time, peaking at peak_hour."""
    local_h = ((t * 86400.0 / DAY_S / 3600.0) + tz_hours) % 24
    return 0.5 + 0.5 * math.cos((local_h - peak_hour) / 24 * 2 * math.pi)


@dataclass
class HostState:
    role: str
    rng: np.random.Generator
    cpu_ar: float = 0.0
    mem: float = 55.0
    disk: float = 52.0
    base_cpu: float = 35.0
    amp: float = 18.0  # CPU swing over the daily cycle
    phase_h: float = 0.0  # hosts peak at slightly different hours
    mem_target: float | None = None  # steady memory level; None = role default
    extra: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.mem = self.mem_level()  # start where memory settles, so a restart does not look like a leak

    def mem_level(self) -> float:
        return self.mem_target if self.mem_target is not None else (62.0 if self.role == "db" else 48.0)

    def step(self, t: float, tz_h: float, faults: dict) -> dict[str, float]:
        d = diurnal(t, tz_h + self.phase_h)
        self.cpu_ar = 0.8 * self.cpu_ar + self.rng.normal(0, 3.0)
        cpu = self.base_cpu + self.amp * d + self.cpu_ar
        cpu += faults.get("cpu_spike", 0.0)
        cpu = float(np.clip(cpu, 0.5, 100))

        # memory: mean-reverting drift around a role-specific level, plus leak
        target = self.mem_level()
        self.mem += 0.02 * (target - self.mem) + self.rng.normal(0, 0.15)
        self.mem += faults.get("mem_leak", 0.0)
        self.mem = float(np.clip(self.mem, 5, 99.5))

        # disk: slow linear fill; rotation drop every ~6 h of sim time
        self.disk += 0.00015 + faults.get("disk_fill", 0.0)
        if self.disk > 75 and not faults.get("disk_fill"):
            self.disk = 52.0
        self.disk = float(np.clip(self.disk, 1, 100))

        net_base = 2.0e6 if self.role in ("web", "gateway") else 6.0e5
        backup = 4.0e6 if (int(t) % 3600) < 120 and self.role == "db" else 0.0
        net_in = max(0.0, net_base * (0.4 + d) * (1 + self.rng.normal(0, 0.08)) + backup)
        net_out = max(0.0, net_in * (1.6 if self.role == "web" else 0.7) * (1 + self.rng.normal(0, 0.05)))
        capacity = 1.25e8  # 1 Gbit/s
        return {
            "cpu": cpu, "mem": self.mem, "disk": self.disk,
            "net_in": net_in, "net_out": net_out,
            "net_util": min(100.0, 100 * (net_in + net_out) / capacity),
        }


@dataclass
class LinkState:
    rng: np.random.Generator
    bad: bool = False  # Gilbert-Elliott state

    base_rtt: float = 20.0

    def step(self, faults: dict, load: float = 0.0) -> dict:
        # rtt ~ log-normal(mu=ln base, sigma=0.25), busier at peak load, multiplied by any latency ramp
        rtt = float(self.rng.lognormal(math.log(self.base_rtt), 0.25)) * (1 + 0.35 * load) * faults.get("rtt_mult", 1.0)
        # Gilbert-Elliott: good->bad 0.2%, bad->good 20%
        if self.bad:
            self.bad = self.rng.random() > 0.20
        else:
            self.bad = self.rng.random() < 0.002
        loss = float(self.rng.uniform(5, 15)) if self.bad else float(max(0.0, self.rng.normal(0.05, 0.05)))
        loss += faults.get("loss", 0.0)
        ok = True
        if faults.get("down"):
            ok, loss, rtt = False, 100.0, 0.0
        return {"rtt_ms": round(rtt, 2), "loss": round(min(100.0, loss), 2), "ok": ok}


@dataclass
class ServiceState:
    rng: np.random.Generator

    base_ms: float = 12.0

    def step(self, faults: dict, link_rtt: float | None, load: float = 0.0) -> dict:
        base_err = 0.004
        err = max(0.0, self.rng.normal(base_err * (1 + 0.5 * load), 0.0015)) + faults.get("error_rate", 0.0)
        latency = float(self.rng.lognormal(math.log(self.base_ms), 0.3)) * (1 + 0.5 * load)
        if link_rtt:
            latency += link_rtt * 0.6
        # health check: background error noise (~0.5 %) never fails it; a real error spike (> 2 %) does,
        # increasingly often (service_errors at +10 % fails ~80 % of checks)
        ok = self.rng.random() > min(0.95, max(0.0, err - 0.02) * 10) if not faults.get("down") else False
        return {"error_rate": round(min(1.0, err), 5), "latency_ms": round(latency, 1),
                "ok": bool(ok), "status": 200 if ok else 503}


@dataclass
class ColdChainUnitState:
    """Realistic eVIN Ice-Lined Refrigerator, Deep Freezer, Inverter, and Cellular Modem state."""

    rng: np.random.Generator
    ilr_temp_c: float = 4.4
    freezer_temp_c: float = -19.5
    compressor_duty_pct: float = 36.0
    inverter_battery_pct: float = 96.0
    modem_rssi_dbm: float = -72.0
    logger_hb_age_s: float = 3.0

    def step(self, t: float, tz_h: float, faults: dict) -> dict[str, float]:
        r = self.rng
        d = diurnal(t, tz_h, peak_hour=15.0)
        power_down = bool(faults.get("power_down"))
        drift = float(faults.get("compressor_drift", 0.0))
        door_sec = float(faults.get("door_open_sec", 0.0))
        cell_down = bool(faults.get("cellular_blackout"))

        # Mains power & inverter battery
        grid_up = 0.0 if power_down else 1.0
        if power_down:
            self.inverter_battery_pct = max(5.0, self.inverter_battery_pct - 0.45)
        else:
            self.inverter_battery_pct = min(98.0, self.inverter_battery_pct + 0.15)

        # Compressor duty cycle: rises on thermal drift or warm ambient, drops if battery depleted
        duty_target = 34.0 + 14.0 * d + (32.0 if drift > 0 else 0.0) + (18.0 if power_down else 0.0)
        if power_down and self.inverter_battery_pct < 15.0:
            duty_target = 0.0
        self.compressor_duty_pct += 0.15 * (duty_target - self.compressor_duty_pct) + float(r.normal(0, 1.2))
        self.compressor_duty_pct = float(np.clip(self.compressor_duty_pct, 0.0, 100.0))

        # ILR temperature (+2.0°C to +8.0°C nominal)
        ambient_warm = 0.35 * d
        if drift > 0:
            self.ilr_temp_c = min(11.5, self.ilr_temp_c + drift + float(r.normal(0, 0.03)))
        elif power_down:
            self.ilr_temp_c = min(12.0, self.ilr_temp_c + 0.025 + float(r.normal(0, 0.03)))
        elif door_sec > 0:
            self.ilr_temp_c = 8.4 + float(r.normal(0, 0.08))
        else:
            target_ilr = 4.3 + ambient_warm
            self.ilr_temp_c += 0.12 * (target_ilr - self.ilr_temp_c) + float(r.normal(0, 0.05))
        self.ilr_temp_c = float(np.clip(self.ilr_temp_c, -5.0, 25.0))

        # Deep freezer (-25.0°C to -15.0°C nominal)
        if power_down:
            self.freezer_temp_c = min(-10.0, self.freezer_temp_c + 0.03 + float(r.normal(0, 0.04)))
        else:
            self.freezer_temp_c += 0.1 * (-19.6 + 0.5 * d - self.freezer_temp_c) + float(r.normal(0, 0.06))

        # Cellular backhaul
        if cell_down:
            rssi = -108.0 + float(r.normal(0, 1.5))
            wan_lat = 950.0 + abs(float(r.normal(0, 80.0)))
            wan_loss = float(np.clip(55.0 + float(r.normal(0, 10.0)), 35.0, 100.0))
            self.logger_hb_age_s = min(300.0, self.logger_hb_age_s + 1.0)
        else:
            rssi = self.modem_rssi_dbm + float(r.normal(0, 1.2))
            wan_lat = max(18.0, 46.0 + 18.0 * d + float(r.normal(0, 5.0)))
            wan_loss = max(0.0, float(r.normal(0.15, 0.1)))
            self.logger_hb_age_s = float(np.clip(2.5 + abs(float(r.normal(0, 0.8))), 0.5, 10.0))

        gw_cpu_mem = float(np.clip(18.0 + 8.0 * d + float(r.normal(0, 1.1)), 5.0, 95.0))
        return {
            "ilr_temp_c": round(self.ilr_temp_c, 3),
            "freezer_temp_c": round(self.freezer_temp_c, 3),
            "compressor_duty_pct": round(self.compressor_duty_pct, 2),
            "door_open_sec": round(door_sec, 1),
            "grid_power_up": grid_up,
            "inverter_battery_pct": round(self.inverter_battery_pct, 2),
            "modem_rssi_dbm": round(rssi, 2),
            "wan_latency_ms": round(wan_lat, 2),
            "wan_packet_loss_pct": round(wan_loss, 2),
            "logger_heartbeat_age_sec": round(self.logger_hb_age_s, 2),
            "gateway_cpu_mem": round(gw_cpu_mem, 2),
        }
