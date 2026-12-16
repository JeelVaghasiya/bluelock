"""Stage 5 - Analyse at the edge (BlueLock eVIN Cold-Chain & Security L0).

* Fast path (T):
  - Thermal excursion & gradual drift: immediate alert if ilr_temp_c > 8.0°C or < 2.0°C
    (or freezer_temp_c outside -25.0°C..-15.0°C), plus early drift warning when
    compressor_duty_pct rises alongside an upward temperature slope before breaching 8.0°C.
  - Door-open false-positive suppression: suppresses transient +1°C spikes when
    door_open_sec < 120s and temperature recovers within 2 windows (20 s).
  - Generic N consecutive Poor samples -> threshold_breach / power_outage / cellular_degradation.
* L0 security (runs on-site before redaction drops IP/user context):
  - Sliding 60 s per coded source IP -> brute_force / spray / success_after_failures / login_flood
  - Unauthorized local Modbus/HTTP polling -> poll_spoof (category: "security", pattern: "poll_spoof")
"""
from __future__ import annotations

import asyncio
import math
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone

import numpy as np

from ..models import CleanEvent, Counters

THERMAL_METRICS = {"ilr_temp_c", "freezer_temp_c"}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def is_poor(value: float, th: dict) -> bool:
    if "min_fair" in th and value < float(th["min_fair"]):
        return True
    if th.get("lower_is_worse"):
        return value < float(th["fair"])
    if "min_fair" in th:
        return value > float(th["fair"])
    return value >= float(th["fair"])


def breach_bound(value: float, th: dict) -> float:
    if "min_fair" in th and value < float(th["min_fair"]):
        return float(th["min_fair"])
    return float(th["fair"])


