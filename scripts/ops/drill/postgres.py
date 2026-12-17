"""Opt-in local PostgreSQL drill for #477. No DSN, mount or network input."""

import os
import subprocess
from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory
from uuid import uuid4

from scripts.ops.drill.archive import Drill
from scripts.ops.staging_watchdog import Target

_START = """
set -eu
export PGHOST=/tmp PGUSER=postgres PGDATABASE=postgres
cluster="$PGDATA/cluster"
initdb -D "$cluster" --no-sync --auth-local=trust --auth-host=reject >/dev/null
pg_ctl -D "$cluster" -l /dev/null -o "-k /tmp -c listen_addresses=" -w start >/dev/null
trap 'pg_ctl -D "$cluster" -m fast -w stop >/dev/null' EXIT
"""

_CAPTURE = """
psql -Xq -v ON_ERROR_STOP=1 -c '
    CREATE TABLE drill (id integer PRIMARY KEY, square integer NOT NULL);
    INSERT INTO drill SELECT i, i * i FROM generate_series(1,3) i;
' >/dev/null
pg_dump --format=custom --no-owner
"""

_RESTORE = """
pg_restore --exit-on-error --no-owner --single-transaction --dbname=postgres
psql -XAt -v ON_ERROR_STOP=1 -c '
    SELECT count(*) = 3 AND count(DISTINCT id) = 3
       AND bool_and(id BETWEEN 1 AND 3 AND square = id * id)
    FROM drill;
'
"""


def _run(statement, payload=b""):
    # The host and client config are fixed. Do not inherit the operator's
    # Docker context, database variables, plugin settings or registry credentials.
    with TemporaryDirectory() as home:
        return subprocess.run(
            [
                "docker",
                "--host=unix:///var/run/docker.sock",
                "run",
                "--pull=never",
                "--rm",
                "--network=none",
                "--read-only",
                "--log-driver=none",
                "--tmpfs=/var/lib/postgresql/data:rw,size=256m,mode=1777",
                "--tmpfs=/tmp:rw,size=16m,mode=1777",
                "--user=postgres",
                "--interactive",
                "--entrypoint=timeout",
                "postgres:16-alpine",
                "40",
                "sh",
                "-ec",
                _START + statement,
            ],
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": os.environ["PATH"], "HOME": home},
            timeout=60,
            check=False,
        )


def _restore(payload):
    result = _run(_RESTORE, payload)
    return result.returncode == 0 and result.stdout.strip() == b"t"


def main():
    ids = tuple((uuid4(), uuid4()) for _ in range(4))
    target = Target(uuid4(), uuid4(), ids, ids[0][0])
    with Drill(target) as archive:
        started = datetime.now(UTC)
        receipt = archive.capture(target, started, _run(_CAPTURE))
        backup = archive.restore(receipt, datetime.now(UTC), _restore)
        before = backup.expires_at - timedelta(microseconds=1)
        if archive.expire(before) != 0 or archive.expire(backup.expires_at) != 1:
            raise RuntimeError("drill retention check failed")
    print("Local PostgreSQL restore and simulated seven-day expiry passed.")


if __name__ == "__main__":
    main()
