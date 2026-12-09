# Proposal: separate occurrence delivery from latest resource values

RocketMQ Bridge v1.1.2 stores the most recent event per subject and resource. Its snapshot and `batchSince` read that same map. An A100 Pro knock followed by another identical knock, a leak sensor wet report followed by dry, or successive M1S Music status and parameter reports can therefore be reduced to a subset before HA sees them. The integration preserves the arrival order and identity available to it. Polling can repair a reported state, while a read of the latest value cannot reconstruct an occurrence or prove what played. A gap cannot be repaired from the existing latest-value snapshot alone. [Bridge event broadcaster at v1.1.2](https://github.com/Darkdragon14/aqara-rocketmq-bridge/blob/v1.1.2/service/src/main/java/darkdragon/aqara/bridge/stream/EventBroadcaster.java)

Propose a separate Bridge PR with a bounded stream of ordered occurrences alongside the existing latest state map:

1. Assign one monotonic cursor per received report and retain source timestamp, message ID and original resource identity. A bridge boot identifier scopes the cursor after restart.
2. Send `batch` reports from a bounded queue and preserve distinct cursor entries even if values match. Keep the compact latest map for `snapshot`. Never promote a snapshot row to a live door event.
3. Advertise the retained cursor range. Accept a resume cursor scoped to the current boot or return an explicit gap marker. A bounded limit, retention time and overflow metric make load and loss visible.
4. HA should report an explicit gap and reconcile current state via grouped polling. Resume deduplication should use occurrence identity and cursor, while alarm resolution still needs a suitable ordered dry report. Persisting a cursor improves reconnection and leaves a process restart gap visible.
5. Test repeated identical lock events, rapid wet/dry, partial batch and overflow, clock skew, slow consumers, reconnect within retention and reconnect beyond retention. Check compatibility with existing heartbeat and health behavior.

Keep independent native leak protection active. This repository adds no Bridge change or deployment. Lossless or explicitly reported occurrence delivery remains a prerequisite for stronger end-to-end safety claims.
