# Shared recognition runtime v4

**Implemented, not validated for production cutover.** The default gate is closed.
This checkout has no usable GPU, cannot bind Redis/PostgreSQL sockets in its
sandbox, and only has PostgreSQL 19 binaries. PG16 analytical recovery, real-model
MP4/RTSP execution, and performance comparison have not passed here. Do not treat
skipped recovery tests as passes. No shared server or existing database was changed.

## Execution and ownership

```text
RunStore -> launch pipe gate -> vehicle_console_worker.run
  -> recognition_run.run -> shared_recognition_run.run
  -> RecognitionEngine (all original inference models)
  -> XADD shared stream waycon:{ORG_UUID}:inference:v4
       -> group waycon-plate-v4      -> CPU plate rules -> PostgreSQL state/results
       -> group waycon-attributes-v4 -> CPU attribute rules -> PostgreSQL state/results
       -> second completed seal joins both committed decisions
          -> PostgreSQL immutable accepted projection
          -> existing DB1Adapter transaction: acceptance + row receipts + facts
          -> confirmed COMMIT -> XACK
       -> XDEL only after BOTH required groups have acknowledged that entry
```

The console owns UI/inference only. Consumers and Redis/PostgreSQL outlive it.
The launcher waits for shared-mode producer_enabled before starting Vite;
full_stack_ready is a legacy fixture flag and stays false in shared mode. An
HTTP 200 from /api/t1/stack/ alone does not imply that legacy flag becomes true.
The producer never starts/stops Redis, creates database fixtures, consumes its
stream, deletes epochs, or waits for PostgreSQL at EOF. Completed producer status
does not mean PostgreSQL delivery is complete. `check_shared_run.py` checks that
separately with read-only transactions. Both groups receive the stream, including
irrelevant domain events, so retention has a fixed, explicit two-group contract.

The engine still uses existing provisional parsing/routing/cache rules to choose
which crops and models to run. Changing that planner would change inference.
It strips those provisional conclusions from published events. Plate consumers
replay the unchanged CPU parser/marker/number/category/cache policies from raw
model returns; attribute consumers parse raw VLM JSON using the existing taxonomy.
Neither service initializes an inference model or imports torch/Paddle on its
tested execution path. DINO query features are matched against a frozen,
checksum-verified gallery using the existing CPU ReferenceIndex.match. The
attribute process does not execute plate rules when joining committed decisions.

The worker and GPU preflight call native_runtime.prepare before native imports.
It loads the interpreter/base environment's libstdc++.so.6 when present. This
prevents OpenCV/torch from selecting an older system C++ ABI before Conda ICU,
which otherwise caused the manufacturer binding import to fail with
`CXXABI_1.3.15 not found`. No system libraries, wheels, weights or model rules are
modified. The audited llama_cpp package imports optional diskcache/SQLite support,
but no disk cache is instantiated; the SQLite connection audit guard remains
active. The native-import regression test verifies imports and blocked database
access without constructing an inference model. GPU inference still needs a
real run on the host.

## Event contract and compatibility

Envelope: `schema_version`, `event_id`, `org_id`, `run_id`, `camera_id`, `track_id`,
`kind`, `sequence`, `body`. Schema is `src/contracts/waycon_inference_v4.schema.json`.
Each Redis stream entry has exactly one field, `json`, containing canonical JSON
bytes. Images/pixel arrays never enter Redis. Limits: 8 MiB/event, depth 40,
300,000 JSON nodes, string length 65,536, array length 128, signed-bigint IDs.

| Kind | Body and purpose |
| --- | --- |
| `run.started` | Source kind/checksum/metadata, natural context/start time, registered logical camera, detector identity, artifact root, sampling and manufacturer setting. No RTSP URL. |
| `run.models` | Loaded model/policy identities. Lazy category identities also appear in sealed evidence. |
| `track.opened` | `life` (original context/receipt/service ID; closure may be null), `data`. |
| `attributes.inferred` | `life`, `data.attempt`: frame identity and raw VLM `model_output` or original failure. No authoritative manufacturer/colour claim. |
| `plate.inferred` | `life`, `data.attempt`: ordinal, plate-track ID, receipt, quality, raw ordered category/marker/OCR returns, required crop reference and model provenance. DINO query is 12x128 numbers, not pixels. |
| `track.closed` | `life` with closure, `data.incomplete`. Model work may still arrive before seal. |
| `track.sealed` | Complete settled `evidence` and selected `crops` (kind, durable file URI, checksum). Includes original receipts/models, all admitted attempts and cache history needed for cross-vehicle plate associations. This is the authoritative finalization barrier. |
| `run.ended` | End reason, decoded/analyzed frame counts and sealed tracks. Never causes Redis deletion. |

