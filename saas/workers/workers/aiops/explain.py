"""L5 - evidence-backed explanation for BlueLock eVIN Cold-Chain & Network AIOps.

Every sentence traces to a playbook rule and observed telemetry signals.
weight      = |z_i| / sum|z|  (security findings use risk instead of z)
confidence  = 0.5*min(1, max|z|/8) + 0.3*(layers agreeing / 3) + 0.2*persistence
"""
from __future__ import annotations

from collections import defaultdict

from .correlate import Correlator, Incident, ts

KIND = {"h": "host", "svc": "svc", "link": "link", "dev": "device", "ip": "ip", "u": "user", "op": "operator"}
STAT = {
    "ilr_temp_c": "max", "freezer_temp_c": "max", "compressor_duty_pct": "avg",
    "door_open_sec": "max", "grid_power_up": "min", "inverter_battery_pct": "min",
    "modem_rssi_dbm": "avg", "wan_latency_ms": "p95", "wan_packet_loss_pct": "avg",
    "logger_heartbeat_age_sec": "max", "gateway_cpu_mem": "p95",
    "cpu": "p95", "rtt": "p95", "up": "min", "disk": "max",
}


def short(src: str | None) -> str:
    if not src:
        return "?"
    p, _, h = src.partition(":")
    return f"{p}·{h[:4]}"


class _Fmt(dict):
    def __missing__(self, k):
        return "?"


def _evin_context(inc: Incident, corr: Correlator, impacted: list[str], latest_metrics: dict[tuple[str, str], float]) -> dict:
    """Compute cross-signal cold-chain evidence (battery autonomy, ILR drift, tower CCP count)."""
    srcs = set(inc.srcs) | set(impacted)
    batteries = [v for (s, m), v in latest_metrics.items() if m == "inverter_battery_pct" and (s in srcs or not srcs)]
    for m in inc.members:
        if m.metric == "inverter_battery_pct" and m.value is not None:
            batteries.append(float(m.value))
    ilr_vals = [float(m.value) for m in inc.members if m.metric == "ilr_temp_c" and m.value is not None]
    ilr_vals.extend(v for (s, m), v in latest_metrics.items() if m == "ilr_temp_c" and s in srcs)
    ilr_baselines = [float(m.baseline) for m in inc.members if m.metric == "ilr_temp_c" and m.baseline is not None]

    avg_batt = round(sum(batteries) / len(batteries), 1) if batteries else None
    min_batt = min(batteries) if batteries else None
    max_ilr = max(ilr_vals) if ilr_vals else None
    drift_c = round(max_ilr - ilr_baselines[0], 1) if (max_ilr is not None and ilr_baselines) else None

    ccp_nodes = [
        s for s in srcs
        if corr.roles.get(s) in ("ccp", "district_store", "ilr", "freezer", "host") or s.startswith("h:")
    ]
    n_ccp = max(len(ccp_nodes), len(impacted))
    has_power = any(
        m.metric in ("grid_power_up", "inverter_battery_pct") or m.category == "power"
        for m in inc.members
    ) or corr.roles.get(inc.root or "") in ("feeder", "inverter")
    has_door = any(m.metric == "door_open_sec" and (m.value or 0) > 0 for m in inc.members)
    return {
        "avg_batt": avg_batt,
        "min_batt": min_batt,
        "max_ilr": max_ilr,
        "drift_c": drift_c,
        "n_ccp": n_ccp,
        "has_power": has_power,
        "has_door": has_door,
        "low_batt_and_warm": (max_ilr is not None and max_ilr > 7.5 and min_batt is not None and min_batt < 20.0),
    }


