# HA08 native M1S scene notifications in dev.5 and dev.6

## Scope and evidence

Task 005 starts from `7e2c7e99567e0298aeec42f96e2f96d315504bee`. dev.5 adds a native scene backend for the China M1S (`lumi.gateway.acn004`). Task 005.1 starts from `90170b44d9cb5eecd6a13fcdba35a4918097cbed` and corrects scene detail and position validation in dev.6. The existing HA integration domain, config entry, device registry and entity identities carry forward with the grouped-polling options, leak journal, curtain controls, read-only A100 Pro, API ledger and native RGB entities.

The December 9–15 hardware observations supplied with Task 005 were recorded on M1S Gen 1 firmware `4.5.20_0023.0024`, China Mainland Open API v3, HA Core 2026.12.1 and Aqara RocketMQ Bridge 1.1.2. The developer application created, read and repeatedly ran one scene for built-in tone 10 at volume 10 and one for the installed custom slot 101 at volume 10. No Music or Alarm reset was needed. An API scene reported `localize=1`. Offline operation from an Open API request remains unverified. Native Aqara Home scene listing and detail permissions may differ from developer application permissions. The earlier detail read returned 708.

On that hub, a ringtone scene sent during a physically verified leak alarm returned code 0 while the alarm continued and the ringtone stayed inaudible. A native leak alarm also interrupted custom playback already in progress. These two observations support independent native priority on that firmware. They leave priority on other hardware, other alarm types and other scenes unverified. Alarm `14.1.111` and Music `14.3.111` can stay at 1 after audible playback ends. HA labels these as last reports. A scene execution ACK establishes acceptance by Aqara. Audible output, duration and priority require physical observations.