Run events use track 0 and sequences 1/2/3. Track sequences increase per service
track. UUID5 IDs bind version/tenant/run/camera/track/kind/sequence to one configured
namespace. Retries reuse identical bytes. Same event identity with a different
digest is rejected. Changing namespace mid-run is unsupported.

Original v3 natural vehicle/row identities and DB1 construction/validation remain
in use; v4 is a new inference envelope, not a compatible legacy stream message.
`ResolvedRecognitionCodec` is an internal bridge bound to both PostgreSQL-committed
CPU decisions, not an untrusted-network decoder. Its output still undergoes
natural row, registration and adapter validation. Historical v3 replay remains
available, and refuses v4 directories instead of constructing a SQLite outbox.

## PostgreSQL and ACK boundary

Platform migration owners must review/install `src/contracts/shared_runtime_v4.sql`
explicitly, and supply approved existing DB1 tables and adapter compatibility
metadata. `src/db1_contract/*.sql` describes a development contract; the retained
`src/tests/db1_integration/acceptance_proposal.sql` is the historical test proposal.
The explicit service-owned setup template is now
`src/contracts/db1_delivery_v1.sql`; it still needs platform review before
deployment. Services never apply these files or provision tenants,
cameras, catalogues, roles, or databases. The CPU services now insert missing run,
detector/recognition model and source-media metadata into the existing tables;
they never create schema or user accounts.

Dedicated normal LOGIN/NOBYPASSRLS role, not schema owner/superuser. Grant USAGE on
`waycon_runtime`, SELECT on compatibility, SELECT/INSERT/UPDATE on inbox,
track_state, results and accepted; no DELETE needed. Existing DB1 adapter grants
must include public reference-table SELECT, four fact INSERTs, acceptance and
row_receipt INSERT/SELECT and required sequence USAGE. Tenant tables must enable
and FORCE RLS. Adapter requires PostgreSQL 16 and its exact compatibility marker.
Automatic registration additionally requires INSERT on public.dim_model,
public.dim_run and public.media_object, with their sequence USAGE. Organization,
camera/SCD2 version, vehicle lane, calendar and label catalogues must already
exist. They are not created or renamed from inference output.

Consumer startup probes required relations with read-only to_regclass calls
before consuming Redis. Missing runtime/delivery/platform tables produce one
`database_schema_setup_required` report with `missing_tables` and `retry=false`,
then exit 2. Automatic registration inserts records into existing tables; it does
not install the schemas. A table removed while processing similarly stops the
service without ACKing the failed event. Schema setup belongs to the database
owner; restarting or changing environment variables cannot create these tables.

If the three db1_delivery tables are missing, generate the one-time SQL, including
the exact compatibility marker for the current recognition adapter:

```bash
python -B src/scripts/prepare_delivery_schema.py
```

This writes `runtime/db1-delivery-setup.sql` and never connects to PostgreSQL or
Redis. Review that generated file. With the database owner's authorization,
apply it once using the same setup connection used for the runtime schema:

```bash
psql -h 127.0.0.1 -p 5433 -U intern -d intern \
  -v ON_ERROR_STOP=1 -f runtime/db1-delivery-setup.sql
```

It creates only db1_delivery.compatibility, acceptance and row_receipt, their
tenant policies and the compatibility row in one transaction. Existing public
tables, rows, users and grants remain unchanged. Existing tables are not dropped,
truncated or replaced; rerunning an already-applied setup fails rather than
overwriting delivery history. Do not apply the template directly or use the old
fixture setup to initialize a shared database. Restart the consumer afterward.

