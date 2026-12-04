# Shared PostgreSQL parent delivery (reviewed cutover required)

This checkout implements one original `run_id` and one vehicle per `(run_key,
track_id)`. It does **not** apply a migration to the platform database. Deployment
is blocked until the migration and isolated PG16/Redis recovery checks pass.

## Verified schema and platform callers

The operator supplied live `information_schema` and all 64 result/parent
constraints. They match `mohamed/VehicleRec/vehicle/api/migrations/0005_fixed_model_groups.py`
and `0006_dim_run_service_group.py`:

* `dim_run.run_id` is globally UNIQUE. `(run_key,org_id,camera_key)` is UNIQUE and
  every fact references it. `(camera_key,org_id)` references `dim_camera`.
* `dim_model` has UNIQUE `(model_name,version)` and `(model_key,models_id)`;
  `models_id` is NOT NULL and references `run_models`.
* `dim_run.model_key` references **run_models.models_id**, not dim_model.
  UNIQUE `(run_key,model_key)` supports `fact_vehicle_run_group_fk`.
* `fact_vehicle` has UNIQUE `(run_key,track_id)`, UNIQUE `uid`, and UNIQUE
  `(run_key,track_id,org_id,camera_key)` (also a grouped five-column unique).
* Plate, colour and make have UNIQUE `uid`, ungrouped tenant/camera/track parent
  FKs and grouped five-column parent FKs. Plate fixes `models_id=1`; colour and
  make fix `models_id=2`. Each result's `(model_key,models_id)` references
  `dim_model(model_key,models_id)`.

The old schema cannot represent both service groups on the same parent. The
focused `src/contracts/shared_parent_delivery_v1.sql`:

1. Adds nullable `dim_run.detector_model_key -> dim_model(model_key)`.
   New shared runs have `model_key=NULL`, detector_model_key populated. Existing
   runs and their group IDs are unchanged; no historical detector is guessed.
2. Allows a NULL group for a shared vehicle. Retains the run/group FK (NULL skips
   that composite FK), all natural uniqueness constraints and the ordinary
   result-to-vehicle FKs. Removes **only the three grouped result-to-vehicle FKs**.
3. Adds triggers requiring legacy vehicles/results to retain their original
   group relationship; shared vehicles have NULL group. Parent group is immutable.
   Result fixed-group checks and model/group FKs are untouched.
4. Adds tenant-RLS-protected `waycon_runtime.service_acceptance` and the
   `shared-parent-delivery-v1` compatibility marker. No rows are backfilled,
   deleted or reassigned. Old runtime accepted projections and delivery receipts
   remain accessible and protected.

The sibling platform's `api/model_groups.py` and `api/model_registry.py` use the
fixed 1/2 model groups. `api/db1.py` writes service-prefixed runs, checks
`run.model_id` against its group, and supplies model groups on every fact. These
legacy writes retain their fields and constraints. They must **not** be used to
reopen a new shared Waycon run as a service-prefixed run. The inspected API views
expose health only; models/admin expose the analytical tables. Unfiltered reads
and ordinary parent joins can retrieve both result types. Readers that filter
parents by group, or inner-join the parent's group, must use result membership
instead; NULL denotes the shared parent, not missing inference.

The platform owner should represent `detector_model_key` as a nullable FK to
DimModel and override FactVehicle.run_models to nullable in Django migration
state (the other three fact group fields remain NOT NULL). DimRun.model is already
nullable. No sibling platform files are changed by this checkout. Applying the
SQL alone does not update Django migration state or unknown deployed readers.
Those changes must be coordinated with its owner before platform deployment.

## Runtime and ACK boundary

Engine -> unchanged v4 Redis stream -> plate/attributes consumer groups -> each
service's PostgreSQL transaction -> ACK. Neither service calls its peer's CPU
rules or waits for a joined decision. Inference models/events/sampling are unchanged.

