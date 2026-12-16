/* Deterministic simulated tenant for VITE_MOCK=1 / "demo data" mode.
 *
 * Every value is a pure function of (source, metric, time) plus a fault schedule, so history is
 * available for any range without storing it, and the picture matches what the real backend
 * produces: pseudonymous codes only, health from the same thresholds, incidents with evidence.
 */
import type {
  Investigation,
  Collector, EventRow, Evidence, Finding, HealthState, IncidentDetail, IncidentRow, Kind, MetricQuery,
  Overview, OverviewSeries, Remediation, Slo, Source, Topology,
} from "@/lib/types";

// ------------------------------------------------------------------ helpers
function fnv(s: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}
const code = (prefix: string, name: string) =>
  `${prefix}:${(fnv(name + "#a").toString(16).padStart(8, "0") + fnv(name + "#b").toString(16).padStart(8, "0")).slice(0, 12)}`;
function rnd(seed: number): number {
  // mulberry32 single step
  let t = (seed + 0x6d2b79f5) | 0;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
}
const gauss = (seed: number) => {
  const u = Math.max(1e-9, rnd(seed));
  const v = rnd(seed ^ 0x9e3779b9);
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(2 * Math.PI * v);
};
const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
const iso = (ms: number) => new Date(ms).toISOString();
const WIN = 5000;
const winOf = (ms: number) => Math.floor(ms / WIN) * WIN;

// ------------------------------------------------------------------ the site
interface Node {
  name: string;
  src: string;
  kind: Kind;
  role: string;
  collector: string;
}
const COLLECTORS = [
  { id: "col-ac01", label: "Pune District Store (eVIN)" },
  { id: "col-ac02", label: "Block-C PHC Cluster" },
];
const defs: [string, Kind, string, string][] = [];
const add = (names: string[], kind: Kind, role: string, col: string) => names.forEach((n) => defs.push([n, kind, role, col]));
add(["district_store_01"], "host", "district_store", "col-ac01");
add(["ccp_phc_01", "ccp_phc_02", "ccp_phc_03"], "host", "ccp", "col-ac01");
add(["ccp_phc_04", "ccp_phc_05", "ccp_phc_06"], "host", "ccp", "col-ac02");
add(["gateway_01"], "host", "gateway", "col-ac02");
add(["substation_feeder_b"], "device", "feeder", "col-ac01");
add(["ilr_unit_01", "ilr_unit_02"], "device", "ilr", "col-ac01");
add(["freezer_unit_01"], "device", "freezer", "col-ac01");
add(["inverter_01"], "device", "inverter", "col-ac01");
add(["cell_tower_block_c"], "link", "cell_tower", "col-ac02");
add(["evin-sync", "logger-gw"], "svc", "api", "col-ac01");

const prefixOf: Record<Kind, string> = { host: "h", svc: "svc", link: "link", device: "dev", ip: "ip", user: "u", other: "h" };
export const NODES: Node[] = defs.map(([name, kind, role, collector]) => ({
  name, kind, role, collector, src: code(prefixOf[kind], name),
}));
const byName = Object.fromEntries(NODES.map((n) => [n.name, n]));
const S = (name: string) => byName[name].src;

const EDGES: [string, string, string][] = [
  ["ccp_phc_01", "substation_feeder_b", "powered_by"],
  ["ccp_phc_02", "substation_feeder_b", "powered_by"],
  ["ccp_phc_03", "substation_feeder_b", "powered_by"],
  ["district_store_01", "substation_feeder_b", "powered_by"],
  ["inverter_01", "substation_feeder_b", "powered_by"],
  ["ilr_unit_01", "district_store_01", "runs_on"],
  ["ilr_unit_01", "inverter_01", "powered_by"],
  ["freezer_unit_01", "district_store_01", "runs_on"],
  ["ccp_phc_04", "cell_tower_block_c", "routes_via"],
  ["ccp_phc_05", "cell_tower_block_c", "routes_via"],
  ["ccp_phc_06", "cell_tower_block_c", "routes_via"],
  ["gateway_01", "cell_tower_block_c", "routes_via"],
  ["evin-sync", "gateway_01", "runs_on"],
  ["logger-gw", "gateway_01", "runs_on"],
];

export const METRICS: Record<Kind, string[]> = {
  host: ["ilr_temp_c", "grid_power_up", "inverter_battery_pct", "wan_packet_loss_pct"],
  svc: ["error_rate", "rtt", "up"],
  link: ["wan_packet_loss_pct", "wan_latency_ms", "modem_rssi_dbm"],
  device: ["ilr_temp_c", "compressor_duty_pct", "inverter_battery_pct"],
  ip: [], user: [], other: [],
};
const UNIT: Record<string, string> = {
  ilr_temp_c: "°C", compressor_duty_pct: "%", grid_power_up: "ratio", inverter_battery_pct: "%",
  wan_packet_loss_pct: "%", wan_latency_ms: "ms", modem_rssi_dbm: "dBm",
  cpu: "%", mem: "%", disk: "%", rtt: "ms", loss: "%", jitter: "ms", error_rate: "ratio", up: "ratio",
};

export const THRESHOLDS: Record<string, { stat: string; excellent: number; good: number; fair: number; min_excellent?: number; min_good?: number; min_fair?: number; lower_is_worse?: boolean; unit?: string }> = {
  ilr_temp_c: { stat: "max", min_excellent: 2.5, min_good: 2.2, min_fair: 2.0, excellent: 6.5, good: 7.5, fair: 8.0, unit: "°C" },
  compressor_duty_pct: { stat: "avg", excellent: 55, good: 75, fair: 90, unit: "%" },
  grid_power_up: { stat: "min", excellent: 1.0, good: 0.99, fair: 0.5, lower_is_worse: true },
  inverter_battery_pct: { stat: "min", excellent: 80, good: 50, fair: 20, lower_is_worse: true, unit: "%" },
  wan_packet_loss_pct: { stat: "avg", excellent: 1.0, good: 5.0, fair: 30.0, unit: "%" },
  wan_latency_ms: { stat: "p95", excellent: 120, good: 300, fair: 800, unit: "ms" },
  modem_rssi_dbm: { stat: "avg", excellent: -75, good: -90, fair: -102, lower_is_worse: true, unit: "dBm" },
  rtt: { stat: "p95", excellent: 50, good: 100, fair: 200, unit: "ms" },
  loss: { stat: "avg", excellent: 0.5, good: 1, fair: 3, unit: "%" },
  up: { stat: "min", excellent: 1.0, good: 0.99, fair: 0.95, lower_is_worse: true },
  error_rate: { stat: "avg", excellent: 0.01, good: 0.02, fair: 0.05 },
};

export function classify(metric: string, v: number): HealthState {
  const t = THRESHOLDS[metric];
  if (!t) return "excellent";
  if (t.min_fair !== undefined && t.min_good !== undefined && t.min_excellent !== undefined) {
    if (v < t.min_fair || v > t.fair) return "poor";
    if (v < t.min_good || v > t.good) return "fair";
    if (v < t.min_excellent || v > t.excellent) return "good";
    return "excellent";
  }
  if (t.lower_is_worse) return v >= t.excellent ? "excellent" : v >= t.good ? "good" : v >= t.fair ? "fair" : "poor";
  return v < t.excellent ? "excellent" : v < t.good ? "good" : v < t.fair ? "fair" : "poor";
}