For the existing development server where `intern` is the only administrator,
both CPU service processes may explicitly enable:

```bash
export WAYCON_DEV_ALLOW_INTERN_SUPERUSER=1
```

This exception accepts a privileged role only when both session_user and
current_user are `intern`. Other privileged users and role switching remain
rejected; the default remains unprivileged roles only. The services log a startup
warning because PostgreSQL tenant RLS does not protect a superuser/BYPASSRLS
connection. This is a development exception, not tenant-isolation validation.
It changes no database roles or grants, and does not skip schema, registration,
tenant identity, payload conflict, commit or ACK validation. Unset it for normal
production role enforcement. The existing private intern DSN can be supplied
through WAYCON_DATABASE_DSN_FILE without copying its password.

1. `SharedConsumer.step` reads at most 32 events (hard limit 128), blocking at
   most 250 ms for a batch. It commits that batch immediately; no EOF batch.
2. One PostgreSQL transaction persists inbox digest and per-domain track state;
   sealing also persists the service decision, source digest and crop references.
   Advisory locks serialize a track/service. Synchronous commit is on, lock wait
   is bounded at 2 seconds and state statement time at 15 seconds.
3. The first group's seal may ACK after its durable decision commit. The second
   group's seal joins both results, freezes the complete resolved adapter payload
   in PostgreSQL `waycon_runtime.accepted`, and calls the unchanged DB1Adapter.
   It writes all typed facts, acceptance and row receipts in a transaction.
4. **Only after confirmed relevant commit does the consumer call XACK.** A crash
   before commit leaves pending input. A crash after commit/before ACK safely
   retries the same frozen projection. Existing DB1 receipts reconcile uncertain
   commit outcomes and reject conflicting payloads instead of silently changing
   the accepted result. This supporting PG projection replaces the protection of
   the old SQLite accepted outbox; it is not a file journal or evaluation store.
5. Own pending entries are retried first, abandoned entries reclaimed using
   XAUTOCLAIM after 60 seconds, then new entries. Both services must eventually
   handle every event. No automatic dead-letter ACK: malformed/conflicting inputs
   remain pending and report safe IDs/error types for operator investigation.

Late results before seal remain durable; original sealed evidence determines
the final decision. Historical sequence events arriving after seal cannot mutate
it. A new event after the seal sequence or a conflicting reseal is rejected.
Track decisions can reach PostgreSQL while later frames are processing. A track
still open at EOF naturally waits for its closure/settlement.

## Redis recovery, retention and outage limits

Platform Redis 6.2+ must have durable storage for its AOF directory and these
operator-configured settings (the runtime checks them, never changes them):

```conf
appendonly yes
appendfsync always
no-appendfsync-on-rewrite no
maxmemory 1gb
maxmemory-policy noeviction
```

1 GiB is an example **bounded** memory allocation, not a measured sizing result;
any positive maxmemory is required. Monitor memory, disk/AOF health, stream depth,
group lag and PEL. Preserve the AOF volume through restart; do not use disposable
container storage. Do not externally expire/trim this stream or delete its groups.
Provide CONFIG GET and INFO access for verification and stream/EVAL access scoped
to this tenant. Redis Cluster has not been exercised; both Lua keys use one hash
slot. AOF protection is a local-primary contract, not replicated failover or
disk-loss protection. Platform backup/replication remains an operational concern.

Redis authentication is independent of PostgreSQL. An authenticated URL has the
form `redis://USERNAME:PERCENT_ENCODED_PASSWORD@HOST:PORT/0` (`default` is the
usual requirepass user). Enter credentials privately; do not print the URL.
Consumer authentication and ACL failures now report `redis_authentication_failed`
or `redis_acl_permission_denied` once and exit 2. Connection outages still retry;
changing SQL schemas cannot repair Redis credentials or command permissions.

Stream entries have no TTL or MAXLEN trim. Fixed required groups start at 0-0.
`<stream>:acks` is a hash of entry ID to the two-group ACK bitmap; Lua XACKs and
updates it, then XDELs an entry and its bitmap only when both groups have ACKed.
`<stream>:event:<event UUID>` is a seven-day string digest/stream-ID dedup record;
its TTL does not expire unhandled stream entries. PostgreSQL inbox/accepted
identities provide lasting duplicate/conflict protection after that TTL.

