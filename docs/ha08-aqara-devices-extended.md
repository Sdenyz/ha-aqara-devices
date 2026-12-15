# HA08 Aqara Devices Extended

## Architecture and evidence

This change set starts from upstream v1.5.2 and commit `90171bd8d6d037b231c78df51f112187457f2a68`.
It keeps the `ha_aqara_devices` domain, config entries, registry identifiers, authentication, account topology and the separately deployed RocketMQ Bridge v1.1.2. Operation depends on the Aqara Open API v3 and cloud push. The project retains upstream attribution and the MIT license.

The device inventory combines the account list with the hub's child list by device ID. The China M1S joins the existing parent discovery path. Explicitly mapped leak sensors and C3 motors remain visible even if Aqara omits their parent. Independently supported devices keep their own platform and IDs. The virtual curtain group supplies no resources.

The generic catalog path sends an empty `resourceId` for a full-model query and sends the requested ID for a single-resource query. It rejects explicit model mismatches at the catalog and resource levels and deduplicates resource IDs. The new models use fixed mappings for documented reads. Access flags alone cannot distinguish useful read telemetry from safe writes.

Upstream PR #90 covers `lumi.gateway.aeu01` and `lumi.gateway.agl002`. Its direct alarm status writes and RGB encoding are technical references. The different model IDs, access flags and firmware prevent treating those tests as proof of Chinese firmware command behavior. AqaraBridge was reviewed as a comparison for the cloud and device model. Its RocketMQ runtime and credential workflow are independent from this fork's existing bridge.
See [upstream PR #90](https://github.com/Darkdragon14/ha-aqara-devices/pull/90), [AqaraBridge](https://github.com/HerbertGao/AqaraBridge), [Home Assistant cover developer documentation](https://developers.home-assistant.io/docs/core/entity/cover/) and [Aqara Open API documentation](https://opendoc.aqara.com/). The cloud proxy blocked the direct documentation sites. The Home Assistant cover documentation was read from its source repository and the Aqara resource evidence came from the supplied API catalog.

Task 003 updates are described in the [readiness review](ha08-production-readiness.md) and [hardware acceptance checklist](ha08-hardware-acceptance.md).

Task 004 updates Music notifications, grouped polling and API diagnostics in the [dev.4 contract](ha08-task-004.md).

Task 005 defines the native scene notification and maintenance actions in the [dev.5 HA12 contract](ha08-task-005.md).

## Resource and entity contract

The following tables account for the 41 physical-model resource IDs supplied with the task. The IDs for inherited entities and config entries stay in their existing namespaces. New monitoring entities continue the child unique ID pattern `<did>_child_<resource-id>`, the night light uses `<did>_night_light`, the feedback cover uses `<did>_curtain_cover` and the door event uses `<did>_live_door_event`. Home Assistant assigns the actual entity IDs.

### China M1S `lumi.gateway.acn004`

| Resource | Meaning | Entity and current behavior |
| --- | --- | --- |
| 14.1.85 | Alarm tone | Diagnostic sensor, disabled by default |
| 14.1.111 | Alarm status | Diagnostic sensor, reported code |
| 14.1.113 | Alarm duration | Diagnostic sensor, disabled by default |
| 14.1.1000 | Alarm volume | Diagnostic sensor, disabled by default |
| 14.2.85 | Doorbell tone | Diagnostic sensor, disabled by default |
| 14.2.111 | Doorbell status | Diagnostic sensor, reported code |
| 14.2.113 | Doorbell duration | Diagnostic sensor, disabled by default |
| 14.2.1000 | Doorbell volume | Diagnostic sensor, disabled by default |
| 14.3.85 | Music tone | Diagnostic sensor, disabled by default |
| 14.3.111 | Music playback status | Diagnostic sensor, reported code |
| 14.3.113 | Music duration | Diagnostic sensor, disabled by default |
| 14.3.1000 | Music volume | Diagnostic sensor, disabled by default |
| 14.7.111 | Night light state | Native RGB light, off/on for 0/1, unknown for toggle and smart mode |
| 14.7.85 | Night light ARGB | RGB channels of the same light |
| 14.7.1006 | Night light brightness | Brightness of the same light, 0–100 mapped to HA 0–255 |
| 14.11.85 | System volume | Diagnostic sensor, disabled by default |
| 8.0.2026 | Wi-Fi RSSI | Enabled diagnostic signal-strength sensor, dBm |

The RGB light is disabled by default for manual test opt-in. It accepts standard light on/off, RGB and brightness actions. It checks current mode before writing, serializes commands issued through the entity, and checks cloud readback. The cloud API has no conditional-write primitive in this implementation, so mode changes initiated concurrently in Aqara Home could race the check. Reported readback is cloud state. Confirm physical light output during acceptance.

The opt-in playback and configuration entities are described in the [actuator contract](#actuator-contract-and-commissioning). The catalog includes alarm tones 0–8 and default command 10000. Music additionally includes 10–15, 20–29 and 101–130. This commissioning profile accepts the restricted tone sets in the contract. Timer units, channel isolation and native alarm precedence still need physical verification.

### Leak sensor `lumi.sensor_wleak.aq1`

| Resource | Meaning | Entity and current behavior |
| --- | --- | --- |
| 3.1.85 | Leakage status | Enabled moisture binary sensor. 0 dry, 1 wet, invalid or missing unknown |
| 8.0.2007 | Zigbee link quality | Enabled diagnostic measurement, raw integer 0–255 |
| 8.0.2008 | Battery voltage | Enabled diagnostic voltage measurement. Millivolts × 0.001, e.g. 3045 mV → 3.045 V |
| 8.0.9001 | Low battery | Enabled diagnostic battery binary sensor |
| 8.0.2041 | Reported model | Optional disabled diagnostic sensor |

All are read-only. An invalid push value is ignored, and a partial poll with missing moisture reports unknown when wet has not already been established. An incomplete or failed read preserves a known wet state until a valid dry observation arrives. Other readings can become unavailable. Task 003 stores an independent unresolved leak alarm across restart. A restored historical alarm does not restore moisture telemetry. None of those paths fabricates a dry transition. Link quality is unitless and battery state comprises voltage and the low-battery flag.

### Curtain C3 `lumi.curtain.acn04`

| Resource | Meaning | Entity and current behavior |
| --- | --- | --- |
| 14.2.85 | Movement command and status | Opt-in open, close and stop candidates using 0, 1 and 2 |
| 1.1.85 | Opening percentage | Cover position feedback and independently gated position command |
| 13.4.85 | Motor operation | Cover opening and obstacle feedback, plus diagnostic status code. 0 off, 1 opening, 2 stopped, 3 obstructed |
| 1.35.85 | Motor speed | Diagnostic sensor and independently gated Number, valid range 1–100 |
| 4.3.85 | Hand-pull start | Read-only binary diagnostic |
| 4.2.85 | Movement polarity | Read-only diagnostic. 0 forward, 1 reverse |
| 4.1.85 | Travel calibration | Read-only binary diagnostic. Writing 0 deletes calibration |
| 0.1.85 | Full travel time | Read-only duration diagnostic in seconds |
| 8.0.2007 | Zigbee link quality | Read-only unitless diagnostic, 0–255 |
| 8.0.8101 | Name | Deferred resource control. Device registry uses discovery metadata |
| 8.0.8112 | Opening side | Read-only diagnostic. 1 left, 2 right, 3 both sides |

The cover defaults to feedback only and advertises only the movement actions granted for that device. It makes no closing inference. Inspect `obstacle_detected` on the Cover entity for a confirmed obstruction. The `app.group.curtain` catalog is empty. After individual movement features pass acceptance, use **Settings → Devices & services → Helpers → Create helper → Group → Cover group** and select the two actual Cover entities from the entity registry. The group delegates actions to individual covers and offers no guarantee of synchronized travel. Group actuation requires commissioning the corresponding action on each member.

### A100 Pro `aqara.lock.acn001`

| Resource | Meaning | Entity and current behavior |
| --- | --- | --- |
| 13.88.85 | Door lock status | Existing sensor and state values 1–8 |
| 13.17.85 | Door event | Existing last-event sensor and separate live event entity |
| 13.18.85 | External unlocking method | Existing telemetry sensor |
| 13.42.85 | Fingerprint user ID | Existing telemetry sensor |
| 13.43.85 | Password user ID | Existing telemetry sensor |
| 13.44.85 | NFC user ID | Existing telemetry sensor |
| 13.45.85 | HomeKit Bluetooth user ID | Existing telemetry sensor |
| 13.46.85 | Temporary password user ID | Existing telemetry sensor |

The live event emits `door_opened`, `door_closed`, `timeout_without_closing`, `knock_on_the_door`, `attempted_break_in` and `door_ajar`. It accepts batch events with an Aqara message ID and a millisecond timestamp up to 60 seconds old or 5 seconds ahead, and starts accepting occurrences at the current SSE connection time. Snapshots, duplicate message occurrences and older ordered occurrences are ignored. Event occurrences have no user identity attributes. The old last-event sensor remains observational telemetry. Existing access identifiers are opaque slot IDs. There is no new lock write path or battery entity.

## Recovery and privacy

- The leak, China M1S and C3 coordinators have an independent sequential polling sweep, approximately every five minutes plus the duration of a sweep. It survives frequent SSE traffic and is canceled on entry unload. A100 family and other inherited devices retain their existing polling policy.
- On SSE disruption the bridge manager checks consumer health and restores its subscription set before reconnecting, with exponential delay. Malformed SSE JSON is discarded. Aqara HTTP 429 responses start a per-client cooldown. The existing single-resource fallback can still expand a rejected batch into several reads.
- Every accepted wet/dry transition is published separately. A dry event with an ambiguous timestamp cannot close an unresolved wet alarm. For explicitly mapped devices, timed push samples older than a prior timed sample for that resource are discarded, and cached SSE snapshots are skipped. A cloud request preserves validated push values received after it started, while still updating its other resources. Aqara's value API supplies no comparable per-resource sample time, so a cached cloud reading returned by a later-started request can still disagree with push.
- Use **Download diagnostics** on the integration entry. Bridge health checks, the current SSE connection state and receipt of a batch or snapshot are reported separately from the last attempted and successful cloud reads and the last valid push per monitored device. Diagnostics omit credentials, device identifiers and state values.
- `last_successful_cloud_read` is when at least one requested resource validated. Physical freshness stays unknown because the cloud can answer from cache and a sleeping sensor can remain silent. A wet indication can remain visible during an outage, but monitoring and native safeguards are still needed.

- API request/response logging now omits payload bodies, and bridge errors no longer include response bodies or the bridge URL on the connected path. Existing unrelated legacy diagnostic paths should still be treated as potentially sensitive. Turn off verbose logging in production and remove identifiers and history before sharing logs. Fixtures and examples contain synthetic values only.

## HA12 examples

These are illustrative fragments. Replace placeholder entity IDs with actual IDs from the test installation. Building HA12 dashboards or cross-system automations is outside this change set.

Use a wet-only trigger. Handle unknown/unavailable separately so the interface never displays those values as dry.

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.replace_with_leak_entity
    to: "on"
```

For live door occurrences use the event entity and its event type. Do not use the last-event sensor as an occurrence trigger.

```yaml
triggers:
  - trigger: state
    entity_id: event.replace_with_live_door_event
conditions:
  - condition: template
    value_template: "{{ trigger.to_state is not none and trigger.to_state.attributes.get('event_type') == 'door_ajar' }}"
```

After the night light is accepted and explicitly enabled, use native actions for visual notifications.

```yaml
actions:
  - action: light.turn_on
    target:
      entity_id: light.replace_with_night_light
    data:
      brightness_pct: 25
      rgb_color: [48, 112, 255]
```

## Actuator contract and commissioning

Use **Settings → Devices & services → Aqara Devices Extended → Configure → Actuator commissioning**. Select one isolated test device and grant only the capability being tested. Grants start empty, are matched against both the device ID and model, and are rechecked at the command boundary. Saving or revoking grants reloads the entry. Setup, restoration and polling can read resources without granting or starting audio or motion.

| Model and entity | Native HA action | Commissioning capability and behavior |
| --- | --- | --- |
| M1S alarm `siren` | `siren.turn_on` | `alarm_play`. Tone, volume and duration service arguments require their respective setting grants |
| M1S doorbell and music `button` | `button.press` | `doorbell_play` or `music_play`. Uses current validated channel settings |
| M1S tone `select` | `select.select_option` | One `<channel>_tone` grant. Numeric option strings, 0–8 for alarm and doorbell and 10–15 or 20–29 for music |
| M1S volume and duration `number` | `number.set_value` | One `<channel>_volume` or `<channel>_duration` grant. Volume 0–100 and candidate duration 1–10; siren action volume uses 0–1 |
| C3 `cover` | `cover.open_cover`, `cover.close_cover`, `cover.stop_cover`, `cover.set_cover_position` | Independent `cover_open`, `cover_close`, `cover_stop` and `cover_position` grants |
| C3 speed `number` | `number.set_value` | `curtain_speed`, integer 1–100 |

New standalone actuator entities use `<did>_ha08_<capability>` as their unique ID; the existing cover, light and monitoring unique IDs are retained. Use the entity registry to obtain actual entity IDs. Siren stop, system volume, lock and calibration commands have no commissioning grant. In particular, Aqara reports no alarm ownership marker or atomic “start only if idle” operation. All three sound statuses must report idle immediately before a sound command. Unknown or active sound blocks playback and setting writes. A native trigger can still race the cloud preflight. Keep M1S sound capabilities off on a device responsible for operational protection until independent hardware qualification.

### M1S protocol and test order

The provisional request writes settings and verifies cloud readback before a separate start write to the selected channel's `*.111` status. Setting changes requested in a siren call can persist in the hub and affect subsequent native playback. Record the original settings and restore them through Aqara's supported controls at the end. A network timeout or partial acceptance can also leave settings changed. Check physical state before repeating anything.

1. On an isolated unit with a local means to interrupt audio, read the idle statuses and original tone, volume and timer. Grant each tone, volume and duration setting separately. Test a candidate tone known from the table, low volume, and duration 1. Verify readback and the native app's value. Confirm that no setting change starts sound.
2. Grant `doorbell_play` only. Use `button.press` once. Confirm only the doorbell plays, and measure actual duration until it stops on its own. Revoke the grant. Repeat separately for `music_play` with tone 10, if available on this firmware.
3. Grant `alarm_play` only after confirming the isolated unit's native alarm precedence. Start once with the native siren action using the validated settings. Observe the actual output and cessation. Start a native alarm through the supported controls and verify that an HA request is rejected without a write; confirm native alarm behavior independently. Turn off the native alarm using those controls. Revoke test grants.
4. Record hub model, firmware, resource acknowledgements, observed channel, elapsed time, and native behavior. A successful ACK or readback alone cannot establish timing or channel isolation.

Upstream PR #90 demonstrates separate writes for M1S alarm and music playback and related-model duration, tone and volume settings. The China catalog identifies the doorbell channel but its start write and both channel and timing semantics remain unverified. [Upstream PR #90](https://github.com/Darkdragon14/ha-aqara-devices/pull/90)

### C3 protocol and test order

1. Use a secured test area and keep native stop accessible. Grant `cover_stop` first and verify candidate command `14.2.85=2` during a short movement initiated from the native controls. A failed or uncertain stop is a reason to halt the tests and use the native controls.
2. Grant `cover_open` and `cover_close` one at a time. Separately verify `14.2.85=0` and `14.2.85=1` move in the advertised directions. Confirm the meaning of zero and 100 in feedback. If orientation differs, revoke the affected grants.
3. Grant `cover_position` only after checking direction and stop. Request one intermediate position while the curtain is idle, calibrated and unobstructed, and compare physical travel and feedback. The request writes `1.1.85` in the range 0–100.
4. Grant `curtain_speed` separately. Record the old value. Write one nearby approved value while stopped and verify the readback and behavior in a controlled run. Restore the original setting and revoke commissioning grants. Verify missing readiness and obstruction prevent open, close, position and speed commands. Stop remains callable without a readiness read when separately commissioned.

AqaraBridge maps the C3 model to `14.2.85` for the 0/1/2 operation commands and `1.1.85` for position. Its running-status resource differs, so this fork keeps the C3 feedback seen in our catalog. These references support request construction. Direction, speed, behavior under obstruction and physical completion require the commissioning run. [AqaraBridge C3 mapping](https://github.com/HerbertGao/AqaraBridge/blob/6f750621996bdd3bbe5f90cc0347440c19e36ac8/custom_components/aqara_bridge/core/aiot_mapping.py#L813) · [AqaraBridge Cover commands](https://github.com/HerbertGao/AqaraBridge/blob/6f750621996bdd3bbe5f90cc0347440c19e36ac8/custom_components/aqara_bridge/cover.py#L27)

## Installation, acceptance and rollback

1. Review the branch and run the local checks below. Prepare an isolated Home Assistant test installation and back up its configuration, custom component files and registries. Use the existing Aqara Open API credentials and bridge binding within the authorized test installation. Avoid concurrent consumers if they would contend for the same Aqara subscription.
2. Install only the branch's `custom_components/ha_aqara_devices` folder in the test configuration and restart Home Assistant. Keep the bridge version, native Aqara scenarios, Apple Home, Ajax, Zigbee bindings and existing config entry intact. Confirm there are 12 physical devices, each available parent link is correct, the existing A100 Pro entities retain their mapping, and the virtual group does not create entities.
3. For each of the eight leak sensors, observe dry → wet → dry in a controlled test. Compare voltage and LQI against Aqara and verify four enabled monitoring entities per sensor. Confirm native leak alarming continues independently. Disconnect the bridge, restore it and repeat with an SSE connection that delivers no events. Check cloud polling, unknown states, and the absence of synthetic dry notifications.
4. Enable the test M1S RGB light and try bounded brightness, RGB, off/on, smart mode and readback failure. Confirm actual color and brightness locally, and confirm setup/reload stays silent. Use the M1S commissioning procedure above to qualify duration units, tone tables, channel isolation and native alarm precedence. Alarm stop remains excluded while ownership is ambiguous.
5. For both C3 units, operate the motor through native onsite controls to establish the orientation of 0% and 100%, opening/closing behavior, movement bit meanings and position update timing. Confirm obstacle reporting using the manufacturer's safe acceptance procedure. Use the C3 commissioning procedure above to qualify stop, open, close, target position and speed independently. Do not clear calibration. Verify the group only after individual actuation is accepted.
6. On the A100 Pro test repeated identical door occurrences, reconnect and restart. Confirm native lock state and existing sensors remain intact. Verify old snapshot data never triggers the new live event and confirm production automations remain unchanged.
7. For rollback, stop the test instance, restore the v1.5.2 component files and restart using the retained config entry. Restore the pre-test registry backup if exact pre-test entity registration is required. Confirm A100 Pro state and live upstream behavior before ending the rollback. Production deployment requires separate approval.

## Review map and release proposal

| Change set | Files and reason |
| --- | --- |
| Discovery and catalog | `__init__.py`, `const.py`, `child_devices.py`, `api.py`, `device_info.py` recognize the China M1S, attach children or preserve them without known topology, validate catalogs and register stable devices |
| Monitoring and UI | `sensor.py`, `sensors.py`, `binary_sensor.py`, `light.py`, `cover.py` expose model-specific measurements and native platform contracts |
| Recovery and events | `bridge_specs.py`, `push.py`, `api.py`, `event.py`, `events.py` maintain initial/fallback reads, restore subscriptions and separate live A100 Pro events from observed state |
| Review corrections | `monitored.py` and `diagnostics.py` reconcile push and polling and report redacted connection data. `actuators.py`, `options_flow.py`, `siren.py`, `button.py`, `cover.py`, `select.py` and `number.py` implement the per-device capability contract |
| Language and validation | `translations/en.json`, `translations/ru.json` add entity translations, and the existing test files add discovery, value, request, platform and recovery coverage |
| Maintainer documentation | This document and the README link cover the HA12 contract and review, installation, acceptance and rollback |

The manifest and HACS display name identify the fork as Aqara Devices Extended. The Task 002 review version was `1.5.3-dev.2`, with the integration domain, existing unique IDs and upstream attribution preserved. Review this version in Draft PR #1 before any release decision.

Consider upstreaming the empty resource ID/model validation, strict leak telemetry and polling/reconnection fixes as small independent changes after review. Discuss the model-specific actuator contract separately with hardware evidence. Preserve the parent project's attribution and open any review request in the fork first.

To reproduce the local test and syntax checks from the repository root:

```bash
.venv/bin/python -m pytest -q tests
.venv/bin/python -m compileall -q custom_components tests
git diff --check
```

The upstream baseline had 58 passing tests and the first review revision had 77. The Task 002 review tree has 89 passing tests. Python compilation, diff whitespace checks and selected Ruff syntax and undefined-name checks passed. Hassfest reported one integration and zero invalid integrations. The earlier HACS action stopped before validation because its GitHub token was absent.

The offline runtime smoke test passed on Home Assistant 2024.6.0 and 2026.11.3. It checks real Home Assistant entity features, coordinator refresh, the Home Assistant options selector, version ordering, and absence of startup writes. The unit and runtime tests use synthetic responses. A separate commissioning run is required to confirm physical behavior.

To repeat the runtime smoke test on a selected Home Assistant image:

```bash
docker run --rm --network none --entrypoint python \
  --mount "type=bind,src=$PWD,dst=/repo,readonly" \
  -e PYTHONPATH=/repo -w /repo \
  ghcr.io/home-assistant/home-assistant:2026.11.3 tests/ha_runtime_smoke.py
```