// ------------------------------------------------------------------ faults
type FaultKind = "feeder_power_drop" | "cellular_blackout" | "compressor_drift" | "poll_spoof" | "latency_ramp" | "memory_leak" | "login_spray" | "cpu_spike" | "packet_loss" | "service_errors";
interface Fault {
  key: string;
  kind: FaultKind;
  target: string; // node name
  start: number;
  end: number;
  incident: string;
}
const PERIOD = 420_000;
const SCHEDULE: { kind: FaultKind; target: string; at: number; dur: number }[] = [
  { kind: "feeder_power_drop", target: "substation_feeder_b", at: 0, dur: 170_000 },
  { kind: "cellular_blackout", target: "cell_tower_block_c", at: 190_000, dur: 140_000 },
  { kind: "compressor_drift", target: "ilr_unit_01", at: 345_000, dur: 45_000 },
];
const ANCHOR = winOf(Date.now()) - 95_000; // page load lands ~95 s into a link degradation
const injected: Fault[] = [];
const endedEarly = new Map<string, number>();

function faultsAt(ms: number): Fault[] {
  const out: Fault[] = [];
  const cycle = Math.floor((ms - ANCHOR) / PERIOD);
  for (const c of [cycle - 1, cycle]) {
    SCHEDULE.forEach((f, i) => {
      const start = ANCHOR + c * PERIOD + f.at;
      const key = `${f.kind}-${c}`;
      const end = Math.min(start + f.dur, endedEarly.get(key) ?? Infinity);
      if (ms >= start && ms < end + 60_000) out.push({ key, kind: f.kind, target: f.target, start, end, incident: incId(c, i) });
    });
  }
  for (const f of injected) {
    const end = Math.min(f.end, endedEarly.get(f.key) ?? Infinity);
    if (ms >= f.start && ms < end + 60_000) out.push({ ...f, end });
  }
  return out;
}
const incId = (cycle: number, i: number) => `inc-${String(41 + (cycle + 3) * 3 + i).padStart(4, "0")}`;
const active = (f: Fault, ms: number) => ms >= f.start && ms < f.end;
const prog = (f: Fault, ms: number) => clamp((ms - f.start) / (f.end - f.start), 0, 1);

// ------------------------------------------------------------------ values
const BASE: Record<string, (n: Node, seed: number) => number> = {
  ilr_temp_c: (_n, s) => 4.2 + (s % 5) * 0.15,
  compressor_duty_pct: (_n, s) => 34 + (s % 6) * 2,
  grid_power_up: () => 1.0,
  inverter_battery_pct: (_n, s) => 92 + (s % 6),
  wan_packet_loss_pct: () => 0.18,
  wan_latency_ms: () => 46,
  modem_rssi_dbm: (_n, s) => -74 - (s % 8),
  cpu: (n, s) => ({ district_store: 32, ccp: 24, gateway: 28 }[n.role] ?? 26) + (s % 7) * 2,
  mem: (_n, s) => 44 + (s % 5) * 2,
  disk: (_n, s) => 38 + (s % 9) * 2,
  rtt: () => 38,
  loss: () => 0.12,
  jitter: () => 3.5,
  error_rate: () => 0.002,
  up: () => 1,
};

export function value(n: Node, metric: string, ms: number): number {
  const w = winOf(ms);
  const s = fnv(n.name + metric);
  const idx = w / WIN;
  const diurnal = Math.sin(((w / 1000) % 1800) / 1800 * Math.PI * 2 + (s % 10));
  const noise = gauss(s ^ idx);
  let v = BASE[metric]?.(n, s) ?? 0;
  switch (metric) {
    case "ilr_temp_c": v += diurnal * 0.25 + noise * 0.08; break;
    case "compressor_duty_pct": v += diurnal * 6 + noise * 2.0; break;
    case "inverter_battery_pct": v += noise * 0.2; break;
    case "wan_packet_loss_pct": v = Math.abs(v + noise * 0.08); break;
    case "wan_latency_ms": v = Math.max(15, v * (1 + diurnal * 0.1 + noise * 0.06)); break;
    case "modem_rssi_dbm": v += noise * 1.1; break;
    case "cpu": v += diurnal * 6 + noise * 3.2; break;
    case "mem": v += diurnal * 1.5 + noise * 0.8; break;
    case "disk": v += ((w - ANCHOR) / 3_600_000) * 0.05 + noise * 0.05; break;
    case "rtt": v *= 1 + diurnal * 0.05 + noise * 0.06; break;
    case "loss": v = Math.abs(v + noise * 0.06); break;
    case "jitter": v = Math.abs(v + noise * 0.6); break;
    case "error_rate": v = Math.abs(v * (1 + noise * 0.25)); break;
    case "up": v = 1; break;
  }
  for (const f of faultsAt(w)) {
    if (!active(f, w)) continue;
    const p = prog(f, w);
    const t = (w - f.start) / 1000;
    const isFeederNode = ["substation_feeder_b", "ccp_phc_01", "ccp_phc_02", "ccp_phc_03", "district_store_01", "inverter_01", "ilr_unit_01"].includes(n.name);
    const isTowerNode = ["cell_tower_block_c", "ccp_phc_04", "ccp_phc_05", "ccp_phc_06", "gateway_01"].includes(n.name);
    if (f.kind === "feeder_power_drop" && isFeederNode) {
      if (metric === "grid_power_up") v = 0.0;
      if (metric === "inverter_battery_pct") v = clamp(94 - p * 78, 12, 98);
      if (metric === "ilr_temp_c") v += p * 3.6;
    } else if (f.kind === "cellular_blackout" && isTowerNode) {
      if (metric === "wan_packet_loss_pct") v = 42.0 + Math.abs(noise) * 8;
      if (metric === "wan_latency_ms") v = 890 + Math.abs(noise) * 120;
      if (metric === "modem_rssi_dbm") v = -106 + noise * 2;
    } else if (f.kind === "compressor_drift" && (n.name === f.target || n.name === "district_store_01")) {
      if (metric === "ilr_temp_c") v += p * 2.9;
      if (metric === "compressor_duty_pct") v += p * 48;
    } else if (f.kind === "latency_ramp" && n.name === f.target && metric === "rtt") {
      v += Math.min(190, t * 1.45);
    } else if (f.kind === "cpu_spike" && n.name === f.target && metric === "cpu") {
      v += 52 * Math.min(1, t / 10);
    }
  }
  if (metric === "compressor_duty_pct" || metric === "inverter_battery_pct" || metric === "wan_packet_loss_pct" || metric === "cpu" || metric === "mem" || metric === "disk") {
    v = clamp(v, 0, 100);
  }
  if (metric === "error_rate") v = clamp(v, 0, 1);
  return Math.round(v * 1000) / 1000;
}

const STAT_NOISE: Record<string, number> = { cpu: 1.18, rtt: 1.22 };
function stat(metric: string, v: number, which: string): number {
  if (which === "p95" || which === "max") return Math.round(v * (STAT_NOISE[metric] ?? 1) * 100) / 100;
  if (which === "min" && metric === "up") return v;
  return v;
}

function hoursToFull(n: Node, ms: number): number | null {
  if (n.kind !== "host") return null;
  const now = value(n, "disk", ms);
  const before = value(n, "disk", ms - 600_000);
  const rate = (now - before) / (600 / 3600);
  if (rate <= 0.01) return null;
  return Math.round(((100 - now) / rate) * 10) / 10;
}