Backpressure: 50,000 retained stream entries; producer model-event buffer 4,096
events/64 MiB. Required publish retries for 30 seconds with 50 ms to 1 second
backoff, bounded socket waits. Full broker/outage fails the run visibly with
`required_publication_unconfirmed`; it never silently drops an event. Total
failure latency can include the final socket timeout. Consumer reconnect backoff
is 1 second. Required events/crops never use the optional preview queue.

If the producer crashes **before Redis accepts an event**, its in-memory pending
work is not recoverable automatically. The run is incomplete and must be rerun
with a new run identity; there is no file outbox, automatic video checkpoint or
automatic repair of an unsealed track. If Redis accepted it but the reply was
lost, accepted input survives under the AOF contract and stable retries/PG inbox
handle duplicates. Accepted partial-track state remains in PG, but cannot invent
missing model results or seal an abruptly killed producer. EOF/Stop/console exit
never destroys Redis work still needed by consumers.

## Files and user-facing changes

| Output | New production runs |
| --- | --- |
| `evaluation.sqlite3`, SQLite WAL/SHM, evaluation model-call/quality/review/CSV records | Not created/opened. No replacement evaluation recorder, diagnostic switch, or evaluation database. |
| `outbox.sqlite`, execution-fence SQLite | Not constructed on the v4 path. Historical replay code retained until full recovery cutover passes. |
| `attribute-crops/`, `attribute-inputs/`, `plate-inputs/`, `quality_decisions.jsonl`, `plate-decisions.jsonl` | Debug/duplicate copies stopped. |
| Plate prediction/feedback/track-final JSONL under `plate-evidence/` | Stopped; meaningful required inference evidence goes through Redis/PG. |
| `plate-evidence/crops/<sample-id>.jpg` | Kept for every published admitted plate attempt; immutable URI/SHA/byte count. |
| `crops/track-<service-id>-vehicle.png`, `...-plate.png` | Kept for selected settled result when available. Durable write finishes before publishing references. |
| `required-spill/*.png` | Only lossless internal inference retention above 128 MiB RAM budget; released after use, never published as result evidence. |
| `runtime-assets/reference-index.npz` and `.json` | Frozen, hashed gallery for CPU policy recovery; keep while events/results require it. |
| `media-objects/waycon-local-media/<org>/<camera-hash>/clips/<sha>.video` under the artifact root | One retained source copy per camera/checksum for MP4 registration. Actual bytes are copied, hashed and fsynced before publishing their URI; RTSP creates no clip. |
| `runtime/registrations/<run-id>.json` and per-run `.lock` | Automatically generated private database-key mappings and writer coordination, not an acceptance/outbox journal. |
| `crops.json` | Compact currently retained selected-crop manifest; durable historical references are in PG results. Not a full run-row journal. |
| `config.json`, `status.json`, lifecycle/worker/stop files | Retained. Status updates at most once/second plus state transitions/finalization; `rows=[]`. No settled-row list serialized every frame. |
| `preview.jpg` | Latest-only background writer, at most one pending plus one in-flight; offers every 500 ms, optional stale frames coalesce. Errors counted. EOF/stop joins writer. RTSP decoder no longer writes competing live-preview/input-counts files. |
| `benchmark*.json`/optional profile, `failure.json` on failure | Operational reports only. No plate/credential values in safe failure report. |

Mount WAYCON_ARTIFACT_ROOT durably at the **same absolute path** on producer and
consumer hosts. File URIs are the implemented durable-reference transport; no
object-store uploader is introduced. Do not garbage collect published crops or
gallery files based only on producer completion. PG typed rows keep existing
media-resolution rules; they do not pretend a local file was uploaded to S3.

Console now shows progress/preview and directs users to platform results, without
inventing local final rows. New runs have no evaluation/review/CSV feature; old
evaluation pages, reviews, CSV and SQLite files remain accessible through the
historical catalogue. New runs are excluded from that catalogue before launch.
Existing files/artifacts were not removed. The pipe launch gate, models/settings,
frame sampling, normal RTSP latest-frame drops and recognition rules stay intact.