class FastPath:
    def __init__(
        self,
        threshold_for,
        consecutive: int = 3,
        rearm_after: int = 15,
        door_open_suppress_s: float = 120.0,
        door_open_window_s: float = 20.0,
        thermal_drift_duty_pct: float = 65.0,
    ):
        self.threshold_for = threshold_for
        self.n = consecutive
        self.rearm = rearm_after
        self.door_suppress_s = door_open_suppress_s
        self.door_window_s = door_open_window_s
        self.drift_duty_pct = thermal_drift_duty_pct
        self.run_len: dict[tuple[str, str], int] = defaultdict(int)
        self.first_ts: dict[tuple[str, str], float] = {}
        self.normal_run: dict[tuple[str, str], int] = defaultdict(int)
        self.armed: dict[tuple[str, str], bool] = defaultdict(lambda: True)
        self.hist: dict[tuple[str, str], deque] = defaultdict(lambda: deque(maxlen=300))

        # eVIN cold-chain state per source
        self.door_open: dict[str, tuple[float, float]] = {}  # src -> (ts, door_open_sec)
        self.pending_door_spike: dict[str, dict] = {}  # src -> {first_ts, windows, peak, th}
        self.temp_hist: dict[str, deque] = defaultdict(lambda: deque(maxlen=30))
        self.duty_hist: dict[str, deque] = defaultdict(lambda: deque(maxlen=30))
        self.drift_armed: dict[str, bool] = defaultdict(lambda: True)
        self.door_suppressed: int = 0

    def robust_z(self, key, value) -> tuple[float | None, float | None]:
        h = self.hist[key]
        if len(h) < 30:
            return None, None
        arr = np.fromiter(h, float)
        med = float(np.median(arr))
        mad = float(np.median(np.abs(arr - med)))
        z = (value - med) / (1.4826 * mad + max(1e-6, abs(med) * 0.01))
        return round(med, 4), round(z, 2)

    def _recent_door_open(self, src: str, ts: float) -> float:
        rec = self.door_open.get(src)
        if not rec:
            return 0.0
        dts, sec = rec
        if ts - dts <= 120.0:
            return sec
        return 0.0

    def _check_thermal(self, ce: CleanEvent, th: dict, src_tz: str, baseline: float | None, z: float | None) -> dict | None:
        src, metric, val, ts = ce.src, ce.metric, float(ce.value), ce.event_ts
        door_sec = self._recent_door_open(src, ts)
        poor = is_poor(val, th)

        if metric == "ilr_temp_c":
            self.temp_hist[src].append((ts, val))

        if not poor:
            # Recovery within 2 windows of a door-open spike -> suppress false positive
            pend = self.pending_door_spike.pop(src, None)
            if pend is not None:
                self.door_suppressed += 1
            self.run_len[(src, metric)] = 0
            self.normal_run[(src, metric)] += 1
            if self.normal_run[(src, metric)] >= self.rearm:
                self.armed[(src, metric)] = True
            if metric == "ilr_temp_c" and val < 5.5:
                self.drift_armed[src] = True
            if metric == "ilr_temp_c":
                return self._check_thermal_drift(ce, th, src_tz, baseline, z, door_sec)
            return None

        # Thermal excursion (immediate unless transient door-open spike)
        if metric == "ilr_temp_c" and 0 < door_sec < self.door_suppress_s and 8.0 < val <= 9.5:
            pend = self.pending_door_spike.get(src)
            if pend is None:
                self.pending_door_spike[src] = {"first_ts": ts, "windows": 1, "peak": val}
                return None
            pend["windows"] += 1
            pend["peak"] = max(pend["peak"], val)
            if ts - pend["first_ts"] <= self.door_window_s and pend["windows"] <= 2:
                return None
            breach_ts = pend["first_ts"]
            self.pending_door_spike.pop(src, None)
        else:
            breach_ts = ts

        if not self.armed[(src, metric)]:
            return None
        self.armed[(src, metric)] = False
        self.normal_run[(src, metric)] = 0
        now = time.time()
        return {
            "type": "finding", "finding_id": str(uuid.uuid4()), "event_ts": iso(ts),
            "breach_ts": iso(breach_ts), "collect_ts": iso(now), "src_tz": src_tz,
            "src": src, "category": "thermal", "pattern": "thermal_excursion",
            "severity": "critical" if (val > 10.0 or val < 1.0 or metric == "freezer_temp_c") else "high",
            "risk": 0.9, "layer": "T", "metric": metric, "value": round(val, 4),
            "threshold": breach_bound(val, th), "baseline": baseline, "z": z, "window_s": 10,
        }

    def _check_thermal_drift(self, ce: CleanEvent, th: dict, src_tz: str, baseline: float | None, z: float | None, door_sec: float) -> dict | None:
        src, val, ts = ce.src, float(ce.value), ce.event_ts
        if door_sec > 0 or not self.drift_armed[src] or val < 5.8:
            return None
        thist = self.temp_hist[src]
        dhist = self.duty_hist[src]
        if len(thist) < 5 or len(dhist) < 5:
            return None
        temp_delta = thist[-1][1] - thist[0][1]
        duty_now = dhist[-1][1]
        duty_delta = duty_now - dhist[0][1]
        if temp_delta >= 0.4 and (duty_now >= self.drift_duty_pct or duty_delta >= 8.0):
            self.drift_armed[src] = False
            now = time.time()
            return {
                "type": "finding", "finding_id": str(uuid.uuid4()), "event_ts": iso(ts),
                "breach_ts": iso(thist[0][0]), "collect_ts": iso(now), "src_tz": src_tz,
                "src": src, "category": "thermal", "pattern": "thermal_drift",
                "severity": "medium", "risk": 0.72, "layer": "T", "metric": "ilr_temp_c",
                "value": round(val, 4), "threshold": float(th["fair"]),
                "baseline": baseline if baseline is not None else round(thist[0][1], 4),
                "z": z if z is not None else round(max(3.1, temp_delta * 4.0), 2),
                "window_s": max(1, int(round(ts - thist[0][0]))),
            }
        return None

    def check(self, ce: CleanEvent, src_tz: str) -> dict | None:
        if ce.metric == "door_open_sec":
            self.door_open[ce.src] = (ce.event_ts, float(ce.value))
        elif ce.metric == "compressor_duty_pct":
            self.duty_hist[ce.src].append((ce.event_ts, float(ce.value)))

        th = self.threshold_for(ce.metric)
        key = (ce.src, ce.metric)
        baseline, z = self.robust_z(key, ce.value)
        self.hist[key].append(ce.value)
        if not th or (ce.metric == "rtt" and not ce.src.startswith("link:")):
            return None

        if ce.metric in THERMAL_METRICS:
            return self._check_thermal(ce, th, src_tz, baseline, z)

        if is_poor(ce.value, th):
            self.normal_run[key] = 0
            if self.run_len[key] == 0:
                self.first_ts[key] = ce.event_ts
            self.run_len[key] += 1
            if self.run_len[key] >= self.n and self.armed[key]:
                self.armed[key] = False
                now = time.time()
                down = ce.metric == "up"
                power = ce.metric in ("grid_power_up", "inverter_battery_pct")
                cell = ce.metric in ("wan_packet_loss_pct", "wan_latency_ms", "modem_rssi_dbm")
                cat = "power" if power else "connectivity" if (down or cell) else "threshold"
                pat = (
                    "power_outage" if power else
                    "cellular_degradation" if cell else
                    "link_down" if down and ce.src.startswith("link:") else
                    "threshold_breach"
                )
                return {
                    "type": "finding", "finding_id": str(uuid.uuid4()), "event_ts": iso(ce.event_ts),
                    "breach_ts": iso(self.first_ts[key]), "collect_ts": iso(now), "src_tz": src_tz,
                    "src": ce.src, "category": cat, "pattern": pat,
                    "severity": "high", "risk": 0.8, "layer": "T", "metric": ce.metric,
                    "value": round(ce.value, 4), "threshold": float(th["fair"]),
                    "baseline": baseline, "z": z, "window_s": self.n,
                }
        else:
            self.run_len[key] = 0
            self.normal_run[key] += 1
            if self.normal_run[key] >= self.rearm:
                self.armed[key] = True
        return None