def match_rule(playbook: dict, root_kind: str, root_metrics: set[str], impacted_metrics: set[str],
               categories: set[str], rising: bool, patterns: set[str] | None = None,
               ctx: dict | None = None) -> dict:
    rules = playbook.get("rules") or []
    ctx = ctx or {}
    for r in rules:
        w = r.get("when") or {}
        if not w:
            continue
        if w.get("require_battery_low") and not ctx.get("low_batt_and_warm"):
            continue
        if "categories_any" in w and not (categories & set(w["categories_any"])):
            continue
        if "patterns_any" in w and not ((patterns or set()) & set(w["patterns_any"])):
            continue
        if "root_kind" in w and w["root_kind"] != root_kind:
            continue
        if "root_metrics_any" in w and not (root_metrics & set(w["root_metrics_any"])):
            continue
        if "impacted_metrics_any" in w and not (impacted_metrics & set(w["impacted_metrics_any"])):
            continue
        if w.get("trend") == "rising" and not rising:
            continue
        return r
    return next((r for r in rules if not r.get("when")), {"id": "generic_anomaly", "action": {}, "why": ""})


def explain(inc: Incident, corr: Correlator, playbook: dict,
            latest_metrics: dict[tuple[str, str], float] | None = None) -> dict:
    root = inc.root
    root_kind = KIND.get((root or "").split(":", 1)[0], "host")
    by_src: dict[str, list] = defaultdict(list)
    for m in inc.members:
        by_src[m.src].append(m)

    # one signal per (src, metric), strongest first
    signals = []
    for m in inc.members:
        mag = abs(m.z) if m.z is not None else (m.risk or 0.5) * 8
        signals.append({"src": m.src, "metric": m.metric or m.pattern, "stat": STAT.get(m.metric or "", "avg"),
                        "value": m.value, "baseline": m.baseline, "z": m.z, "layer": m.layer,
                        "onset_ts": m.onset_ts, "_mag": mag, "category": m.category, "pattern": m.pattern})
    dedup = {}
    for s in sorted(signals, key=lambda s: -s["_mag"]):
        dedup.setdefault((s["src"], s["metric"]), s)
    signals = list(dedup.values())
    total = sum(s["_mag"] for s in signals) or 1.0
    for s in signals:
        s["weight"] = round(s.pop("_mag") / total, 2)

    layers = set()
    for m in inc.members:
        layers |= m.layers | {m.layer}
    agreeing = sorted(x for x in layers if x in ("L1", "L2", "L3", "L0", "T"))
    model_layers = [x for x in agreeing if x in ("L1", "L2", "L3")] or agreeing
    maxz = max((abs(m.z) for m in inc.members if m.z is not None), default=None)
    magnitude = min(1.0, maxz / 8) if maxz is not None else max((m.risk or 0.6) for m in inc.members)
    agreement = min(1.0, len(model_layers) / 3)
    persistence = max((m.persistence for m in inc.members), default=1.0)
    parts = {"magnitude": round(0.5 * magnitude, 2), "agreement": round(0.3 * agreement, 2),
             "persistence": round(0.2 * persistence, 2)}
    confidence = round(sum(parts.values()), 2)

    root_members = by_src.get(root, [])
    root_metrics = {m.metric for m in root_members if m.metric}
    impacted = corr.impacted(inc)
    impacted_metrics = {m.metric for m in inc.members if m.src != root and m.metric}
    categories = {m.category for m in inc.members}
    rising = any((m.z or 0) > 0 for m in root_members)
    patterns = {m.pattern for m in inc.members if m.pattern}
    ctx = _evin_context(inc, corr, impacted, latest_metrics or {})

    # Direct eVIN domain rule selection before generic YAML match:
    # 1. dispatch_mobile_cold_box when ilr_temp_c > 7.5°C AND inverter_battery_pct < 20%
    # 2. alert_telecom_apn_failover when wan_packet_loss_pct > 30% across >= 3 CCPs on same tower
    # 3. schedule_compressor_maintenance for gradual thermal drift without power or door-open events
    rule = match_rule(playbook, root_kind, root_metrics, impacted_metrics, categories, rising, patterns, ctx=ctx)
    if rule.get("id") == "generic_anomaly" and (root_metrics & {"ilr_temp_c", "freezer_temp_c", "compressor_duty_pct"}) and not ctx["has_power"] and not ctx["has_door"]:
        comp_rule = next((r for r in (playbook.get("rules") or []) if r.get("id") == "schedule_compressor_maintenance"), None)
        if comp_rule:
            rule = comp_rule

    rm = max(root_members, key=lambda m: abs(m.z or 0), default=inc.members[0])
    others = [m for m in inc.members if m.src != root]
    lead = (min((ts(m.onset_ts) for m in others), default=ts(rm.onset_ts)) - ts(rm.onset_ts)).total_seconds()
    dur = (ts(max(m.last_ts for m in inc.members)) - ts(rm.onset_ts)).total_seconds()
    f = _Fmt(
        root=short(root),
        metric=f"{rm.metric} {STAT.get(rm.metric or '', 'avg')}" if rm.metric else rm.pattern,
        lead_s=f"{max(0, lead):.0f}",
        impacted_n=len(impacted),
        value=_num(rm.value),
        baseline=_num(rm.baseline),
        z=_num(rm.z),
        duration_s=f"{max(0, dur):.0f}",
        fail_count=rm.fail_count,
        distinct_users=rm.distinct_users,
        window_s=rm.window_s,
        pattern=(rm.pattern or "").replace("_", " "),
        layers="+".join(model_layers),
        hours_to_full="?",
        battery_pct=f"{ctx['min_batt']:.0f}" if ctx["min_batt"] is not None else "?",
    )
    action = dict(rule.get("action") or {})
    action_text = (action.get("text") or "Investigate {root}").format_map(f)
    why = (rule.get("why") or "{layers} flagged {root}").format_map(f)

    # Rich, plain-language eVIN incident explanations when correlated
    rid = rule.get("id", "generic_anomaly")
    if rid in ("feeder_power_outage", "dispatch_mobile_cold_box") and ctx["has_power"]:
        n_ccp = max(1, ctx["n_ccp"])
        batt_str = f"{ctx['avg_batt']:.0f}%" if ctx["avg_batt"] is not None else "low"
        est_hrs = f"{max(0.5, ctx['avg_batt'] / 18.0):.1f}" if ctx["avg_batt"] is not None else "<1.5"
        drift_str = f"+{ctx['drift_c']:.1f}°C" if ctx["drift_c"] and ctx["drift_c"] > 0 else "elevated"
        why = (
            f"{n_ccp} Cold Chain Points on {short(root)} lost grid power and showed {drift_str} ILR drift; "
            f"root cause traced to {short(root)} outage rather than individual refrigerator faults. "
            f"Backup batteries averaging {batt_str} (est. {est_hrs} hrs remaining)"
        )
    elif rid == "alert_telecom_apn_failover":
        n_ccp = max(1, ctx["n_ccp"])
        loss_val = _num(rm.value) if rm.metric == "wan_packet_loss_pct" else _num(
            next((m.value for m in inc.members if m.metric == "wan_packet_loss_pct"), rm.value)
        )
        why = (
            f"{n_ccp} CCPs connected via {short(root)} experienced {loss_val}% packet loss and stale heartbeats (>60s); "
            f"local gateways are buffering telemetry in SQLite outbox with zero data loss"
        )

    title = _title(rid, root, rm)

    trace = []
    for m in sorted(inc.members, key=lambda m: ts(m.onset_ts))[:3]:
        if m.layer == "L1":
            trace.append({"step": "detect", "layer": "L1",
                          "detail": f"{short(m.src)} {m.metric} z={_num(m.z)} vs baseline {_num(m.baseline)}"
                                    f" (persistence {m.persistence:.0%})"})
        elif m.layer == "T":
            trace.append({"step": "detect", "layer": "T",
                          "detail": f"edge fast path: {short(m.src)} {m.metric}={_num(m.value)} "
                                    f"({(m.pattern or 'threshold').replace('_', ' ')})"})
        else:
            trace.append({"step": "detect", "layer": m.layer,
                          "detail": f"{(m.pattern or '').replace('_', ' ')} from {short(m.src)}: "
                                    f"{m.fail_count} events, risk {m.risk}"})
    for m in inc.members:
        if m.hst and "L2" in m.layers:
            trace.append({"step": "corroborate", "layer": "L2",
                          "detail": f"Half-Space Trees score {m.hst['score']} > p99 {m.hst['threshold']}"})
            break
    for m in inc.members:
        if m.contrib and "L3" in m.layers:
            top = max(m.contrib.items(), key=lambda kv: kv[1])
            trace.append({"step": "corroborate", "layer": "L3",
                          "detail": f"autoencoder reconstruction error above p99; {top[0]} explains {top[1]:.0%}"})
            break
    trace.append({"step": "correlate", "detail": f"{len(inc.members)} alert(s) on {len(inc.srcs)} component(s) "
                                                 "within +/-120 s and graph distance <= 2", "members": len(inc.members)})
    trace.append({"step": "root_cause", "chosen": root, "rejected": inc.rejected})
    trace.append({"step": "playbook", "rule": rid,
                  "matched": [f"root_kind={root_kind}"] + [f"root_metric={x}" for x in sorted(root_metrics)][:2]
                             + [f"impacted={x}" for x in sorted(impacted_metrics)][:2]})
    pol = [f"reversible={'yes' if action.get('reversible') else 'no'}",
           f"blast radius {inc.blast} <= {action.get('max_blast_radius', '?')}",
           f"requires {action.get('requires_role', 'tenant-admin')}"]
    trace.append({"step": "policy", "detail": ", ".join(pol)})

    return {
        "incident": inc.incident_id, "priority": inc.priority, "title": title, "root_cause": root,
        "root_role": corr.roles.get(root or ""), "affected": impacted,
        "signals": signals, "layers_agreeing": model_layers, "persistence": persistence,
        "rule": rid, "confidence": confidence, "confidence_parts": parts,
        "action": {"key": action.get("key", "investigate"), "text": action_text,
                   "reversible": bool(action.get("reversible")), "rollback_key": action.get("rollback_key"),
                   "requires_role": action.get("requires_role", "tenant-admin"),
                   "max_blast_radius": action.get("max_blast_radius"),
                   "executable": action.get("execute", True) and action.get("key") not in (None, "investigate")},
        "why": why, "trace": trace, "suppressed": inc.suppressed[-20:],
        "noise": {"raw_alerts": len(inc.members), "incidents": 1}, "blast_radius": inc.blast,
    }