The official documentation URLs returned HTTP 403 at the proxy. The request envelopes were cross-checked against public SDK source. The December 10 detail response supplied for Task 005.1 is now a regression fixture. Its result omits `positionId`. The action includes `model`, `actionName`, `delayTime: "0"` and `delayTimeUnit: "1"`. dev.6 recognizes those fields and checks the model when supplied. Exact scene and hub IDs, a single Music action, parameter IDs, values, types and units, and zero delay are still required. [Anonymized M1S detail fixture](../tests/fixtures/aqara_m1s_scene_detail.json) · [Aqara Scene Management](https://opendoc.aqara.com/en/docs/developmanual/apiDocument/SceneManagement.html) · [Position Management](https://opendoc.aqara.com/en/docs/developmanual/apiDocument/PositionManagement.html) · [Linkage Introduction](https://opendoc.aqara.com/en/docs/developmanual/appendix/LinkageIntroduction.html)

## Implementation and alternatives

| Area | Implementation |
| --- | --- |
| Wire protocol | `api.py` uses the existing signed Open API client, authentication, request slots, cooldown and counters. `notification_scenes.py` defines exactly one Music action with `subjectId`, `actionDefinitionId` and two `params` entries. |
| Registry and ownership | `scene_registry.py` stores versioned records under the entry and a digest of account, developer app and region. Every record binds the discovered hub and position to a sound, volume, scene ID, action fingerprint and validation state. |
| Safety and execution | `scene_notifications.py` manages provisioning and execution. It shares the hub command lock and checks connected leak sensors, the leak journal and bridge state at admission and at HTTP dispatch. |
| HA access | `actions.py`, `services.yaml`, the options flow and translations expose a filtered M1S device selector, catalog and custom tone choices, separate native enablement and administrator management. |
| Night light | `actuators.py` verifies timestamped reports through the per-device observation logic in `monitored.py`. Existing light state, brightness, RGB codecs and unique IDs are retained. |

| Intent | Request data |
| --- | --- |
| `query.position.info` | Numeric `pageNum` and `pageSize`. Cold provisioning checks the position from the device inventory. A scoped `query.position.detail` with `positionIds` can confirm an exact room if the paged list shows only homes. |
| `query.ifttt.action` | `models` containing the China M1S model. A new scene requires the requested definition in the returned catalog. |
| `config.scene.create` | `name`, explicit `positionId` and `action` containing one item. The action uses the catalog fields below. The create result supplies `sceneId`. |
| `query.scene.detail` | `sceneId`. The scoped scene result must echo the exact scene ID and one matching action. A supplied `positionId` must match the selected position. |
| `query.scene.listByPositionId` | `positionId`, numeric `pageNum` and `pageSize`. Used for reconciliation and for current position evidence when a detail response omits the position. |
| `query.scene.listBySubjectId` | `subjectId`. Used for read-only scene discovery and for a second scoped view during uncertain creation reconciliation. |
| `config.scene.run` | Single `sceneId` from the validated registry record. |
| `config.scene.delete` | Single exact, confirmed `sceneId` for a currently validated integration-owned scene. See removal below. |

The built-in definition is `AD.lumi.gateway.music` with `PD.musicIndex`, type `"0"`, unit `""` and an ID encoded as a string. The custom definition is `AD.customize_music` with `PD.CustomizeMusic` and the same type and unit. Both creation requests include `PD.vol`, type `"1"`, unit `"%"`, with a string value. Detail comparison accepts parameter reordering and known integer/string equivalence while checking the exact IDs, values, units and types. The tested M1S reports `PD.vol` type `"0"` for custom recording detail. dev.7 recognizes this response while preserving the creation request and fingerprint. [dev.7 compatibility](ha08-task-005-2.md#scene-validation-and-dev6-registry-compatibility) · [Scene and action wire format](https://github.com/lvillis/aqara-sdk-rust/blob/a9a417d9c5938aeb5d9b0e0d0e1cc353b261810c/src/api/scenes.rs) · [Action catalog](https://github.com/lvillis/aqara-sdk-rust/blob/a9a417d9c5938aeb5d9b0e0d0e1cc353b261810c/src/api/ifttt.rs) · [Position query](https://github.com/moff4/aqara_capi/blob/2fc730e1b6e99b08404448dd3127466a599e80da/aqara_capi/client/position.py)

Direct resource writes require several reads and writes and can depend on latched Alarm and Music status. The hardware experiments support native scenes for ordinary notifications. Arbitrary scene IDs and automatic discovery-based adoption would give unrelated or edited scenes a path to execute. Creating a new scene for each call would increase requests and leave duplicates after ambiguous replies. The dedicated, allowlisted scene registry uses administrative provisioning and reuses a verified definition.

## Configuration and HA12 actions

In **Settings → Devices & services → Aqara Devices Extended → Configure → Actuator commissioning**, select one M1S and grant **Enable native scene notifications**. This grant starts unchecked, including for entries that had the dev.4 direct Music grant. The action selector filters for the exact China M1S model on both tested HA versions. The backend also checks the loaded integration entry and hub model.

**Installed M1S ringtones** uses the existing local `101=Name` alias configuration. Register up to five installed slots with distinct labels. The action exposes all 25 built-in tones by name. Custom slots use a text field for the configured slot ID or alias because the native HA action selector cannot populate per-hub choices based on another field. Select exactly one audio source and an integer volume from 0 to 100. A different volume uses a different prepared definition.

In **Developer tools → Actions**, run `manage_notification_scene` as an HA administrator. Start with an isolated hub and a quiet tone. The action returns the registration for review and creates a scene only on `prepare` for a missing safe definition. An example using the built-in Doorbell from the supplied experiment follows.

```yaml
action: ha_aqara_devices.manage_notification_scene
data:
  device_id: replace_with_the_ha_device_id
  operation: prepare
  ringtone: "10"
  volume: 10
response_variable: prepared_notification
```

Use the same definition for manual calls and automations. For custom audio use `custom_ringtone: "101"` or the configured alias in place of `ringtone`.

```yaml
action: ha_aqara_devices.play_notification
data:
  device_id: replace_with_the_ha_device_id
  ringtone: "10"
  volume: 10
response_variable: m1s_notification
```

The success response contains `outcome: accepted_unconfirmed`, `ringtone_id` and `one_shot: true`. HA action errors distinguish unavailable telemetry, wet or unresolved leaks, an invalid or inaccessible scene, an expired validation, an authentication failure, throttling and uncertain execution. Review the physical hub before repeating an unknown execution outcome. The legacy bench action is `ha_aqara_devices.play_notification_direct`. It uses the existing experimental grant and conditions. Move prior isolated manual tests to that action. Ordinary notifications use native scenes exclusively.

## Scene management, ownership and retention

1. Use `operation: list` with the hub only to review local registrations. Names and Aqara scene IDs in this administrator response may be private. Downloaded diagnostics contain counts and statuses.
2. Use `prepare` with an exact sound and volume. A missing definition goes through position, catalog and safety checks. HA synchronously commits a unique marker in a private, versioned journal before sending the create call. After an explicit create result, the returned ID and the named single action are read back and validated. Repeated preparation revalidates or reconciles the existing record.
3. An ambiguous creation holds its reserved slot across restart and blocks further creation for that hub. Repeat `prepare` with the original definition to reconcile against both scoped listings and a matching detail. A unique matching ID and verified current position permit recovery. An administrator can also select the exact scene ID in the developer application and pass it to `adopt` with the original sound and volume. An empty or incomplete listing leaves the reservation in place. A developer console or vendor support can establish what happened when both views omit the scene.
4. Use `adopt` with a specific existing `scene_id` and exact sound and volume. HA verifies one compatible Music action on that M1S and confirms the scene's current position. To detach an adopted or recovered registration, set `operation: detach` and repeat the exact `scene_id` as `confirmation`. The corresponding Aqara scene remains in the account.
5. For cloud deletion, use `operation: delete` with the exact registered `scene_id` repeated as `confirmation`. The record must have an original create response from this entry. HA verifies the created name, exact action and current position before writing a durable deletion reservation. A timeout keeps the scene blocked. A subsequent explicit deletion can reconcile a confirmed absence or verify that the exact owned scene is still present. A 708 response alone cannot establish absence. Removal, reload and uninstall leave vendor scenes intact. A renamed or modified scene needs manual review in the authorized developer application.

**Configure → M1S notification scenes** sets a default registry capacity of eight definitions, adjustable from 1 to 24 per account entry. Owned, adopted and unresolved records count toward that limit. This is an integration limit. The vendor's scene and position quotas remain unverified. The store has a versioned, private atomic file in HA `.storage`. An unsupported or corrupt file disables scene operations while other device platforms continue. Back up the file before maintenance, especially if there are unresolved mutations.

Default validation reads detail on every run. Aqara's run intent has no verified scene revision condition, so even this setting has a race between reading detail and dispatching execution. For a developer application with controlled editing access, an administrator can explicitly set an owned-scene validation lifetime from 1 to 300 seconds. During that interval a validated warm run normally makes one `config.scene.run` request. External edits during the window are invisible until validation. Adopted and recovered scenes read detail on every use. Restart clears cached verification. Known changed scenes are blocked. The engine does no scheduled scene reads or writes at startup.

## Position evidence in dev.6

For a scene created by the integration, HA verifies the hub's discovered position before creation, commits a reservation, sends the explicit `positionId`, and records the successful response's scene ID in that scoped registry. Current detail must match that ID, the creation marker and the exact single action for the hub. This proves creation provenance and supports preparation and playback when the current detail omits the position. It leaves current position membership unconfirmed. An explicit position mismatch in a create response leaves the reservation unresolved. An explicit mismatch in detail invalidates the scene.

Adoption, recovery and revalidation of adopted or recovered scenes require independently verified current membership. Deletion requires both the original creation provenance and independently verified current membership. When detail omits `positionId`, the integration checks the requested position's paginated scene list for a row with the exact `sceneId` and an explicit matching `positionId`. The read is bounded to four pages at 50 rows per request and respects the reported total count. An ID or name alone does not establish membership. An incomplete or denied list leaves the position unverified. A conflicting explicit position is rejected. The time spent on the listing counts against the detail-to-dispatch validation window. SDK source confirms the query parameters and pagination. The December 15 operator capture supplied for dev.7 confirms this row shape for the tested room and account. [Room-scoped list fixture](../tests/fixtures/aqara_m1s_room_scene_list.json) · [Position-scoped list request in the public SDK](https://github.com/danielcy/aqara_python_sdk/blob/fcc9d10748cfa1b065c73e48a0b69477b8335d0d/src/aqara_python_sdk/client.py#L54-L67)

If a prior dev.5 preparation saved an owned scene as invalid, run `manage_notification_scene` with `operation: prepare` and the same hub, sound and volume in dev.6. This revalidates the existing scene ID. The registry schema and ownership are unchanged.

### Read-only operator verification

Use this read-only request if another account or firmware leaves current membership unverified. Use the same Aqara developer application and the exact `positionId` assigned to the test M1S in device discovery. Increment `pageNum` if the scene is on a later page.

```json
{
  "intent": "query.scene.listByPositionId",
  "data": {
    "positionId": "<M1S positionId>",
    "pageNum": 1,
    "pageSize": 50
  }
}
```

Share the anonymized response for the page containing the same scene ID as `query.scene.detail`. Preserve the response wrapper, `code`, `totalCount`, and whether the matching row carries `sceneId` and `positionId`. Use consistent placeholder IDs and omit credentials and household names. If the row omits `positionId`, the capture helps determine what evidence the endpoint exposes. Confirmation of current membership for adoption, recovery or deletion remains pending in that case.

## Leak safety and ordering

The safety scope includes discovered sensors paired to the selected hub. An unparented leak sensor discovered under the same entry participates conservatively. Each relevant sensor needs a healthy subscribed bridge connection and a valid dry report corroborated in the current connection. A missing moisture value can invalidate the earlier observation until a subsequent accepted read or live report corroborates it. Age alone does not make a sleeping sensor's last-known dry value unusable. The accepted report is distinct from its receipt time. The persisted wet journal has priority over cached dry reads. A recent Alarm status report can also block a request as a conservative signal.

Each play request is admitted or discarded. A second concurrent request and starts within five seconds are rejected. The engine checks the same safety scope immediately before send, including after token refresh or waiting for an API slot. Wet followed by dry during the request still invalidates admission. Auth code 108 is an explicit rejection and can cause one refresh and guarded reattempt. HTTP failure or timeout with ambiguous execution causes no automatic replay. Error 708 stays a scene visibility error. The cloud, physically later alarms and gaps before HA receive time are outside the transaction boundary.

Aqara Bridge v1.1.2 can coalesce wet then dry and repeated identical lock events before HA receives them. The journal preserves delivered occurrences. A last-value reconciliation read cannot recover an omitted wet occurrence. Leave independent native protection active, and treat notifications as auxiliary. Membership of devices invisible to the Aqara application remains unknown to HA. [Bridge assessment and proposal](ha08-bridge-event-proposal.md)

## M1S night-light confirmation

Upstream PR #90 associates status, packed ARGB and separate brightness with `14.7.111`, `14.7.85` and `14.7.1006`. On the target implementation, assigned power states 0 and 1 allow manual control. Smart mode or other status blocks a write. The earlier code asked for one immediate scalar readback, so a newer push could display the requested state while the read returned the previous value. That is a plausible explanation for the supplied December 15 failure. Its precise hardware cause remains unconfirmed. [Upstream PR #90](https://github.com/Darkdragon14/ha-aqara-devices/pull/90)

The dev.5 transaction checks timestamped mode and values, avoids sending an already reported identical setting, and captures the baseline close to dispatch. After one write it considers post-dispatch push and at most three readbacks within four seconds. A same-timestamp changed push may confirm a transition when receipt and ordering tie it to the current check. An equal-timestamp contradictory cloud row cannot replace accepted push. When brightness is separately requested and confirmed, ARGB's RGB channels can be validated independently. Confirmation updates observed values through the same coordinator watermarks. Acceptance without sufficient telemetry still produces a confirmation error and a diagnostic outcome. The write is never repeated by verification.

## API cost and diagnostics

Keep the existing 4-device, 32-resource, 300-second settings for the supplied installation. For 12 devices, a sweep that fits in three grouped requests uses about 864 routine read attempts/day. Resource boundaries, cohort timing, omitted devices, token refresh, bridge subscription traffic and other actions can increase that total. A cold new definition uses a position read, catalog read, create and detail under a typical available-position response. Strict playback of an owned scene uses detail and run. An optional warm owned-scene execution typically uses run only. Adopted or recovered scenes whose detail omits the position also require the bounded position listing before run.

The supplied December 15 account figures were 6,600 requests and 1,939 pushes, or 8,539 combined against 100,000 monthly, with 1,991,202 remaining cumulative. These include manual tests and provider reporting lag. The existing local ledger counts scene operations by intent and includes all attempted HTTP calls. It provides a local measurement of traffic. The provider's billing method for grouped reads and push usage remains unverified.

Downloaded HA diagnostics include registry size, unresolved mutations, last validation, last notification outcome, the runtime safety-blocked count, authentication health and the existing daily and monthly API intent totals. The block count resets on entry reload. The private registry carries identifiers required to run exact scenes. Raw credentials and registry identifiers are omitted from downloaded diagnostics.

## Migration, pinned installation and rollback

Upgrade uses the same entry, registry, aliases and polling options. dev.4 had no scene registry to migrate. The first successful native management operation persists the new versioned records. The direct-resource grant remains separate. Use a staged Git checkout and an isolated HA instance. Set `HA08_COMMIT` to the full commit from Draft PR #1 and `HA08_CONFIG` to that instance's configuration directory. Back up the configuration and protect the backup as it contains credentials. Review the archived integration before stopping Core.

```bash
HA08_COMMIT='<full reviewed commit SHA>'
HA08_CONFIG='/path/to/isolated-ha-config'
git fetch origin ha08/m1s-cn-support
git cat-file -e "$HA08_COMMIT^{commit}"
HA08_STAGE=$(mktemp -d "$HA08_CONFIG/.ha08-upgrade.XXXXXX")
git archive "$HA08_COMMIT" custom_components/ha_aqara_devices | tar -x -C "$HA08_STAGE"
ha core stop
mv "$HA08_CONFIG/custom_components/ha_aqara_devices" "$HA08_STAGE/pre-upgrade"
if ! mv "$HA08_STAGE/custom_components/ha_aqara_devices" "$HA08_CONFIG/custom_components/"; then
  mv "$HA08_STAGE/pre-upgrade" "$HA08_CONFIG/custom_components/ha_aqara_devices"
  exit 1
fi
ha core start
```

For rollback, pause newly configured notification automations. If restoring dev.4, revoke any experimental direct Music grant first. In dev.4 the original `play_notification` name selects the legacy backend. Stop Core, move the upgraded component aside, restore `pre-upgrade` from the backup directory and restart. Keep the same config entry and current credentials. dev.4 ignores the scene grant and private scene registry. Restoring dev.5 restores its original detail parser. Existing device and entity identifiers, histories, labels and areas are preserved by the entry and registry. Keep the component directory under one update owner while testing.

## Operator procedure for an exposed access token

Use a trusted operator machine and the same authorized region, developer app and account. Pause the integration before a manual refresh to avoid concurrent use of the same refresh chain. A secure backup of the current entry should be available to the operator only. If only the access token was exposed and the refresh token is still trusted, use Aqara's official refresh operation `config.auth.refreshToken` with the existing refresh token. The integration's `AqaraApi.refresh_access_token(force=True)` implements this request and persists the refreshed authorization when used within the loaded integration. For manual recovery while Core is stopped, use the provider's trusted console or an approved local client with output protected. Keep the same OpenID and replace access token, expiry and any rotated refresh token as one entry update. Preserve the existing refresh token when the response omits a replacement. Avoid putting any credential in command history, repository files, screenshots or diagnostics.

Before re-enabling notifications, verify read-only authentication with the same entry. Confirm the exposed token's invalidation with Aqara. Rotation or revocation semantics for a previously issued token are provider-controlled. If the refresh token or app secret was also exposed, or the provider rejects the existing chain, use Aqara's revocation and HA reauthentication flow for the same account. Retain the entity and device registry. Restoring a backup's old refresh token after a provider-side rotation can break the new chain.

## Acceptance and validation

Start with the [hardware acceptance checklist](ha08-hardware-acceptance.md). Prioritize startup with no grants, one built-in and one installed custom recording, repeated warm runs, blocked wet and unresolved states, and the existing native alarm priority tests. Check direct cloud detail shape and ownership on a controlled developer app. Compare manual Aqara Home feedback and HA verification for RGB, brightness, on/off and smart mode. Physical accuracy of night-light timing, complete scene schema, deletion permissions, quota accounting and delivery through the deployed bridge remain hardware or provider acceptance items.

The automation fixtures are synthetic. The baseline has 115 tests and 147 subtests. dev.5 passes 148 tests and 147 subtests. The offline lifecycle passed on Core 2024.6.0 and 2026.12.1, including the service selector, registry restart, disabled grants, prepared-scene playback, leak denial and safe startup. Hassfest validated one integration. Ruff's selected rules and compilation passed. The local test environment dependency audit found no known vulnerabilities. Bandit reported the baseline findings, including the vendor-required MD5 signature. The draft review records the full HACS run and its environmental limits.

The second diff pass traced each scene mutation from the HA authority check to the signed request. It checked scope binding, reservation durability, concurrent admission, cancellation, guarded refresh, partial subscriptions, timestamp ordering and the rollback interaction with the legacy action name. The code review and the tests establish software behavior with synthetic payloads. The hardware and provider acceptance items above remain open.

For Task 005.1 the full suite passed 161 tests and 168 subtests. The captured detail shape was used in the parser regression and the offline HA lifecycle fixture. dev.7 adds the subsequent room-list and custom-detail captures. Requests to prepare, execute and delete continue to use the same SDK-derived envelopes. [dev.7 upgrade and acceptance](ha08-task-005-2.md)

```bash
.venv/bin/pytest -q
python -m compileall -q custom_components tests
ruff check --isolated --select E4,E7,E9,F custom_components tests
bandit -r custom_components/ha_aqara_devices
pip-audit --path .venv/lib/python3.12/site-packages
for version in 2024.6.0 2026.12.1; do
  docker run --rm --network none -v "$PWD:/repo:ro" -w /repo \
    -e PYTHONPATH=/repo -e PYTHONDONTWRITEBYTECODE=1 \
    --entrypoint /bin/sh "ghcr.io/home-assistant/home-assistant:$version" \
    -c 'python tests/ha_runtime_smoke.py && python tests/ha_lifecycle_smoke.py'
done
docker run --rm --network none -v "$PWD:/github/workspace:ro" ghcr.io/home-assistant/hassfest:latest
```
