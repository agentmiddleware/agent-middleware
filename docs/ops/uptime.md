# AMW API Uptime Monitoring

## Overview

GitHub Actions requests a production API check every five minutes. It also
checks on pushes to `main` and on manual dispatch. Scheduled runs can be
delayed or missed. Use the optional VM probe below to collect samples
independently of GitHub.

## What is Checked

The uptime check performs the following validations:

1. **Health Endpoint** (`https://api.agentmiddleware.dev/health`)
   - HTTP 200 response
   - Body is exactly one JSON object
   - JSON `status` field equals `"healthy"`

2. **Dependencies Endpoint** (`https://api.agentmiddleware.dev/health/dependencies`)
   - HTTP 200 response
   - Body is exactly one JSON object
   - JSON `status` field equals `"healthy"`
   - JSON `runtime_degradation.degraded` field is `false`
   - The primary upstream is enabled and up, with a positive whole tool count
   - Enabled dedicated echo and advertised demo capability report `registered`
   - Disabled registrations report `not_configured` with boolean `enabled: false`

3. **Readiness** (`https://api.agentmiddleware.dev/health/ready`)
   - HTTP 200 with one JSON object and status `ready`
   - State store, database and signing key each report `up`
   - MQTT reports `up`, `not_used` or `not_configured`

4. **TLS Certificate**
   - Certificate is valid and not expired
   - Fails if expiry is within 7 days
   - Warns if expiry is within 21 days

Each HTTP request is configured with:
- 10-second timeout per attempt
- 1 retry after 20 seconds when an attempt fails (2 attempts total)
- an attempt passes only when curl exits 0, the HTTP status is 200, the body is exactly one JSON object, and the JSON field checks pass
- multi-value bodies, arrays, scalars, empty input, and truncated or invalid JSON fail the attempt
- each attempt checked on its own response, so a failed body is discarded before the retry

## Service Level Objective (SLO)

**Target Availability:** 99.5% over a rolling 30-day window

This translates to an **error budget** of approximately **3 hours 36 minutes** per 30-day period.

Classify each completed GitHub run as follows.
- **Success:** All checks pass (the gateway is healthy, ready and free of reported runtime degradation, and TLS is valid)
- **Failure:** Any check fails (curl error, non-200 HTTP status, invalid JSON, a body that is not exactly one JSON object, unhealthy status, degraded runtime, or TLS issues)

## Schedule coverage

After the probes, each GitHub run reports the previous scheduled start time,
the longest interval and the number of intervals lasting at least 15 minutes.
The report reads up to 100 scheduled runs. Prior starts count only completed
first attempts that succeeded or failed, even if some probes were skipped.
For a scheduled first attempt, the interval ends when the run starts. If
that timestamp is missing, coverage is unknown. Manual checks, pushes,
reruns and the standalone CLI measure age at report time.

A warning appears if the interval is **at least 15 minutes** or
history is unavailable. Check the independent timer and its separate
11-minute heartbeat. Service health between samples is unknown. Coverage
warnings leave the probe verdict unchanged. GitHub failure notifications
depend on account settings. GitHub cannot alert during complete workflow
silence.

To check the schedule from a checkout, use Node 22 and an authenticated
GitHub CLI with Actions read access. This command reads history without
contacting the AMW API. It exits nonzero for stale or unknown coverage.

```sh
node scripts/ci/uptime-cadence.mjs --check
```

## Running the Check Manually

You can trigger the uptime check on demand:

