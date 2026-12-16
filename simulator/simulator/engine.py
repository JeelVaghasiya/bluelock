"""Per-site runtime: produces one second of telemetry per tick."""
from __future__ import annotations

import random
import uuid
from datetime import datetime, timedelta, timezone

import numpy as np

from .faults import FaultBook
from .infra import AppState, NetDeviceState, StorageState
from .logs import app_log, pii_injection_logs, secret_log, sshd_line
from .signals import ColdChainUnitState, HostState, LinkState, ServiceState, diurnal
from .sites import Site


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def tz_hours(tz: str) -> float:
    sign = -1 if tz.startswith("-") else 1
    h, m = tz[1:].split(":")
    return sign * (int(h) + int(m) / 60)


class SiteRuntime:
    def __init__(self, site: Site, seed: int):
        self.site = site
        self.rng = np.random.default_rng(seed)
        self.tz_h = tz_hours(site.tz)
        self.hosts = {h: HostState(role=r, rng=self.rng, base_cpu=30 + 10 * self.rng.random())
                      for h, r in site.hosts.items()}
        self.links = {link: LinkState(rng=self.rng) for link in site.links}
        self.services = {s: ServiceState(rng=self.rng) for s in site.services}
        if site.dynamic:  # varied fleet: each host its own level, swing and peak hour; links and services differ
            vr = np.random.default_rng(seed + 7)
            for st in self.hosts.values():
                st.base_cpu = float(vr.uniform(18, 34))
                st.amp = float(vr.uniform(12, 24))
                st.phase_h = float(vr.uniform(-2.5, 2.5))
                st.mem = st.mem_target = float(vr.uniform(40, 62))  # level it starts at AND reverts to
                st.disk = float(vr.uniform(35, 70))
            for st in self.links.values():
                st.base_rtt = float(vr.uniform(10, 26))
            for st in self.services.values():
                st.base_ms = float(vr.uniform(6, 22))
        # wider estate (large profile): own random stream, so the host/link/service signals above are unchanged
        ir = np.random.default_rng(seed + 11)
        self.irng = ir
        self.apps = {s: AppState(role=site.service_roles.get(s, "other"), rng=ir, scale=float(ir.uniform(0.6, 1.4)))
                     for s in site.services} if site.service_roles else {}
        self.storage: dict[str, StorageState] = {}
        self.netdev: dict[str, NetDeviceState] = {}
        for d, role in site.devices.items():
            k = site.device_kinds.get(d, "switch" if role == "network" else "san")
            if role == "storage":
                san = k == "san"
                self.storage[d] = StorageState(rng=ir, cap_iops=20000 if san else 6000, base_ms=0.9 if san else 2.0,
                                               io_size=16384 if san else 65536, capacity=float(ir.uniform(55, 72)))
            else:
                self.netdev[d] = NetDeviceState(rng=ir, kind=k, base_util=float(ir.uniform(10, 24)),
                                                mem=round(float(ir.uniform(32, 55)), 1))
        self.book = FaultBook()
        self.pending_secret: list[str | None] = []
        self.pending_pii: bool = False
        # eVIN cold-chain units, CCPs, substation feeder, and cell tower backhaul states
        cc_entities = list(dict.fromkeys([
            site.evin_feeder, site.evin_tower, *site.evin_feeder_ccps, *site.evin_tower_ccps, *site.evin_units,
        ]))
        self.coldchain: dict[str, ColdChainUnitState] = {
            name: ColdChainUnitState(rng=ir, ilr_temp_c=4.2 + float(ir.uniform(-0.3, 0.4)),
                                     inverter_battery_pct=float(ir.uniform(92.0, 98.0)))
            for name in cc_entities
        }
        self.last_records: list[dict] = []
        self.held_back: list[dict] = []
        self.pid = 1000
        self.spray_idx = 0
        self.flood_idx = 0
        self.saf_count = 0

    # ---------------------------------------------------------------- helpers
    def _rec(self, ts: float, **kw) -> dict:
        return {"ts": iso(ts), "eid": str(uuid.uuid4()), "site": self.site.name, **kw}

    def _syslog_ts(self, ts: float) -> str:
        local = datetime.fromtimestamp(ts, tz=timezone.utc) + timedelta(hours=self.tz_h)
        return f"{local:%b} {local.day:2d} {local:%H:%M:%S}"  # RFC 3164: day space-padded

    # ---------------------------------------------------------------- tick
    def tick(self, now: float) -> tuple[list[dict], list[str]]:
        book = self.book
        book.prune(now)
        skew = sum(f.magnitude for f in book.of("clock_skew", now))
        ts = now + skew
        recs: list[dict] = []
        sys_lines: list[str] = []

        # ---- hosts
        for host, st in self.hosts.items():
            mods = {
                "cpu_spike": sum(f.magnitude for f in book.of("cpu_spike", now) if f.target == host),
                "mem_leak": sum(f.magnitude for f in book.of("mem_leak", now) if f.target == host),
                "disk_fill": sum(f.magnitude for f in book.of("disk_fill", now) if f.target == host),
            }
            vals = st.step(now, self.tz_h, mods)
            if self.site.dynamic:  # load average per core follows CPU
                vals["load"] = max(0.0, vals["cpu"] / 100 * 1.15 + float(self.irng.normal(0, 0.03)))
            mine = []
            for name, unit in (("cpu", "%"), ("mem", "%"), ("disk", "%"), ("net_in", "B/s"),
                               ("net_out", "B/s"), ("net_util", "%"), ("load", "ratio")):
                if name in vals:
                    mine.append(self._rec(ts, kind="metric", host=host, name=name,
                                          value=round(vals[name], 3), unit=unit))
            recs += mine
            if host in self.site.double_scraped:  # a second agent reports the same readings (new event ids)
                recs += [{**r, "eid": str(uuid.uuid4()), "agent": "node-exporter"} for r in mine]

        # ---- storage arrays and network devices (large profile)
        load_now = diurnal(now, self.tz_h) if self.site.dynamic else 0.0
        io_lat: dict[str, float] = {}
        dev_errs: dict[str, float] = {}
        for d, st in self.storage.items():
            mult = 1.0
            for f in book.of("storage_latency", now):
                if f.target == d:
                    mult *= f.magnitude
            for name, v, unit in st.step(load_now, {"io_mult": mult}):
                recs.append(self._rec(ts, kind="metric", device=d, name=name, value=round(v, 4), unit=unit))
            io_lat[d] = st.last_latency
        for d, st in self.netdev.items():
            e = sum(f.magnitude for f in book.of("nic_errors", now) if f.target == d)
            dev_errs[d] = e
            for name, v, unit in st.step(load_now, {"if_errors": e}):
                recs.append(self._rec(ts, kind="metric", device=d, name=name, value=round(v, 4), unit=unit))

        # ---- links (in the large profile, busy hours congest links and slow services down)
        load = diurnal(now, self.tz_h) if self.site.dynamic else 0.0
        link_rtt: dict[str, float] = {}
        svc_err_extra: dict[str, float] = {s: 0.0 for s in self.services}
        for link, st in self.links.items():
            mods: dict = {}
            for f in book.of("latency_ramp", now):
                if f.target == link:
                    e = f.elapsed(now)
                    mods["rtt_mult"] = 1 + (f.magnitude - 1) * min(1.0, e / 60)
                    if e > 75 and link not in book.failed_over:
                        for svc, via in self.site.service_links.items():
                            if via == link:  # only the services routed over the degraded link
                                svc_err_extra[svc] += 0.09 * min(1.0, (e - 75) / 30)
            for f in book.of("packet_loss", now):
                if f.target == link:
                    mods["loss"] = f.magnitude
            for f in book.of("link_down", now):
                if f.target == link:
                    mods["down"] = True
                    if link not in book.failed_over:
                        for svc, via in self.site.service_links.items():
                            if via == link:
                                svc_err_extra[svc] += 0.3
            p = st.step(mods, load)
            link_rtt[link] = p["rtt_ms"]
            recs.append(self._rec(ts, kind="probe", link=link, target=f"probe.{link}", **p))

        # ---- services
        for svc, st in self.services.items():
            for f in book.of("service_errors", now):
                if f.target == svc:
                    svc_err_extra[svc] += f.magnitude
            via = self.site.service_links.get(svc)
            if via in book.failed_over:
                via = "uplink-2"
            # the wider estate leaks into the service: slow storage and a flapping switch cost latency and errors
            stor = io_lat.get(self.site.service_storage.get(svc, ""), 0.0)
            sw_err = dev_errs.get(self.site.service_switch.get(svc, ""), 0.0)
            if stor > 3:
                svc_err_extra[svc] += min(0.08, 0.004 * (stor - 3))
            if sw_err:
                svc_err_extra[svc] += min(0.06, 0.0012 * sw_err)
            c = st.step({"error_rate": svc_err_extra[svc]}, link_rtt.get(via) if via else None, load)
            c["latency_ms"] = round(c["latency_ms"] + 2.0 * stor + 0.5 * sw_err, 1)
            recs.append(self._rec(ts, kind="check", service=svc, ok=c["ok"],
                                  latency_ms=c["latency_ms"], status=c["status"]))
            recs.append(self._rec(ts, kind="metric", service=svc, name="error_rate",
                                  value=c["error_rate"], unit="ratio"))
            app = self.apps.get(svc)
            if app:
                fx = {"cache_miss": sum(f.magnitude for f in book.of("cache_miss_storm", now)),  # falls through to db
                      "repl_lag": sum(f.magnitude for f in book.of("repl_lag", now) if f.target == svc),
                      "consumer_slow": min(0.95, sum(f.magnitude for f in book.of("queue_backlog", now)
                                                     if f.target == svc))}
                if app.role not in ("cache", "db"):
                    fx["cache_miss"] = 0.0
                for name, v, unit in app.step(load, fx, c["error_rate"], c["latency_ms"], stor or 1.0):
                    recs.append(self._rec(ts, kind="metric", service=svc, name=name, value=round(v, 4), unit=unit))

        # ---- application logs (2-4 per second)
        n_logs = int(self.rng.integers(2, 5)) if not self.site.dynamic else int(self.rng.integers(4, 7) + 10 * load)
        for _ in range(n_logs):
            host = list(self.hosts)[int(self.rng.integers(0, len(self.hosts)))]
            app = self.site.hosts[host]
            line = app_log(self.rng, self.site, host, app)
            if line:
                recs.append(self._rec(ts, kind="log", host=host, app=app, **line))
        while self.pending_secret:
            which = self.pending_secret.pop()
            _, line = secret_log(self.rng, self.site, which)
            recs.append(self._rec(ts, kind="log", host="api-01" if "api-01" in self.hosts else list(self.hosts)[0],
                                  app="api", **line))
        if self.pending_pii:
            self.pending_pii = False
            for line in pii_injection_logs(self.site):
                recs.append(self._rec(ts, kind="log", **line))

        # ---- eVIN Cold-Chain & Gateway Telemetry
        feeder_down = bool(book.of("feeder_power_drop", now))
        cell_down = bool(book.of("cellular_blackout", now))
        door_faults = book.of("door_open_spike", now)
        drift_faults = book.of("compressor_drift", now)

        for cc_name, cc_st in self.coldchain.items():
            is_feeder_dep = cc_name in self.site.evin_feeder_ccps or cc_name in (self.site.evin_feeder, *self.site.evin_units)
            is_tower_dep = cc_name in self.site.evin_tower_ccps or cc_name == self.site.evin_tower
            cc_faults = {
                "power_down": feeder_down and is_feeder_dep,
                "cellular_blackout": cell_down and is_tower_dep and cc_name != self.site.evin_tower or (cell_down and cc_name == self.site.evin_tower),
                "door_open_sec": max((f.magnitude for f in door_faults if f.target in (cc_name, None)), default=0.0),
                "compressor_drift": sum(f.magnitude for f in drift_faults if f.target in (cc_name, None)),
            }
            vals = cc_st.step(now, self.tz_h, cc_faults)
            if cc_name == self.site.evin_tower:
                target_kw = {"link": cc_name}
                emit_keys = ("modem_rssi_dbm", "wan_latency_ms", "wan_packet_loss_pct")
            elif cc_name == self.site.evin_feeder:
                target_kw = {"device": cc_name}
                emit_keys = ("grid_power_up", "inverter_battery_pct")
            elif cc_name in self.site.evin_units:
                target_kw = {"device": cc_name}
                emit_keys = ("ilr_temp_c", "freezer_temp_c", "compressor_duty_pct", "door_open_sec")
            else:
                target_kw = {"host": cc_name}
                emit_keys = (
                    "ilr_temp_c", "freezer_temp_c", "compressor_duty_pct", "door_open_sec",
                    "grid_power_up", "inverter_battery_pct", "modem_rssi_dbm", "wan_latency_ms",
                    "wan_packet_loss_pct", "logger_heartbeat_age_sec", "gateway_cpu_mem",
                )
            for mname in emit_keys:
                recs.append(self._rec(ts, kind="metric", name=mname, value=vals[mname], **target_kw))

        # ---- Rogue/replay Modbus/HTTP polling attempts
        for f in book.of("poll_spoof", now):
            for _ in range(max(1, int(f.magnitude))):
                recs.append(self._rec(
                    ts, kind="poll_spoof", host="gateway_01", src_ip=self.site.attacker_ips[0],
                    operator_id="ROGUE-POLL-99",
                    msg=f"Unauthorized Modbus/HTTP poll coil_read=40001 from {self.site.attacker_ips[0]}",
                ))

        # ---- sshd (syslog UDP)
        sys_lines.extend(self._sshd(ts, now))

        # ---- delivery pathologies
        out = recs
        if book.of("out_of_order", now):
            random.shuffle(out)
            keep, hold = [], []
            for r in out:
                (hold if self.rng.random() < 0.3 else keep).append(r)
            for r in hold:  # stamp them 2-8 s in the past, deliver next tick
                past = datetime.fromisoformat(r["ts"].replace("Z", "+00:00")) - timedelta(seconds=float(self.rng.uniform(2, 8)))
                r["ts"] = past.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            out = keep + self.held_back
            self.held_back = hold
        elif self.held_back:
            out = out + self.held_back
            self.held_back = []
        dups = [f for f in self.book.faults if f.kind == "dup_burst"]
        if dups:
            for f in dups:
                for _ in range(int(f.magnitude)):
                    out = out + [dict(r) for r in self.last_records]
            self.book.clear("dup_burst")
        self.last_records = recs
        return out, sys_lines

    def _sshd(self, ts: float, now: float) -> list[str]:
        out: list[str] = []
        stamp = self._syslog_ts(ts)
        site = self.site
        gw = "gw-01"

        def nxt() -> int:
            self.pid += 1
            return self.pid

        # background: a legit login now and then, rare fat-fingered failure
        if self.rng.random() < 0.03:
            out.append(sshd_line(stamp, gw, "ok", "deploy", site.internal_ips[0], nxt()))
        if self.rng.random() < 0.01:
            out.append(sshd_line(stamp, gw, "fail", site.users[1].split("@")[0], site.internal_ips[1], nxt()))

        for f in self.book.of("login_flood", now):
            # distributed: 64 bot IPs (RFC 2544 benchmark range) x many accounts; a gateway rate-limit caps it
            n = 2 if self.book.auth_rate_limited else max(1, int(f.magnitude))
            for _ in range(n):
                self.flood_idx += 1
                i = self.flood_idx
                user = site.users[i % len(site.users)].split("@")[0] if i % 4 else f"admin{i % 97}"
                out.append(sshd_line(stamp, gw, "invalid" if i % 5 == 0 else "fail", user, f"198.18.0.{i % 64 + 10}", nxt()))

        attacker = site.attacker_ips[0]
        if attacker in self.book.blocked_ips:
            return out
        for f in self.book.of("login_spray", now):
            for _ in range(max(1, int(f.magnitude))):
                user = site.users[self.spray_idx % len(site.users)].split("@")[0]
                self.spray_idx += 1
                out.append(sshd_line(stamp, gw, "invalid" if self.spray_idx % 3 == 0 else "fail", user, attacker, nxt()))
        for f in self.book.of("brute_force", now):
            for _ in range(max(1, int(f.magnitude))):
                out.append(sshd_line(stamp, gw, "fail", "root", site.attacker_ips[1], nxt()))
        for f in self.book.of("success_after_failures", now):
            self.saf_count += 1
            user = site.users[2].split("@")[0]
            kind = "ok" if self.saf_count == 9 else ("fail" if self.saf_count < 9 else None)
            if kind:
                out.append(sshd_line(stamp, gw, kind, user, site.attacker_ips[2], nxt()))
        if not self.book.of("success_after_failures", now):
            self.saf_count = 0
        return out

    # ---------------------------------------------------------------- remediation hooks
    def action(self, key: str, target: str | None) -> dict:
        b = self.book
        if key == "failover_uplink":
            link = target or "uplink-1"
            b.failed_over.add(link)
            n = sum(b.clear(k, link) for k in ("latency_ramp", "packet_loss", "link_down"))
            return {"ok": True, "detail": f"traffic moved off {link}; {n} link fault(s) mitigated"}
        if key == "failback_uplink":
            b.failed_over.discard(target or "uplink-1")
            return {"ok": True, "detail": "traffic restored to primary uplink"}
        if key == "restart_service":
            hosts = self.site.services.get(target or "", [target]) if target else list(self.hosts)
            n = sum(b.clear(k, target) for k in ("service_errors", "repl_lag", "cache_miss_storm", "queue_backlog"))
            for h in hosts:
                n += b.clear("mem_leak", h) + b.clear("cpu_spike", h)
                if h in self.hosts:
                    self.hosts[h].mem = 48.0 if self.hosts[h].role != "db" else 60.0
            return {"ok": True, "detail": f"restarted {target}; {n} fault(s) cleared"}
        if key == "failover_device":  # move I/O to the replica array / traffic to the redundant device
            n = sum(b.clear(k, target) for k in ("storage_latency", "nic_errors"))
            return {"ok": True, "detail": f"traffic moved off {target}; {n} device fault(s) mitigated"}
        if key == "failback_device":
            return {"ok": True, "detail": f"traffic restored to {target}"}
        if key in ("scale_out",):
            n = b.clear("cpu_spike", target) + b.clear("queue_backlog", target) + b.clear("cache_miss_storm", target)
            return {"ok": True, "detail": f"load shifted from {target}; {n} fault(s) cleared"}
        if key == "scale_in":
            return {"ok": True, "detail": "capacity returned to baseline"}
        if key == "rotate_logs":
            n = b.clear("disk_fill", target)
            if target in self.hosts:
                self.hosts[target].disk = 52.0
            return {"ok": True, "detail": f"logs rotated on {target}; {n} fault(s) cleared"}
        if key == "block_source_ip":
            b.blocked_ips.update(self.site.attacker_ips if not target else [target])
            n = sum(b.clear(k) for k in ("login_spray", "brute_force", "success_after_failures"))
            return {"ok": True, "detail": f"blocked attacker source(s); {n} attack(s) stopped"}
        if key == "enable_auth_rate_limit":
            b.auth_rate_limited = True
            return {"ok": True, "detail": "gateway login rate-limit on (fail2ban-style jail): flood capped at 2/s"}
        if key == "disable_auth_rate_limit":
            b.auth_rate_limited = False
            return {"ok": True, "detail": "gateway login rate-limit removed"}
        if key == "unblock_source_ip":
            b.blocked_ips.clear()
            n = b.clear("poll_spoof")
            return {"ok": True, "detail": f"block removed; {n} poll_spoof fault(s) cleared"}
        if key == "dispatch_mobile_cold_box":
            t = target or "district_store_01"
            b.cold_boxes_dispatched.add(t)
            n = b.clear("feeder_power_drop")
            return {"ok": True, "detail": f"mobile vaccine cold box dispatched to {t}; {n} feeder fault(s) mitigated"}
        if key == "recall_mobile_cold_box":
            b.cold_boxes_dispatched.discard(target or "district_store_01")
            return {"ok": True, "detail": "mobile cold box recalled after grid restoration"}
        if key == "alert_telecom_apn_failover":
            t = target or "cell_tower_block_c"
            b.failed_over.add(t)
            n = b.clear("cellular_blackout")
            return {"ok": True, "detail": f"switched CCPs off {t} to secondary APN/SIM; {n} blackout(s) mitigated"}
        if key == "failback_primary_apn":
            b.failed_over.discard(target or "cell_tower_block_c")
            return {"ok": True, "detail": "restored primary telecom APN"}
        if key == "schedule_compressor_maintenance":
            t = target or "ilr_unit_01"
            b.maintenance_scheduled.add(t)
            n = b.clear("compressor_drift")
            if t in self.coldchain:
                self.coldchain[t].ilr_temp_c = 4.4
                self.coldchain[t].compressor_duty_pct = 36.0
            return {"ok": True, "detail": f"cold-chain technician scheduled for {t}; {n} drift fault(s) cleared"}
        if key == "cancel_compressor_maintenance":
            b.maintenance_scheduled.discard(target or "ilr_unit_01")
            return {"ok": True, "detail": "maintenance ticket cancelled"}
        return {"ok": False, "detail": f"unknown action {key}"}
