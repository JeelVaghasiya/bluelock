import { formatDistanceToNowStrict } from "date-fns";
import type { HealthState, Severity } from "./types";

export const STATE_COLOR: Record<HealthState, string> = {
  excellent: "var(--excellent)",
  good: "var(--good)",
  fair: "var(--fair)",
  poor: "var(--poor)",
};
export const STATE_GLYPH: Record<HealthState, string> = { excellent: "●", good: "◐", fair: "▲", poor: "■" };
export const SEV_COLOR: Record<Severity, string> = {
  critical: "var(--critical)",
  high: "var(--high)",
  medium: "var(--medium)",
  low: "var(--low)",
  info: "var(--info)",
};
export const PRIO_COLOR: Record<string, string> = { P1: "var(--critical)", P2: "var(--high)", P3: "var(--medium)", P4: "var(--low)" };

/** Reads a CSS variable so ECharts gets concrete colours that follow the theme. */
export function cssVar(name: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#888";
}

const KIND_LABEL: Record<string, string> = { h: "ccp", svc: "svc", link: "tower", dev: "unit", ip: "ip", u: "user", op: "op" };
export function shortSrc(src?: string | null): string {
  if (!src) return "—";
  const [p, h] = src.split(":");
  return `${KIND_LABEL[p] ?? p}·${(h ?? "").slice(0, 4)}`;
}

export function fmtNum(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(digits) + "B";
  if (a >= 1e6) return (v / 1e6).toFixed(digits) + "M";
  if (a >= 1e4) return (v / 1e3).toFixed(digits) + "k";
  if (a >= 100) return Math.round(v).toLocaleString();
  if (Number.isInteger(v)) return String(v); // counts: "11", not "11.0"
  if (a >= 1) return v.toFixed(digits);
  return v.toFixed(3);
}

export function fmtMetric(metric: string, v: number | null | undefined): string {
  if (v === null || v === undefined) return "—";
  switch (metric) {
    case "ilr_temp_c":
    case "freezer_temp_c":
      return `${v.toFixed(1)}°C`;
    case "modem_rssi_dbm":
      return `${Math.round(v)} dBm`;
    case "door_open_sec":
    case "logger_heartbeat_age_sec":
      return `${Math.round(v)} s`;
    case "compressor_duty_pct":
    case "inverter_battery_pct":
    case "wan_packet_loss_pct":
    case "gateway_cpu_mem":
    case "cpu":
    case "mem":
    case "disk":
    case "net_util":
    case "capacity":
      return `${v.toFixed(1)}%`;
    case "grid_power_up":
      return `${(v * 100).toFixed(0)}%`;
    case "wan_latency_ms":
      return v >= 1000 ? `${(v / 1000).toFixed(1)} s` : `${Math.round(v)} ms`;
    case "apdex":
    case "load":
      return v.toFixed(2);
    case "cache_hit":
      return `${(v * 100).toFixed(1)}%`;
    case "query_ms":
    case "io_latency":
    case "repl_lag":
    case "consumer_lag":
      return v >= 1000 ? `${(v / 1000).toFixed(1)} s` : v >= 100 ? `${Math.round(v)} ms` : `${v.toFixed(1)} ms`;
    case "req_rate":
    case "qps":
    case "iops":
    case "evictions":
    case "if_errors":
    case "drops":
      return `${v >= 1000 ? `${(v / 1000).toFixed(1)}k` : v.toFixed(v < 10 ? 1 : 0)}/s`;
    case "db_conns":
    case "queue_depth":
    case "sessions":
      return v >= 1000 ? `${(v / 1000).toFixed(1)}k` : `${Math.round(v)}`;
    case "io_bytes":
    case "net_in":
    case "net_out":
      return v >= 1e9 ? `${(v / 1e9).toFixed(2)} GB/s` : v >= 1e6 ? `${(v / 1e6).toFixed(1)} MB/s` : `${(v / 1e3).toFixed(0)} kB/s`;
    case "loss":
      return `${v.toFixed(2)}%`;
    case "rtt":
    case "jitter":
      return v >= 100 ? `${Math.round(v)} ms` : `${v.toFixed(1)} ms`;
    case "error_rate":
      return `${(v * 100).toFixed(2)}%`;
    case "up":
      return `${(v * 100).toFixed(1)}%`;
    case "disk_hours_to_full":
      return `${v.toFixed(1)} h`;
    default:
      return fmtNum(v);
  }
}

export function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  const a = Math.abs(ms); // negative values (clock skew) format like positive ones
  if (a >= 10_000) return `${(ms / 1000).toFixed(0)} s`;
  if (a >= 1000) return `${(ms / 1000).toFixed(2)} s`;
  return `${Math.round(ms)} ms`;
}

export function ago(ts?: string | number | null): string {
  if (!ts) return "—";
  try {
    return formatDistanceToNowStrict(typeof ts === "number" ? ts : new Date(ts), { addSuffix: true });
  } catch {
    return "—";
  }
}

export function hhmmss(ts?: string | null): string {
  if (!ts) return "—";
  const d = new Date(ts);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

export const METRIC_LABEL: Record<string, string> = {
  ilr_temp_c: "ILR temperature",
  freezer_temp_c: "Deep freezer temp",
  compressor_duty_pct: "Compressor duty",
  door_open_sec: "Door open duration",
  grid_power_up: "Grid power",
  inverter_battery_pct: "Inverter battery",
  modem_rssi_dbm: "Cellular RSSI",
  wan_latency_ms: "WAN latency",
  wan_packet_loss_pct: "WAN packet loss",
  logger_heartbeat_age_sec: "Logger heartbeat age",
  gateway_cpu_mem: "Gateway CPU/mem",
  cpu: "CPU",
  mem: "Memory",
  disk: "Disk used",
  rtt: "Latency",
  loss: "Packet loss",
  jitter: "Jitter",
  error_rate: "Error rate",
  up: "Availability",
  disk_hours_to_full: "Disk full in",
  net_in: "Traffic in",
  net_out: "Traffic out",
  net_util: "Port / NIC utilisation",
  load: "Load average (per core)",
  req_rate: "Requests",
  apdex: "Apdex",
  db_conns: "DB connections",
  qps: "Queries",
  query_ms: "Query time",
  repl_lag: "Replication lag",
  cache_hit: "Cache hit ratio",
  evictions: "Evictions",
  queue_depth: "Queue depth",
  consumer_lag: "Consumer lag",
  iops: "IOPS",
  io_latency: "I/O latency",
  io_bytes: "I/O throughput",
  capacity: "Capacity used",
  if_errors: "Interface errors",
  drops: "Dropped packets",
  sessions: "Active sessions",
};

export const cx = (...xs: (string | false | null | undefined)[]) => xs.filter(Boolean).join(" ");
