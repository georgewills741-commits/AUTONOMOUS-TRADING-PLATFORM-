# Stage 2, Checkpoint C, Unit U6 (storage and retention) — Verification Record

> **Status:** ACTIVE record of the second unit of Stage 2's checkpoint C, built before checkpoint B's venue adapters: U6, storage and retention, in `atp.storage` (the platform's database: its connection and each transaction's outcome, the one migration runner, the schema version, and each table's record of its contracts) and in `atp.marketdata` (SYS-02's tables and migrations, the writer off the hot path with its record of gaps, the readers, and the retention and archive of market data), with the names of venues and instrument types moved into the contract kernel and the structure test's rules on the database drivers, on import cycles, and on the archive's division by a day; the owner's two instructions to continue of 2026-12-01 preserved as [owner decisions 50](../handoffs/owner-decisions-50-instructions-to-continue.md); and the reconciliation of the backup commits of the change that builds U7 with its commit, `d12a5d2` ([DEC-071](../decisions/DEC-071-one-reusable-backup-branch.md), decision 4). Its three gates: "Final status and remaining issues". The stage's status is in the [Stage 2 record](stage-02-data-foundation.md); the format follows the [traceability README](README.md).

## Identity

- **Date:** 2026-12-01.
- **Stage:** Stage 2 (DATA FOUNDATION), checkpoint C, as the [Stage 2 plan](../roadmap/stage-02-data-foundation-plan.md) defines it (U6 and U7), authorized by [DEC-073](../decisions/DEC-073-stage-2-plan-approved-with-changes.md) (decision 6) and built before checkpoint B's venue adapters by [DEC-080](../decisions/DEC-080-checkpoint-c-before-the-venue-adapters.md); this change builds U6, after U7 ([checkpoint C (U7) verification](stage-02-checkpoint-c-u7-verification.md)), and with it checkpoint C ([Stage 2 record](stage-02-data-foundation.md), "Checkpoint C: U6, storage and retention").
- **Starts from:** commit `d12a5d2` on branch `claude/code-builder-constitution-rrewgf`, equal to the remote: the change that builds U7, whose machine checks passed ([run 46601256997](https://github.com/georgewills741-commits/AUTONOMOUS-TRADING-PLATFORM-/actions/runs/46601256997), triggered by its push: its jobs "checks" and "secrets" both passing). This record's own commit is entered in the project state's checkpoint log by the next change.
- **Temporary backup** ([DEC-057](../decisions/DEC-057-progress-continuity-no-loss-and-recovery.md), decision 4; DEC-071): the reusable branch `claude/unverified-backup-reusable`, reused after the eight checks below. This change's first backup commit, `e3027b8`, has as its parent `4a78739`, the last backup commit of the change that builds U7, and was pushed at 14:12:41 UTC, holding owner decisions 50's first message and the documents it changes; U6's code and tests, drafted first in a scratch clone of the repository in the builder's workspace, as U7's were, entered the repository with `8ce19ee`, at 15:08:22 UTC, and with its mutation entries `03c740d`, at 15:29:48 UTC; after the stop below, the owner's second message entered it with `5aefa36`, at 20:28:42 UTC, and the documents with the backup commits after it. Each write to the repository was followed by a backup (check 9).
- **Interruptions:** the account's 5-hour usage limit stopped the session at 15:37 UTC, while this record and the Stage 2 record's sections were being drafted in the builder's workspace (the limit reset at 19:00 UTC; the worker's restart at 17:02 UTC met the limit again), until the owner's message of 20:26 UTC. The container stopped meanwhile, ending the builder's first round of mutation entries (check 8) and the Docker daemon, which was started again at 20:27 UTC, with the same mirror, its image still on disk; the containers and volumes the stopped test runs had left were removed. Nothing was lost: the backup commit `5aefa36`, the first after the stop, differs from `03c740d`, the last before it, only in the three files the owner's second message changed after the restart (owner decisions 50, the preserved-text manifest, and the documentation index), and the drafts in the builder's workspace were kept.

## Scope

**Added:** `src/atp/storage/`, a new package, the platform's database: `_database.py` (the connection and each transaction's outcome), `_migrations.py` (the migration runner, the schema version, and each table's record of its contracts), `_numeric.py` (whether a `NUMERIC` column holds an amount as the same amount), and its first migration, `migrations/0001_schema_record.sql`; in `atp.marketdata`, `_tables.py` (SYS-02's tables, declared once, their migration generated from the declarations), `_store.py` (the writer and the readers), `_archive.py` (retention and archive), and `migrations/0001_market_data_tables.sql`; in `atp.contracts`, `_markets.py` (the names of venues and instrument types); the data-gap contract's committed schema, `contracts/atp.marketdata.data-gap/1.0.schema.json`; `tests/storage/` (`test_database.py`, `test_migrations.py`) and `tests/marketdata/conftest.py`, `test_store.py`, and `test_archive.py`; owner decisions 50; this record.