// ------------------------------------------------------------------ health
export function sourceAt(n: Node, ms: number): Source {
  const signals: Source["signals"] = {};
  let worst: HealthState = "excellent";
  let reason = "all signals within thresholds";
  const rank: Record<HealthState, number> = { excellent: 0, good: 1, fair: 2, poor: 3 };
  for (const m of METRICS[n.kind]) {
    const th = THRESHOLDS[m];
    const v = stat(m, value(n, m, ms), th.stat);
    const st = classify(m, v);
    const unit = th.unit ?? "";
    const disp = m === "error_rate" ? v.toFixed(3) : `${v.toFixed(v >= 100 ? 0 : 1)}${unit}`;
    const r = `${m} ${th.stat} ${disp} (${st})`;
    signals[m] = { state: st, value: v, stat: th.stat, reason: r, ts: iso(winOf(ms)) };
    if (rank[st] > rank[worst]) {
      worst = st;
      reason = r;
    }
  }
  const h = hoursToFull(n, ms);
  if (h !== null && h < 24) {
    signals.disk_hours_to_full = { state: "poor", value: h, stat: "forecast", reason: `disk full in ${h.toFixed(1)}h < 24h (poor)` };
    if (rank.poor > rank[worst]) {
      worst = "poor";
      reason = signals.disk_hours_to_full.reason;
    }
  }
  const inc = openIncidentsAt(ms).find((i) => i.root === n.name || i.affected.includes(n.name));
  if (inc && rank[worst] < rank.fair) {
    worst = "fair";
    reason = `open incident ${inc.id} (${reason})`;
  }
  return {
    src: n.src, kind: n.kind, role: n.kind === "host" ? n.role : n.name, collector_id: n.collector, state: worst,
    stale: false, reason, signals, since: iso(winOf(ms) - 60_000), last_data_ts: iso(winOf(ms)),
  };
}

// ------------------------------------------------------------------ incidents
interface Inc {
  id: string;
  fault: Fault;
  root: string;
  affected: string[];
  opened: number;
  resolved: number | null;
}
function incidentFor(f: Fault): Inc {
  const delay = f.kind === "poll_spoof" || f.kind === "login_spray" ? 8_000 : 25_000;
  const affected =
    f.kind === "feeder_power_drop"
      ? ["ccp_phc_01", "ccp_phc_02", "ccp_phc_03", "district_store_01"]
      : f.kind === "cellular_blackout"
        ? ["ccp_phc_04", "ccp_phc_05", "ccp_phc_06", "gateway_01"]
        : f.kind === "compressor_drift"
          ? ["district_store_01"]
          : [];
  const root = f.kind === "login_spray" ? "evin-sync" : f.target;
  const quiet = 35_000;
  return { id: f.incident, fault: f, root, affected, opened: f.start + delay, resolved: f.end < Infinity ? f.end + quiet : null };
}
function incidentsUntil(ms: number): Inc[] {
  const seen = new Map<string, Inc>();
  for (let t = ms - 2 * PERIOD; t <= ms; t += 5_000) {
    for (const f of faultsAt(t)) {
      const inc = incidentFor(f);
      if (inc.opened <= ms) seen.set(inc.id, inc);
    }
  }
  return [...seen.values()].sort((a, b) => b.opened - a.opened);
}
function openIncidentsAt(ms: number): Inc[] {
  return incidentsUntil(ms).filter((i) => i.opened <= ms && (i.resolved === null || i.resolved > ms));
}

const remediations = new Map<string, Remediation[]>();
const auditTrail: { actor: string; role: string; action: string; target: string | null; detail: Record<string, unknown>; at: string }[] = [];
const acked = new Set<string>();

