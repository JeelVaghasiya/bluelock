"""vaxline.v1 - the ONLY shape of data allowed to cross the BlueLock trust boundary (hop H2).

Default-deny: every model forbids unknown fields (extra="forbid"), every identity field
accepts only a 12-hex HMAC-SHA256 pseudonym, and free text is restricted to a length-capped
safe character class. The same models are imported by the Tier 1 edge collector (Stage 6 policy)
and by Tier 2 ingest-api, so both ends enforce the identical allow-list.

Serialise ALWAYS with ``model_dump_json(by_alias=True)``. ``tenant_id`` is deliberately
NOT a field: the regional control room derives the tenant from the verified mTLS client
certificate, and any payload claiming a tenant is rejected.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Literal, Union
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
)

SCHEMA = "vaxline.v1"
MAX_RECORDS = 500


def _utc(v: datetime) -> datetime:
    if v.utcoffset() != timedelta(0):
        raise ValueError("timestamp must be UTC")
    return v


def _v7(u: UUID) -> UUID:
    if u.version != 7:
        raise ValueError("payload_id must be UUIDv7")
    return u


UtcTs = Annotated[AwareDatetime, AfterValidator(_utc)]
UUID7 = Annotated[UUID, AfterValidator(_v7)]
Hex12 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{12}$")]
# dev = ILR / deep freezer / inverter / substation feeder / sensor / logger
# op  = cold-chain operator / technician ID
SrcId = Annotated[str, StringConstraints(pattern=r"^(h|ip|u|svc|link|dev|op):[0-9a-f]{12}$")]
TzOffset = Annotated[str, StringConstraints(pattern=r"^[+-]\d{2}:\d{2}$")]
CollectorId = Annotated[str, StringConstraints(pattern=r"^col-[0-9a-f]{4,12}$")]
RuleName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{2,32}$")]
SafeText = Annotated[
    str,
    StringConstraints(max_length=160, pattern=r"^[A-Za-z0-9 _.,:;=/()\[\]<>'\"#@+*%!?|-]*$"),
]
NonNeg = Annotated[int, Field(ge=0)]
Region = Literal["ap-south", "eu-west"]
MetricName = Literal[
    # eVIN cold-chain equipment & thermal telemetry
    "ilr_temp_c",
    "freezer_temp_c",
    "compressor_duty_pct",
    "door_open_sec",
    # eVIN mains power & inverter backup telemetry
    "grid_power_up",
    "inverter_battery_pct",
    # eVIN cellular/GPRS backhaul & gateway health
    "modem_rssi_dbm",
    "wan_latency_ms",
    "wan_packet_loss_pct",
    "logger_heartbeat_age_sec",
    "gateway_cpu_mem",
    # generic gateway / host / network / service metrics
    "cpu", "mem", "disk", "disk_hours_to_full", "net_in", "net_out", "net_util", "load",
    "rtt", "jitter", "loss", "if_errors", "drops", "sessions",
    "up", "error_rate", "req_rate", "apdex",
    "db_conns", "qps", "query_ms", "repl_lag", "cache_hit",
    "evictions", "queue_depth", "consumer_lag",
    "iops", "io_latency", "io_bytes", "capacity",
]
Unit = Literal["°C", "C", "dBm", "s", "%", "ms", "B/s", "ratio", "h", "ops/s", "count"]
Severity = Literal["info", "low", "medium", "high", "critical"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class MetricRecord(_Strict):
    type: Literal["metric"]
    event_ts: UtcTs  # 10 s window start (= oldest possible sample)
    collect_ts: UtcTs  # window emitted at collector
    win_s: Literal[1, 5, 10, 60]
    rev: Annotated[int, Field(ge=0, le=50)] = 0
    n: Annotated[int, Field(ge=1)]
    src_tz: TzOffset
    src: SrcId
    metric: MetricName
    min: float
    avg: float
    p95: float
    max: float
    p50: float | None = None
    unit: Unit


class FindingRecord(_Strict):
    type: Literal["finding"]
    finding_id: UUID
    event_ts: UtcTs
    breach_ts: UtcTs  # first offending raw sample -> alert-latency origin
    collect_ts: UtcTs
    src_tz: TzOffset
    src: SrcId
    category: Literal["auth", "security", "threshold", "anomaly", "connectivity", "thermal", "power"]
    pattern: Literal[
        "brute_force", "spray", "success_after_failures", "login_flood",
        "poll_spoof", "threshold_breach", "thermal_excursion", "thermal_drift",
        "power_outage", "cellular_degradation", "edge_anomaly", "link_down",
    ]
    severity: Severity
    risk: Annotated[float, Field(ge=0, le=1)]
    layer: Literal["L0", "T"]
    metric: MetricName | None = None
    value: float | None = None
    threshold: float | None = None
    baseline: float | None = None
    z: float | None = None
    fail_count: NonNeg | None = None
    distinct_users: NonNeg | None = None
    window_s: Annotated[int, Field(ge=1, le=3600)] | None = None


class EventRecord(_Strict):
    type: Literal["event"]
    event_ts: UtcTs
    collect_ts: UtcTs
    win_s: Literal[5, 10, 60]
    src_tz: TzOffset
    src: SrcId
    category: Literal["auth", "system", "network", "app", "security", "coldchain", "power"]
    level: Literal["debug", "info", "warn", "error", "critical"]
    template_id: Hex12
    # e.g. "Door opened on <dev:4be1c02a9f10> by <op:3fa1c09e7d22> duration <num>s"
    template: SafeText
    count: Annotated[int, Field(ge=1)]
    redacted: NonNeg


class HeartbeatRecord(_Strict):
    type: Literal["heartbeat"]
    event_ts: UtcTs
    src_tz: TzOffset
    version: Annotated[str, StringConstraints(pattern=r"^\d+\.\d+\.\d+$")]
    config_hash: Hex12
    cpu: Annotated[float, Field(ge=0)]
    mem_mb: Annotated[float, Field(ge=0)]
    buffer_depth: NonNeg
    buffer_bytes: NonNeg
    last_acked_seq: NonNeg
    last_assigned_seq: NonNeg
    redactions_total: NonNeg
    blocked_total: NonNeg
    dup_source_events: NonNeg
    late_beyond_horizon: NonNeg
    uptime_s: NonNeg
    saas_reachable: bool
    gateway_cpu_mem: Annotated[float, Field(ge=0, le=100)] | None = None
    logger_heartbeat_age_sec: Annotated[float, Field(ge=0)] | None = None
    modem_rssi_dbm: float | None = None


class TopoNode(_Strict):
    src: SrcId
    kind: Literal["host", "svc", "link", "device"]
    role: Literal[
        "web", "api", "db", "gateway", "uplink", "worker", "other",
        "compute", "storage", "network", "cache", "queue",
        "feeder", "cell_tower", "ccp", "district_store", "ilr", "freezer",
        "inverter", "sensor", "modem",
    ]


class TopoEdge(_Strict):
    dependent: SrcId
    dependency: SrcId
    kind: Literal["depends_on", "runs_on", "routes_via", "powered_by", "monitors"]


class TopologyRecord(_Strict):
    type: Literal["topology"]
    event_ts: UtcTs
    nodes: Annotated[list[TopoNode], Field(max_length=500)]
    edges: Annotated[list[TopoEdge], Field(max_length=2000)]


class ActionResultRecord(_Strict):
    type: Literal["action_result"]
    event_ts: UtcTs
    action_id: UUID
    status: Literal["executed", "failed", "rolled_back", "refused_local_policy"]
    code: RuleName


Record = Annotated[
    Union[
        MetricRecord, FindingRecord, EventRecord, HeartbeatRecord,
        TopologyRecord, ActionResultRecord,
    ],
    Field(discriminator="type"),
]


class PayloadEnvelope(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, allow_inf_nan=False, populate_by_name=True
    )
    # 'schema' shadows a BaseModel attribute -> use an alias on the wire
    schema_: Literal["vaxline.v1"] = Field(default=SCHEMA, alias="schema")
    payload_id: UUID7
    collector_id: CollectorId
    seq: Annotated[int, Field(ge=1)]
    region: Region
    sent_ts: UtcTs  # sealed time; immutable across retries
    redactions: NonNeg
    redactions_by_rule: dict[RuleName, NonNeg] = Field(default_factory=dict)
    records: Annotated[list[Record], Field(min_length=1, max_length=MAX_RECORDS)]

    def to_json_bytes(self) -> bytes:
        return self.model_dump_json(by_alias=True).encode()


Payload = PayloadEnvelope