**Changed:** `atp.marketdata` (the data-gap contract, `RecordKind`, and `GapCause`; its exports, docstring, and requirement marker; the names it imports from the kernel); `atp.config` (the same names, imported from the kernel, not from `atp.marketdata`); `atp.contracts`' exports; the structure test (the import rules of `atp.storage` and `atp.marketdata`, the check for import cycles, the database drivers' owners, and the archive in `INTEGER_DIVISION_ALLOWED`, held to division by a day's length, each with planted samples); `tests/conftest.py` (the database server the database tests share); `tests/marketdata/test_contracts.py` (the data-gap contract); `tests/repository/test_values.py` (V-18 and V-22) and `test_project.py` (the workflow's image); the workflow (the image pulled by its digest before the tests); `tools/mutation/mutations.py` (117 entries for U6's rules, `S2-U6 `, and five earlier entries whose text or file moved); the preserved-text manifest, `tools/docs/preserved-texts.sha256` (owner decisions 50); and the documents the [Stage 2 record](stage-02-data-foundation.md)'s documentation status names: the developer guide, the contract conventions, the numerical policy, the architecture-to-repository map, the market-data specification, the roadmap, the project state, the Stage 2 record, the root README, and the documentation and traceability indexes.

**Requirements:** none added, removed, or changed (check 3).

**Out of scope:** the process that runs the writer and the retention, with their limits from measurement, the migrations at its start, and D7's Compose file (U10); the threat model's database boundary (U11); the restorable backup a migration that rewrites stored rows needs, none of Stage 2's doing so; how stored history reaches the indicators (U8); checkpoint D, whose place DEC-080 leaves to be assessed now that checkpoint C is built; checkpoint B's venue adapters (OQ-34; DEC-080). No venue endpoint, credential, AI, or network access to a venue is used.

**The owner's messages after the last one the previous record names** (the [checkpoint C (U7) verification](stage-02-checkpoint-c-u7-verification.md) names none after 2026-12-01, 04:41 UTC, at 07:45 UTC): the messages of 2026-12-01, 14:01 and 20:26 UTC, each "Continue ", preserved word for word as owner decisions 50, more than [DEC-047](../decisions/DEC-047-preserve-stage-transition-persistence-rules.md), decision 7, requires (it counts "Continue" among the procedural messages it leaves unkept).

## Checks

The change's own checks, on the working tree with this change: the documentation tools with the system Python 3.11, the [developer guide](../development.md)'s checks through `uv run --locked`, the database tests against the image the guide names, the mutation runner on git clones, git, and GitHub's branch list and workflow runs.

| # | Check | How | Result |
|---|---|---|---|
| 1 | The documentation checker | `python3 tools/docs/build_index.py --check-only`, after `python3 tools/docs/build_index.py` | PENDING |
| 2 | The documentation tools' self-test | `python3 tools/docs/selftest.py` | PENDING |
| 3 | No requirement added, removed, or changed | `python3 tools/docs/compare_requirements.py d12a5d2 --strict` | PENDING |
| 4 | The developer guide's checks, and the build | `uv run --locked` with `ruff check`, `ruff format --check`, `mypy`, `mypy --config-file tools/docs/mypy.ini`, and `pytest`, the database tests against PostgreSQL 16.15 with TimescaleDB 2.32.0 started from the image by its digest; `uv build` | PENDING |
| 5 | Hygiene of the change | `git diff --check d12a5d2`, its new files included; a scan of the lines it adds for local paths, session or model identifiers, and secrets | PENDING |
| 6 | The preserved texts | The change's files against `d12a5d2`, its new files included, under `docs/handoffs` and `docs/builder`; owner decisions 50's blocks against the owner's turns in the session record, byte for byte, and its manifest line | PENDING |
| 7 | Quotations | The quotation script on the lines this change adds to the documents; each quotation of a source outside the repository found in it | PENDING |
| 8 | Check 7, the mutation check ([DEC-045](../decisions/DEC-045-apply-foundation-convergence-audit.md), decision 6) | `tools/mutation/run.py`'s functions on three git clones of a backup commit, each with its remote removed, in three slices: this change's entries outside the structure test with the earlier ones whose text moved, each checked with the tests that read the code they change (`tests/storage`, `tests/marketdata`, `tests/config`, `tests/contracts`, and the repository tests of the values and the project); then the structure test's; then, on checkpoint C's final tree, the full list with the official runner, as decision 6 asks once per checkpoint, and the 62 entries whose checks read the documents | PENDING |
| 9 | The reusable branch | `git rev-list --parents` on the branch fetched from GitHub; the labels, record, trailers, and marker of each commit after `4a78739`; the workflow's runs on its pushes | PENDING |
| 10 | Stale statements ([DEC-069](../decisions/DEC-069-owner-questions-and-efficiency-directive.md), decision 4) | The stale-statement script on the active documents, and a search by subject for statements this change makes stale: storage or a database as not built or not existing, U6 as next, checkpoint C as in progress, the names of venues and instrument types as `atp.marketdata`'s, and how stored data names its contracts as undecided; and each changed document's own dates of update | PENDING |
| 11 | U6's acceptance | The plan's U6 against the code and the tests | PENDING |

## Reconciliation of the last change's temporary backup

Owner decisions 10's eight checks, on the backup commits of the change that builds U7, against its commit `d12a5d2`, before the reusable branch was used again ([DEC-071](../decisions/DEC-071-one-reusable-backup-branch.md), decision 4), on 2026-12-01 from 14:02:38 to 14:07:06 UTC. The branch held 85 commits after `953f2f6`, the last commit the previous reconciliation checked: `8f8f5dd` (2026-11-21, 20:27 UTC) to `4a78739` (2026-12-01, 07:45 UTC), each with a single parent, the one before it, and each with the labels, the record, and the trailers, without a marker.

| # | Check (owner decisions 10) | Evidence | Result |
|---|---|---|---|
| 1 | Every intended valid change is preserved | `d12a5d2`'s tree is `4a78739`'s, `a97e28c9` (`git diff --name-only`: no difference) | PASS |
| 2 | Corrections made during verification are preserved | The same tree: the fixes of that change's twelve Gate 3 runs, and its record's account of them | PASS |
| 3 | No required work exists only on the temporary backup | Each of the 46 files the commits change against `953f2f6`, whose tree is `8116301`'s, `990ce9f3`, is in `d12a5d2` as in the last backup commit; the one file of an intermediate commit not in the last, `docs/handoffs/owner-decisions-48-two-instructions-to-continue.md`, is owner decisions 48 under an earlier name, renamed during that change as its messages grew | PASS |
| 4 | No unverified or rejected implementation is accidentally promoted | `d12a5d2`'s parent is `8116301`; none of the 85 commits is in its history or in `main`'s (`7172a5c`) | PASS |
| 5 | The authoritative branch contains the correct final state | On a fresh clone of the designated branch, at `d12a5d2` (14:03:32 UTC): the documentation checker and its self-test pass, and 758 requirements, as at `8116301`, none added, removed, or changed | PASS |
| 6 | Required documentation and traceability are updated | `d12a5d2` holds that change's record with its final status, PASS for its gates, and the project state, roadmap, and Stage 2 record that describe it | PASS |
| 7 | The official verified checkpoint has been successfully pushed | `d12a5d2` is the tip of the remote designated branch, and the machine checks passed on it ([run 46601256997](https://github.com/georgewills741-commits/AUTONOMOUS-TRADING-PLATFORM-/actions/runs/46601256997), "checks" and "secrets") | PASS |
| 8 | Repository status is clean and consistent | `git status --porcelain` printed nothing at `d12a5d2` (14:04:33 UTC); the branch is not protected, and the 85 runs on its pushes ran the secret test alone, each passing | PASS |

**Result: PASS.** The backup commits' work is VERIFIED AND INCORPORATED in `d12a5d2`. The last backup commit checked is `4a78739`. The branch is then reused by this change, its backup commits appended after `4a78739`.

## Gates

**Verification 1 — the code works as intended:** PENDING

**Verification 2 — architecture and consistency:** PENDING

**Verification 3 — independent end-to-end and failure audit:** PENDING

## Gate 3 runs

- None yet.

## Findings

The findings of Gate 3's runs, numbered on from F-48, U7's last, in checkpoint C's series (DEC-045, decision 3), as checkpoint B's second increment numbered on from its first's, each with its disposition.

| # | Run | Severity | Finding | Disposition |
|---|---|---|---|---|

## Failures and fixes

| Failure | Cause | Fix | Re-run |
|---|---|---|---|
| Drafting the code, the checks refused it: mypy, a re-export the kernel's move left implicit; ruff, SQL built from text (S608); the structure test, JSON read without `parse_float` and `parse_constant`, the `math` module, integer division in the archive, an outcome's private member read, and a package without tests | The builder's first draft | SQL composed with psycopg's `sql` and DuckDB's parameters; JSON read through one reader that refuses floats and constants; the delay after a failed write in whole nanoseconds, with the wait given by the process; the archive admitted to `INTEGER_DIVISION_ALLOWED` by this change, its division held to a day's length; a test package for `atp.storage` | Check 4 |
| The builder's review of the first draft: an error while connecting, the server's included, could read as a server's refusal of the work, and the program's own error as a failed connection | Each error classified by its SQLSTATE alone, not by when it happened | The phase of the transaction recorded (connecting, working, committing): any error while connecting is `CONNECTION_FAILED`; an error of the program's own, raised before anything reached the server, reaches the caller unchanged; tests of each | Check 4; check 8 |
| The builder's review of the first draft: a batch that failed to connect, or whose commit was uncertain, was counted as a gap, and so lost, though writing it again stores each row once | The writer's first policy: every unsuccessful write a gap | Connection failures and uncertain commits written again after a delay, a record's uncertain cause kept should it end in a gap; a server's refusal counted in a gap; a cancelled write written again; tests of a short outage (nothing lost), of an outage (the hot path running on), of an unknown commit, and of a cancellation | Check 4; check 8 |
| The builder's review of the first draft: the archive's verification held a day's rows in memory, so a large day could exhaust it | Both sides read whole before comparing | A sha256 digest of each side's rows in order, read in batches through a named cursor and DuckDB's batches | Check 4 |
| The developer guide's first statement that the connection takes nothing from libpq's environment variables was too broad: a service file named in `PGSERVICE` is still read by libpq, and its test failed with it set | libpq reads its service file and client certificates before the parameters given | The statement narrowed to the parameters given (host, port, database, user, password, timeout, TLS and GSS encryption, options, encoding, and application name), with what libpq still reads named in the module's docstring, the guide, and the Stage 2 record; `PGSERVICE` left out of the test | Check 4 |
| Check 8's first round, on `03c740d`: `S2-U6 a configuration without a database accepted` SURVIVED | The test of a configuration without a database checked the refusal's type only, and the password check, reached next, raises the same type | The test, and the two of the password's declaration, check the refusal's message too; the mutant killed alone | Check 8 |
| Check 8's first round stopped after 71 of its 103 entries | The container stopped at the 5-hour limit ("Identity") | The round run again from its start on `8e766e3`, after the fix above | Check 8 |
| The builder's review (Gate 2): in the archive, which the structure test admits to integer division, its check that times are divided only by a day's length read `//`, `%`, and `divmod` calls, so `divmod` handed on, the `operator` module's division, a context's `divide_int`, and a second binding of `DAY_NS` would pass it | The check written for the forms the module uses, not for every form N4 lists | The check refuses every other form of integer division there and any binding of `DAY_NS` but its one definition, a day's length in nanoseconds; 15 planted samples, a control, a test of the length, and 11 entries | Check 4; check 8 |
| The builder's review (Gate 2): `atp.marketdata`'s requirement marker named neither MKD-007, TEC-006, nor TEC-012, which its storage implements and its tests name, so the verification matrix would show their tests without an implementation | The marker not updated with the module's storage | The marker names them; the architecture-to-repository map repeats it | Check 1 |

## Final status and remaining issues

PENDING

## Environment

This cloud environment, in the United States. Python 3.12.3 for the platform, through uv 0.12.23 and `uv run --locked`; the system Python 3.11.18 for the documentation tools; Docker Engine 29.9.2, its daemon started with `mirror.gcr.io` as its registry mirror, running PostgreSQL 16.15 with TimescaleDB 2.32.0 from the image `timescale/timescaledb@sha256:2f87efeaec6fbdd3ba4a6993b921c05d069cd8e980792cb23c7c5f32a6fe68a7`; git and GitHub's API for the branches and the machine checks' runs. No network access to a venue was used.