PostgresState first commits each group's raw-event inbox, aggregation state and
CPU decision. ProductionDelivery reads only its own committed decision. Its
registration transaction resolves the same original run ID, camera and detector,
using an advisory run lock, UNIQUE run_id and conflict checks. It supplies group 2
for detector/VLM models, group 1 for composite plate OCR models, validating existing
run_models roles rather than inventing catalogue rows or IDs.

SharedDB1Adapter reuses the production adapter's PG16, RLS, timestamp, dimension,
model, tenant, row-contract and transaction validation. It takes the same vehicle
advisory lock in both services. It inserts one parent, or verifies all its stable
identity/lifetime fields against the other service's parent. Plate creates an
unknown-type placeholder; attributes alone fills class_key/class_conf from its
existing CPU decision. A late plate write never erases the attribute decision.
The parent UID and original run/track IDs do not change.

Each transaction inserts only its service's result rows and its own acceptance
receipt, keyed by `(org_id,service,identity)`. The receipt contains the canonical
validated construction (natural payload, SQL projections, diagnostics), plus a
hash of the complete original inference evidence and the service name. Peer raw
outputs are not replayed to prepare the local construction. These in-transaction
receipts replace the new path's joined/frozen acceptance dependency; there is no
file outbox or SQLite. Exact retries compare full canonical payloads and verify
analytical rows. Conflicting payloads, unreceipted existing facts, a changed group
or missing fact raise visible errors. Attribute enrichment is the sole permitted
change to the shared parent: plate retries deliberately verify all other fields.

`deliver()` returns after its fact+receipt transaction commits. Only then does
SharedConsumer call the existing ACK Lua script. A state commit alone cannot ACK
a seal. Before-commit failure rolls back facts/receipt; commit-before-ACK retries
find the receipt and return identical after verification. An uncertain commit is
resolved by reconnecting and repeating the same locked transaction. Entries remain
until both unchanged groups ACK; producer/server retention is unchanged.

A blocked first run.started metadata event remains pending; it is not skipped.
Ready tracks commit on track.sealed, without waiting for run.ended/EOF. Late model
returns still follow the unchanged engine seal/lifetime contract.

## Pending events and deployment order

1. Stop both consumers and stop/start no additional analyses during cutover.
   Keep the shared Redis server/AOF and all retained artifacts. Do not reset groups,
   flush Redis, delete entries or edit run IDs. Take owner-approved database backups.
2. Run the private tests below. The shared database migration needs explicit owner
   approval. The SQL is transactional with a five-second lock timeout; inspect
   constraints, platform reader changes and grants together. Do not run it twice.
3. Inspect old acceptances read-only. `waycon_runtime.accepted` and
   `db1_delivery.acceptance` may contain immutable joined projections. New delivery
   refuses to reinterpret such a track. A track with an old acceptance, existing
   analytical fact without a service receipt, or previously registered nonshared
   dim_run needs a separately reviewed reconciliation, not blind replay/deletion.
   The reported NotNullViolation events failed before metadata/fact registration,
   but verify that condition for every affected run. Existing JSON registrations
   must agree with the database; conflicting mappings are never overwritten.
4. After approval, the owner applies:

   ```bash
   psql -h 127.0.0.1 -p 5433 -U intern -d intern -v ON_ERROR_STOP=1 \
     -f src/contracts/shared_parent_delivery_v1.sql
   ```

   The application role needs SELECT/INSERT on service_acceptance, SELECT on
   delivery_compatibility/run_models and UPDATE(class_key,class_conf) on
   fact_vehicle in addition to existing runtime/table/sequence privileges. Keep
   normal RLS and tenant settings; the existing explicit intern development
   exception remains opt-in. No schema/role changes run automatically.
