# BlueLock — Tech Stack & Features Overview

**BlueLock** is a local-first, tamper-evident monitoring and AI operations platform for India's Electronic Vaccine Intelligence Network (eVIN) cold-chain infrastructure. It monitors vaccine refrigerators, freezers, backup power, and cellular links without ever letting patient records, staff identities, or facility credentials leave the clinic.

---

## 1. Tech Stack (Explained Simply)

BlueLock is split into two parts: an **On-Site Collector** at the vaccine store/clinic, and a **Regional Control Room** in the cloud/data center.

### On-Site Collector (Tier 1 — Inside the Clinic)
- **Python 3.12+ (`asyncio`) & FastAPI:** The lightweight brain running on a local mini-PC or gateway. It polls sensors and receives logs continuously without blocking, and serves a local web page (`:9090`).
- **Pydantic v2:** A strict "bouncer" at the exit door. Every piece of data must match an exact allow-list (`vaxline.v1`) before leaving the clinic—if anything unexpected or raw appears, it blocks the entire message.
- **Presidio + spaCy + Regex/Entropy Scanners:** Automatic privacy scrubbers that spot and erase patient/beneficiary names, Aadhaar/ABHA IDs, staff phone numbers, and SIM/API secrets before data leaves the building.
- **SQLite (WAL mode):** A reliable local file database on the clinic gateway that stores:
  - Raw logs locally (`raw.db`)
  - A tamper-evident SHA-256 hash-chained receipt book (`egress.db`)
  - An offline outbox (`outbox.db`) that holds data safely when cellular internet drops.
- **eVIN Simulator (`FastAPI`):** A built-in lab tool (`:8090`) that mimics real vaccine refrigerators, power feeders, cell towers, and fault scenarios for testing.

### Regional Control Room (Tier 2 — State/Regional Server)
- **nginx (mTLS / TLS 1.3):** The security gatekeeper (`:8443`). Only clinics with a valid, signed digital certificate can connect, and every connection is encrypted.
- **FastAPI (`ingest-api`, `control`, `api`):**
  - `ingest-api` receives clinic summaries and verifies the clinic's certificate matches its tenant/region.
  - `control` manages clinic certificates, enrolment, and revocation.
  - `api` (`:8000`) powers the control room dashboard and login (`JWT` tokens).
- **NATS JetStream:** A fast, reliable message queue that buffers incoming clinic data and automatically removes duplicates if a clinic replays data after an internet outage.
- **PostgreSQL + TimescaleDB (with Row-Level Security):** The central time-series database. Row-Level Security (RLS) enforces strict database-level isolation so one state or district can never read another's data.
- **Python AIOps Engine (`scikit-learn`, `River`):** The anomaly-detection and correlation brain that learns normal temperature/power patterns, spots gradual compressor drift early, and groups related failures into one root-cause incident.
- **React + TypeScript + Vite:** The modern web interface powering all three dashboards (Regional Control Room, Collector Local Proof UI, and eVIN Simulator Lab).

---

## 2. Current Features

### Cold-Chain & Network Monitoring
- **eVIN Equipment Telemetry:** Tracks Ice-Lined Refrigerator temperatures (`ilr_temp_c`, nominal `+2.0°C` to `+8.0°C`), deep freezers (`freezer_temp_c`, `-25.0°C` to `-15.0°C`), compressor duty cycle (`compressor_duty_pct`), and door-open duration (`door_open_sec`).
- **Power & Cellular Backhaul Health:** Monitors grid power (`grid_power_up`), inverter battery percentage (`inverter_battery_pct`), cellular signal strength (`modem_rssi_dbm`), WAN latency (`wan_latency_ms`), packet loss (`wan_packet_loss_pct`), and gateway health.
- **Four-State Health Model:** Automatically classifies every clinic, device, and link as **Excellent**, **Good**, **Fair**, or **Poor** with clear plain-language reasons.

### Privacy-First Security & Tamper-Evident Audit
- **Zero Patient/Staff Data Leakage:** Strips beneficiary names, Aadhaar/ABHA IDs, staff phone numbers, and SIM/APN credentials on-site before anything crosses the network.
- **HMAC-SHA256 Pseudonymization:** Replaces real device serials and operator IDs with keyed pseudonyms (`dev:<hex>`, `op:<hex>`) that only the clinic can re-identify locally.
- **Fail-Closed Egress Policy (`vaxline.v1`):** Any unapproved or raw field is blocked at Stage 6 and recorded as `blocked` in `egress.db`.
- **SHA-256 Hash-Chained Egress Proof:** Every sent or blocked payload is cryptographically chained to the previous one, preventing silent suppression or retroactive tampering.
- **Mutual-TLS & Tenant Isolation:** Enforces TLS 1.3 client certificates at `nginx`, binds `tenant_id` to the certificate, and enforces PostgreSQL Row-Level Security (`force_rls`).
- **Rogue Polling Detection:** Flags repeated unauthorized local Modbus/HTTP polling attempts (`poll_spoof`) at the edge.

### Offline Resilience
- **Store-and-Forward Outbox:** During rural cellular blackouts, Tier 1 buffers 10-second summaries in `SQLite WAL` (`outbox.db`).
- **Zero-Loss, Zero-Duplicate Replay:** When connectivity returns, buffered summaries replay oldest-first and `NATS JetStream` + PostgreSQL deduplicate by `payload_id` with zero sequence gaps.

### AIOps Correlation & Human-Approved Playbooks
- **Door-Open False-Positive Suppression:** Ignores brief `+1°C` temperature bumps from normal stock-handling door openings (`< 120s`) that recover quickly.
- **Gradual Compressor Drift Detection:** Combines persistence rules, streaming anomaly scoring, and ML baselines to catch slow warming trends before vaccines spoil (`> 8.0°C`).
- **Topology Root-Cause Correlation:** Uses the district power/tower graph (`config/topology.yaml`) to collapse downstream alerts into a single root-cause incident (e.g., tracing 4–7 affected Cold Chain Points back to a Substation Feeder B outage or Cell Tower Block-C blackout) with plain-language explanations.
- **Human-Approved Civic Playbooks:** Recommends auditable actions—`dispatch_mobile_cold_box`, `alert_telecom_apn_failover`, and `schedule_compressor_maintenance`—requiring human approval before execution.

### Interactive Dashboards & Fault Lab
- **Regional Control Room (`:8000`):** Fleet health, active incidents with evidence traces, metrics, service/topology map, delivery ledger, and live tenant-isolation/residency verification.
- **Collector Local Proof UI (`:9090`):** Side-by-side view of raw clinic logs vs. redacted/hash-chained egress receipts, outbox buffer depth, and local re-identification.
- **eVIN Simulator Lab (`:8090`):** One-click fault injection (`feeder_power_drop`, `cellular_blackout`, `compressor_drift`, `raw_patient_pii_injection`, `door_open_spike`, `poll_spoof`) and automated trust-boundary tests.