The old normal DB1 path provisioned a private fixture once when a run's retained
database registration was absent, then reconnected on later epochs. It did not
create the full fixture per track; a separate older fixture consumer path could.
The new runtime never imports that fixture path.

## Configuration and exact commands

For this checkout's local development instance, Redis was started separately on
port **6381**. Source `runtime/waycon-dev.env` from the repository root in each
engine/consumer terminal to reuse the supplied organization/camera/DSN-file
settings. This contains no password and enables the explicit intern development
exception. Keep the Redis terminal running; its data-directory name
`runtime/redis-6380` does not change the listening port. The unrelated server on
6379 is not used. This development file is installation-specific, not a shared
production configuration. Live connectivity cannot be verified from this
sandbox; use the commands on the host.

From repository root, activate cuda-dev. Set these to **platform-supplied** values;
the placeholders below are not usable registrations. Keep Redis credentials in
the environment/private launcher config and the DSN in an owned mode-0600 file.

```bash
export WAYCON_REDIS_URL='redis://<platform Redis endpoint>/0'
export WAYCON_ORG_ID='<registered organization UUID>'
export WAYCON_IDENTITY_NAMESPACE='<fixed UUID namespace>'
export WAYCON_CAMERA_ID='<registered logical camera ID>'
export WAYCON_CAMERA_VALID_FROM='<camera SCD2 timestamp with timezone>'
export WAYCON_ARTIFACT_ROOT='/home/intern/part-time/waycon-main'
export T1_CONSOLE_RUN_ROOT="$WAYCON_ARTIFACT_ROOT/src/vehicle/media/t1-console"
export WAYCON_DATABASE_DSN_FILE='<owned private PG16 application DSN file>'
unset WAYCON_REGISTRATIONS_DIR
export T1_CONSOLE_DB1=shared
```

Consumers now create missing run/model registrations automatically and generate
the mapping files. Leave WAYCON_REGISTRATIONS_DIR unset: the default is
`$WAYCON_ARTIFACT_ROOT/runtime/registrations`, created on the first event. An
explicit WAYCON_REGISTRATIONS_DIR only overrides that location; it does not
enable a separate read-only mode. Both services must share the same directory.
Do not use a different folder per service.

On run.started, each service commits the original start metadata to its durable
runtime state, then idempotently inserts/resolves the detector, input media and
dim_run record before ACK. The metadata describes the actual run ID, camera
version, start timestamp, model name/version/task and source; no latest-run or
model fallback is used. Both services use the same natural identities. Database
uniqueness/advisory locks and conflict checks reject incompatible existing rows.
No INSERT overwrites a different registered payload.

On each joined track.sealed result, the service registers newly executed model
identities and resolves existing class/colour/category/manufacturer catalogue
entries by exact name. The mapping JSON is updated with a union of all previous
models/dimensions/dates. Both services serialize updates with a per-run file lock
(five-second acquisition bound) and PostgreSQL run lock. Metadata transactions
commit before the mode-0600 JSON becomes visible through atomic fsync/rename.
The service loads that file for normal adapter delivery. A crash after metadata
commit but before the JSON write retries idempotently and regenerates the file.
File errors propagate and leave the event unacknowledged. JSON contains only
registrations, not accepted results, passwords, image pixels or a file outbox.

MP4 registration retains a verified content-addressed source under
`$WAYCON_ARTIFACT_ROOT/media-objects/waycon-local-media/`. Its DB bucket is
`waycon-local-media`; object_key is relative to that directory. This is an
explicit **local filesystem media namespace**, not an S3/MinIO upload. Consumers
must share this mount; a platform media reader must map that namespace to the
same directory. S3 delivery/serving is not implemented here. The producer keeps
its original decode path and copies source bytes only for durable registration.
Unchanged camera/checksum pairs reuse the retained file; mutation is rejected.
This adds initial copy/hash/disk cost (`source.persist`) and disk retention; it
must be included in new benchmark results, with first-copy versus reuse noted.
RTSP registers source_kind=stream and does not retain a source clip.