function evidenceFor(inc: Inc, ms: number): Evidence {
  const f = inc.fault;
  const short = (s: string) => `${s.split(":")[0]}·${s.split(":")[1].slice(0, 4)}`;
  if (f.kind === "feeder_power_drop") {
    const ilr = value(byName["district_store_01"], "ilr_temp_c", Math.min(ms, f.end - 1));
    const batt = value(byName["substation_feeder_b"], "inverter_battery_pct", Math.min(ms, f.end - 1));
    const sig = [
      { src: S("substation_feeder_b"), metric: "grid_power_up", stat: "min", value: 0, baseline: 1.0, z: -8.1, layer: "L1", onset_ts: iso(f.start + 5_000), weight: 0.45 },
      { src: S("district_store_01"), metric: "ilr_temp_c", stat: "max", value: ilr, baseline: 4.3, z: 5.4, layer: "L1", onset_ts: iso(f.start + 35_000), weight: 0.32 },
      { src: S("substation_feeder_b"), metric: "inverter_battery_pct", stat: "min", value: batt, baseline: 94, z: -4.2, layer: "L1", onset_ts: iso(f.start + 25_000), weight: 0.23 },
    ];
    return {
      incident: inc.id, priority: "P1", title: `Substation feeder power outage on ${short(S("substation_feeder_b"))}`, root_cause: S("substation_feeder_b"),
      root_role: "feeder", affected: inc.affected.map(S), signals: sig, layers_agreeing: ["L1", "L2", "L3"], persistence: 1,
      rule: "dispatch_mobile_cold_box", confidence: 0.93, confidence_parts: { magnitude: 0.48, agreement: 0.3, persistence: 0.2 },
      action: { key: "dispatch_mobile_cold_box", text: `Dispatch insulated mobile cold box to ${short(S("substation_feeder_b"))} CCPs and transfer vaccine stock`, reversible: true, rollback_key: "recall_mobile_cold_box", requires_role: "tenant-admin", max_blast_radius: 12, executable: true },
      why: "4 Cold Chain Points on Feeder B lost grid power and showed +1.8°C ILR drift; root cause traced to Substation Feeder B outage rather than individual refrigerator faults. Backup batteries averaging 64% (est. 3.5 hrs remaining)",
      trace: [
        { step: "detect", layer: "L1", detail: `${short(S("substation_feeder_b"))} grid_power_up z=-8.1 vs baseline 1.0 (persistence 100%)` },
        { step: "detect", layer: "L1", detail: `${short(S("district_store_01"))} ilr_temp_c=${ilr.toFixed(1)}°C vs baseline 4.3°C` },
        { step: "corroborate", layer: "L2", detail: "Half-Space Trees score 0.95 > p99 0.81" },
        { step: "corroborate", layer: "L3", detail: "autoencoder reconstruction error above p99; grid_power_up explains 74%" },
        { step: "correlate", detail: "5 alert(s) on 5 component(s) within +/-120 s and graph distance <= 2", members: 5 },
        { step: "root_cause", chosen: S("substation_feeder_b"), rejected: [{ src: S("ccp_phc_01"), why: `powered_by ${S("substation_feeder_b")}; onset +20 s` }, { src: S("district_store_01"), why: `powered_by ${S("substation_feeder_b")}; onset +30 s` }] },
        { step: "playbook", rule: "dispatch_mobile_cold_box", matched: ["root_kind=device", "root_metric=grid_power_up", "impacted=ilr_temp_c"] },
        { step: "policy", detail: "reversible=yes, blast radius 5 <= 12, requires tenant-admin" },
      ],
      suppressed: [
        { src: S("ccp_phc_01"), metric: "ilr_temp_c", reason: `absorbed into ${inc.id}` },
        { src: S("ccp_phc_02"), metric: "ilr_temp_c", reason: `absorbed into ${inc.id}` },
        { src: S("ccp_phc_03"), metric: "grid_power_up", reason: `absorbed into ${inc.id}` },
      ],
      noise: { raw_alerts: 9, incidents: 1 }, blast_radius: 5,
    };
  }
  if (f.kind === "cellular_blackout") {
    return {
      incident: inc.id, priority: "P2", title: `Cellular backhaul degradation on ${short(S("cell_tower_block_c"))}`, root_cause: S("cell_tower_block_c"), root_role: "cell_tower",
      affected: inc.affected.map(S), layers_agreeing: ["L1", "L2"], persistence: 1, rule: "alert_telecom_apn_failover", confidence: 0.84,
      confidence_parts: { magnitude: 0.44, agreement: 0.2, persistence: 0.2 },
      signals: [
        { src: S("cell_tower_block_c"), metric: "wan_packet_loss_pct", stat: "avg", value: 42.0, baseline: 0.2, z: 7.2, layer: "L1", onset_ts: iso(f.start + 10_000), weight: 0.65 },
        { src: S("ccp_phc_04"), metric: "wan_latency_ms", stat: "p95", value: 890, baseline: 46, z: 4.5, layer: "L1", onset_ts: iso(f.start + 20_000), weight: 0.35 },
      ],
      action: { key: "alert_telecom_apn_failover", text: `Trigger secondary SIM/APN failover across CCPs on ${short(S("cell_tower_block_c"))}`, reversible: true, rollback_key: "failback_primary_apn", requires_role: "tenant-admin", max_blast_radius: 12, executable: true },
      why: `4 CCPs connected via ${short(S("cell_tower_block_c"))} experienced 42.0% packet loss and stale heartbeats (>60s); local gateways are buffering telemetry in SQLite outbox with zero data loss`,
      trace: [
        { step: "detect", layer: "L1", detail: `${short(S("cell_tower_block_c"))} wan_packet_loss_pct z=7.2 vs baseline 0.2%` },
        { step: "corroborate", layer: "L2", detail: "Half-Space Trees score 0.89 > p99 0.80" },
        { step: "correlate", detail: "4 alert(s) on 4 CCPs within +/-120 s and graph distance <= 2", members: 4 },
        { step: "root_cause", chosen: S("cell_tower_block_c"), rejected: [{ src: S("ccp_phc_04"), why: `routes_via ${S("cell_tower_block_c")}; onset +10 s` }] },
        { step: "playbook", rule: "alert_telecom_apn_failover", matched: ["root_kind=link", "root_metric=wan_packet_loss_pct"] },
        { step: "policy", detail: "reversible=yes, blast radius 4 <= 12, requires tenant-admin" },
      ],
      suppressed: [{ src: S("ccp_phc_05"), metric: "wan_packet_loss_pct", reason: `absorbed into ${inc.id}` }], noise: { raw_alerts: 6, incidents: 1 }, blast_radius: 4,
    };
  }
  return {
    incident: inc.id, priority: "P2", title: `ILR compressor thermal drift on ${short(S("ilr_unit_01"))}`, root_cause: S("ilr_unit_01"), root_role: "ilr",
    affected: [S("district_store_01")], layers_agreeing: ["L1", "L2", "L3"], persistence: 1, rule: "schedule_compressor_maintenance", confidence: 0.88,
    confidence_parts: { magnitude: 0.38, agreement: 0.3, persistence: 0.2 },
    signals: [
      { src: S("ilr_unit_01"), metric: "ilr_temp_c", stat: "max", value: 7.4, baseline: 4.3, z: 5.8, layer: "L1", onset_ts: iso(f.start + 10_000), weight: 0.62 },
      { src: S("ilr_unit_01"), metric: "compressor_duty_pct", stat: "avg", value: 84.0, baseline: 36.0, z: 4.9, layer: "L1", onset_ts: iso(f.start + 10_000), weight: 0.38 },
    ],
    action: { key: "schedule_compressor_maintenance", text: `Schedule cold-chain technician inspection for ${short(S("ilr_unit_01"))} compressor/thermostat`, reversible: true, rollback_key: "cancel_compressor_maintenance", requires_role: "tenant-admin", max_blast_radius: 6, executable: true },
    why: `Gradual thermal drift on ${short(S("ilr_unit_01"))} (ilr_temp_c=7.4°C vs baseline 4.3°C, z=5.8) with compressor_duty_pct=84.0% and no power or door-open event`,
    trace: [
      { step: "detect", layer: "L1", detail: `${short(S("ilr_unit_01"))} ilr_temp_c z=5.8 vs baseline 4.3°C` },
      { step: "corroborate", layer: "L3", detail: "autoencoder reconstruction error above p99; compressor_duty_pct explains 64%" },
      { step: "correlate", detail: "2 alert(s) on 2 component(s)", members: 2 },
      { step: "root_cause", chosen: S("ilr_unit_01"), rejected: [] },
      { step: "playbook", rule: "schedule_compressor_maintenance", matched: ["root_kind=device", "root_metric=ilr_temp_c", "pattern=thermal_drift"] },
      { step: "policy", detail: "reversible=yes, blast radius 2 <= 6, requires tenant-admin" },
    ],
    suppressed: [], noise: { raw_alerts: 3, incidents: 1 }, blast_radius: 2,
  };
}

function incidentRow(inc: Inc, ms: number): IncidentRow & { evidence: Evidence } {
  const ev = evidenceFor(inc, ms);
  const open = inc.resolved === null || inc.resolved > ms;
  return {
    incident_id: inc.id, status: !open ? "resolved" : acked.has(inc.id) ? "acknowledged" : "open",
    priority: ev.priority as IncidentRow["priority"], severity: ev.priority === "P1" ? "critical" : ev.priority === "P2" ? "high" : "medium",
    title: ev.title, root_cause_src: ev.root_cause, affected: ev.affected, alert_count: ev.noise.raw_alerts,
    breach_ts: iso(inc.fault.start + 10_000), opened_ts: iso(inc.opened), alert_ts: iso(inc.opened + 900),
    resolved_ts: open ? null : iso(inc.resolved!), confidence: ev.confidence, rule: ev.rule, evidence: ev,
  };
}

// ------------------------------------------------------------------ events / security / privacy
const TEMPLATES = [
  { t: "Modbus poll ok on <dev:code> operator_id=<op:code> in <num>ms", level: "info", cat: "coldchain", w: 40 },
  { t: "POST /api/evin/telemetry <num> <num>ms", level: "info", cat: "network", w: 22 },
  { t: "beneficiary=<secret:patient_pii> abha=<secret:abha_id> phone=<person>", level: "error", cat: "coldchain", w: 2 },
  { t: "dial error apn_pass=<secret:sim_apn_cred> logger_id=<dev:code>", level: "warning", cat: "network", w: 3 },
  { t: "Unauthorized Modbus/HTTP poll coil_read=<num> from <ip:code>", level: "warning", cat: "security", w: 2 },
  { t: "door sensor pulse on <h:code> took <num>s for operator=<op:code>", level: "info", cat: "coldchain", w: 4 },
  { t: "inverter voltage sag detected on <h:code>", level: "error", cat: "power", w: 1 },
];
const RULES = ["patient_pii", "sim_apn_cred", "abha_id", "person_name", "ipv4", "aws_access_key", "password_kv", "high_entropy"];
const RULE_W = [22, 18, 12, 18, 14, 5, 6, 5];