1. Go to [Actions → AMW API Uptime Check](https://github.com/agentmiddleware/agent-middleware/actions/workflows/uptime-api.yml)
2. Click "Run workflow"
3. Select the branch (typically `main`)
4. Click "Run workflow"

When the run finishes, inspect the workflow run summary.

## Interpreting Results

- **Latency:** Reported for each endpoint in the step summary, for the attempt that decided the check
- **HTTP Status:** Included in error messages if non-200
- **Response Body:** Health and dependency checks include response detail. Readiness logs only the HTTP code and timing.
- **TLS Days:** Number of days until certificate expiry

## Independent VM probe

The optional [probe](../../scripts/ops/uptime_probe.py) uses Python 3.11 or newer
and requires no packages or API key. It checks all three paths on
`api.agentmiddleware.dev` and the compatibility host `api.thisisatest.tech`.
Each host has a separate result. Normal TLS validation applies. GitHub still
checks advance certificate expiry. The probe rejects redirects, incomplete
responses, bodies over 64 KiB, duplicate JSON keys and nonstandard constants.
After the first round it waits 20 seconds and retries failed URLs once.
For these hosted APIs, a healthy dependency summary alone is insufficient.
The primary upstream must report `enabled: true`, status `up` and a positive
whole tool count. A failed check returns `primary_upstream_unavailable`.
The API reports dedicated configuration in `demo_echo` and advertised demo
capability in `demo_availability`. Each field must contain a boolean `enabled`.
Enabled fields require status `registered`; disabled fields require
`not_configured`. Both fields must be present for this contract. The probe
reports `demo_echo_unavailable` or `demo_availability_unavailable` for a
failed or malformed field. Older releases omit both fields or publish only
the legacy `demo_echo.status`, which must be `registered` when present.
Disabling dedicated echo does not hide an unavailable advertised demo.
Passing this check does not prove that a demo call will succeed.

The socket timeout is 10 seconds. A healthy API response that takes 10
seconds or longer counts as a timeout and follows the same retry rule.
Slow failures retain their specific reason in the log. DNS resolution and
slow transfers can exceed the socket timeout. The service caps the entire
run at 180 seconds.

### Roll out the demo echo health contract

The VM runs an independently installed copy of `scripts/ops/uptime_probe.py`.
Merging gateway changes does not update that copy. An older probe requires
every present `demo_echo` to report `registered`, so it rejects the new valid
disabled state.

1. Select the reviewed gateway and monitoring release. Confirm the updated
   probe accepts legacy responses before changing the gateway schema.
2. Run the offline probe tests and shared contract tests from that checkout.
   The shared test also needs `jq` and `.github/workflows/uptime-api.yml`.
   Install the [test prerequisites](#test-and-install) before this command.

   ```sh
   python3 -m unittest discover -s scripts/ops -v
   ```

3. With monitoring-host approval, [install the updated probe](#test-and-install)
   before deploying the gateway. Keep the previous files for rollback.
   Do not discard the journal, heartbeat, or observer history.
4. On an approved probe host, check the updated probe against the current
   gateway. Record genuine failures rather than requiring an existing broken
   demo to appear healthy. Manual checks do not establish scheduled coverage.
5. After staging and separate production approval, apply the chosen
   [demo configuration mode](../../gateway/docs/deployment-configuration.md#demo-echo-configuration)
   and deploy the approved gateway release. Confirm the expected SHA on each
   worker. Require registered enabled capabilities and `not_configured`
   disabled capabilities, alongside the normal primary and readiness checks.
6. Verify scheduled probe samples and heartbeat coverage before declaring
   monitoring healthy. Registration checks do not prove that an invocation
   succeeds; retain the separate staging invocation and replay evidence.

If the gateway is rolled back, keep the updated probe while verifying its
legacy-response compatibility. Do not restore the old probe first while a
gateway still serves the split schema.

### Optional site checks

Run `python3 -I scripts/ops/uptime_probe.py --site` from an approved probe
host to diagnose intermittent page timeouts. This mode checks `/` and
`/docs/three-minute-quickstart/` on both `agentmiddleware.dev` and
`www.agentmiddleware.dev`. The API service and timer do not run it. Use a
separate service, heartbeat path and alert stream if scheduling site checks.

Both pages must serve complete HTML with the expected canonical link.
The apex may instead return 301, 302, 307 or 308 pointing exactly to the
same HTTPS path on www. The probe records `canonical_redirect` and checks
the destination separately. It never follows a server-supplied URL.

The socket timeout is eight seconds. A request that eventually completes
in eight seconds or more also counts as a timeout. DNS resolution and slow
transfers can exceed a socket timeout, so cap the whole service externally.
Examine first attempts even after a successful retry. Compare `dns_error`,
`tls_error`, `timeout` and HTTP status failures by host and path. Correlate
their timestamps with resolver, hosting and edge logs before attributing a
timeout to a component. Keep site samples separate from the API SLO.

### Test and install

Use a Linux VM outside the API hosting environment. The probe runtime needs
only Python 3.11 or newer, but the checkout's shared offline tests also need
the `jq` executable. With monitoring-host approval, install `jq` using the
host's package manager before running those tests. On Debian or Ubuntu:

```sh
sudo apt-get update
sudo apt-get install --no-install-recommends jq
```

From the repository root run these checks first. Only the second command
contacts the public API.

```sh
python3 -m unittest discover -s scripts/ops -v
python3 -I scripts/ops/uptime_probe.py
```

Expect six successful endpoint results and a final `complete` event with
status 0. With approval, install the system units on the monitoring VM.
Check that `/usr/bin/python3` meets the version requirement. The service
runs as a dynamic user. Inside the service namespace the state directory
is `/var/lib/amw-uptime`. On the host, read the private backing directory
as root. Keep its permissions restricted.

```sh
sudo install -Dm644 scripts/ops/uptime_probe.py /opt/amw-uptime/uptime_probe.py
sudo install -m644 scripts/ops/amw-uptime.service scripts/ops/amw-uptime.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now amw-uptime.timer
sudo systemctl start amw-uptime.service
systemctl list-timers amw-uptime.timer
sudo journalctl -u amw-uptime.service -n 20 --no-pager
sudo /usr/bin/python3 -I /opt/amw-uptime/uptime_probe.py --check-heartbeat /var/lib/private/amw-uptime/last
```

### Observe scheduled coverage

Use a systemd version that supplies `TRIGGER_UNIT` to timer-activated services.
The service passes `--timer`. An API run counts only when systemd also sets
`TRIGGER_UNIT=amw-uptime.timer`. The manual service start above can test the
heartbeat and network, but its result is `unconfirmed`. A direct CLI probe
is `manual`. Check for a scheduled `complete` event with `source` equal to
`timer` before relying on the feed. Manual results, site diagnostics and
older records without all three API paths cannot fill gaps.

Read a single monitor's trusted journal feed. The observer needs a full
window on each invocation. Include a little extra for the current partial
slot. Keep the state file in a private directory, serialize observations
and use a different file per monitor. Run this diagnostic from a checkout
with permission to read the service journal.

```bash
set -o pipefail
umask 077
mkdir -p "$HOME/.local/state/amw-uptime"
journalctl -u amw-uptime.service --since "25 hours ago" --no-pager -o cat |
  python3 -I scripts/ops/uptime_probe.py --observe "$HOME/.local/state/amw-uptime/observer.json"
```

Each `coverage` record counts the last 288 completed five-minute UTC slots
for one API host. Start is inclusive and end is exclusive. Samples use
completion time. An observed slot counts once and remains failed if any
final result in that slot failed after retries. Unobserved slots remain
missing. The latest valid sample, including the current unfinished slot,
sets the live status. Failures take precedence at equal timestamps.

A transition to failed or missing emits `alert`. A return to healthy emits
`recovery`. The observer exits 0 when both hosts are currently healthy,
1 for a recent failure or 2 for stale or absent data or state errors.
Inspect missing and failed counts even on exit 0. The state file records
transitions for deduplication. It does not establish notification delivery.

### Alerts and gaps

Forward the JSON journal records to the approved monitoring system. They
contain timestamps in Unix seconds, endpoint, attempt, outcome and latency,
without response bodies. Alert on a failed service or final status 1 after
retry. A recent heartbeat returns the last completed probe's exit status.
Status 2 indicates missing, invalid, stale (over 11 minutes) or unwritable
state. The next run logs `heartbeat_gap` when a prior heartbeat is stale.
The timer alone sends no alerts.

Configure a separate observer to alert if no `complete` event arrives for
11 minutes, including when the VM itself stops. Verify the route with the
observer's test notification and a controlled pause of the timer on a test
VM. Restart the timer and verify the recovery notification. Confirm two
successive scheduled samples before relying on coverage.

For a rolling 30-day period there are 8,640 expected five-minute UTC slots.
Count distinct slots with a completed result per monitor and report missing
slots separately. Retries and manual reruns cannot fill earlier gaps. Keep
the canonical API and compatibility host separate when reporting availability.
A passing sample rate alone cannot establish the 99.5% target during gaps.

### Rollback

Disable the independent alert rule, then stop the timer and service with
`sudo systemctl disable --now amw-uptime.timer` and
`sudo systemctl stop amw-uptime.service`. Restore the previous files or
remove only the three files installed above, run
`sudo systemctl daemon-reload` and check the timer list. Retain the journal
for incident review. The GitHub workflow remains independent.