Missing organization/camera/lane/calendar/catalogue entries, missing grants,
conflicting metadata or failed file writes still block delivery, with safe error
codes and pending events preserved. They are not fixed by creating new schemas
or by silently mapping labels. Older v4 run.started events without the new source
metadata cannot be auto-registered; they remain pending with an explicit rerun
code. New runs publish the required metadata and retain it in PostgreSQL even
after both groups ACK the header. check_shared_run.py reads counts directly from
PostgreSQL without needing a registration-directory environment variable.

Enable the following **only in isolated staging for validation**, then in
production only after the remaining recovery/real-model checks pass:

```bash
export WAYCON_SHARED_RUNTIME_ENABLE=1
python -B src/scripts/recognition_service.py --service plate --name plate-01
```

In a separate process with the same settings:

```bash
python -B src/scripts/recognition_service.py --service attributes --name attributes-01
```

Start the existing console with `python -B src/scripts/vehicle_console_launcher.py`
or use the real worker benchmark below. Services may start before/after a run;
keep them running while inference is active to verify continuous delivery.

```bash
python -B src/scripts/benchmark_recognition.py \
  --video '/home/intern/part-time/10.0.0.78_01_20261029165418543 - Trim.mp4' \
  --out benchmarks/shared-processing-gpu-001 \
  --sample-every 1 --manufacturer --db1 off
```

For the **processing-only** comparison, use an isolated persistent staging Redis
and no CPU consumers on that tenant stream. Both groups are still created and
input remains recoverable. `--db1 off` is a compatibility CLI flag and cannot
stop independently running consumers. Repeat with both services running and a
fresh output directory `benchmarks/shared-delivery-gpu-001` for end-to-end work.
Run/model/input registrations and their JSON are generated while processing.
Verify facts appear before run.ended (for tracks that settle early), then:

```bash
python -B src/scripts/check_shared_run.py benchmarks/shared-delivery-gpu-001 --timeout 120
```

Run the checker after the producer command returns, with both consumers still
running. It reads PostgreSQL in a consistent read-only snapshot per poll and
checks the new `waycon_runtime.service_acceptance` receipts for **each** service;
it does not expect historical joined acceptances. Exact event/digest and
track/camera identities must agree, every decision must have its own receipt,
and both services must resolve the same shared run and vehicle parents.

Redis ACK verification is scoped to that run's published events, using retained
publication IDs and each group's delivered position/pending list. Unrelated
runs' backlog does not block this check. Missing publication records (which
expire after seven days) cannot prove ACK and leave verification incomplete.
The checker never reads model payloads from Redis or changes stream/group state.

The JSON report distinguishes `database_complete`, `redis_ack_complete`, and
`delivery_complete` from `benchmark_complete`. Exit code 0 requires a completed
MP4 at EOF with `full_video_complete=true` and fully committed/acknowledged
delivery. Stopped/partial runs can have drained delivery but exit 1, as do failed
runs and timeouts. `database_checks` explains failed database conditions. This
is a completion check, not a measurement of end-to-end time from producer start.

Never reuse baseline/output directories. MP4/RTSP console starts use exactly the
same producer. Validate a real RTSP start/Stop, outage and queued late work too.