function levelBoost(ms: number): number {
  return faultsAt(ms).some((f) => active(f, ms) && f.kind === "latency_ramp" && ms - f.start > 65_000) ? 4 : 1;
}

function eventsAt(ms: number): EventRow[] {
  const w = winOf(ms);
  const out: EventRow[] = [];
  TEMPLATES.forEach((tp, i) => {
    let c = Math.round(tp.w * (0.6 + rnd(w / WIN + i * 977) * 0.8));
    if (tp.level === "error") c *= levelBoost(w);
    if (tp.cat === "auth" && tp.level === "warning" && faultsAt(w).some((f) => f.kind === "login_spray" && active(f, w))) c += 40;
    if (c <= 0) return;
    const red = (tp.t.match(/<(u|ip|h|svc|dev|op|secret|person)/g) || []).length * c;
    out.push({
      src: tp.cat === "coldchain" ? S("district_store_01") : tp.cat === "power" ? S("substation_feeder_b") : S("gateway_01"),
      template_id: (fnv(tp.t) >>> 0).toString(16).slice(0, 8), event_ts: iso(w), category: tp.cat, level: tp.level,
      template: tp.t, count: c, redacted: red, payload_id: uuidish(w + i), collector_id: "col-ac01",
    });
  });
  return out;
}
function uuidish(n: number): string {
  const h = (k: number) => (fnv(String(n) + k) >>> 0).toString(16).padStart(8, "0");
  return `0193${h(1).slice(0, 4)}-${h(2).slice(0, 4)}-7${h(3).slice(0, 3)}-8${h(4).slice(0, 3)}-${h(5)}${h(6).slice(0, 4)}`;
}

function findingsBetween(t0: number, t1: number): Finding[] {
  const out: Finding[] = [];
  for (let w = winOf(t0); w <= t1; w += WIN) {
    const r = rnd(w / WIN + 31337);
    const spray = faultsAt(w).find((f) => f.kind === "login_spray" && active(f, w));
    const add = (pattern: string, severity: Finding["severity"], risk: number, ipn: string, extra: Partial<Finding> = {}) =>
      out.push({
        finding_id: uuidish(w + pattern.length), event_ts: iso(w), breach_ts: iso(w - 3000), src: code("ip", ipn), category: "auth",
        pattern, severity, risk, layer: "L0", fail_count: 8 + Math.round(r * 30), distinct_users: pattern === "spray" ? 14 + Math.round(r * 12) : 1,
        window_s: 60, payload_id: uuidish(w), ...extra,
      });
    if (spray && (w / WIN) % 2 === 0) add("poll_spoof", "critical", 0.94, "203.0.113.77", { category: "security" });
    if (r > 0.9) add("poll_spoof", "high", 0.78, "198.51.100." + Math.floor(r * 200), { category: "security" });
    else if (r > 0.82) add("brute_force", "medium", 0.52, "192.0.2." + Math.floor(r * 90));
    else if (r < 0.025) add("thermal_excursion", "critical", 0.93, "198.51.100.23", { category: "thermal", src: S("ilr_unit_01"), metric: "ilr_temp_c", value: 8.4, threshold: 8.0 });
    else if (r < 0.1)
      out.push({
        finding_id: uuidish(w + 7), event_ts: iso(w), breach_ts: iso(w - 15000), src: S("cell_tower_block_c"),
        category: "connectivity", pattern: "cellular_degradation", severity: "medium", risk: 0.45, layer: "T", metric: "wan_packet_loss_pct", value: 36, threshold: 30, payload_id: uuidish(w),
      });
  }
  return out.reverse();
}

