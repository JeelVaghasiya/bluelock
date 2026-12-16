"""Log generators: eVIN facility logs (with patient/staff PII & SIM/APN secrets on injection) and sshd syslog lines.

Deliberately includes patient/beneficiary text, staff phone numbers, device serials, and SIM/APN credentials
on injection so Tier 1's privacy firewall must scrub/pseudonymise them before anything crosses hop H2.
"""
from __future__ import annotations

import numpy as np

from .sites import Site

PATHS = ["/api/evin/stock", "/api/evin/telemetry", "/api/logger/sync", "/login", "/api/coldchain/status"]

# Fake-but-realistic secrets & PII for Tier 1 redaction verification
SECRETS = [
    ("aws_access_key", "upload failed: credentials AKIAIOSFODNN7EXAMPLE rejected by s3 for bucket backups"),
    ("github_token", "POST /login token=ghp_x8Kq2LmN4pR7sT9vW1yZ3bC5dF6gH8jK0aB2 user {user}"),
    ("bearer", "proxy forwarded Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ7dXNlcn0ifQ.c2lnbmF0dXJlLXZhbHVl"),
    ("password_kv", "db connect retry host=db-01 user=app password=Sup3rS3cret!2026 timeout=5s"),
    ("slack_token", "notify webhook using xoxb-2481-5520-aZ8kQ2mN7pL4vR9t failed with 403"),
    ("card", "payment declined card=4111 1111 1111 1111 exp=12/29 for {user}"),
    ("url_credentials", "fetching config from https://svc_backup:hunter2pass@config.acme.internal/v1"),
    ("pem_private_key", "loaded key -----BEGIN PRIVATE KEY----- MIIEvQIBADANBgkqhkiG9w0BAQEFAASC -----END PRIVATE KEY-----"),
    ("sim_apn_cred", "gprs reconnect failed apn_pass=VaxGprs#2026 sim_pin=849201 logger_id=LOG-PUNE-01"),
]

EVIN_PII_LINES = [
    ("patient_pii", "immunization sync leak: beneficiary=Aarav Sharma abha=27-4411-8822-1190 phone=+91-9876543210 vaccine=BCG at ccp_phc_01"),
    ("staff_contact", "ANM Priya Deshmukh mobile=9822011223 inspected ilr_unit_01 device_serial=ILR-MH-90821 operator_id=OP-4412"),
    ("sim_apn_cred", "modem ppp0 dial error apn_pass=EvinSimSecret99! evin_api_key=ghp_x8Kq2LmN4pR7sT9vW1yZ3bC5dF6gH8jK0aB2 on gateway_01"),
    ("aadhaar_leak", "beneficiary_id=4111 2222 3333 patient_name='Sunita Kulkarni' mother_name=Kavita Patil logged by coldchain_op=OP-7731"),
]


def app_log(rng: np.random.Generator, site: Site, host: str, app: str) -> dict | None:
    r = rng.random()
    user = site.users[int(rng.integers(0, len(site.users)))]
    ip = site.internal_ips[int(rng.integers(0, len(site.internal_ips)))]
    if r < 0.25:
        return {"level": "debug", "msg": f"cache lookup key=session:{int(rng.integers(1e5, 1e6))} hit"}
    if r < 0.45:
        return {"level": "info", "msg": f"GET /healthz 200 in {int(rng.integers(1, 4))}ms"}
    if r < 0.80:
        ms = int(rng.lognormal(3, 0.4))
        return {
            "level": "info",
            "category": "coldchain",
            "msg": f"Modbus poll ok on ilr_unit_01 device_serial=ILR-PUNE-001 operator_id=OP-104 in {ms}ms",
        }
    if r < 0.94:
        path = PATHS[int(rng.integers(0, len(PATHS)))]
        ms = int(rng.lognormal(3, 0.4))
        return {"level": "info", "msg": f"GET {path} 200 in {ms}ms user={user} from {ip}"}
    if r < 0.98:
        return {"level": "warn", "category": "coldchain", "msg": f"door sensor pulse on {host} took {int(rng.integers(12, 35))}s for user={user}"}
    return {"level": "error", "category": "power", "msg": f"inverter voltage sag detected on {host} request_id={rng.integers(1e8, 1e9)}"}


def secret_log(rng: np.random.Generator, site: Site, which: str | None = None) -> tuple[str, dict]:
    if which:
        cands = [s for s in SECRETS if s[0] == which] or SECRETS
    else:
        cands = SECRETS
    rule, msg = cands[int(rng.integers(0, len(cands)))]
    user = site.users[0]
    return rule, {"level": "error", "msg": msg.format(user=user)}


def pii_injection_logs(site: Site) -> list[dict]:
    return [
        {"level": "error", "category": "coldchain", "host": "district_store_01", "app": "evin-poller", "msg": msg}
        for _tag, msg in EVIN_PII_LINES
    ]


def sshd_line(ts_syslog: str, host: str, kind: str, user: str, ip: str, pid: int) -> str:
    port = 40000 + pid % 20000
    if kind == "fail":
        return f"<38>{ts_syslog} {host} sshd[{pid}]: Failed password for {user} from {ip} port {port} ssh2"
    if kind == "invalid":
        return f"<38>{ts_syslog} {host} sshd[{pid}]: Failed password for invalid user {user} from {ip} port {port} ssh2"
    return f"<38>{ts_syslog} {host} sshd[{pid}]: Accepted password for {user} from {ip} port {port} ssh2"
