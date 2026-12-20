#!/usr/bin/env sh
# Validate before Alembic and before any command override.
set -e

case "${RUN_MIGRATIONS_ON_START-false}" in
  true)
    (cd "$(dirname "$0")/.." && python3 -m scripts.check_migration_target)
    echo "docker_entrypoint: alembic upgrade head"
    alembic upgrade head
    ;;
  false) ;;
  *)
    echo "docker_entrypoint: RUN_MIGRATIONS_ON_START must be true or false; refusing to start" >&2
    exit 1
    ;;
esac

# Docker/Compose command overrides retain their arguments after the same
# fail-closed migration gate used by the default application command.
if [ "$#" -gt 0 ]; then
  exec "$@"
fi

app_module="${APP_MODULE:-app.main:app}"
exec uvicorn "$app_module" --host 0.0.0.0 --port "${PORT:-8000}"
