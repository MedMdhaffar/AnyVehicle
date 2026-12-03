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
`src/tests/db1_integration/acceptance_proposal.sql` explicitly requires platform
review before deployment. Services never apply these files or provision tenants,
cameras, runs, models, catalogues, roles, or databases.

Dedicated normal LOGIN/NOBYPASSRLS role, not schema owner/superuser. Grant USAGE on
`waycon_runtime`, SELECT on compatibility, SELECT/INSERT/UPDATE on inbox,
track_state, results and accepted; no DELETE needed. Existing DB1 adapter grants
must include public reference-table SELECT, four fact INSERTs, acceptance and
row_receipt INSERT/SELECT and required sequence USAGE. Tenant tables must enable
and FORCE RLS. Adapter requires PostgreSQL 16 and its exact compatibility marker.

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
export WAYCON_REGISTRATIONS_DIR='<private directory of platform-approved run registrations>'
export T1_CONSOLE_DB1=shared
```

Registration file `<WAYCON_REGISTRATIONS_DIR>/<run_id>.json`, owned mode 0600,
contains JSON serialization of `db1_rows.records.Resolutions`: `run`, `classes`,
`colours`, `plate_categories`, `models`, `media`, `manufacturers`. Run includes
registered run/camera/detector/database keys, lane name/key, source media, original
started_at, version, date keys, provenance, and **synthetic=false**. Camera has org,
logical/key identity, timezone and validity. Models map original recognition
model identities to approved keys. Dimensions explicitly mark approved mappings.
Media uses registered object-store identities when present. Source context/model
identities are available in run.started/run.models/sealed events and status.
No script here guesses or auto-approves platform registrations; that integration
must be supplied and tested before cutover.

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
Have the platform register that new run while it is processing. Verify facts
appear before run.ended (for tracks that settle early), then:

```bash
python -B src/scripts/check_shared_run.py benchmarks/shared-delivery-gpu-001 --timeout 120
```

Never reuse baseline/output directories. MP4/RTSP console starts use exactly the
same producer. Validate a real RTSP start/Stop, outage and queued late work too.

## Checks and measurements

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_shared_runtime.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_shared_producer.py' -v
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_recognition_benchmark.py' -v
WAYCON_TEST_PG_BIN=/usr/lib/postgresql/16/bin \
WAYCON_TEST_REDIS_SERVER="$PWD/redis-8.2.11/src/redis-server" \
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover -s tests -p 'test_shared_recovery.py' -v
```

Recovery tests create private temporary clusters only: PG outage, pre-commit
rollback/reclaim, commit-before-ACK state dedup, immutable acceptance conflict,
both domain results before EOF, AOF restart/PEL/first ACK, capacity, EOF retention.
The PG16-only analytical test installs the development contracts exclusively in
that private cluster, exercises ProductionDelivery/DB1Adapter, kills Redis after
fact commit/before ACK, and checks one fact/acceptance after retry. It does not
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

- 19 executable tests passed (7 benchmark, 2 simulated producer, 10 protocol/CPU
  rules/guard/crop tests). Four Redis tests skipped; the PostgreSQL recovery class
  could not start, so its seven tests, including analytical delivery, did not run.
- Isolated Redis and PostgreSQL both failed Unix socket binding with
  `Operation not permitted`; no infrastructure recovery claim follows.
- 154 Python files parsed with AST, schema JSON parsed, App.jsx ESLint passed,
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