// ------------------------------------------------------------------ public mock API
let demoStart = Date.now();
export const mock = {
  me: () => ({ email: "admin@acme.test", tenant: "acme", role: "tenant-admin", tenant_name: "Pune District Vaccine Store (eVIN)", region: "ap-south", regions_connected: ["ap-south", "eu-west"] }),

  topology(ms = Date.now()): Topology {
    return {
      nodes: NODES.map((n) => ({ src: n.src, kind: n.kind, role: n.kind === "host" ? n.role : n.name, state: sourceAt(n, ms).state })),
      edges: EDGES.map(([a, b, k]) => ({ dependent: S(a), dependency: S(b), kind: k })),
    };
  },

  sources(ms = Date.now()): { sources: Source[] } {
    return { sources: NODES.map((n) => sourceAt(n, ms)) };
  },

  source(src: string, ms = Date.now()) {
    const n = NODES.find((x) => x.src === src);
    if (!n) throw new Error("unknown source");
    const transitions = [] as { old_state: string | null; new_state: string; reason: string; at: string }[];
    let prev: HealthState | null = null;
    for (let t = ms - 30 * 60_000; t <= ms; t += 15_000) {
      const s = sourceAt(n, t);
      if (s.state !== prev) transitions.push({ old_state: prev, new_state: s.state, reason: s.reason, at: iso(t) });
      prev = s.state;
    }
    return {
      health: sourceAt(n, ms), transitions: transitions.reverse().slice(0, 30),
      latest: METRICS[n.kind].map((m) => ({ metric: m, event_ts: iso(winOf(ms)), avg: value(n, m, ms), p95: stat(m, value(n, m, ms), "p95"), max: stat(m, value(n, m, ms), "max"), unit: UNIT[m] })),
      incidents: incidentsUntil(ms).filter((i) => i.root === n.name || i.affected.includes(n.name)).slice(0, 5).map((i) => {
        const r = incidentRow(i, ms);
        return { incident_id: r.incident_id, title: r.title, priority: r.priority, status: r.status };
      }),
    };
  },

  metricQuery(src: string, metric: string, minutes = 15, statName?: string, ms = Date.now()): MetricQuery {
    const n = NODES.find((x) => x.src === src) ?? NODES[0];
    const th = THRESHOLDS[metric];
    const st = statName ?? th?.stat ?? "avg";
    const step = minutes <= 15 ? WIN : minutes <= 60 ? 15_000 : 60_000;
    const pts = [];
    for (let t = winOf(ms - minutes * 60_000); t <= ms - WIN; t += step) pts.push({ t: iso(t), v: stat(metric, value(n, metric, t), st) });
    const base = pts.slice(0, Math.max(10, Math.floor(pts.length / 2))).map((p) => p.v).sort((a, b) => a - b);
    const med = base[Math.floor(base.length / 2)] ?? 0;
    const mad = base.map((v) => Math.abs(v - med)).sort((a, b) => a - b)[Math.floor(base.length / 2)] ?? 0;
    const wdt = 3 * (1.4826 * mad + Math.max(0.01, Math.abs(med) * 0.01));
    const alerts = incidentsUntil(ms).filter((i) => i.root === n.name || i.affected.includes(n.name))
      .map((i) => ({ onset_ts: iso(i.opened), z: 6.2, incident_id: i.id })).filter((a) => Date.parse(a.onset_ts) > ms - minutes * 60_000);
    return { src, metric, stat: st, points: pts, band: { median: med, lo: med - wdt, hi: med + wdt }, thresholds: th ?? null, alerts };
  },

  overview(ms = Date.now()): Overview {
    const srcs = NODES.map((n) => sourceAt(n, ms));
    const states = { excellent: 0, good: 0, fair: 0, poor: 0 } as Record<HealthState, number>;
    const byKind = new Map<string, number>();
    srcs.forEach((s) => {
      states[s.state]++;
      byKind.set(`${s.state}|${s.kind}`, (byKind.get(`${s.state}|${s.kind}`) ?? 0) + 1);
    });
    const incs = openIncidentsAt(ms).map((i) => incidentRow(i, ms));
    const hrs = (ms - demoStart) / 3_600_000 + 6;
    const red = Math.round(1284 + hrs * 210);
    return {
      states, states_by_kind: [...byKind].map(([k, n]) => ({ state: k.split("|")[0] as HealthState, kind: k.split("|")[1], n })),
      incidents: incs, noise: { raw_alerts_24h: 61 + Math.floor((ms - demoStart) / 30000), incidents_24h: 8 + Math.floor((ms - demoStart) / PERIOD) * 3, reduction: 0 },
      privacy: {
        redactions_24h: red, payloads_24h: Math.round(hrs * 3600), records_24h: Math.round(hrs * 3600 * 38),
        by_rule: RULES.map((r, i) => ({ rule: r, n: Math.round((red * RULE_W[i]) / 100) })).sort((a, b) => b.n - a.n),
        lines_24h: Math.round(hrs * 3600 * 82), templates_24h: 214, blocked_total: 2,
      },
      slo: {
        dash: { n: 512, p50: 820 + rnd(winOf(ms)) * 150, p95: 1460 + rnd(winOf(ms) + 1) * 300, max: 2900, target: 10000 },
        alert: { n: 12, p50: 2100, p95: 3900 + rnd(winOf(ms) + 2) * 500, max: 5200, target: 15000 },
        offline: { n: 2, p50: 47000, p95: 49000, max: 49000, target: 60000 },
      },
      fleet: COLLECTORS.map((c) => ({ collector_id: c.id, state: "online", buffer_depth: 0, last_hb_event_ts: iso(winOf(ms)) })),
      findings_24h: 342 + Math.floor((ms - demoStart) / 12000),
    };
  },

  overviewSeries(minutes = 60, ms = Date.now()): OverviewSeries {
    const step = Math.max(10, minutes) * 1000;
    const t0 = Math.floor((ms - minutes * 60_000) / step) * step;
    const redactions: OverviewSeries["redactions"] = [];
    const security: OverviewSeries["security"] = [];
    const events: OverviewSeries["events"] = [];
    const payloads: OverviewSeries["payloads"] = [];
    const latency: OverviewSeries["latency"] = [];
    const fs = findingsBetween(t0, ms);
    for (let t = t0; t < ms; t += step) {
      const k = t / step;
      const spray = faultsAt(t).some((f) => f.kind === "login_spray" && active(f, t));
      RULES.forEach((r, i) => {
        const base = (RULE_W[i] / 100) * 9 * (step / 10_000);
        const n = Math.round(base * (0.55 + rnd(k * 13 + i) * 0.9) * (r === "ipv4" && spray ? 3 : 1) * levelBoost(t) ** (r === "high_entropy" ? 0.5 : 0));
        redactions.push({ t: iso(t), rule: r, n });
      });
      (["critical", "high", "medium", "low"] as const).forEach((sev) => {
        const n = fs.filter((f) => f.severity === sev && Date.parse(f.event_ts) >= t && Date.parse(f.event_ts) < t + step).length;
        security.push({ t: iso(t), severity: sev, n: n + (sev === "low" ? Math.round(rnd(k + 5) * 2) : 0) });
      });
      const ev = eventsAt(t);
      for (const lv of ["info", "warning", "error"]) events.push({ t: iso(t), level: lv, n: ev.filter((e) => e.level === lv).reduce((a, e) => a + e.count, 0) * (step / WIN) });
      payloads.push({ t: iso(t), payloads: step / 1000, records: Math.round((step / 1000) * (36 + rnd(k) * 6)) });
      latency.push({ t: iso(t), kind: "dash", p95: 1200 + rnd(k + 99) * 500 + (levelBoost(t) > 1 ? 250 : 0) });
      latency.push({ t: iso(t), kind: "alert", p95: 3200 + rnd(k + 77) * 900 });
    }
    const latest = NODES.flatMap((n) => METRICS[n.kind].map((m) => ({ src: n.src, metric: m, p95: stat(m, value(n, m, ms), "p95"), avg: value(n, m, ms) })));
    const disk = NODES.filter((n) => n.kind === "host").map((n) => ({ src: n.src, avg: hoursToFull(n, ms) ?? 999 })).sort((a, b) => a.avg - b.avg).slice(0, 5);
    return { step_s: step / 1000, redactions, security, events, payloads, latency, latest, disk_forecast: disk };
  },

  events(minutes = 15, ms = Date.now()): { events: EventRow[] } {
    const out: EventRow[] = [];
    for (let t = winOf(ms) - WIN; t > ms - minutes * 60_000 && out.length < 400; t -= WIN) out.push(...eventsAt(t));
    return { events: out };
  },

  facets(ms = Date.now()) {
    const ev = this.events(60, ms).events;
    const f = (k: keyof EventRow) => {
      const m = new Map<string, number>();
      ev.forEach((e) => m.set(String(e[k]), (m.get(String(e[k])) ?? 0) + e.count));
      return [...m].map(([value, n]) => ({ value, n })).sort((a, b) => b.n - a.n);
    };
    return { level: f("level"), category: f("category"), src: f("src") };
  },

  findings(ms = Date.now()) {
    return { findings: findingsBetween(ms - 30 * 60_000, ms).slice(0, 300) };
  },

  incidents(ms = Date.now()) {
    return { incidents: incidentsUntil(ms).map((i) => { const { evidence: _e, ...row } = incidentRow(i, ms); return row; }) };
  },

  incident(id: string, ms = Date.now()): IncidentDetail {
    const inc = incidentsUntil(ms).find((i) => i.id === id);
    if (!inc) throw new Error("no such incident");
    const row = incidentRow(inc, ms);
    advanceRemediations(ms);
    return {
      incident: row,
      alerts: row.evidence.signals.map((s, i) => ({ alert_id: `${id}-a${i}`, src: s.src, metric: s.metric, layer: s.layer, z: s.z, onset_ts: s.onset_ts, suppressed_reason: i ? `absorbed into ${id}` : null })),
      remediations: remediations.get(id) ?? [],
      audit: [
        { actor: "aiops", role: "system", action: "incident.opened", detail: { confidence: row.confidence }, at: row.opened_ts },
        ...auditTrail.filter((a) => a.target === id).map((a) => ({ actor: a.actor, role: a.role, action: a.action, detail: a.detail, at: a.at })),
        ...(row.resolved_ts ? [{ actor: "aiops", role: "system", action: "incident.resolved", detail: { why: "all signals normal for 120 s" }, at: row.resolved_ts }] : []),
      ],
    };
  },

  incidentOp(id: string, op: string) {
    if (op === "ack") acked.add(id);
    if (op === "resolve") {
      const inc = incidentsUntil(Date.now()).find((i) => i.id === id);
      if (inc) endedEarly.set(inc.fault.key, Date.now() - 60_000);
    }
    auditTrail.push({ actor: "admin@acme.test", role: "tenant-admin", action: `incident.${op}`, target: id, detail: {}, at: iso(Date.now()) });
    return { incident_id: id, status: op === "ack" ? "acknowledged" : "resolved" };
  },

  investigations: new Map<string, Investigation>(),

  /** Demo-mode stand-in for the in-region deterministic investigator (same shape as the API). */
  investigate(id: string): Investigation {
    const t0 = Date.now();
    const ev = this.incident(id).incident.evidence;
    const sigs = [...ev.signals].sort((a, b) => (b.weight ?? 0) - (a.weight ?? 0)).slice(0, 6);
    const top = sigs[0];
    const pending = (remediations.get(id) ?? []).find((r) => r.state === "proposed");
    const queued = ev.action.executable ? (pending ? { action_id: pending.action_id, state: "proposed", note: "already awaiting approval" } : { action_id: this.propose(id).action_id, state: "proposed" }) : null;
    const inv: Investigation = {
      incident_id: id, engine: "deterministic", model: null, fallback_reason: "demo mode", requires_approval: true, policy_note: null, queued,
      diagnosis: {
        summary: `${ev.title}. The origin is most likely ${ev.root_cause}` + (top ? `: ${top.metric} is ${top.value} against a baseline of ${top.baseline} (z=${top.z}, weight ${top.weight})` : "") +
          `. ${ev.affected.length} dependent component(s) degraded after it; ${ev.layers_agreeing.length} detection layer(s) agree (${ev.layers_agreeing.join(", ")}), confidence ${ev.confidence}.` +
          (ev.action.executable ? ` Recommended: ${ev.action.key} - queued for approval.` : " No safe automatic action; investigate manually."),
        root_cause: ev.root_cause, root_cause_reasoning: ev.why,
        citations: sigs.map((s) => ({ src: s.src, metric: s.metric, value: s.value, baseline: s.baseline, z: s.z, weight: s.weight, role: s.src === ev.root_cause ? "root_cause" : "impacted" })),
        layers_agreeing: ev.layers_agreeing, confidence: ev.confidence,
        recommended_action: ev.action.executable ? ev.action.key : "investigate", action_rationale: ev.action.text,
        rollback_plan: ev.action.reversible && ev.action.rollback_key && ev.action.rollback_key !== "none" ? `${ev.action.rollback_key} restores the previous state` : "not reversible - approve only with a manual recovery plan",
        risk: ev.action.reversible ? "low" : "medium",
        caveats: ev.layers_agreeing.length < 2 ? ["only one detection layer agrees - treat as a lead, not a conclusion"] : [],
      },
      trace: [
        { step: "tool", tool: "get_incident_context", input: { incident_id: id }, ok: true, ms: 3.1, result_preview: `{"confidence": ${ev.confidence}, "signals": ${ev.signals.length}}` },
        { step: "tool", tool: "query_topology", input: { source_id: ev.root_cause }, ok: true, ms: 1.4, result_preview: `{"dependents": ${JSON.stringify(ev.affected.slice(0, 3))}}` },
        { step: "tool", tool: "fetch_playbook_rule", input: { rule_name: ev.rule }, ok: true, ms: 0.4, result_preview: `{"action": {"key": "${ev.action.key}"}}` },
      ],
      usage: { requests: 0 }, ms: Date.now() - t0 + 40, at: iso(Date.now()), data_sent: "none (ran in-region)",
    };
    this.investigations.set(id, inv);
    auditTrail.push({ actor: "admin@acme.test", role: "tenant-admin", action: "investigation.completed", target: id, detail: { engine: "deterministic" }, at: iso(Date.now()) });
    return inv;
  },

  propose(id: string) {
    const d = this.incident(id);
    const ev = d.incident.evidence;
    const checks = [
      { check: "reversible", ok: true, detail: `rollback: ${ev.action.rollback_key ?? "none"}` },
      { check: "blast_radius", ok: ev.blast_radius <= (ev.action.max_blast_radius ?? 99), detail: `${ev.blast_radius} <= ${ev.action.max_blast_radius}` },
      { check: "approver_role", ok: true, detail: `requires ${ev.action.requires_role} to approve` },
      { check: "collector_known", ok: true, detail: "col-ac01" },
      { check: "local_allowlist", ok: true, detail: "enforced again on site by the collector" },
    ];
    const r: Remediation = {
      action_id: uuidish(Date.now()), incident_id: id, action_key: ev.action.key, params: { target: ev.root_cause }, policy: { checks, ok: true },
      state: "proposed", collector_id: "col-ac01", proposed_by: "admin@acme.test", proposed_ts: iso(Date.now()),
    };
    remediations.set(id, [...(remediations.get(id) ?? []), r]);
    auditTrail.push({ actor: "admin@acme.test", role: "tenant-admin", action: "remediation.proposed", target: id, detail: { action_key: r.action_key }, at: r.proposed_ts });
    return { action_id: r.action_id, state: "proposed", checks };
  },

  remediationOp(aid: string, op: string) {
    for (const [iid, list] of remediations) {
      const r = list.find((x) => x.action_id === aid);
      if (!r) continue;
      const now = Date.now();
      if (op === "approve") Object.assign(r, { state: "approved", approved_by: "admin@acme.test", approved_ts: iso(now) });
      if (op === "reject") r.state = "rejected";
      if (op === "rollback") r.state = "rolled_back";
      auditTrail.push({ actor: "admin@acme.test", role: "tenant-admin", action: `remediation.${r.state}`, target: iid, detail: { action_id: aid, action_key: r.action_key }, at: iso(now) });
      return { action_id: aid, state: r.state };
    }
    throw new Error("no such action");
  },

  fleet(ms = Date.now()): { collectors: Collector[]; scope: string } {
    const up = (ms - demoStart) / 1000;
    return {
      scope: "acme",
      collectors: COLLECTORS.map((c, i) => ({
        tenant_id: "acme", collector_id: c.id, region: "ap-south", state: "online", state_reason: "heartbeat ok", last_hb_event_ts: iso(winOf(ms)),
        version: "0.1.0", config_hash: i ? "4c1d0e9a2b7f" : "9f3c1a7e5b20", expected_config_hash: i ? "4c1d0e9a2b7f" : "9f3c1a7e5b20",
        cpu: 3.1 + rnd(winOf(ms) + i) * 2, mem_mb: 92 + i * 11, buffer_depth: 0, buffer_bytes: 0,
        last_acked_seq: 18234 + Math.floor(up) - i * 6000, last_assigned_seq: 18234 + Math.floor(up) - i * 6000,
        redactions_total: 48211 + Math.floor(up * 3.4) - i * 20000, blocked_total: 2 - i, skew_ms: 38 + i * 21, cert_serial: i ? "5a1e9c" : "3f8b20",
      })),
    };
  },

  delivery(ms = Date.now()) {
    const up = Math.floor((ms - demoStart) / 1000);
    return {
      ledger: COLLECTORS.map((c, i) => ({
        collector_id: c.id, min_seq: 1, max_seq: 18234 + up - i * 6000, received: 18234 + up - i * 6000, gaps: 0,
        js_duplicates: 25 - i * 20, db_conflicts: 0, gaps_open: 0, last_assigned_seq: 18234 + up - i * 6000, last_acked_seq: 18234 + up - i * 6000, buffer_depth: 0,
        last_received: iso(ms - 600),
      })),
      recent: Array.from({ length: 20 }, (_, k) => ({
        payload_id: uuidish(winOf(ms) - k * 1000), seq: 18234 + up - k, result: k === 7 ? "duplicate" : "stored", lane: k > 15 ? "backlog" : "live",
        attempt: k === 7 ? 2 : 1, received_at: iso(ms - k * 1000), skew_ms: 30 + rnd(k) * 20,
      })),
    };
  },

  isolation() {
    return {
      tenant: "acme", db_role: "tl_api", role_bypasses_rls: false, force_rls: true,
      sql: "SELECT tenant_id, count(*) FROM metrics WHERE tenant_id <> current_setting('app.tenant_id') GROUP BY 1",
      other_tenant_rows: 0, rows_visible_total: 1_284_330, rows_own_tenant: 1_284_330, rows_without_tenant_context: 0,
      policies: [
        { tablename: "events", policyname: "tenant_isolation", qual: "(tenant_id = current_setting('app.tenant_id'::text, true))" },
        { tablename: "incidents", policyname: "tenant_isolation", qual: "(tenant_id = current_setting('app.tenant_id'::text, true))" },
        { tablename: "metrics", policyname: "tenant_isolation", qual: "(tenant_id = current_setting('app.tenant_id'::text, true))" },
      ],
      pass: true, ms: 7.4,
    };
  },

  residency() {
    return {
      regions: [
        { region: "ap-south", connected: true, tenants: [{ tenant_id: "acme", metrics: 1_284_330, events: 402_118, findings: 9_381 }, { tenant_id: "other", metrics: null }] },
        { region: "eu-west", connected: true, tenants: [{ tenant_id: "other", metrics: null }] },
      ],
      home_regions: { acme: "ap-south" },
    };
  },

  audit(pid: string) {
    return {
      payload_id: pid, home_region: "ap-south", metric_rows: 31,
      attempts: [
        { result: "stored", attempt: 1, lane: "live", received_at: iso(Date.now() - 4000), sha256: "9f3c" + pid.replace(/-/g, "").slice(0, 60), region: "ap-south", seq: 18190 },
        { result: "duplicate", attempt: 2, lane: "live", received_at: iso(Date.now() - 3000), sha256: "9f3c" + pid.replace(/-/g, "").slice(0, 60), region: "ap-south", seq: 18190 },
      ],
      stored: { payload_id: pid, seq: 18190, records: 38, redactions: 4, received_at: iso(Date.now() - 4000) },
    };
  },

  slo(ms = Date.now()): Slo {
    const recent = Array.from({ length: 240 }, (_, i) => {
      const alert = i % 20 === 0;
      const r = rnd(winOf(ms) / 1000 + i);
      return { kind: alert ? "alert" : "dash", total_ms: alert ? 2400 + r * 2600 : 650 + r * 900 + (r > 0.95 ? 1400 : 0), at: iso(ms - i * 3750) };
    });
    const hist: Slo["histogram"] = [];
    for (const kind of ["dash", "alert"]) {
      const b = new Map<number, number>();
      recent.filter((r) => r.kind === kind).forEach((r) => b.set(Math.floor(r.total_ms / 500) + 1, (b.get(Math.floor(r.total_ms / 500) + 1) ?? 0) + 1));
      [...b].sort((x, y) => x[0] - y[0]).forEach(([bb, n]) => hist.push({ kind, b: bb, n }));
    }
    const pct = (xs: number[], p: number) => { const s = [...xs].sort((a, b) => a - b); return s[Math.min(s.length - 1, Math.floor(p * s.length))] ?? 0; };
    const kinds: Slo["kinds"] = {};
    for (const kind of ["dash", "alert"]) {
      const xs = recent.filter((r) => r.kind === kind).map((r) => r.total_ms);
      kinds[kind] = { n: xs.length, p50: pct(xs, 0.5), p95: pct(xs, 0.95), max: Math.max(...xs) };
    }
    kinds.offline = { n: 2, p50: 46800, p95: 48900, max: 48900 };
    return {
      targets: { dash: 10000, alert: 15000, offline: 60000 }, kinds, excluded: { backlog: 41, revision: 7 },
      hops_ms: { window_wait: 2520, seal: 140, wire: 95, store: 38, push: 12, render: 44 }, histogram: hist, recent, bucket_ms: 500,
    };
  },

  thresholds() {
    return { defaults: THRESHOLDS, file_overrides: {}, tenant_overrides: {}, updated_by: null };
  },

  auditLog() {
    return {
      audit: [
        ...auditTrail.map((a, i) => ({ id: 1000 + i, ...a })).reverse(),
        { id: 3, actor: "admin@acme.test", role: "tenant-admin", action: "trust.isolation_test", target: null, detail: { other_rows: 0, unset_rows: 0 }, at: iso(demoStart - 600_000) },
        { id: 2, actor: "aiops", role: "system", action: "incident.resolved", target: "inc-0040", detail: { why: "auto: all signals normal for 120 s" }, at: iso(demoStart - 900_000) },
        { id: 1, actor: "collector:col-ac01", role: "system", action: "remediation.executed", target: "inc-0039", detail: { action_key: "failover_uplink" }, at: iso(demoStart - 1_400_000) },
      ],
    };
  },

  scenarios() {
    return {
      scenarios: [
        { kind: "feeder_power_drop", label: "Feeder B Power Drop", target: "substation_feeder_b" },
        { kind: "cellular_blackout", label: "Cell Tower Block-C Blackout", target: "cell_tower_block_c" },
        { kind: "compressor_drift", label: "ILR Compressor Drift", target: "ilr_unit_01" },
        { kind: "poll_spoof", label: "Modbus/HTTP Poll Spoof", target: "gateway_01" },
      ],
      status: { site: "acme", active: faultsAt(Date.now()).filter((f) => active(f, Date.now())).map((f) => ({ kind: f.kind, target: f.target })) },
    };
  },

  inject(kind: string) {
    const sc = this.scenarios().scenarios.find((s) => s.kind === kind);
    if (!sc) throw new Error("unknown scenario");
    const start = Date.now();
    injected.push({ key: `inj-${start}`, kind: kind as FaultKind, target: sc.target, start, end: start + 150_000, incident: `inc-${String(900 + injected.length).padStart(4, "0")}` });
    return { ok: true, kind, target: sc.target };
  },

  clear() {
    const now = Date.now();
    injected.forEach((f) => endedEarly.set(f.key, now));
    return { ok: true };
  },

  reset() {
    demoStart = Date.now();
  },
};

