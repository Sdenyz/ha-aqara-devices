# BRIDGE-002 · design and validation

[Operator guide, compatibility, migration, rollback and hardware plan](ha08-bridge-002.md)

## Storage decision

**A, one versioned HA record**, with a small writer around HA's private atomic file primitive. The incident map, deduplication evidence, disposition of possible effects, recovery and processed checkpoint change together. There is one writer per config entry. No delayed writer or shutdown-only save can overwrite it.

The public `Store.async_save` API cannot express the necessary receipt. In [Core 2024.6.0](https://github.com/home-assistant/core/blob/2024.6.0/homeassistant/helpers/storage.py#L423) and [Core 2026.12.1](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/helpers/storage.py#L517) the stop path can defer work. Both implementations default to `atomic_writes=False`. Their write handlers can return in read-only mode and catch and log serialization and write errors ([2024.6](https://github.com/home-assistant/core/blob/2024.6.0/homeassistant/helpers/storage.py#L522), [2026.12](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/helpers/storage.py#L624)). A corrupt load can look like an absent record after quarantine. A successful await alone gives insufficient evidence to advance.

`safety.py` reads the same HA envelope directly in the executor, validates it and calls [write_utf8_file_atomic](https://github.com/home-assistant/core/blob/2026.12.1/homeassistant/util/file.py#L18) with `private=True`. The inspected POSIX atomicwrites path syncs the temporary file, replaces the destination and syncs its directory. Errors reach the writer. Mode 0600 was checked on Linux. A crash before replacement leaves the previous record available. A crash after replacement can leave the complete new record even if the caller saw an error. On ambiguous failure the still-running client holds the old receipt, retains wet observations, restores uncommitted clears and retries conservatively. On restart it checks the record and relatches coverage. There is no separate crash interval between a committed incident and its checkpoint.

This establishes a local processing boundary under the filesystem's semantics. It cannot establish survival of host power loss, write-cache behavior, volume rollback, physical-media failure or correct hypervisor barriers. There is no multi-process writer lock or protection against a malicious local writer. A file identity check before replacement catches unexpected changes between writes. Private snapshots and loss of both storage files remain operational risks. Recheck HA's file helper and envelope before updating Core support.

**B, two independent stores**, would need incident and effect dispositions first, a recoverable intent, idempotent replay of the intermediate state, then a checkpoint and cleanup. Both writers would still need reliable error propagation. **C, a separate SQLite database**, could provide a transaction but would introduce a second schema, connection lifecycle and backup policy for a small bounded workload. Neither improves the short single-record transaction here. Revisit SQLite if measured writes, retained history or inventory size require it.

### Record layout and migration

| Location | Meaning |
| --- | --- |
| `.storage/ha_aqara_devices.leaks.<entry_id>` | Same private HA key, outer version 1, minor 1. `data` remains a map by sensor. Strictly check key, version, duplicate keys, types and ranges. Accept the original dev.7 `wet` and `watermark` without resetting any row. The first v2 enrollment or incident write adds the extension. |
| Per-sensor fields | `wet` is the unresolved alarm. `watermark` bounds automatic resolution. `manual`, `last_wet` (local ms), `count` and `receipt` (SHA-256 over stream, cursor and witness) preserve review requirements and retry evidence. Live wet revisions for in-flight operations are process local. |
| `delivery` version 2 | `owner` hashes the configured URL, region, app, key ID and account identity. The rotating access and Bridge tokens are excluded. `sensors` retains known leak inventory. `checkpoint` names the last processed row. `resume` names an accepted input boundary, `offered` awaits approval, `previous` retains the last displaced position. Each token contains stream, generation, cursor and witness. |
| Disposition and recovery | `reason` latches coverage, `decision` retains the most recent floor decision, `gaps` counts detected interruptions and `processed_at` is local receipt time. The last 256 `seen` digests suppress repeated event effects. Committing a disposition consumes the chance to emit it. No uncertain effect is queued for replay. |
| `checksum` and `.enrolled` | SHA-256 of canonical JSON excluding the checksum detects accidental damage. It is unkeyed. An empty, private JSON sentinel is created after the extended file and before first v2 consumption. It never stores state or a cursor. Its presence detects a missing record or a writer that stripped the extension. |

Invalid, unsupported, quarantined or unreadable storage blocks setup. Missing, replaced or unwritable storage at commit blocks advancement and dispatch. A write failure may itself be impossible to persist. The entry retains the failure in RAM and requires a successful retry. Every v2 start requires review even when no previous failure could be written. A local wet from a poll or legacy batch can be lost on a crash before storage succeeds. There is no replay guarantee for those inputs.

## Wire processing and safety review

The implementation was checked against the [protocol and reviewed Java sources](https://github.com/Sdenyz/aqara-rocketmq-bridge/tree/d68264ed117963cebd432c930a9ed156e46e2414), including EventJournal, JournalStore, Report, Checkpoint, ReliableController, AuthFilter, RocketMqMessageParser and RocketMqHealth, and the accompanying audit, operations, validation and release notes.

1. `options_flow.py`, `__init__.py` and `push.py` choose one reader for the entry. An owner change pauses v2 before sending a header. `reliable.py` uses the configured bearer header for both routes, disallows redirects and URL credentials, demands HTTP 200 and integer version 2, and probes health at opening and on frames about every 60 s. The health request has a 10 s total deadline. The whole SSE frame has 45 s, including partial lines. Responses are bounded at 256 KiB per frame or health document. Retry jitter is 75–100% of an exponential delay capped at 30 s. Subscription retries are spaced by at least 60 s within one reader.
2. `reliable_protocol.py` checks UTF-8, the pinned single-data-line format, duplicate fields, JSON numbers and types, stream window, canonical tokens, per-page witnesses, positions, original indices, last ID and fixed inclusive replay cut. Only an opening hello or terminal gap can start a response. A heartbeat requires the reader to be at the advertised tip. A data frame has 1–16 contiguous rows. Repeated identical last pages are ignored. Any other discontinuity closes the response. There is no automatic HTTP last-ID cache.
3. A valid hello fixes the replay cut. The parser's position is speculative. The next HTTP request uses only a persisted input boundary or processed checkpoint. A retained generation change needs the exact same stream, cursor and witness and two ordered saves, uncertainty first and new request boundary second. The old processing checkpoint stays intact until actual rows commit. Retention and divergent history persist a pending decision and stop reconnecting until approved. A journal read can proceed during broker loss. If the pinned journal has a transient read failure while still writable, only a handshake can clear its read-failure flag. Require a healthy second probe before accepting data. An unwritable journal remains blocked.
4. The event loop holds one entry lock through projection and the awaited write. Grouped network I/O runs outside it. Poll publication, push, recovery and persistence serialize. The poll records the start time and wet revision before I/O. A wet arriving during a sweep invalidates its dry proof. Polls preserve push ordering and the existing missing-value and agreement checks. The reader drains an in-flight writer under cancellation before releasing the lock. Unload stops tasks and flushes under the same lock. A synchronous safety check rejects a busy writer. A change in connection or wet revision invalidates in-flight scene requests. A dispatched remote action cannot be recalled.
5. Process known leak resource `3.1.85` before the ordinary source watermark. M200 also uses this identifier, so require leak inventory evidence. A wet opens or renews the incident even if the current display stays dry. Missing enrolled sensors block recovery. Untimed, delayed, replayed, retried, recovering or out-of-order v2 wets require review. Typed trait evidence for the same path may raise an alarm but cannot automatically resolve it. An ordinary live dry can resolve an ordinary incident only when strictly newer than its incident watermark, ordered against the current observation and fresh. A poll, snapshot or historical dry cannot resolve one. The previous alarm stays visible through a tentative clear, including a handler or disk error. The dev.7 legacy freshness window remains in force. See the [operator decisions](ha08-bridge-002.md#recovery-decisions) for review after a gap.
6. Validate the frame before applying data. Commit adjacent passive rows through the next moisture observation or page end, so every moisture transition has a separate receipt. A failed segment cannot acknowledge later rows. Passive coordinator values may be visible before commit and can be published again. They carry no authority to clear the recovery latch. Replay applies moisture evidence, consumes event dispositions and leaves other current values to ordinary refresh and live monitoring. The reader suppresses household effects across a page containing wet. All sibling dispositions must be durable before a live occurrence can be emitted. A crash or publication error here can lose an effect by design.
7. The v2 `Report` omits open ID, trigger source, attachment and status code. Successful input is selected in Java. Resource values are strings and spec traits keep JSON types. The A100 Pro door mapping `13.17.85` still validates values 0–5, message ID and nondecreasing time. Require live tail, recovery cleared, zero retries, both Bridge receipt and source times at or after connection, with maximum age 60 s and future allowance 5 s. Replay, uncertain source identity and untimed reports cannot emit occurrences. Equal sibling events with different original indices stay distinct. Digest evidence combines device, resource, source ID and item index. A reused identity can suppress a legitimate effect. The bounded window cannot identify every vendor duplicate ever created.
8. Redacted reports are consumed without applying values. IDs `13.42.85` through `13.46.85` and credential-like resources have no v2 value. Do not infer a user, access method or grant from omitted fields. Existing queryable state and Recorder history need independent access controls. The new private record contains sensor IDs and continuity evidence, no raw lock values, source IDs, endpoint strings or credentials. Diagnostics provide aggregates and allowlisted reasons. Protect plain HTTP links against interception. No unlocking, upload, valve or alarm override was added.

### Bridge follow-up before production

`RocketMqMessageParser.parseDetailed` accepts a non-null scalar resource value, then `text(item, "value")` converts blank text to null. `Report.from` can consequently project a non-redacted null for an ordinary resource, contrary to the documented string contract. A source item with `"value":" "` is sufficient. This client rejects the page and retains its prior checkpoint. Do not skip the row. In a separate BRIDGE-001 correction, reject blank resource text before appending, surface the rejected or partial ingestion interruption, specify how to recover already persisted rows and add a real wire regression. No Bridge repository change is included here.

## Cost and scope of validation

The default schedule remains 300 s per monitored device class. Each grouped call targets at most two devices and 24 resources by default. Twelve devices require at least six calls if all are due and fit. Splitting, missing data and enabled resources affect actual counts. Existing per-client concurrency of four, the 429 cooldown, token refresh, a maximum of two isolated fallback calls per sweep and the 900 s per-device fallback cooldown are unchanged. Recovery brings the same due times forward at most once per 300 s per entry instance and respects the 30 s refresh guard. A reload creates a new instance. There is no extra steady-state Aqara loop. The v2 health checks visit the Bridge. Only legacy batches use the existing Bridge message estimates in `usage.py`. V2 delivery counts are separate. HTTP counts are local attempts, never a vendor billing statement.

### Synthetic storage results

Linux cloud workspace, overlay filesystem, two-CPU quota, 8 GiB memory limit, Core 2026.12.1, Python 3.14.10. Eight synthetic incident records and a full 256-digest window. Each case warmed up for 30 commits then measured 500 with `tests/ha_storage_probe.py`. The timer covers local snapshot, submission, serialization, private atomic write and completion. It excludes parsing, Java, networking and HA platform callbacks.

| Rows per commit | File bytes | Median ms | p95 ms | p99 ms | CPU ms/commit | Linux write_bytes/row |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 10,963 | 1.686 | 2.549 | 4.235 | 0.929 | 12,288 |
| 16 | 10,964 | 1.692 | 2.613 | 4.386 | 0.966 | 768.5 |

Batching up to the page boundary amortizes passive traffic. Sixteen moisture observations still cause sixteen writes. The kernel counter is process I/O accounting, with no estimate of SSD wear or physical write amplification. Bursts, slow storage and eviction under replay need target measurements. A child process exited immediately before or after HA's atomic write. Restart recovered the old pair or the new pair, never a mixed incident and receipt.

### Checks

| Check | Local evidence |
| --- | --- |
| dev.7 before edits | 168 tests and compilation passed. Real Core runtime and lifecycle smoke passed on both versions. |
| dev.8 | Python 3.12.14 with pytest 9.0.3 passed 241 tests and 179 subtests. Compilation and whitespace checks passed. Tests include every pinned gap reason plus malformed responses, auth, lost and retained history, repeated generations, cursor and witness disagreement, empty enrollment, polling races, storage faults, cancellation and effect suppression. |
| Real Core | 2024.6.0 on Python 3.12.14 and 2026.12.1 on Python 3.14.10 passed runtime, setup, options default, 12-device fixture, grouped refresh, dev.6 registry migration, scene lifecycle, reload, unload and restart. Compared all fixture entity IDs through the transport switch and restart, inspected the full diagnostic export, and read the resulting wet map through a version-1 HA Store. |
| Java loopback | Built the pinned service and [1.1.2](https://github.com/Darkdragon14/aqara-rocketmq-bridge/tree/382898d7dc570a403491ac2f0f399e9124051738) from source with JDK 17 and Maven 3.9.11. Both passed against both real Core runtimes. The launchers use real Spring HTTP servers, parser, auth and SSE, with SQLite on v2. Synthetic inputs exercise legacy snapshot and live data, v2 unauthorized health, hello, replay, redaction, heartbeat, paired live knocks, readiness gap, receipt reuse, an open incident across Core restart and a dry sent while offline. No production credentials or broker connections. |
| Fault review | An earlier dry-poll merge obscured a valid legacy dry transition. During a second review, a handler failure after projecting dry could expose a premature clear. Both were corrected and tested. The original lifecycle fixture called the projection helper directly and timed out on both Cores after the second correction. It now exercises the real legacy dispatch and commit barrier, with the same alarm assertions. |
| Lint and manifest | Official Hassfest container validated one integration with zero invalid. Ruff 0.14.10 default checks passed. Ruff 0.17.7 defaults still report the same 122 findings as dev.7 after comparing file, rule and message without line numbers. No repository-wide cleanup. |
| Security | Bandit reported the same eight findings as dev.7, including the vendor API's existing MD5 signature and seven low findings. The signing algorithm remains unchanged. pip-audit found no known advisory for the resolved integration requirement pycryptodome 4.8.0 and six pinned Python check packages. detect-secrets flagged translation and configuration names, fixture hashes and a synthetic URL. No live secret was identified. |

The Java builds skipped their own unit suites. This is a client interoperability test. The RocketMQ runner is disabled during launch, readiness is supplied locally and Aqara API calls are simulated. No live broker, vendor quota or delivery guarantee, real account, physical device, alarm priority, audible output, production registry, HA OS, Proxmox power cut, long-duration load, full transitive HA/Java/container security audit or physical downgrade was tested. Dependency and runtime setup required local test extras and sequential Core runs. See the fork PR for the actual GitHub Actions results.

### Repeat on an isolated host

From this repository run the following with Python 3.12 and pytest 9.0.3.

```sh
python -m pytest -q
python -m compileall -q custom_components tests
ruff check custom_components tests
git diff --check
```

Use separate fully provisioned Core environments with their matching frontend and platform dependencies. For the optional loopback test build each specified Bridge in its own disposable copy with `mvn -f service/pom.xml -DskipTests package`. Unpack the executable Spring Boot JAR with `jar xf` in a separate directory for each build. Point the two variables below at the real extracted directories containing `classes` and `lib`. Run from the integration repository, one Core at a time, with JDK 17 on PATH and a free local HA HTTP port.

```sh
export PYTHONPATH=.
export HA08_BRIDGE_CLASSES=/path/to/pinned/BOOT-INF
export HA08_LEGACY_CLASSES=/path/to/legacy/BOOT-INF
python tests/ha_runtime_smoke.py
python tests/ha_lifecycle_smoke.py
python tests/ha_storage_probe.py
```

The storage probe needs Linux procfs. It terminates only its own temporary child processes. The lifecycle script skips Java when the variables are unset. Check for both Bridge success lines. Do not run this fixture inside an active HA installation.

## Maintenance

Keep the existing license, config entry domain, unique IDs, native scene ownership, API signing and refresh paths intact. Isolate future Darkdragon14 changes on a separate comparison branch. Review upstream diffs in setup, coordinator specs, event mapping, polling, authentication and storage before porting any change. Check Report projection and the source binding against the exact Bridge revision. Re-run dev.7 regressions, both Core runtimes, both wire fixtures, storage and fault tests, ID comparison, dependency scans and isolated hardware acceptance before promotion.

Inherited workflow review covered path-filtered Python 3.12 tests and compilation, HACS validation and Hassfest on push and PR, plus release packaging on published releases. The validation workflows reference mutable action branches. No workflow was changed. This fork-local draft is for review only.
