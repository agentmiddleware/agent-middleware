# AMW API Uptime Monitoring

## Overview

The AMW API production endpoint is monitored for availability via a GitHub Actions workflow that runs every 5 minutes.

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

3. **TLS Certificate**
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

Availability is measured by this uptime check:
- **Success:** All checks pass (both endpoints return healthy, non-degraded responses, and TLS is valid)
- **Failure:** Any check fails (curl error, non-200 HTTP status, invalid JSON, a body that is not exactly one JSON object, unhealthy status, degraded runtime, or TLS issues)

## Limitations

- **Resolution:** GitHub Actions scheduled workflows have a minimum interval of 5 minutes. This means outages shorter than 5 minutes may not be detected.
- **Timing:** Scheduled workflows may experience delays of several minutes during peak GitHub usage. The actual check interval may vary.
- **Alert Mechanism:** Failures trigger GitHub's built-in failed-workflow notifications. There is no separate alerting system.

## Running the Check Manually

You can trigger the uptime check on demand:

1. Go to [Actions → AMW API Uptime Check](https://github.com/RegEngine-AI/agent-middleware/actions/workflows/uptime-api.yml)
2. Click "Run workflow"
3. Select the branch (typically `main`)
4. Click "Run workflow"

The check will execute immediately and results will appear in the workflow run summary.

## Interpreting Results

- **Latency:** Reported for each endpoint in the step summary, for the attempt that decided the check
- **HTTP Status:** Included in error messages if non-200
- **Response Body:** A snippet is included in error messages for debugging
- **TLS Days:** Number of days until certificate expiry

## Notes

- This check provides a **best-effort** monitoring signal based on GitHub Actions reliability
- For more detailed observability, use the production logging and metrics systems
