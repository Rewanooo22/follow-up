# Deploying the Follow-up Monitor on one server

Connecting Gmail (read-only, needs approval) is a separate procedure: `docs/GMAIL.md`.

This sets up the dashboard behind HTTPS, with the scheduled jobs running on their own and an alert when something
stops working. It does **not** connect Gmail or send email: those do not exist in this build (see the README status
table). After this guide the system runs in **shadow mode**: cases come in only through `ingest-dir`, reminders are
generated and stored but never sent.

Tested on Linux (systemd). The Windows notes at the end were not tested.

## 1. What runs where

```
 Browser ──HTTPS──▶ Caddy or nginx (:443, TLS certificate)
                        │  X-Forwarded-For / -Proto
                        ▼
                 serve.py  (waitress, 127.0.0.1:5055, 8 threads)  ◀── followup-web.service (always on, restarts on failure)
                        │
                        ▼
          /var/lib/followup/followup.db  (SQLite, WAL)  ◀── jobs started by systemd timers:
                                                             tick        every 5 min   (reminder scheduler, simulated)
                                                             retention   daily 02:10
                                                             backup      daily 02:40   → /var/lib/followup/backups
                                                             check       every 15 min  (alerts if anything is wrong)
                                                             ai-worker   every 10 min  (optional, FU_AI_ENABLED=1)
```

`run.py` is the **demo** launcher (Flask development server, Simulation Lab on). Never use it for a deployment.
`serve.py` refuses to start if the Simulation Lab is on or the cookies are not marked HTTPS-only.

## 2. Install

As root, on a Linux server with Python 3.10+:

```bash
useradd --system --home /var/lib/followup --shell /usr/sbin/nologin followup
mkdir -p /opt/followup /var/lib/followup/backups /etc/followup
cp -r . /opt/followup                        # or: git clone ... /opt/followup
python3 -m venv /opt/followup/.venv
/opt/followup/.venv/bin/pip install -r /opt/followup/requirements.txt
chown -R followup:followup /var/lib/followup && chmod 700 /var/lib/followup
```

Settings: copy `deploy/followup.env.example` to `/etc/followup/followup.env`, then fill in `FU_COMPANY_DOMAIN`
(and `FU_ALERT_WEBHOOK` if you want alerts in Slack, Teams or similar).

```bash
cp /opt/followup/deploy/followup.env.example /etc/followup/followup.env
chown root:followup /etc/followup/followup.env && chmod 640 /etc/followup/followup.env
```

Create the database and the first Admin (use a long password; it is only typed here, never stored in plain text):

```bash
sudo -u followup /opt/followup/deploy/run-job.sh initdb
sudo -u followup /opt/followup/deploy/run-job.sh create-user yourname Admin --password 'a-long-unique-password'
```

Do **not** run `seed` on a deployment: it creates demo users and synthetic cases.

## 3. HTTPS reverse proxy

Pick one:

* **Caddy** (simplest; gets and renews the certificate itself): copy `deploy/proxy/Caddyfile` into
  `/etc/caddy/Caddyfile`, change the host name, `systemctl reload caddy`.
* **nginx**: `deploy/proxy/nginx.conf`, with a certificate from certbot.

Both pass the real client address to the app. The app trusts it only because `FU_PROXY_HOPS=1`; keep the app bound to
`127.0.0.1` so nothing can reach it except through the proxy (otherwise a client could fake its address and dodge the
login rate limit).

## 4. Start the service and the timers

```bash
cp /opt/followup/deploy/systemd/* /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now followup-web.service
systemctl enable --now followup-tick.timer followup-retention.timer followup-backup.timer followup-check.timer
# optional, only with FU_AI_ENABLED=1:  systemctl enable --now followup-ai-worker.timer
```

Run each job once now, so the health check has something to look at instead of waiting for tonight:

```bash
systemctl start followup-job@tick followup-job@retention followup-job@backup   # waits for all three
systemctl start followup-job@check && echo healthy
```

Without systemd: `deploy/crontab.example` does the same with cron and `deploy/run-job.sh`.

## 5. Check it works

```bash
systemctl status followup-web          # active (running)
systemctl list-timers 'followup-*'     # next run times
curl -s https://followup.example.com/healthz          # {"ok":true}
sudo -u followup /opt/followup/deploy/run-job.sh check  # details; exit code 0 = healthy
```

Then sign in, and open **Health**: the last scheduler run should be a few minutes old.

## 6. Monitoring and alerts

| What | How it is watched |
| --- | --- |
| Web server crashed | systemd restarts it (`Restart=on-failure`). `/healthz` fails while it is down |
| A job failed | `check` (every 15 min) reports it; the unit also shows in `systemctl --failed` |
| A job stopped running (timer disabled, machine was off) | `check`: tick older than 20 min, retention or backup older than 26 h |
| A job hung | `check`: started over an hour ago and never finished |
| Mail source error | `check`: `sync_state` error newer than its last success |

How you hear about it, pick at least one:

* `FU_ALERT_WEBHOOK=https://...`: `check` POSTs `{"text": "...", "ok": false, "problems": [...]}`. That fits Slack and
  Teams incoming webhooks and most monitoring tools. Only job names, times and error types are sent, never email text.
* An external uptime monitor (UptimeRobot, Better Stack, your own) on `https://<host>/healthz`: 200 when healthy,
  503 otherwise. It needs no login and reveals nothing but healthy or not.

Thresholds can be changed with `FU_CHECK_TICK_MAX_MIN`, `FU_CHECK_RETENTION_MAX_MIN`, `FU_CHECK_BACKUP_MAX_MIN`
(minutes).

A fresh install reports "has never completed" until each job has run once (step 4 runs them).

## 7. Backups

`backup` writes a consistent copy to `FU_BACKUP_DIR` every night and deletes copies older than 30 days (C11.5).
**These copies are on the same disk as the database.** Copy them off the machine (rsync, your backup tool, a
storage bucket); they contain customer email content, so the destination needs the same protection as the server.

Restore: stop `followup-web`, copy a backup file over `FU_DB`, start it again.

## 8. Upgrades

```bash
systemctl stop followup-web
cd /opt/followup && git pull            # or copy the new release
.venv/bin/pip install -r requirements.txt
sudo -u followup /opt/followup/deploy/run-job.sh backup   # backup first
sudo -u followup /opt/followup/deploy/run-job.sh initdb   # applies new migrations, if any
systemctl start followup-web
```

## 9. Windows (not tested)

`serve.py` runs on Windows (waitress is pure Python). Behind IIS or Caddy for Windows as the HTTPS proxy, run
`serve.py` as a service (for example with NSSM), and create Task Scheduler tasks that run
`.venv\Scripts\python.exe -m app.cli tick` (every 5 minutes), `retention` and `backup` (daily) and `check` (every
15 minutes), each with the variables from `followup.env` set for the task's user.

## 10. Limits of this setup

* One server, SQLite. Fine for one team; many simultaneous writers would need PostgreSQL (the schema has never been
  run on PostgreSQL).
* Shadow mode only: no Gmail, no sending (README).
* No log shipping: logs are in the journal (`journalctl -u followup-web`) and the app's own audit tables.
