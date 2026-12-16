# HA08 BRIDGE-002 · operator guide for 1.5.3-dev.8

This is a development build for an isolated test system. Native Aqara alarms and the independent Ajax layer remain in service. HA does not control water flow. A dry reading says nothing about events lost before the Bridge received them. **Check every protected location before acknowledging an incident.**

- The integration starts at [dev.7, 1e9b002552fd990f7fe53cfff445821701a78678](https://github.com/Sdenyz/ha-aqara-devices/tree/1e9b002552fd990f7fe53cfff445821701a78678) on `ha08/m1s-cn-support`. Work stays on `ha08/bridge-v2-client` in this fork.
- The v2 contract is [BRIDGE-001, d68264ed117963cebd432c930a9ed156e46e2414](https://github.com/Sdenyz/aqara-rocketmq-bridge/blob/d68264ed117963cebd432c930a9ed156e46e2414/docs/ha08/protocol.md). See its [operations guide](https://github.com/Sdenyz/aqara-rocketmq-bridge/blob/d68264ed117963cebd432c930a9ed156e46e2414/docs/ha08/operations.md) before changing the Bridge.
- [Architecture, failure analysis, measurements and test instructions](ha08-bridge-002-review.md) cover the implementation. [Earlier hardware observations](ha08-task-005-2.md) apply to earlier builds.

## Changelog and compatibility

dev.8 adds one optional transport, immediate persistence of incident changes, a recovery action restricted to administrators, English and Russian controls, and redacted diagnostics. Delayed wet reports can now raise an alarm while the current reading stays dry. Existing scene and direct playback paths check delivery safety again before dispatch. Playback blocked for safety is discarded. No new entity, registry migration, grant, lock command, scene creation on setup, or polling interval change is required.

| Integration and Bridge | Expected operation |
| --- | --- |
| dev.7 with 1.1.2 | Reference installation. Legacy latest values, with possible gaps between them. |
| dev.8 with 1.1.2 | Keep **Legacy**. Existing entries and new entries default to this mode. Uses the original `/health` and `/events` routes. |
| dev.8 with BRIDGE-001 | Legacy remains selectable. **Reliable v2** uses authenticated journal replay and requires review on first enrollment and each Core start or entry reload. |
| dev.8 set to v2 with 1.1.2, failed authentication or unsupported v2 | Delivery stays blocked. Fix the configuration or deliberately select the known legacy installation. |
| HA Core | The minimum remains 2024.6.0. Offline lifecycle and Java loopback tests passed on 2024.6.0 and 2026.12.1. Other Core versions and HA OS deployment were not exercised. |

## Prepare and enable

1. On the **test installation**, pause dependent automations. Keep native protection operational. Inventory the device and entity registry, grants, scenes and unresolved incidents. Record the firmware and versions. Stop both applications for consistent private backups of Core configuration including all of `.storage`, component files, Bridge configuration and the whole Bridge journal directory where applicable. Protect these backups as credentials.
2. Use the dev.8 component with the existing entry and legacy setting first. Check the 12 physical devices, 92 existing entity identities, eight leak sensors, two curtains, M1S and A100 Pro against your baseline. The fixture count does not establish the actual registry count. Preserve the scene registry and 300 s settings.
3. Set up BRIDGE-001 separately with persistent storage. Check the owner, network isolation, clock synchronization, bearer credential and journal health. Use a protected internal route or authenticated TLS with a trusted certificate. Disable proxy buffering and caching. A reverse proxy must preserve `Last-Event-ID` and permit idle periods longer than the heartbeat. Do not expose the stream to the internet.
4. In **Settings → Devices & services → Aqara Devices Extended → Configure → Bridge transport**, choose **Reliable v2**. The entry reloads. There is one reader per entry. Verify the actual mode in **Download diagnostics → bridge**. After enrolling in v2, even an explicit switch back to Legacy requires review before playback can resume.
5. Inspect the site, review the evidence below and run the necessary recovery action. Keep downstream automations disabled throughout acceptance. A new entry or a deleted file is never a shortcut to recovery.

## Read the evidence

| In diagnostics | Meaning |
| --- | --- |
| `configured_transport`, `effective_transport`, `legacy_degraded` | The requested mode, the stream actually opened or disconnected, and the absence of journal coverage in legacy mode. |
| `sse_connected`, `subscriptions_accepted`, `broker_ready`, `journal_healthy`, `transport_failure` | The reader, subscription and last observed broker and journal status. Some fields exist only in v2. A connected stream can still be catching up or reading while the broker is offline. |
| `last_processed_at_ms`, `replay_remaining`, `delivery_lag_rows`, `last_delivery_lag_ms` | Local commit time in Unix milliseconds, rows left to the fixed cut, rows behind the latest advertised tip and age since Bridge reception. Clock skew can distort age. The tip can become stale while offline. |
| `frames`, `unique_occurrences`, `replayed_occurrences`, `duplicate_reports`, `broker_retries` | Per-reader totals. Unique counts newly committed journal rows, including replay. Duplicates include repeated pages and suppressed source identities. A broker redelivery can create a new row. See `local_usage` for actual local API attempts. |
| `current_leaks`, `wet_observations`, `unresolved_incidents`, `missing_enrolled_sensors` | Current reading counts, cumulative recorded wet observations, outstanding sensor incidents and missing coordinators. Look at each sensor's moisture and **Unresolved leak alarm** separately. |
| `delivery_uncertain`, `gap_detections`, `recovery_reason`, `required_action`, `reconciled`, `persistence_failure`, `safety_blocked` | The persistent recovery latch, gap count, current reason, next decision, poll evidence, local writer failure and transport safety gate. Repeated faults can coalesce. Scene-specific permission, native alarm and registry checks also apply. |

## Recovery decisions

Use **Developer tools → Actions → Aqara Devices Extended → Review Bridge recovery** (`ha_aqara_devices.recover_bridge`). A direct authenticated HA administrator must select the affected config entry, choose one operation and explicitly confirm. Calls with a parent context, missing user, missing confirmation or a mismatched operation are rejected. Never schedule this action. Each decision applies to the entire selected entry.

| Reason | Response |
| --- | --- |
| `bootstrap`, `restart`, `legacy_selected` | Expect unknown coverage, including an empty journal. Check the installation and wait for reconciliation. |
| `bridge_start`, `readiness_lost`, `invalid_payload`, `partial_message`, `ingestion_failure`, `journal_failure` | Investigate the Bridge. HA records uncertainty, verifies the identical stream, cursor and row witness under a new generation, then reconnects for the retained backlog. Repeated generation changes keep the latch set. |
| `retention` | Some history is gone. Check downtime, retention and local incident history. Compare available readings with the physical sensors and native alarm history. Choose **accept_retention** to request the surviving rows from the offered floor. More eviction can require another decision. |
| `invalid_cursor`, `wrong_stream`, `future_cursor`, `history_changed`, `configuration_changed` | Stop and check the URL, account, project, database, schema and backup lineage. Correct mistakes first. Only when replacement or divergence is understood, choose **reenroll**. A configuration change starts an enrollment without the old header. A terminal offer uses the verified floor. Prior incidents survive both paths. |
| `journal_unavailable` | Repair storage on the Bridge. No safe floor is available. Wait for a successful probe and reconnect. |
| `authentication`, `missing_endpoint`, `subscription`, `broker_unavailable`, `transport_error`, `timeout`, `eof`, `protocol_error`, `recovery_required` | Restore service, authorization, schema and broker readiness. Check Bridge rejection counters. HA retries from its saved position. A repeatedly malformed row requires investigation at the source. |
| `storage_failure` or setup blocked | Stop dependent actions. Check access, disk space, integrity and backup lineage. The writer retries conservatively. After repair retry setup if needed. Preserve corrupt files for investigation and restore a verified private backup while stopped. |

**accept_retention** and **reenroll** only allow reading to continue. Neither resolves an incident. The reader may encounter another gap. Recheck diagnostics after each decision.

Use **acknowledge** only after all of the following hold.

1. The correct connection and subscriptions are healthy. For v2, the broker and journal are healthy, the reader has reached the latest known tip and there is no pending boundary decision.
2. Every enrolled or affected leak sensor is present, enabled and subscribed. Wait for a successful grouped, timestamped dry observation after catch-up and after each sensor's last wet. A missed, older, conflicting or in-flight read can delay review. Wait for the next sweep. Repeated attempts cannot bypass the cooldown.
3. Check every location physically, account for native alarm history, and resolve any actual leak. The action records acceptance of unknown coverage and resolves **all** outstanding incidents for this entry together. It cannot prove that no wet occurred. Verify zero unresolved incidents and a clear gate afterward. Native alarm evidence can still block playback.

Restore a missing sensor or the original account to review its incident. A permanently unavailable sensor with an unresolved alarm needs a supervised offline recovery using verified backups and physical records. There is no remote force-clear. Avoid deleting storage, disabling sensors or fabricating timestamps.

## Rollback

Prefer selecting **Legacy** in dev.8 for a known 1.1.2 Bridge. Wait for a new grouped reconciliation, inspect all locations and explicitly acknowledge the loss of v2 coverage. Legacy cannot recover intermediate reports. Returning to v2 starts another review.

For a code rollback, pause all dependent automations and notification calls, keep native protection active, stop Core and the Bridge and preserve **both** the current and pre-upgrade backups. Record outstanding alarms before changing anything. Restore the exact dev.7 component and compatible Bridge configuration. Keep the latest verified incident map with the same entry identity. dev.7 reads its original map but cannot enforce v2 uncertainty, historical protection or effect suppression. Never replace a newer unresolved incident with an older dry backup. Keep automations off until independent inspection is complete.

A dev.7 save can strip the extension. Preserve the enrollment marker and the archived extended record. A subsequent dev.8 start detects this mismatch and blocks. Reconcile the intervening incident history offline under supervision before restoring a complete consistent copy and re-enrolling as required. Never delete the marker to silence an error. A simultaneous loss of all files cannot be distinguished from first installation locally.

## Isolated hardware acceptance before use

1. Repeat the [existing bench procedure](ha08-hardware-acceptance.md) for discovery, safety, read-only lock monitoring, night light, curtains and scene permissions on spare equipment. Use this guide's stricter restart and gap criteria. Record Core, Bridge, HA OS, storage type and exact sensor and hub firmware. Compare with the earlier China M1S `lumi.gateway.acn004` firmware `4.5.20_0023.0024`. Retest after firmware changes.
2. Repeat with 1.1.2 and then BRIDGE-001. Photograph or log a manufacturer-approved brief wet/dry test on an isolated probe. Compare occurrence, moisture, incident and timed dry evidence. Test every channel. A delayed wet must remain visible even if current moisture reads dry. A normal fresh ordered pair must raise and then resolve the alarm.
3. Interrupt the test network, restart Core while wet, restart the Bridge twice, interrupt broker readiness and test limited retention and divergent backups on disposable copies. Check the reason and operator decision at each step. Simulate read-only/full storage safely on a test volume. Verify zero unsafe clears, skipped failed rows, unintended sound or lock effects. Exercise rollback.
4. Check two benign identical A100 events live and during replay. Verify only fresh live events produce occurrences. Confirm the original scene registrations and grants. After recovery use authorized low-volume trials of built-in tone 10 and installed custom slot 101 at 10%. Verify native alarm priority on this firmware and blocked dispatch during uncertainty. Stop on any unexpected sound, motion, loss of native protection or ambiguous result.
5. Measure poll attempts, cooldowns, replay speed, journal growth, fsync latency and post-reboot state on the intended N150/Proxmox storage stack. Use redacted evidence only. Keep the system in observation mode through a soak and independent safety review. Neither cloud delivery nor physical actuation is guaranteed.