5. Restart consumers with the same names/environment. They read their own pending
   entries, then reclaim abandoned entries after the configured 60 seconds. v4
   event IDs, raw-event inbox hashes, group names, persisted CPU decisions and
   retained media remain compatible. Old joined/frozen tables are retained.

   ```bash
   source runtime/waycon-dev.env
   python -B src/scripts/recognition_service.py --service plate --name plate-01
   # separate terminal, same environment:
   python -B src/scripts/recognition_service.py --service attributes --name attributes-01
   # engine/console remains unchanged:
   bash src/scripts/run_vehicle_console.sh
   ```

## Verification

No tests below read the platform DSN or use its Redis URL. Private infrastructure
uses temporary directories, a private PostgreSQL cluster and Redis Unix sockets.
Use PostgreSQL **16** binaries for full production adapter tests:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:tests python -B -m unittest \
  test_shared_parent_delivery.IndependentDeliveryTests test_runtime_registration \
  test_platform_registrations test_database_roles test_service_schema test_shared_postgres

WAYCON_TEST_PG_BIN=/path/to/postgresql16/bin \
WAYCON_TEST_REDIS_SERVER="$PWD/redis-8.2.11/src/redis-server" \
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:tests python -B -m unittest -v \
  test_shared_parent_delivery.SharedParentPostgresTests test_shared_recovery
```

The private fixture reconstructs the relevant platform 0005/0006 constraints,
then applies the proposed SQL; it never migrates the shared database. Integration
assertions cover either arrival order, an offline peer, concurrent run/parent
creation, rollback before fact commit and retry after commit before ACK, before
any EOF event. Existing recovery tests cover broker restart and pending-state
reclamation/PostgreSQL outage. Skips are blockers, not successful recovery tests.

Use this read-only query after an approved isolated run to show the actual common
vehicle key (fake values must not be presented as measured evidence):

```sql
SELECT r.run_id,v.vehicle_id,v.track_id,p.plate_read_id,c.colour_read_id,m.make_read_id
FROM public.dim_run r JOIN public.fact_vehicle v USING(run_key,org_id,camera_key)
LEFT JOIN public.fact_plate_read p USING(run_key,track_id,org_id,camera_key)
LEFT JOIN public.fact_vehicle_colour c USING(run_key,track_id,org_id,camera_key)
LEFT JOIN public.fact_vehicle_make m USING(run_key,track_id,org_id,camera_key)
WHERE r.org_id = current_setting('app.org_id')::uuid
ORDER BY r.run_id,v.track_id;
```

`vehicle_id` exists only on the parent: child links use the original composite
run/track/org/camera identity. Independent services need no duplicate vehicle IDs.

## Checks executed in this checkout

* `python -B -m unittest test_shared_parent_delivery.IndependentDeliveryTests test_runtime_registration test_platform_registrations test_database_roles test_service_schema test_shared_postgres` with `PYTHONPATH=src:tests` and bytecode disabled: **27 tests passed**.
* `python -B -m unittest discover -s tests -p 'test_shared*.py'`: **21 tests ran, 6 skips, no failures**. Both private PostgreSQL server classes and the four Redis tests could not bind sockets (`Operation not permitted`). A class-level skip does not count its unexecuted individual recovery cases as passes.
* `python -B -m unittest -v test_shared_parent_migration`: **passed** using the installed **PostgreSQL 19.0**, a temporary private `initdb`, and `postgres --single -j`. No server/socket was launched. The migration was applied to reconstructed platform constraints after seeding a legacy row. Both arrival orders, repeated parent insertion, distinct tracks/runs/organizations, cross-tenant rejection, legacy-group preservation and result/model group rejection passed SQL assertions. Actual fake-fixture evidence: `attributes-first` joined plate/colour/make through vehicle key **4**, and `plate-first` through vehicle key **2** (the uniqueness retries consume identity sequence values).
* Full PG16 application-role/RLS, concurrent production adapter transactions, commit ambiguity and live Redis pending/restart checks remain **unverified** here. The offline PG19 check does not establish those guarantees. The shared platform database was not changed and its Redis stream was not touched.
* `git diff --check`: passed.

For the offline migration check alone:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:tests python -B -m unittest -v test_shared_parent_migration
```
