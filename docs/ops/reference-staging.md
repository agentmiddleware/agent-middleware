# Reference staging controls

The [offline policy](../../scripts/ops/staging_watchdog.py) evaluates inputs
in memory. It cannot start or stop a deployment, capture a backup, contact
Slack or enable a schedule. Keep the four reference deployments stopped
with their data retained. Production and consequential tools are out of
scope. Do not use a policy result as permission to activate anything.

Run the offline tests from the repository root.

```sh
python3 -m unittest discover -s scripts/ops -p test_staging_watchdog.py -v
```

## Inputs and decisions

- Obtain the approved project UUID, environment UUID, database service UUID
  and four service and deployment UUID pairs from the owner. Pin them
  independently of discovery. Use the same order for both inventories.
  Any replacement needs fresh approval of the exact deployment.
- Record a staffed UTC window, absolute UTC stop deadline, project spend
  threshold in integer cents, maximum inventory age and Slack channel ID.
  Treat the end of the window and deadline as exclusive.
- Collect a fresh scoped inventory and normalize only confirmed active or
  stopped states to `RUNNING` or `STOPPED`. Treat stale or unscoped spend
  as unknown. Associate verified ciphertext evidence with the same target.
- Call `plan(coverage, sample, now)`. On scope, state or clock errors,
  escalate for manual inspection and collect fresh evidence. Never infer
  a target by name or stop an unconfirmed deployment.
- A fault selects only active, pinned deployments. An empty candidate
  list authorizes no action. The policy never proposes starting, deleting,
  redeploying or modifying data. Before any future stop adapter acts,
  independently recheck all IDs and current state. Confirm each stop with
  a fresh read. A timer can run late and spend estimates can lag.
- For an incident use `alert_due` with the last confirmed acknowledgement.
  A future adapter must check authenticated Slack workspace identity,
  successful HTTP delivery and the actual `chat.postMessage` response.
  Call `acknowledge` on that response and persist only the confirmed
  result for the current incident. Clear it on recovery. Failed or ambiguous
  sends must remain eligible for retry and escalation. A Slack API response
  does not establish that a human saw the message.

## Before any live workflow

1. Confirm the isolated project and test credentials scoped to inventory
   reads and stop-only access. Prove the stop credential cannot start or
   redeploy, change volumes or reach any other target. If the provider
   cannot enforce that boundary, keep shutdown manual.
2. Agree on staffed UTC coverage, contact and escalation ownership, budget
   and deadline. Confirm the exact Slack workspace and channel by testing
   delivery, deduplication, escalation and recovery with an operator present.
3. Approve separate encryption and recovery key custody, storage location,
   access and seven-day artifact expiry. Plan hourly capture while active.
   Stream the database dump directly through the approved encryption tool.
   Never persist plaintext or upload logs as artifacts. Reject partial
   streams or any failed process. Publish ciphertext only after successful
   completion. Record the scoped capture time, ciphertext digest, verified
   expiry and storage receipt. Treat absent evidence as an unverified backup.
4. Restore an encrypted artifact in isolation with the recovery custodian.
   Follow the [database runbook](../../gateway/docs/backup-restore-runbook.md)
   and separately account for state outside the database. Record the actual
   recovery point, elapsed time and integrity checks. Verify expiry.
5. Review the provider adapters and obtain explicit owner approval before
   enabling live controls or activating staging. The offline checks cannot
   establish delivery, a hard spending cap, precise stop timing or recovery
   objectives.
