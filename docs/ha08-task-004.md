# HA08 dev.4 review and operating contract

For dev.5, see the [native scene action contract and migration](ha08-task-005.md).

This is a commissioning build for Aqara M1S China and A100 Pro. It keeps the integration domain, existing entities, curtain support, leak journal, and account entry. No runtime dependency is added. The physical evidence below was supplied with Task 004. Software checks use synthetic data.

## Evidence and decisions

| Capability | Evidence | dev.4 behavior |
| --- | --- | --- |
| M1S first-generation China, firmware 4.5.20_0023.0024 | dev.3 loaded on HA 2026.12.1 and found all 12 physical devices. RGB control and Aqara Home synchronization were confirmed on hardware. | Existing RGB entity and write path are retained. |
| M1S Doorbell, GuitarClassic and a custom recording | Native Aqara Home scenes reported Music tone 10, 22 and 101 respectively, volume 10, 10 and 12, duration 0 and Music status 1. | One action prepares Music values and requests one start. The direct Open API command sequence is a commissioning candidate. |
| M1S Alarm and Music status | Alarm status 1 was about 24 days old on a silent hub. Music status 1 also persisted after playback. The 14.2 Doorbell channel supplied no values during the tests. | Status is the timestamped report. Current audio output remains unconfirmed. The new action writes only 14.3 and uses both Alarm and Music reports to guard the start. |
| M1S custom slots | The action catalog lists 101–130. Aqara Home supports up to five installed recordings, up to 2 MB each. Slot 101 was heard. | Name up to five installed slots per hub. Names are local labels for the user's installed recordings. The other slots remain unverified. |
| M1S illumination | The trigger catalog contains night-light state, brightness and illumination thresholds, with illumination thresholds up to 80 lux. The reported resources contain no confirmed illuminance measurement. | The release leaves illuminance unsupported. A distinct readable resource and reliable units are prerequisites for a sensor. |
| A100 Pro | Aqara returned `AD.unlock` as action metadata. The gateway's automation unlock permission is disabled. | Existing access state and live-event entities stay read-only. Remote execution remains unverified. |
| Grouped query | One real `query.resource.value` returned multiple `subjectId` rows. An invalid DID was omitted while the overall code was 0. | Each requested device and resource is reconciled independently. |

