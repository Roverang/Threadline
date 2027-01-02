# External sources

Threadline can import from Google Drive, Slack and Notion. Each member connects their own
account, chooses what to import, and the documents keep the source's permissions
(see [permissions.md](permissions.md#imported-documents)).

> **Verification status.** All three connectors are tested only against stand-ins built from the
> providers' documentation (`backend/tests/fakes.py`). **None has been run against a real Google,
> Slack or Notion account.** Use the checklist below before relying on one.

## What is imported

| Source | You choose | Imported as | Scopes |
| --- | --- | --- | --- |
| Google Drive | Folders, with their subfolders | One document per file: Docs as Markdown, Sheets as CSV (first sheet only), Slides as text, and PDF, DOCX, Markdown and text files as they are | `drive.readonly` |
| Slack | Channels the app is invited to | One Markdown document per channel per month, for the last 90 days (`SLACK_HISTORY_DAYS`) | bot: `channels:read`, `channels:history`, `groups:read`, `groups:history`, `users:read`, `users:read.email` |
| Notion | Pages shared on Notion's consent screen, with the pages below them | One Markdown document per page | Read content capability |

`drive.readonly` is the narrowest scope that can import a folder. Google's narrower `drive.file`
only reaches files picked one by one in Google's file picker, which Threadline does not have.

## Synchronization

A connection is synchronized when its selection changes, on **Sync now**, and every
`CONNECTOR_SYNC_MINUTES` (60) by Celery beat. Each run lists everything selected without its
content, applies removals and permission changes first, then downloads only what is new or
changed. It does not use the providers' change feeds, so a run's cost grows with the size of the
selection.

- Nothing is deleted unless the whole list was read.
- Rate limits are waited out; other temporary failures are retried five times, then left for the
  next scheduled run.
- A large import continues over several tasks, and an interrupted one resumes.
- Revoked authorization marks the connection, erases the stored tokens and hides its documents
  until the account is connected again.

## Operating it

- Run **one** beat scheduler: `celery -A app.worker worker --beat` (as Compose does), or a
  separate `celery -A app.worker beat`. Without it only manual synchronization happens.
- `TASKS_EAGER=true` synchronizes inside the request and cannot wait or retry. For development.
- A serverless deployment without a worker, such as the current demonstration, cannot run
  connectors.

## Setup (manual steps)

All three need:

1. An encryption key for stored tokens, kept outside Git and the database:

   ```powershell
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Set it as `CONNECTOR_ENCRYPTION_KEYS` for the API and the worker. Losing it means everyone
   connects again. To rotate, put the new key first and keep the old one until every connection
   has been connected again or has renewed its token.
2. `PUBLIC_URL` set to the address people use. Redirect URIs are built from it.
3. The client id and secret of each source you want, in the API's and the worker's environment.
   A source without them is not offered.

### Google Drive

1. In [Google Cloud Console](https://console.cloud.google.com/) create a project and enable the
   **Google Drive API**.
2. Configure the OAuth consent screen: user type External, add the scope
   `https://www.googleapis.com/auth/drive.readonly`, and add your test accounts as test users.
3. Create an OAuth client of type **Web application** with the redirect URI
   `{PUBLIC_URL}/api/v1/connectors/google_drive/callback`.
4. Set `GOOGLE_DRIVE_CLIENT_ID` and `GOOGLE_DRIVE_CLIENT_SECRET`.

Limits to know: while the app's publishing status is **Testing**, Google expires refresh tokens
after 7 days, so connections need reconnecting weekly. `drive.readonly` is a **restricted**
scope: publishing to the public needs Google's verification, and a security assessment for an app
that stores the data on a server.

### Slack

1. Create an app at https://api.slack.com/apps.
2. Under **OAuth & Permissions** add the redirect URL
   `{PUBLIC_URL}/api/v1/connectors/slack/callback`. Slack requires HTTPS, so local development
   needs an HTTPS tunnel set as `PUBLIC_URL`.
3. Add the bot token scopes listed above.
4. Set `SLACK_CLIENT_ID` and `SLACK_CLIENT_SECRET`.
5. After connecting, invite the app to each channel to import (`/invite @YourApp`).

Limits to know: keep it an **internal** app. Slack limits apps distributed outside its
Marketplace to one history request a minute. Leave **token rotation off** if several members will
connect the same Slack workspace: they share one bot installation, and rotation keeps only two
tokens valid.

### Notion

1. Create a **public** (OAuth) connection at https://www.notion.so/profile/integrations.
2. Give it only the **Read content** capability.
3. Add the redirect URI `{PUBLIC_URL}/api/v1/connectors/notion/callback`.
4. Set `NOTION_CLIENT_ID` and `NOTION_CLIENT_SECRET`.

## Live verification checklist

Use test accounts and made-up content only. For each source:

- [ ] Connect, and see the right account name.
- [ ] Choose something and see it imported, searchable and cited with the right text.
- [ ] Edit it at the source, synchronize, and see the change.
- [ ] Delete it at the source, synchronize, and see it gone.
- [ ] With a second Threadline account (same address as a second source account): shared content
      is visible, unshared content is not, including to the workspace owner.
- [ ] Withdraw that share, synchronize, and see access end.
- [ ] Remove the app's authorization at the provider, synchronize, and see "Not connected".
- [ ] Disconnect, and see the authorization gone at the provider.

Also: a file in a shared drive (Drive), a private channel and a thread (Slack), and a nested page
(Notion).