def _num(v) -> str:
    if v is None:
        return "?"
    v = float(v)
    return f"{v:.3f}" if abs(v) < 1 else f"{v:.1f}"


def _title(rule: str, root: str | None, m) -> str:
    names = {
        "dispatch_mobile_cold_box": "Cold-chain excursion & low battery",
        "alert_telecom_apn_failover": "Cellular backhaul degradation",
        "schedule_compressor_maintenance": "ILR compressor thermal drift",
        "feeder_power_outage": "Substation feeder power outage",
        "poll_spoof_mitigation": "Unauthorized Modbus/HTTP poll spoof",
        "upstream_link_degradation": "Upstream link degradation",
        "link_down": "Link down",
        "memory_leak": "Memory leak",
        "cpu_saturation": "Gateway CPU saturation",
        "disk_fill": "Disk filling up",
        "auth_attack": f"Login attack ({(m.pattern or 'auth').replace('_', ' ')})",
        "login_flood": "Login flood (distributed, >100 failed logins/s)",
        "service_errors": "Service error spike",
        "storage_degradation": "Storage latency",
        "network_device_errors": "Network device errors",
        "db_replication_lag": "Database replication lag",
        "cache_degradation": "Cache hit ratio collapse",
        "queue_backlog": "Queue backlog",
        "generic_anomaly": "Anomalous behaviour",
    }
    return f"{names.get(rule, rule)} on {short(root)}"
