#!/bin/sh
# Run one Follow-up Monitor job with the deployment's settings: run-job.sh tick|retention|backup|check|ai-worker
# For cron (crontab.example) or any scheduler that is not systemd. Exits with the job's status.
set -eu
ENV_FILE=${FU_ENV_FILE:-/etc/followup/followup.env}
APP_DIR=${FU_APP_DIR:-/opt/followup}
set -a
. "$ENV_FILE"
set +a
cd "$APP_DIR"
exec "$APP_DIR/.venv/bin/python" -m app.cli "$@"