/** remediation lifecycle in demo mode: approved -> dispatched (2 s) -> executed (5 s) -> verified (15 s) */
function advanceRemediations(ms: number) {
  for (const [iid, list] of remediations) {
    for (const r of list) {
      const at = r.approved_ts ? Date.parse(r.approved_ts) : 0;
      if (r.state === "approved" && ms - at > 2000) Object.assign(r, { state: "dispatched", dispatched_ts: iso(at + 2000) });
      if (r.state === "dispatched" && ms - at > 5000) {
        Object.assign(r, { state: "executed", executed_ts: iso(at + 5000), result_code: "executed" });
        const inc = incidentsUntil(ms).find((i) => i.id === iid);
        if (inc) endedEarly.set(inc.fault.key, at + 5000);
        auditTrail.push({ actor: "collector:col-ac01", role: "system", action: "remediation.executed", target: iid, detail: { action_key: r.action_key }, at: iso(at + 5000) });
      }
      if (r.state === "executed" && ms - at > 15000) {
        Object.assign(r, { state: "verified", verified_ts: iso(at + 15000) });
        auditTrail.push({ actor: "aiops", role: "system", action: "remediation.verified", target: iid, detail: { action_key: r.action_key }, at: iso(at + 15000) });
      }
    }
  }
}
export function tickMock(ms = Date.now()) {
  advanceRemediations(ms);
}
