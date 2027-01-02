# Threadline handover (2027-01-02)

## State
- P01-P05 done. `main` = `8039098`, tagged `p05`.
- P06 built on branch `phase-06` (pushed, CI green). NOT merged, NOT tagged `p06`.
- The live demo was NOT redeployed; it runs the pre-P05 build. Leave it until P08.

## Decisions (details in docs/permissions.md and docs/connectors.md)
- Owners and admins read every uploaded document, but never bypass source permissions on
  imported ones.
- Imported access is fail-closed: unknown readers means only the connecting user.
- Notion imports are visible to the connecting user only (its API exposes no page ACL).
- Any member may connect their own account; owners/admins may disconnect it.
- Sync lists the whole selection and fetches only changes; no provider change feeds.
- Drive uses `drive.readonly` (a Google restricted scope).

## Blockers before tagging p06
- No connector has been run against a real provider. Needs OAuth apps and test accounts for
  Google, Slack and Notion, authorized by the owner, plus an HTTPS `PUBLIC_URL` for Slack.
  Checklist: docs/connectors.md#live-verification-checklist.

## Test results
- Local: backend 357 passed, 6 skipped (worker); frontend 48 passed, build OK; browser
  walkthrough of connect/choose/sync/disconnect with a stand-in Drive.
- CI: worker 6, connectors 65 (mocked providers), authorization 50, search/answers 66; frontend
  and Compose jobs green.

## Local test database with pgvector (no Docker)
- `.cache/pgs/pixeltable_pgserver/pginstall/bin/pg_ctl -D .cache/pgs-data -o "-p 5434" start`
- `bash .cache/t.sh` runs the backend suite against it.
- Browser walkthrough: `.cache/fake_api.py` and `.cache/e2e_connectors.py` (gitignored).

## Pending
- P07 reliability/performance, P08 release. Not started.
- Next demo deploy applies migrations 0004-0007. Use `vercel promote` of an old build to roll
  back; rebuilding old code against the migrated database would fail.

## Known limitations
- SMTP not tried against a real server; Google sign-in only against a stub.
- No audit log, no row-level security. Others listed in docs/permissions.md.
- Beat scheduling itself is untested (the due-selection logic is tested); the serverless demo
  has no worker, so connectors cannot run there.
- A selection whose listing alone exceeds the task time limit cannot sync.