## Checks and measurements

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_shared_runtime.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_platform_registrations.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_runtime_registration.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_shared_producer.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_recognition_benchmark.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_shared_run_check.py' -v
WAYCON_TEST_PG_BIN=/usr/lib/postgresql/16/bin \
WAYCON_TEST_REDIS_SERVER="$PWD/redis-8.2.11/src/redis-server" \
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_shared_recovery.py' -v
```

Recovery tests create private temporary clusters only: PG outage, pre-commit
rollback/reclaim, commit-before-ACK state dedup, immutable acceptance conflict,
both domain results before EOF, AOF restart/PEL/first ACK, capacity, EOF retention.
The PG16-only analytical test installs the development contracts exclusively in
that private cluster, automatically registers its run/model/media and JSON,
exercises ProductionDelivery/DB1Adapter, kills Redis after fact commit/before ACK,
and checks one fact/acceptance after retry using retained run-start metadata. It does not
prove production schema compatibility or every real-model domain combination.
Existing deleted `vehicle/common/tests` fixtures were not restored or imported.

Additional cutover checks on PG16 staging: kill a consumer before analytical
commit (no facts and input pending), after commit/before ACK (one fact per UID),
stop/restart PG during delivery, restart persistent Redis abruptly, then EOF/Stop
with consumers offline and restart them. Use private staging fault injection;
never kill shared production servers to perform these checks. Real MP4 and RTSP
runs must complete under the installed SQLite audit guard, show no SQLite files,
and have all referenced crop hashes verified before removing the gate. The guard
rejects CPython sqlite3.connect before it opens a database; third-party native
SDK behavior still needs the real-machine run.

Benchmark uses inclusive host wall times and existing GPU synchronizations; no
new synchronization was added for profiling. Operational aggregate counts,
seconds, maxima and errors replace per-call evaluation records. Model calls
remain serialized by the existing native lane. Ultralytics exposes its own
preprocess/inference/postprocess; other model APIs combine those stages. Do not
sum nested/overlapping timings. CPU consumer 5-second JSON telemetry reports
read wait, CPU/state transaction, adapter delivery and ACK timings, stream depth,
group lag, pending entries and session counts. Redis message dwell and native
lane lock wait remain unavailable. Each process uses a reused PG connection.

`benchmark.json` reports producer wall/loop/settlement/counters/executor queue/RSS
and PyTorch allocator peaks; `status.json` reports runtime counters/queues/model
metrics. `benchmark-launch.json` adds whole-subprocess wall time. Producer
settlement excludes independent PG completion; legacy field
`settlement_and_delivery_seconds` is retained with `producer_settlement_seconds`
as the explicit v4 alias. Whole-process GPU allocator-independent peaks and
simultaneous process-tree memory are unavailable, not estimated.

Step 1 comparison: 1,412 frames, 25 FPS, 56.48 video seconds, 732.03 subprocess
seconds, 367.16 cumulative evaluation SQLite seconds over 14,617 transactions,
DB1 off. SHA256 `8c097c19bba46de4d63ef13045ac5f80c9c276d81642e376f8c7601dbe48df10`.
The 10,722-frame/30m24s PDF run is a separate historical reference. Current
manifest records Git revision, dirty-source fingerprint, actual model hashes,
sampling and runtime. Shared publication/persistence differs from Step 1 private
Redis and must be reported even in the processing-only comparison. No new GPU
timing or speedup has been measured here.

Local verification completed on this checkout:

- 37 executable checks passed across the suites (7 benchmark, 2 simulated producer,
  10 protocol/CPU rules/guard/crop, 4 role-policy, 7 existing-registration lookup,
  7 automatic-registration tests). Automatic tests include file-write recovery,
  concurrent mapping writers, idempotent metadata, conflicts and actual source
  bytes. Their database is a contract-shaped test double, not a live PG result.
  Four Redis tests skipped; the PostgreSQL recovery class
  could not start, so its seven tests, including analytical delivery, did not run.
- Isolated Redis and PostgreSQL both failed Unix socket binding with
  `Operation not permitted`; no infrastructure recovery claim follows.
- 158 Python files parsed with AST, schema JSON parsed, App.jsx ESLint passed,
  Vite production build passed. Existing whitespace warnings in the user's
  recognition_run comments were left unchanged; unrelated deleted tests and
  existing classifier/model/artifact changes were not restored or cleaned up.
- Console readiness/start ignores inherited fixture flags; it cannot probe the
  old fixture database on normal API requests. Django already uses its dummy ORM
  backend (`src/vehicle/vehicle/settings.py:94`), which was left unchanged.
- Actual same-input benchmark command was attempted with output
  `benchmarks/shared-runtime-local-001`; exited 2 before inference. Manifest
  confirms the exact 1,412-frame/25 FPS/SHA workload above. `benchmark-blocked.json`
  records unavailable CUDA, absent shared configuration and the closed cutover
  gate. There is no new timing result and no measured speedup.