The three supplied Open API documentation URLs returned HTTP 403 from the cloud environment. The design uses the reported action and query results, the integration's existing write envelope, and inspectable reference source. The server's documented group limits, exact scene execution intent and billing rules remain unverified. [Scene management](https://opendoc.aqara.com/en/docs/developmanual/apiDocument/SceneManagement.html) · [Resource management](https://opendoc.aqara.com/en/docs/developmanual/apiDocument/ResourceManagement.html) · [Request intents](https://opendoc.aqara.com/en/docs/developmanual/apiIntroduction/requestIntent.html) · [Existing reference write format](https://github.com/HerbertGao/AqaraBridge/blob/6f750621996bdd3bbe5f90cc0347440c19e36ac8/custom_components/aqara_bridge/core/aiot_cloud.py#L278)

## HA12 M1S notifications

The new capability is **Commission one-shot Music notifications**, selected per device in **Settings → Devices & services → Aqara Devices Extended → Configure → Actuator commissioning**. It starts unchecked. Existing siren, light and commissioned entities keep their IDs and grants. The new capability has a separate grant. The legacy actions are still commissioning controls with their original channel and status requirements. Use the one-shot action for the reported Music notification path.

Set installed aliases in **Configure → Installed M1S ringtones**. Enter one mapping per line as `101=Local name`, up to five unique slots. Keep the files in Aqara Home. The integration uses the official built-in IDs 0–8, 10–15 and 20–29, with English and Russian selector labels. Alarm-like tones have no default. A quiet first candidate is GuitarClassic, ID 22, at volume 10.

| Action | Data and response |
| --- | --- |
| `ha_aqara_devices.play_notification` | `device_id` from HA, exactly one of `ringtone` and `custom_ringtone`, and integer `volume` 0–100. A custom selection can be an installed slot number or its configured local name. A successful response is `outcome: accepted_unconfirmed`, `ringtone_id` and `one_shot: true`. |
| `ha_aqara_devices.discover_scenes` | Administrator action with response required. Select an M1S or A100 Pro's HA `device_id`, optionally adding a `scene_id` visible in its subject list. Returns display names and scene IDs. |

Example action data for a commissioned isolated hub:

```yaml
action: ha_aqara_devices.play_notification
data:
  device_id: replace_with_the_ha_device_id
  ringtone: "22"
  volume: 10
response_variable: notification_result
```

The action first reads timestamped Alarm and Music reports and the Music parameters. Ordinary calls require both status values to be recent zeros, with a 60-second local commissioning threshold. A more recent known active observation blocks the call. Fresh status 1 is a reason to stop even on an isolated hub. Missing or invalid status or time blocks all calls. When the statuses are historical, an administrator can use `isolated_manual_check: true` in a direct manual call on a physically checked, isolated test hub. The option is for bench commissioning. The cloud preflight cannot prove that a native trigger will stay idle between requests. Keep this capability disabled on a production safety hub while coexistence is unverified.

The chosen software sequence sends needed writes individually to duration `14.3.113=0`, tone `14.3.85` and volume `14.3.1000` in that order. It then verifies the values and newer sample times for changed parameters, rechecks sound status, and sends `14.3.111=1` once. The existing envelope is `write.resource.device` with a list containing a subject and its resource/value records. The order of native scene reports does not establish vendor execution order. Software treats each step as independent, keeps shared Music setting changes visible, and leaves an uncertain or rejected step for manual inspection. Cloud acceptance leaves physical playback unconfirmed. A timeout can mean the write applied, so repeated calls and auto-retries are inappropriate. A later status 1 gives no measured duration or assurance of audibility.

The catalog describes `AD.lumi.gateway.music` with `PD.musicIndex` and volume default 40, and `AD.customize_music` with `PD.CustomizeMusic` and volume default 30. Those are capability descriptors. The HA action requires its own explicit volume. System volume 44 and native Alarm volume/duration were unchanged in the observed scenes. Music and Alarm coexistence needs independent physical acceptance. Global stop `AD.lumi.gateway.stop_ringtone_light`, alarm parameter changes for notifications, and combined `AD.lumi.gateway.alarm` with flashing light are outside this action. The corridor-light open/close identifiers have ambiguous labels and are left as catalog evidence. Existing verified RGB resource behavior remains the light control path.

## Polling, ordering and local quota measurements

**Configure → Grouped polling** sets local ceilings. Defaults are two devices and 24 resource pairs per HTTP request. Available ranges are 1–12 devices and 1–64 resource pairs. They are scheduler limits, based on a conservative two-device default and bounded resource payloads. They carry no claim about Aqara's maximum. M1S, leak, curtain and A100 Pro intervals are configured separately between 60 and 3600 seconds, each defaulting to 300 seconds. Other account devices retain their prior coordinator behavior.

The group scheduler coalesces due devices and owns regular refresh for these resources even while SSE is connected. HA's manual refresh queues a group refresh with a 30-second minimum gap per device. Rows must match both the physical subject and a requested resource. A device omitted by a successful batch has a failed cloud observation. A partial device keeps its accepted prior values, with current coverage shown in diagnostics. Mixed batches can get at most two isolated-device probes per sweep in response to omission or explicit resource rejection, with a 15-minute cooldown per device. That path sends one bounded group per device. HTTP 429, authentication or transport failure causes no fan-out. Actuator prerequisite and verification reads are independent, explicit work.

Each observation carries the original reported sample time, receipt time, source, subject, resource and validity. The grouped path compares sample timestamps, rejects older values and preserves newer push detected while a query runs. Untimed legacy samples remain unordered. For sample time bounds, a report from the future beyond the clock-skew tolerance provides no ordering. Known ordered state has precedence over unsequenced reports. A fingerprint window suppresses replay of the same state report. Live A100 door events use occurrence identity, so two delivered events with different IDs can be identical in value. Polling and history never synthesize live occurrences.

Cached dry moisture can be legitimate last-known state. Only an ordered live dry report closes a persisted wet alarm. Historical timed wet that precedes a persisted resolution is ignored. A wet report with unknown ordering can still raise an alarm conservatively. The alarm survives reload and restart independently of measurement state. A recent battery or signal sample and an old moisture report on one device do not make its moisture current. On that path, inspect the downloaded per-device poll coverage and transport checks. Physical freshness is unknown.

Enable the diagnostic **Local API requests today** sensor in HA if a dashboard needs it. It is disabled by default and sampled by HA rather than publishing on every request. `today` and `this_month` contain attempts, successes, failures, HTTP 429 responses, distinct incoming bridge message IDs and processed live resource reports. Download diagnostics also includes daily and monthly breakdowns by API intent. The private ledger retains up to 62 days and 24 months. Counting starts when an integration entry attempts HTTP, and a retry is another attempt. A success requires HTTP 2xx and Aqara code 0. Non-successes include uncertain timeouts and application-level rejects. Readable partial data can count as a successful HTTP request while one device failed. Counters are persisted on a short deferred save and normal unload, so abrupt process failure may lose recent counts. The persistent last-4096-message deduplication window stores digests only and is excluded from diagnostics. Each live report with subject and resource IDs is counted once per presented row, even if the message ID repeats or is absent. Startup snapshots and heartbeats are excluded. Config-flow login traffic preceding a loaded entry is outside this ledger.

For the reported 12 physical devices on aligned default schedules, a sweep can fit into six requests with the default limits, compared with 12 individual reads. At 288 sweeps/day that is about **1,728 attempts/day** or **51,840 attempts in 30 days**, before fallback, requests for other device classes, auth work, actions and pushes. Splitting on resource ceilings or using offsets and different intervals changes that estimate. The scheduler adds at most two fallback reads per sweep, subject to cooldown and the separate auth-retry policy. The user's reported shared allowance was 100,000 monthly and 2,000,000 cumulative. Both request and push usage contribute. On December 10, Account Overview showed five December API requests and 751 pushes. Project Overview showed 567 requests, including 487 resource queries, and 1,056 pushes. The 563 successful and four failed requests appeared in the project data. Refresh timing and billing units remain unknown.

To estimate account impact, record the local monthly snapshot and the official detailed project counts at the start of an idle test window spanning several polling cycles. Keep other traffic and schedules known, note any push or action activity, and record the same counters again. Use UTC for the local ledger and note the portal's displayed date range. Wait for the portal figures to settle and compare deltas separately for query intent and push. Try one-device versus grouped reads on equal windows, keeping their resource sets constant. Treat the slope and any differences as measurements with a lag, and never equate one grouped HTTP attempt with one official charge. Portal access remains manual.

## Scene permissions and A100 Pro

The reported subject-scoped scene list returned a localized scene. The detail query returned 708, which is consistent with a deleted scene or insufficient permission. The linkage subject list was empty. The admin reader uses the subject list to scope detail reads and surfaces 708 as `deleted_or_not_authorized` without retrying the permission error or obtaining another scope. List visibility alone does not establish execution rights. The position-based parameter schema, visibility of API-created scenes, and linkage execution permission could not be confirmed from accessible material. Treat them as separate research. Any future scene execution would require an explicit scene/device allowlist, independently verified grant and manual commissioning. This release contains no scene execution, editing or linkage mutation.

The set of 19 A100 Pro trigger definitions is reported hardware evidence. The complete parameter schema for all 19 was not supplied, so the following map limits HA to evidence-backed resources. Aqara automation trigger IDs describe predicates and carry no implied RocketMQ subscription resource ID.

| Trigger family | Current HA evidence and limit |
| --- | --- |
| Locking, unlocking and lock state | `13.88.85` supports read-only reported lock/door state. `13.18.85` reports the method when provided. Neither establishes a writable bolt entity. |
| Inside/outside opening | Keep the existing reported door/method entities. They do not establish an independently reliable side-specific occurrence. |
| Door closed, door ajar, door-not-closed timeout, tampering | `13.17.85` supports the existing door codes and live occurrences. The timeout, knock and attempted-break-in reports are distinct. A broader Aqara tamper trigger is not mapped without a confirmed code. |
| Fingerprint, password, NFC, registered credentials and one-time passwords | The existing read-only method and slot entities cover the reported data. A slot number is a local association, not a PIN, biometric template or proof that a named person opened the door. |
| Lock timeout, away mode and repeated verification failures | Catalog metadata only. No additional HA resources or live events are assigned. |

Leave device enrollment, credentials, Apple Home and Home Key with the native ecosystem. A future label layer could map a slot number to a local label under the HA administrator's explicit configuration, scoped by lock and method. Persist only the slot and alias, let the administrator remove stale aliases, and exclude names from logs, diagnostics and public event data. Slot assignment can change on the vendor side. dev.4 keeps the existing entities and does not add this alias layer.

The authorized remote-control design stays disabled at the design stage. First confirm the official supported authority, region, firmware, gateway policy and an execution intent with a vendor-approved test app. `AD.unlock` metadata and an unlock method label establish neither remote execution nor remote locking. Verify locking as a separate capability. A later explicitly authorized implementation should bind one administrator-approved device and action to its config entry, request a one-use confirmation per call, prevent unattended execution, and audit only time, action type and outcome. It should use one request, no retry after ambiguity, and distinguish a cloud ACK from a newer observation of the bolt that correlates to the request.

For later hardware commissioning, start with a spare lock on a bench with direct access and a mechanical key. Verify the official permission contract and the refusal behavior while the gateway permission is disabled. Keep existing native access available and the production gateway setting unchanged. A separately authorized vendor-supported execution trial would require observer confirmation of the actual bolt position, a newly timed correlated report, and separate outcomes for denial, timeout and success. Revoke the isolated test grant after the trial. This task does not enact such a trial.

## Install and rollback for review

Use the [hardware checklist](ha08-hardware-acceptance.md) on an isolated Home Assistant instance. Back up the config entry and registries. Stop HA and replace the single `config/custom_components/ha_aqara_devices` directory with the checked-out dev.4 files. A local archive can be built with `git archive --format=zip --output=/tmp/ha08-dev.4.zip HEAD custom_components/ha_aqara_devices`. Restart with the same entry and credentials, verify entities and start with no new Music grant. Keep one HACS-managed copy and avoid an automatic HACS update that overwrites the staged files. Rollback restores the saved dev.3 directory with the same domain and entry. New options and the extra local usage ledger remain inert in dev.3. Restore a full configuration backup if exact registry rollback is required. Neither a HACS publication nor a production deployment is part of this build.

The acceptance boundary remains the unverified direct audio and alarm coexistence paths, scene detail permissions, physical A100 Pro actuation, and the [bridge's upstream event loss](ha08-bridge-event-proposal.md).

## Software validation

The baseline had 98 tests and 147 subtests. dev.4 passes 115 tests and 147 subtests. Offline Home Assistant runtime and lifecycle checks passed on Core 2024.6.0 and 2026.12.1. They cover setup of the synthetic 12-device inventory, grouping, action registration, commissioning, reload, unload and restart, including alarm and usage persistence and absence of startup writes. The tests use synthetic API records and do not establish command execution on hardware.

Hassfest and Ruff's `E4,E7,E9,F` checks passed. Ruff's expanded defaults also report import ordering, exception handling and other style findings across the repository. The local Python test environment dependency audit found no known vulnerabilities. Bandit reported existing findings, including the MD5 used in Aqara's vendor-defined request signature. The HACS validation result is tracked in Draft PR #1.