class SecurityL0:
    """Login-attack and rogue local Modbus/HTTP polling detection per coded source IP."""

    FLOOD_WIN = 5  # seconds

    def __init__(self, window_s: int = 60, brute: int = 10, spray_users: int = 5, saf: int = 5,
                 flood_rate: float = 100.0, poll_spoof_threshold: int = 5):
        self.win = window_s
        self.brute, self.spray_users, self.saf = brute, spray_users, saf
        self.flood_rate = flood_rate
        self.poll_spoof_threshold = poll_spoof_threshold
        self.all_fails: deque = deque()
        self.flood_until = 0.0
        self.aggregated = 0
        self.last_flood_ips = 0
        self.fails: dict[str, deque] = defaultdict(deque)
        self.successes: dict[str, deque] = defaultdict(deque)
        self.poll_spoofs: dict[str, deque] = defaultdict(deque)
        self.cooldown: dict[tuple[str, str], float] = {}
        self.iforest = None
        self.training: list[list[float]] = []
        self._seed_model()

    def _seed_model(self) -> None:
        try:
            from sklearn.ensemble import IsolationForest
        except Exception:  # pragma: no cover
            return
        rng = np.random.default_rng(0)
        X = np.column_stack([
            rng.poisson(0.3, 500) / 60.0,
            rng.integers(1, 3, 500),
            np.sin(rng.uniform(0, 2 * math.pi, 500)),
            rng.uniform(0.6, 1.0, 500),
        ])
        self.iforest = IsolationForest(n_estimators=100, contamination=0.01, random_state=0).fit(X)

    def _features(self, ip: str, now: float) -> list[float]:
        fails = self.fails[ip]
        succ = self.successes[ip]
        users = {u for _, u in fails}
        total = len(fails) + len(succ)
        hour = datetime.fromtimestamp(now, tz=timezone.utc).hour
        return [len(fails) / self.win, len(users), math.sin(hour / 24 * 2 * math.pi),
                (len(succ) / total) if total else 1.0]

    def _risk(self, feats: list[float], rule_strength: float) -> float:
        ml = 0.5
        if self.iforest is not None:
            s = float(self.iforest.score_samples([feats])[0])
            ml = max(0.0, min(1.0, (-s - 0.35) / 0.35))
        return round(max(0.0, min(1.0, 0.6 * rule_strength + 0.4 * ml)), 3)

    def observe_poll_spoof(self, ce: CleanEvent, src_tz: str) -> dict | None:
        ip = ce.ip_code or ce.src
        now = ce.event_ts
        dq = self.poll_spoofs[ip]
        while dq and now - dq[0] > self.win:
            dq.popleft()
        dq.append(now)
        if len(dq) < self.poll_spoof_threshold:
            return None
        last = self.cooldown.get((ip, "poll_spoof"), 0)
        if now - last < 30:
            return None
        self.cooldown[(ip, "poll_spoof")] = now
        strength = min(1.0, len(dq) / (self.poll_spoof_threshold * 2.0))
        return {
            "type": "finding", "finding_id": str(uuid.uuid4()), "event_ts": iso(now),
            "breach_ts": iso(dq[0]), "collect_ts": iso(time.time()), "src_tz": src_tz,
            "src": ip, "category": "security", "pattern": "poll_spoof", "severity": "high",
            "risk": round(0.75 + 0.25 * strength, 3), "layer": "L0", "fail_count": len(dq),
            "distinct_users": 1, "window_s": self.win,
        }

    def observe(self, ce: CleanEvent, src_tz: str) -> dict | None:
        ip, now = ce.ip_code, ce.event_ts
        for dq in (self.fails[ip], self.successes[ip]):
            while dq and now - dq[0][0] > self.win:
                dq.popleft()
        if ce.auth_outcome == "fail":
            self.fails[ip].append((now, ce.user_code))
            self.all_fails.append((now, ip, ce.user_code))
        else:
            self.successes[ip].append((now, ce.user_code))
        while self.all_fails and now - self.all_fails[0][0] > self.FLOOD_WIN:
            self.all_fails.popleft()
        span = max(1.0, now - self.all_fails[0][0]) if self.all_fails else self.FLOOD_WIN
        rate = len(self.all_fails) / span
        if len(self.all_fails) >= self.flood_rate and rate > self.flood_rate:
            self.flood_until = now + 30
            if now - self.cooldown.get(("*", "login_flood"), 0) >= 30:
                self.cooldown[("*", "login_flood")] = now
                return self._flood(ce, src_tz, rate)
        fails = self.fails[ip]
        users = {u for _, u in fails}
        pattern = severity = None
        strength = 0.0
        if ce.auth_outcome == "success" and len(fails) >= self.saf and ce.user_code in users:
            pattern, severity, strength = "success_after_failures", "critical", 1.0
        elif len(users) >= self.spray_users:
            pattern, severity = "spray", "high"
            strength = min(1.0, len(users) / (self.spray_users * 2.5))
        elif len(fails) >= self.brute:
            pattern, severity = "brute_force", "high"
            strength = min(1.0, len(fails) / (self.brute * 2.5))
        if not pattern:
            return None
        if pattern != "success_after_failures" and now < self.flood_until:
            self.aggregated += 1
            return None
        last = self.cooldown.get((ip, pattern), 0)
        if now - last < 30 and pattern != "success_after_failures":
            return None
        self.cooldown[(ip, pattern)] = now
        feats = self._features(ip, now)
        return {
            "type": "finding", "finding_id": str(uuid.uuid4()), "event_ts": iso(now),
            "breach_ts": iso(fails[0][0] if fails else now), "collect_ts": iso(time.time()), "src_tz": src_tz,
            "src": ip, "category": "auth", "pattern": pattern, "severity": severity,
            "risk": self._risk(feats, strength), "layer": "L0", "fail_count": len(fails),
            "distinct_users": len(users), "window_s": self.win,
        }

    def _flood(self, ce: CleanEvent, src_tz: str, rate: float) -> dict:
        now = ce.event_ts
        self.last_flood_ips = len({i for _, i, _ in self.all_fails})
        users = {u for _, _, u in self.all_fails}
        return {
            "type": "finding", "finding_id": str(uuid.uuid4()), "event_ts": iso(now),
            "breach_ts": iso(self.all_fails[0][0]), "collect_ts": iso(time.time()), "src_tz": src_tz,
            "src": ce.src, "category": "auth", "pattern": "login_flood", "severity": "critical",
            "risk": round(min(1.0, 0.7 + 0.3 * min(1.0, rate / (self.flood_rate * 3))), 3), "layer": "L0",
            "metric": None, "value": round(rate, 1), "threshold": float(self.flood_rate),
            "fail_count": len(self.all_fails), "distinct_users": len(users), "window_s": self.FLOOD_WIN,
        }


class Analyse:
    def __init__(self, in_q: asyncio.Queue, out_q: asyncio.Queue, counters: Counters, fast: FastPath,
                 sec: SecurityL0, src_tz: str):
        self.in_q, self.out_q, self.c = in_q, out_q, counters
        self.fast, self.sec, self.tz = fast, sec, src_tz

    async def run(self) -> None:
        while True:
            kind, item = await self.in_q.get()
            if kind == "rec":
                await self.out_q.put(item)
                continue
            ce: CleanEvent = item
            finding = None
            if ce.kind == "sample" and ce.value is not None:
                finding = self.fast.check(ce, self.tz)
                self.c.door_open_suppressed = self.fast.door_suppressed
            elif ce.kind == "auth":
                finding = self.sec.observe(ce, self.tz)
                self.c.findings_aggregated, self.c.flood_ips = self.sec.aggregated, self.sec.last_flood_ips
                if finding:
                    finding["_raw"] = [ce.rid]
            elif ce.kind == "poll_spoof":
                finding = self.sec.observe_poll_spoof(ce, self.tz)
                if finding:
                    self.c.poll_spoof_findings += 1
                    finding["_raw"] = [ce.rid]
            if finding:
                self.c.findings += 1
                await self.out_q.put(finding)
