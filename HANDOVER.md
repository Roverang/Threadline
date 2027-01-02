# Threadline handover (2027-01-02)

## State
- P01-P05 done. `main` = `8039098`, tagged `p05`. `phase-05` branch pushed.
- The live demo was NOT redeployed; it runs the pre-P05 build.

## Decisions (details in docs/permissions.md)
- Owners and admins read every document in their workspace.
- Unverified accounts can use no workspace. Invitation acceptance verifies the address.
- The API never returns an invitation token to the sender.
- Access tokens are bound to the session and checked on every request.
- Duplicate detection only considers documents the uploader can read.

## Test results
- Local: backend 292 passed, 6 skipped (worker/Redis); frontend 42 passed; browser walkthrough
  of the P05 flows passed (mock AI providers, console email).
- CI on the branch: all three jobs green.

## Local test database with pgvector (no Docker)
- `.cache/pgs/pixeltable_pgserver/pginstall/bin/pg_ctl -D .cache/pgs-data -o "-p 5434" start`
- `bash .cache/t.sh` runs the backend suite against it.

## Pending
- P06 connectors, P07 reliability/performance, P08 release. Not started.
- Before P06: decide whether source permissions may hide documents from admins.
- Next demo deploy applies migrations 0004-0006 (rehearsed locally). Use `vercel promote` of an
  old build to roll back; rebuilding old code against the migrated database would fail.

## Known limitations
- SMTP not tried against a real server; Google sign-in only against a stub.
- No audit log, no row-level security. Others listed in docs/permissions.md.
