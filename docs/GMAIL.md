# Connecting the Gmail account (read-only)

**Before anything here: connecting Gmail is Phase 2 and needs Rory's explicit approval (R4, C14, C20).** The code ships
switched off. Nothing below happens on its own: each step is a deliberate action by a person, and the approval is
recorded in the audit log by `gmail-auth --approved-by`.

What this connection can do: **read** messages in `followup.operations0@gmail.com`. It cannot send, delete, label,
archive or mark anything as read. The only OAuth scope requested and accepted is `gmail.readonly`; a token with any
other scope is refused at startup. The token must belong to the confirmed account (C1), otherwise it is refused too.
Zoho is never accessed.

## What happens to a message

```
Gmail ──(every 3 min, gmail.readonly)──▶ gmail-sync
   list recent message ids (FU_GMAIL_QUERY, default "newer_than:2d -in:chats")
   skip ids already imported (table source_items)
   download raw RFC 822, oldest first, held in memory only
        ▼
   intake.ingest()  ──  exactly the same path as the synthetic build:
   one-sender check → employee/REF reply? → exclusion → masking → dedupe → case match → case/review item
```

A message that fails to import is not marked as imported, so the next run retries it, and `check` raises an alert
("N message(s) failed to import"). The Gmail account is not changed in any way.

## 1. Prepare (no Gmail access yet)

1. Fill the employee directory. Replies are only accepted from active employees, and reminders go to the assignee
   with the manager in CC:

   ```bash
   run-job.sh employee-add "Mona Ali" mona@company.example --is-manager
   run-job.sh employee-add "Omar Said" omar@company.example --manager mona@company.example
   run-job.sh mailbox-add sales@company.example omar@company.example     # mailbox that forwards customer mail
   run-job.sh directory                                                  # check
   ```

   (`run-job.sh` is `/opt/followup/deploy/run-job.sh`, run as the `followup` user.)

2. Set `FU_COMPANY_DOMAIN` to the real company mail domain. Without it every employee reply is rejected.

3. Install the Gmail libraries: `/opt/followup/.venv/bin/pip install -r requirements-gmail.txt`

## 2. Create the OAuth client (Google Cloud Console)

Done once, by whoever owns the Gmail account:

1. Create a Google Cloud project (any name), enable the **Gmail API**.
2. OAuth consent screen: user type **External**, publishing status **Testing**, add
   `followup.operations0@gmail.com` as a test user, add the scope `.../auth/gmail.readonly` only.
3. Credentials → Create OAuth client ID → **Desktop app**. Download the JSON.
4. Copy it to the server, readable only by the service user:
   `install -o followup -m 600 client_secret.json /etc/followup/gmail-client.json`

> **Note on "Testing" status**: Google expires refresh tokens of apps in Testing status after 7 days. For a lasting
> connection the app must be moved to "In production", which for the restricted `gmail.readonly` scope can require
> Google's verification. This is an open decision for the account owner; until it is made, plan to re-run step 3
> weekly. `check` will raise an alert when the token stops working.

## 3. Authorise (the moment the connection starts)

From your own computer, forward the consent port, then run the consent on the server:

```bash
ssh -L 8765:localhost:8765 your-server
```

```bash
sudo -u followup FU_GMAIL_ENABLED=1 /opt/followup/deploy/run-job.sh gmail-auth \
    --client-secrets /etc/followup/gmail-client.json --approved-by "Rory, approved by email on 2026-12-10"
```

Open the printed URL in your browser, sign in **as followup.operations0@gmail.com**, allow read-only access. The
command keeps the token only if the scope is exactly `gmail.readonly` and the account is the confirmed one, writes it
to `/var/lib/followup/gmail-token.json` (mode 600), and records who approved it.

## 4. TV1: check the evidence before relying on replies

```bash
sudo -u followup FU_GMAIL_ENABLED=1 /opt/followup/deploy/run-job.sh gmail-diagnose --limit 50
```

This reads recent messages and changes nothing: no database writes, no Gmail changes. It prints no subject, body or
sender name, only per message: sender domain, how intake would route it, whether a source mailbox matched, and the
Authentication-Results evidence Gmail recorded (DKIM, DMARC, signing domain).

Ask two or three employees to send a test reply to the Gmail account from their company address first. TV1 is
met when those messages show `"auth_would_pass": true`. If they do not, employee replies cannot be accepted and the
reply design must be revisited **before** step 5. Also check `customer_mail_with_source_mailbox`: if forwarded customer
mail does not show the company mailbox in To/Cc, source-mailbox mapping will not work.

Record the result in the decision log; the system does not mark TV1 as passed by itself.

## 5. Switch on polling

In `/etc/followup/followup.env` set `FU_GMAIL_ENABLED=1`, then:

```bash
systemctl enable --now followup-gmail-sync.timer
systemctl start followup-job@gmail-sync && systemctl start followup-job@check
```

From now on `check` also alerts if the Gmail poll has not succeeded for 20 minutes (`FU_CHECK_GMAIL_MAX_MIN`).

The first run imports everything matching the query (by default the last 2 days). To import less, run it once with
`FU_GMAIL_QUERY="newer_than:1h -in:chats"`.

## Switching it off

* Pause: `systemctl disable --now followup-gmail-sync.timer` and set `FU_GMAIL_ENABLED=0`.
* Revoke: delete `/var/lib/followup/gmail-token.json` **and** remove the app at
  <https://myaccount.google.com/permissions> while signed in as the Gmail account.

## What is still not built

* **Sending reminders.** Reminders are still generated in shadow mode only (step 4 of the plan).
* **TV2** (confirming a sent reminder in the Sent folder) needs sending first.
* **Replies sent straight to the customer** are not seen: only replies to the reminder count (open decision).
