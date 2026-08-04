# WP-201 ingestion retention and orphan reconciliation runbook

Status: accepted for the WP-201 exact-object cleanup boundary on 2026-07-27.
This runbook does not approve a production retention period and does not enable
any TestHub AI feature flag. The production scanner/MIME/parser capability gate
remains independent and must pass before rollout.

## Scope and invariants

This procedure can remove exactly one object referenced or deterministically
derived from one `IngestionJob`:

- a leftover object in the private `knowledge_quarantine` alias for a
  `succeeded` or `cancelled` job; or
- an unreferenced permanent object left after a cancelled job reached
  `security_validated` but never committed `ArtifactRevision.raw_manifest`.

It never deletes MySQL rows, chunks, current revisions, Outbox events, parsed
artifacts, or referenced raw manifests. It never lists a storage prefix or
recursively deletes a directory. A manifest or storage key is never accepted
from the command line and is never printed. `failed` and `dead_letter` jobs are
not eligible because an audited requeue can still recover them.

## Preconditions

1. Obtain an approved UTC cutoff and an opaque change/approval reference. The
   reference may contain only letters, digits, dot, underscore, and hyphen; do
   not put a URL, credential, person name, source title, or other sensitive
   value in it. `OPEN-006` means there is no repository default retention age.
2. Confirm legal hold is cleared for the exact project and job.
3. Confirm a current MySQL and object-storage recovery point exists under the
   environment's normal backup process.
4. Keep the knowledge API, upload-ingestion root, read secondary, and write
   secondary flags disabled. Bring an active job to a normal safe checkpoint;
   do not force-kill a Worker or mutate its lease.
5. Select one safe job UID through the authenticated project audit surface.
   Do not copy a manifest, storage key, filename, checkpoint, or object path
   into the ticket or terminal.
6. Run commands from the deployed release with shell tracing disabled. Do not
   add `--verbosity 3`, redirect environment dumps, or print Django settings.

## Mandatory dry-run

Use an explicit timezone-aware cutoff. Dry-run is the default and does not
resolve or call storage:

```powershell
python manage.py knowledge_retention `
  --job-uid <canonical-job-uuid> `
  --kind quarantine `
  --cutoff <approved-UTC-timestamp>
```

For the narrow cancelled-after-copy crash case, use
`--kind permanent_orphan`. The only successful dry-run fields are
`result=eligible`, job UID, job version, and kind. Treat any fixed rejection as
a stop condition; do not work around it with SQL, model updates, a storage GUI,
or filesystem deletion.

Record the returned job version in the approval record. Re-run dry-run after
any pause, retry, cancellation, deploy, or operator handoff.

## Exact-object apply

Apply requires all destructive gates and repeats every eligibility check:

```powershell
python manage.py knowledge_retention `
  --job-uid <canonical-job-uuid> `
  --kind quarantine `
  --cutoff <approved-UTC-timestamp> `
  --expected-job-version <dry-run-version> `
  --approval-ref <opaque-approved-reference> `
  --legal-hold-cleared `
  --apply
```

Use `--kind permanent_orphan` only when the dry-run accepted that exact kind.
The command derives the canonical manifest from immutable database evidence,
deletes only that object, confirms absence through the storage adapter, and
then verifies that job version/status/stage/completion evidence did not change.
An already absent object returns `result=already_absent` and is an idempotent
success. Backend errors are reduced to a fixed message; do not expose the
backend exception, enable debug logging, or paste raw logs into the ticket.

## Postflight and evidence

1. Repeat the same dry-run. `already_absent` is only emitted by apply; a later
   dry-run can still show the unchanged database candidate because database
   evidence is intentionally retained.
2. Confirm the job, revision, artifact current pointer, chunk count, and Outbox
   count are unchanged through the authenticated audit surface.
3. Record only approval reference, actor, UTC start/end, job UID, expected
   version, kind, and the fixed result code. Do not record hashes, manifests,
   paths, filenames, source text, checkpoint/stats JSON, or backend responses.
4. Watch the normal fixed-code storage/ingestion error metrics. Do not enable
   knowledge read/write or root flags as part of this procedure.

## Failure and rollback

- Before apply, any mismatch or uncertainty means stop with no mutation.
- A storage failure leaves MySQL evidence unchanged. Resolve storage health and
  repeat the same dry-run; never substitute a recursive filesystem command.
- Object deletion is not transactionally reversible. Restore only the exact
  object from the approved recovery point and re-verify it against its retained
  database manifest. Never restore an entire prefix over live data.
- If postflight reports job-state drift, keep all flags disabled, stop further
  cleanup, preserve the fixed result, and escalate for reconciliation review.

## Explicit non-coverage

This WP-201 command intentionally does not process `failed`/`dead_letter`
artifacts, legal deletion requests, tombstoned sources, parsed manifests,
current raw objects, Qdrant/Neo4j projections, or objects with no surviving
database identity. Those require the deletion-request/audit lifecycle from
section 14.10 and later operations work packages. A dedicated storage lifecycle
policy for the isolated quarantine alias may be designed later, but it cannot
be inferred or enabled by this runbook.
