# HA08 Aqara Devices Extended

## Architecture and evidence

This change set starts from upstream v1.5.2 and commit `90171bd8d6d037b231c78df51f112187457f2a68`.
It keeps the `ha_aqara_devices` domain, config entries, registry identifiers, authentication, account topology and the separately deployed RocketMQ Bridge v1.1.2. Operation depends on the Aqara Open API v3 and cloud push. The project retains upstream attribution and the MIT license.

The device inventory combines the account list with the hub's child list by device ID. The China M1S joins the existing parent discovery path. Explicitly mapped leak sensors and C3 motors remain visible even if Aqara omits their parent. Independently supported devices keep their own platform and IDs. The virtual curtain group supplies no resources.

The generic catalog path sends an empty `resourceId` for a full-model query and sends the requested ID for a single-resource query. It rejects explicit model mismatches at the catalog and resource levels and deduplicates resource IDs. The new models use fixed mappings for documented reads. Access flags alone cannot distinguish useful read telemetry from safe writes.

Upstream PR #90 covers `lumi.gateway.aeu01` and `lumi.gateway.agl002`. Its direct alarm status writes and RGB encoding are technical references. The different model IDs, access flags and firmware prevent treating those tests as proof of Chinese firmware command behavior. AqaraBridge was reviewed as a comparison for the cloud and device model. Its RocketMQ runtime and credential workflow are independent from this fork's existing bridge.
See [upstream PR #90](https://github.com/Darkdragon14/ha-aqara-devices/pull/90), [AqaraBridge](https://github.com/HerbertGao/AqaraBridge), [Home Assistant cover developer documentation](https://developers.home-assistant.io/docs/core/entity/cover/) and [Aqara Open API documentation](https://opendoc.aqara.com/). The cloud proxy blocked the direct documentation sites. The Home Assistant cover documentation was read from its source repository and the Aqara resource evidence came from the supplied API catalog.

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

The alarm, doorbell and music command interfaces are deferred. The catalog includes alarm tones 0–8 and documented default command 10000. Music additionally includes 10–15, 20–29 and 101–130. A candidate tone list or reported write-access bit does not establish finite timer semantics, channel isolation or alarm ownership. There is no siren action contract until those are qualified, and no automatic audio writes.

### Leak sensor `lumi.sensor_wleak.aq1`

| Resource | Meaning | Entity and current behavior |
| --- | --- | --- |
| 3.1.85 | Leakage status | Enabled moisture binary sensor. 0 dry, 1 wet, invalid or missing unknown |
| 8.0.2007 | Zigbee link quality | Enabled diagnostic measurement, raw integer 0–255 |
| 8.0.2008 | Battery voltage | Enabled diagnostic voltage measurement. Millivolts × 0.001, e.g. 3045 mV → 3.045 V |
| 8.0.9001 | Low battery | Enabled diagnostic battery binary sensor |
| 8.0.2041 | Reported model | Optional disabled diagnostic sensor |

All are read-only. An invalid push value is ignored, and a partial poll with missing moisture reports unknown. A wholly unsuccessful refresh can mark the entities unavailable. None of those paths fabricates a dry transition. Link quality is unitless and battery state comprises voltage and the low-battery flag.

### Curtain C3 `lumi.curtain.acn04`

| Resource | Meaning | Entity and current behavior |
| --- | --- | --- |
| 14.2.85 | Movement command and status | Deferred. Confirm physical semantics for 0, 1 and 2 and leave auto/toggles gated |
| 1.1.85 | Opening percentage | Read by native Curtain cover. Physical direction remains a hardware acceptance item |
| 13.4.85 | Motor operation | Cover opening and obstacle feedback, plus diagnostic status code. 0 off, 1 opening, 2 stopped, 3 obstructed |
| 1.35.85 | Motor speed | Read-only diagnostic, valid range 1–100 |
| 4.3.85 | Hand-pull start | Read-only binary diagnostic |
| 4.2.85 | Movement polarity | Read-only diagnostic. 0 forward, 1 reverse |
| 4.1.85 | Travel calibration | Read-only binary diagnostic. Writing 0 deletes calibration |
| 0.1.85 | Full travel time | Read-only duration diagnostic in seconds |
| 8.0.2007 | Zigbee link quality | Read-only unitless diagnostic, 0–255 |
| 8.0.8101 | Name | Deferred resource control. Device registry uses discovery metadata |
| 8.0.8112 | Opening side | Read-only diagnostic. 1 left, 2 right, 3 both sides |

The feedback cover advertises no movement features and makes no closing inference. Inspect `obstacle_detected` on the Cover entity for a confirmed obstruction. The `app.group.curtain` catalog is empty. After individual movement features pass acceptance, use **Settings → Devices & services → Helpers → Create helper → Group → Cover group** and select the two actual Cover entities from the entity registry. The group delegates actions to individual covers and offers no guarantee of synchronized travel. Current feedback covers cannot provide grouped actuation.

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

- Initial reads use the existing coordinators. The explicitly mapped devices and A100 family keep the five-minute sanity polling interval even when SSE is open. Existing integrations for other models retain their earlier polling policy. Startup commands only read and subscribe.
- On SSE disruption the bridge manager checks consumer health and restores the existing subscription set before reconnecting, using exponential delay. Malformed SSE JSON is discarded. Aqara HTTP 429 responses start a per-client cooldown, honoring integer `Retry-After` seconds and increasing a local delay on repeated limits. It does not retry writes on ambiguous transport outcomes. Existing single-resource fallback can still produce bursts when the cloud rejects a batch.
- `last_successful_cloud_read` on model-specific monitoring entities is the UTC time at which at least one requested value was validated. It does not prove a sleepy device was physically online when the cloud answered, nor that every resource is fresh. No absence-of-transition timeout is applied to the moisture sensor. Historical SSE snapshots are skipped for explicitly mapped models. Batched values with parsed timestamps have per-resource ordering. Untimestamped samples cannot be ordered reliably.
- Aqara polling and push are separate sources without a comparable observation timestamp on every payload. Sources may temporarily disagree and regular reads may replace push values. The HA coordinator can delay scheduled polling as push updates arrive. These limits need field validation beyond a connected but silent SSE test. Transport health and physical device offline detection remain separate.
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

## Installation, acceptance and rollback

1. Review the branch and run the local checks below. Prepare an isolated Home Assistant test installation and back up its configuration, custom component files and registries. Use the existing Aqara Open API credentials and bridge binding within the authorized test installation. Avoid concurrent consumers if they would contend for the same Aqara subscription.
2. Install only the branch's `custom_components/ha_aqara_devices` folder in the test configuration and restart Home Assistant. Keep the bridge version, native Aqara scenarios, Apple Home, Ajax, Zigbee bindings and existing config entry intact. Confirm there are 12 physical devices, each available parent link is correct, the existing A100 Pro entities retain their mapping, and the virtual group does not create entities.
3. For each of the eight leak sensors, observe dry → wet → dry in a controlled test. Compare voltage and LQI against Aqara and verify four enabled monitoring entities per sensor. Confirm native leak alarming continues independently. Disconnect the bridge, restore it and repeat with an SSE connection that delivers no events. Check cloud polling, unknown states, and the absence of synthetic dry notifications.
4. Enable the test M1S RGB light and try bounded brightness, RGB, off/on, smart mode and readback failure. Confirm actual color and brightness locally, and confirm setup/reload stays silent. Qualify finite-duration units, tone tables, channel independence and native alarm precedence on authorized isolated hardware before implementing any audio writes. Keep alarm stop deferred if ownership remains indistinguishable.
5. For both C3 units, operate the motor through native onsite controls to establish the orientation of 0% and 100%, opening/closing behavior, movement bit meanings and position update timing. Confirm obstacle reporting using the manufacturer's safe acceptance procedure. Qualify open, close, stop, target position, timeout behavior and setting ranges before enabling HA writes. Do not clear calibration. Verify the group only after individual actuation is accepted.
6. On the A100 Pro test repeated identical door occurrences, reconnect and restart. Confirm native lock state and existing sensors remain intact. Verify old snapshot data never triggers the new live event and confirm production automations remain unchanged.
7. For rollback, stop the test instance, restore the v1.5.2 component files and restart using the retained config entry. Restore the pre-test registry backup if exact pre-test entity registration is required. Confirm A100 Pro state and live upstream behavior before ending the rollback. Production deployment requires separate approval.

## Review map and release proposal

| Change set | Files and reason |
| --- | --- |
| Discovery and catalog | `__init__.py`, `const.py`, `child_devices.py`, `api.py`, `device_info.py` recognize the China M1S, attach children or preserve them without known topology, validate catalogs and register stable devices |
| Monitoring and UI | `sensor.py`, `sensors.py`, `binary_sensor.py`, `light.py`, `cover.py` expose model-specific measurements and native platform contracts |
| Recovery and events | `bridge_specs.py`, `push.py`, `api.py`, `event.py`, `events.py` maintain initial/fallback reads, restore subscriptions and separate live A100 Pro events from observed state |
| Language and validation | `translations/en.json`, `translations/ru.json` add entity translations, and the existing test files add discovery, value, request, platform and recovery coverage |
| Maintainer documentation | This document and the README link cover the HA12 contract and review, installation, acceptance and rollback |

Proposed review build tag after validation is `v1.5.3-dev.1`. The installed manifest remains v1.5.2 until an actual fork release is approved. Proposed release notes cover China M1S discovery and opt-in RGB control, leak telemetry, C3 feedback, A100 Pro live events and SSE recovery. Sound and motion commands require a later hardware-qualified change.

Consider upstreaming the empty resource ID/model validation, strict leak telemetry and polling/reconnection fixes as small independent changes after review. Discuss the model-specific actuator contract separately with hardware evidence. Preserve the parent project's attribution and open any review request in the fork first.

To reproduce the local test and syntax checks from the repository root:

```bash
.venv/bin/python -m pytest -q tests
.venv/bin/python -m compileall -q custom_components tests
git diff --check
```

The baseline had 58 passing tests. The review tree has 77 passing tests, including all baseline tests. Python compilation, diff whitespace checks and selected Ruff syntax and undefined-name checks passed. Local Hassfest reported one integration and zero invalid integrations. A Home Assistant 2024.6.0 container imported the integration and verified representative properties of the native Light, Cover and Event entities using synthetic state. The local HACS action stopped before validation because its GitHub token was absent. Mock-based checks verify software behavior with synthetic responses. The cloud setup uses no production credentials and runs no hardware acceptance.
