<div align="center">

<img src="src/frontend/public/any-vehicle-logo.png" width="320" height="320" alt="Any Vehicle logo" />

# Any Vehicle · Waycon

**Big-picture vehicle intelligence. Small GPU footprint.**

From passing vehicles to searchable insights — one shared pipeline, five recognition outputs.

![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Backend-Django-0C4B33?logo=django&logoColor=white)
![React](https://img.shields.io/badge/Frontend-React-149ECA?logo=react&logoColor=white)
![Redis](https://img.shields.io/badge/Messaging-Redis-DC382D?logo=redis&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/Storage-PostgreSQL-4169E1?logo=postgresql&logoColor=white)
![llama.cpp](https://img.shields.io/badge/Local_VLM-llama.cpp-7C3AED)
![Observed GPU memory](https://img.shields.io/badge/Observed_GPU_memory-2092_MiB-0EA5E9)
![License](https://img.shields.io/badge/License-All_rights_reserved-475569)

Recorded video · RTSP cameras · Plate recognition · Vehicle attributes

**Developed by Mohamed Mdhaffar and Mohamed Aziz Saoudi.**

[Architecture](#system-architecture) · [Database schema](#database-schema) · [Evaluation](#evaluation-highlights) ·
[Run the system](#4-run-the-system) · [Setup](#setup-and-usage) · [Models](#3-download-and-place-recognition-models) ·
[Benchmark](#benchmark-and-verify-delivery) · [Current schema and SQL audit](waycon-shared-delivery.html) ·
[Technical report](docs/waycon_pipeline_technical_report.md) · [License](LICENSE.md)

</div>

---

## What the solution does

Any Vehicle is the vehicle analytics console for the Waycon pipeline. Upload a
recording, select a server-local video or connect an RTSP camera. The shared
engine follows vehicle tracks, selects recognition crops and produces structured
results for review and delivery to PostgreSQL.

| Capability | Output |
|---|---|
| Vehicle detection and tracking | Vehicle identities and frame-associated observations |
| License plate recognition | Plate category and validated registration number |
| Local LFM recognition | Manufacturer, exterior colour and vehicle body type |
| Evidence | Selected crops and optional previews; historical evaluation/review exports remain available for recorded evaluation runs |
| Delivery and operations | Shared persistent Redis, independent plate/attribute consumers, PostgreSQL receipts and controlled Stop |

## See it in action

The first **10 seconds** of the supplied annotated analysis, playing in a
continuous loop:

![Any Vehicle annotated analysis — first 10 seconds, looping](docs/media/any-vehicle-demo.gif)

This looping GIF shows the first 10 seconds at 800 pixels wide and 10 fps.

## More intelligence. Less GPU memory.

**Follow the vehicle. Read the plate. Recognize the details.** Any Vehicle brings
plate numbers, plate categories, manufacturer, colour and body type into a single
workspace, with selected image evidence behind the results.

- **Local vision-language inference with llama.cpp.** LFM2.5-VL-450M runs through
  the CUDA-enabled `llama-cpp-python` binding, using a GGUF model and its vision
  projector. One shared LFM inference provides manufacturer, colour and body type.
- **About 2 GB of GPU memory in the captured analysis.** The supplied resource
  monitor shows **2,092 MiB (approximately 2.04 GiB)** for the displayed worker
  process, supporting the project’s compact GPU-footprint positioning.
- **A complete workflow in one console.** Recorded video and RTSP input,
  recognition, selected evidence and independent PostgreSQL delivery. Historical
  evaluation runs also support review and CSV export.

### GPU resource snapshot during analysis

![GPU resource monitor captured during analysis](docs/GPU%20profile.png)

The supplied monitor capture shows the displayed analysis process using
**2,092 MiB of GPU memory**, with the visible history also reporting a maximum
of **2,092 MiB**.
## System architecture

[![Waycon vehicle analytics architecture — scalable vector diagram](docs/architecture.svg)](docs/architecture.svg)

[Open the zoomable SVG](docs/architecture.svg) · [Original PNG](docs/architecture.png)

*The illustration above is the original conceptual architecture. The flow below
describes the implemented shared delivery path; it supersedes the illustration's
legacy or proposed components.*

```text
MP4 / RTSP -> RecognitionEngine (GPU models, tracking, crop selection)
                       |
                       v
       persistent Redis stream: waycon:{ORG_UUID}:inference:v4
                       |
          +------------+-------------+
          v                          v
 group waycon-plate-v4     group waycon-attributes-v4
 CPU plate consumer       CPU attribute consumer
          |                          |
          +---- PostgreSQL ----------+
               one original run
               one vehicle per track
               independent decisions, facts and acceptance receipts
          |                          |
       COMMIT -> XACK             COMMIT -> XACK
          +---- XDEL after BOTH groups acknowledge ----+
```

1. **Input and orchestration.** The Django API admits a video or camera run and
   launches an owned worker. The engine receives decoded frames with frame
   receipts; the RTSP path also uses a separate decoder process.
2. **Shared video engine.** Vehicle detection and ByteTrack establish vehicle
   lifetimes. The engine selects crops and executes plate detection, category
   recognition, registration OCR and local LFM attributes. Heavy models and pixels
   remain inside the engine boundary.
3. **Shared Redis transport.** Stable-ID v4 events contain identifiers, model
   evidence and crop references. Both consumer groups receive the events.
   Image arrays remain outside Redis. Redis is long-lived, uses persistent AOF
   storage, and is not started or stopped by an inference run.
4. **Independent CPU consumers.** Plate and attributes each read bounded batches,
   validate identities and versions, and persist inbox evidence and decisions in
   PostgreSQL. Each commits its own analytical facts and acceptance receipt before
   XACK. Stable IDs and idempotent writes make retries after commit safe. An entry
   is deleted only after both required groups acknowledge it.
5. **Shared analytical parents.** On `track.sealed`, either service can create the
   original run's vehicle parent. Plate can use class `unknown`; attributes later
   enrich that same row. Neither service waits for the other's decision to deliver.
6. **Console and storage.** React polls Django for compact status, progress,
   controls and optional previews. The shared production path creates no SQLite
   evaluation database or SQLite/file outbox. Historical evaluation and recovery
   files remain preserved, but are not the current delivery mechanism.

> **Implementation boundary:** heavy inference remains in one GPU producer; the
> two independently launched consumers execute CPU decision/delivery rules, not
> models. LFM provides manufacturer, colour and type in one inference and still
> runs synchronously in the frame path. Early PostgreSQL parent creation on
> `track.opened` and asynchronous VLM scheduling are not implemented. DeepStream,
> WebSockets and Prometheus/Grafana in the original illustration are extensions.

Current code entry points: [shared producer](src/vehicle/common/shared_recognition_run.py),
[consumer command](src/scripts/recognition_service.py),
[delivery](src/vehicle/common/shared_delivery.py), and
[shared-parent adapter](src/vehicle/common/shared_db1_adapter.py).

See the [technical report](docs/waycon_pipeline_technical_report.md) for the detailed
process boundaries, message contracts, database relationships and failure paths.
The report describes the checkout inspected on **25 November 2026** and includes
the old SQLite/private-Redis architecture. Use this README for current startup
and the [offline shared-delivery guide](waycon-shared-delivery.html) for diagrams
and individually copyable read-only database checks.

## Database schema

DB1 uses a PostgreSQL star schema for vehicle tracks, plate readings, colour and
manufacturer/model recognition. The [current schema and SQL audit](waycon-shared-delivery.html)
includes shared-parent delivery and the runtime namespaces. The historical
diagram below is exported directly
from the supplied [Vehicle Star Schema HTML](src/db1_contract/Vehicle%20Star%20Schema%20%281%29.html),
including all **16 tables**, column types, primary/foreign/unique keys, nullable
fields and composite-key relationships.

[![Detailed Waycon vehicle database schema: 16 tables with columns, types, keys and relationships](docs/media/vehicle-database-schema.png)](docs/media/vehicle-database-schema.png)

**Open at full size:** [High-resolution PNG](docs/media/vehicle-database-schema.png)
· [Zoomable SVG](docs/media/vehicle-database-schema.svg)
· [Interactive HTML](src/db1_contract/Vehicle%20Star%20Schema%20%281%29.html)

The preview is **5,342 × 2,237 pixels**; open it to read the small column labels.
The SVG stays sharp when zoomed. Download/open the HTML in a browser for its
interactive relationship highlighting.

- **Teal tables:** shared and vehicle-specific dimensions, including runs,
  cameras, models, media references and recognition vocabularies.
- **Purple tables:** vehicle, plate, colour and manufacturer recognition facts.
- **PK / FK / UQ:** primary key, foreign key and unique constraint. `null` marks
  nullable fields; brackets identify columns belonging to a composite foreign key.
- **Relationship lines:** show parent/child cardinality; dashed purple links
  connect recognition results to the vehicle track using its run/track identity.

This is a historical static export of the original 16-table development contract.
It omits `waycon_runtime`, `db1_delivery`, service-group additions and the
shared-parent migration. The original schema definitions are in
[`01_shared.sql`](src/db1_contract/01_shared.sql) and
[`02_vehicle.sql`](src/db1_contract/02_vehicle.sql); setup and ownership rules
are in the [DB1 contract README](docs/db1_contract/README.md).

### Shared dimensions and media

The platform owns these tables; the vehicle service references their keys.

| Table | Primary key | Purpose and main fields |
|---|---|---|
| `dim_org` | `org_id` (`uuid`) | Organization: `name` |
| `dim_lane` | `lane_key` (`smallint`) | Processing lane: `name`, `service`; vehicle processing uses the `vehicle` lane |
| `dim_camera` | `camera_key` (`bigint`) | Versioned camera: `camera_id`, `org_id`, `name`, `site`, `stream`, `timezone`, `valid_from`, `valid_to`; null `valid_to` means current |
| `dim_model` | `model_key` (`bigint`) | Versioned ML model: `model_name`, `version`, `task`, `registered_at` |
| `dim_run` | `run_key` (`bigint`) | Original run: `run_id`, `org_id`, `lane_key`, `camera_key`, `detector_model_key` → `dim_model`; legacy `model_key` is a service-group reference and is NULL for shared runs; source and timing metadata |
| `dim_date` | `date_key` (`int`, `yyyymmdd`) | Calendar attributes: `date`, `day_of_week`, `iso_week`, `month`, `quarter`, `year`, `is_weekend`, `is_holiday` |
| `dim_class` | `class_key` (`smallint`) | Class catalogue: `name`, `class_group`; vehicle types, including `unknown`, use `class_group = 'vehicle'` |
| `media_object` | `media_key` (`bigint`) | Media registry: `org_id`, optional `run_key` and `camera_key`, `ts`, `kind`, `bucket`, `object_key`, `content_type`, `bytes`, `width`, `height`, `sha256` |

A run's `source_kind` is `stream` or `file`; `source_media_key` references an input
clip for file runs. Use producer status and the delivery checker to determine
completion; a null PostgreSQL `ended_at` alone does not prove a run is active.

`run_id` is the original UUID; `run_key` is its PostgreSQL surrogate key.
`track_id` identifies a track within that run; `vehicle_id` is the parent row's
surrogate key. `public` holds analytical facts and reference catalogues;
`waycon_runtime` holds incoming evidence, decisions and per-service acceptance;
`db1_delivery` retains earlier adapter compatibility and receipt history.

### Vehicle dimensions

| Table | Primary key | Fields and relationships |
|---|---|---|
| `dim_plate_category` | `plate_category_key` (`smallint`) | Plate category `name` |
| `dim_colour` | `colour_key` (`smallint`) | Colour `name` |
| `dim_manufacturer` | `manufacturer_key` (`int`) | Manufacturer `name` |
| `dim_vehicle_model` | `vehicle_model_key` (`int`) | Vehicle model `name`, `manufacturer_key` → `dim_manufacturer`; unique pair `(vehicle_model_key, manufacturer_key)` |

### Fact tables

Every fact has the standard columns `org_id` (`uuid`), `run_key` (`bigint`),
`camera_key` (`bigint`), `date_key` (`int`), `ts` (`timestamptz`) and a unique
`uid` (`uuid`), plus the fields below. All four primary keys are `bigint`.

| Table | Primary key | Row meaning and additional fields |
|---|---|---|
| `fact_vehicle` | `vehicle_id` | One vehicle track: `track_id`, `first_ts`, `last_ts`, `class_key`, `class_conf`, `frames_observed`, optional `best_media_key` |
| `fact_plate_read` | `plate_read_id` | One plate recognition: `track_id`, `model_key`, `outcome`, `plate_text`, `plate_category_key`, `conf`, `attempts`, `crop_media_key`, `crop_score` |
| `fact_vehicle_colour` | `colour_read_id` | One colour recognition: `track_id`, `model_key`, optional `colour_key`, `conf`, `state`, `samples` |
| `fact_vehicle_make` | `make_read_id` | One manufacturer/model recognition: `track_id`, `model_key`, optional `manufacturer_key` and `vehicle_model_key`, `manufacturer_conf`, `vehicle_model_conf`, `observations` |

The schema's main integrity rules are:

- **Run consistency:** every fact's composite foreign key
  `(run_key, org_id, camera_key)` references `dim_run`, keeping its organization
  and camera consistent with the run.
- **Vehicle identity:** `(run_key, track_id)` is unique in `fact_vehicle`.
  Plate, colour and make facts have an enforced composite foreign key
  `(run_key, track_id, org_id, camera_key)` to that parent.
- **Service groups:** shared runs and vehicle parents have NULL service group;
  plate results retain group `1`, and attribute results retain group `2`, with
  their model/group constraints. Plate delivery cannot reset an enriched class.
- **Retry safety:** each fact's unique `uid` supports idempotent inserts.
- **Time:** timestamps are absolute `timestamptz` values. The development
  contract sets `fact_vehicle.ts = first_ts` and derives `date_key` from the
  camera's local date, using `dim_camera.timezone`.
- **Recognition provenance:** `model_key` records the ML model that produced a
  recognition; `vehicle_model_key` identifies the car model.
- **Plate outcomes:** `outcome` is `read`, `unreadable` or `no_plate`. Failed reads
  remain rows; their text, category, confidence and crop fields may be null.
  `plate_text` is personal data with its own retention and access requirements.
- **Manufacturer/model consistency:** a manufacturer may be known without a car
  model. A car model requires its manufacturer, and the composite foreign key
  `(vehicle_model_key, manufacturer_key)` prevents mismatched pairs.
- **Media references:** facts reference `media_object` keys. The current local
  deployment retains original MP4 bytes under `media-objects/waycon-local-media/`
  and records bucket/object locators; this is not an automatic MinIO/S3 upload.

See [shared-parent migration and invariants](docs/shared-parent-delivery.md).
The existing development database already has marker `shared-parent-delivery-v1`.
Its migration is not idempotent: **do not reapply it** or replace historical data.

## Evaluation highlights

These are historical reviewed evaluation results, not accuracy measurements of
the current shared-delivery benchmark. New shared runs do not record exhaustive
evaluation rows by default.

The technical report analyzes [`waycon_video_12_fusion.csv`](docs/waycon_video_12_fusion.csv): **557 manually reviewed
field predictions** from two runs, representing 128 distinct run/vehicle-lifetime
pairs. Recomputing the source CSV for this README confirmed **518 correct and 39
incorrect predictions**, and agreement between `is_correct` and `review_verdict`
on all 557 rows.

<div align="center">

![Reviewed accuracy](https://img.shields.io/badge/Reviewed_accuracy-93.00%25-2563EB)
![Reviewed predictions](https://img.shields.io/badge/Reviewed_predictions-557-0EA5E9)
![Evaluated runs](https://img.shields.io/badge/Evaluated_runs-2-6366F1)

</div>

| Reviewed output | Correct | Incorrect | Total | Accuracy |
|---|---:|---:|---:|---:|
| Plate number | 102 | 0 | 102 | **100.00%** |
| Vehicle type | 118 | 1 | 119 | **99.16%** |
| Colour | 113 | 5 | 118 | **95.76%** |
| Plate category | 101 | 18 | 119 | **84.87%** |
| Manufacturer | 84 | 15 | 99 | **84.85%** |
| **Overall** | **518** | **39** | **557** | **93.00%** |

| Evaluated video | Run ID | Correct / reviewed predictions | Accuracy |
|---|---|---:|---:|
| Video 12 · Part 1 | `75fd4916-52c0-4a78-8c66-80c558ac94b1` | 212 / 230 | 92.17% |
| Video 12 · Part 2 | `e4b3a022-5531-4fc8-ac86-c24fddc6b185` | 306 / 327 | 93.58% |

> **How to read these results:** the denominator is reviewed field predictions,
> not all vehicles or all visible plates. The 100% plate-number result means all
> 102 reviewed number predictions were marked correct; it does not measure plate
> detection recall or end-to-end reading coverage. Manufacturer and plate
> category account for 33 of the 39 reviewed errors. Annotation inconsistencies
> and missing correction labels remain documented in the report. These two
> videos are different inputs, not a controlled before/after experiment, and
> neither historical run is pinned to a recoverable exact implementation revision.

These are historical evaluation results, not a new benchmark of the current
checkout or proof of accuracy changes from later fixes. Read the
[full methodology, confusion analysis and limitations](docs/waycon_pipeline_technical_report.md#5-evaluation-methodology-and-results)
before drawing deployment conclusions.

---

## Plate-category precision, recall and F1

Open **Evaluation & review** and select a run (and optionally a model). The
four-class report covers `shorta`, `nt`, `tunis` and `idara`, with per-category
precision, recall, F1, support and TP/FP/FN counts. It also shows macro, weighted
and micro averages and a confusion matrix with **actual categories in rows**
and **predicted categories in columns**.

- For a **TRUE** review, the prediction supplies the ground-truth category.
- For a **FALSE** review, select the actual category before saving. It must
  differ from the prediction. Other prediction domains keep their existing review
  behavior.
- Unclear/unreviewed predictions and legacy reviews with missing, unsupported or
  contradictory labels are excluded and counted by reason. Existing review
  history and immutable predictions are preserved.
- Only final known category predictions enter this report. Attempts, missing
  plates and unknown outcomes do not enter the denominator, so the displayed
  recall is classification recall on the labeled subset, not detection recall.

Use **Download CSV · TRUE + FALSE** for the usual prediction export. It preserves
those reviewed rows and appends:

| New column | Meaning |
|---|---|
| `ground_truth_label` | Canonical actual category for a usable plate-category review |
| `category_metric_status` | `included` or the reason the review was excluded |
| `category_metric_class` | Canonical predicted class to which the aggregate scores refer |
| `category_precision`, `category_recall`, `category_f1` | Scores for that class across the selected run/model export |
| `category_support` | Number of included ground-truth examples of that class |

These fields are blank for other domains; scores remain blank for excluded
category reviews. For plotting, filter to `domain == plate_category` and
`category_metric_status == included`, then compare `ground_truth_label` with
`category_metric_class`.

Use **Download category metrics CSV** for a compact, four-row export. Each row is
one actual category and includes TP, FP, FN, TN, support, predicted count,
precision, recall, F1, aggregate averages and exclusion counts. Columns
`predicted_shorta`, `predicted_nt`, `predicted_tunis` and `predicted_idara` contain
that row of the confusion matrix, ready for a heatmap.

The HTTP download is
`/api/t1/evaluation/runs/<run_id>/plate-category.csv`; the optional `model` query
parameter applies the same filter as the evaluation page. All exported scores
are fractions from 0 to 1. A zero denominator produces 0; support/prediction
counts distinguish missing classes from observed errors. Macro averages always
include all four classes. Recompute from labeled prediction rows when combining
runs; do not average or sum the repeated per-class scores in the main CSV.

## Setup and usage

For the configured machine, go directly to [Run the system](#4-run-the-system).
The installation sections cover a fresh Python environment and model placement;
they do not provision a database. Run commands from the repository root.

## 1. Shared Redis and PostgreSQL prerequisites

Use the platform's long-lived Redis and PostgreSQL instances. Current development
endpoints are Redis **127.0.0.1:6381** and PostgreSQL **127.0.0.1:5433**,
database/user `intern`. **Port 6379 belongs to another service: do not touch it.**
The console no longer needs `T1_REDIS_SERVER` or a per-run Redis executable.

Redis startup checks require durable AOF storage and these server settings:

```conf
appendonly yes
appendfsync always
no-appendfsync-on-rewrite no
maxmemory 1gb
maxmemory-policy noeviction
```

1 GiB is an example allocation; the runtime requires a positive memory limit.
Reuse the configured server and its existing persistence directory. Do not start
another server over that directory, flush Redis, trim the stream or reset groups.
A directory named `runtime/redis-6380` does not establish the active server port;
preserve the configured AOF directory regardless of its name.

PostgreSQL 16 needs the platform analytical schema, runtime/delivery schemas,
compatibility markers, grants and reference catalogues installed by its owner.
The existing development database is already migrated. Normal startup never
applies SQL migrations or creates a fixture database. Automatic registration
inserts run, model and source-media metadata into existing tables. Organization,
camera, lane, calendar and recognition catalogues must already exist, including
`dim_class` entry `unknown` in class group `vehicle`.

Every process must load the same local configuration:

```bash
source runtime/waycon-dev.env
```

This supplies shared-runtime enablement, Redis endpoint, organization/camera
identity, fixed UUID namespace, artifact root and a private DSN-file path. Do not
print or commit credentials, the DSN file or credential-bearing Redis URLs.
Keep the namespace fixed across restarts and retained artifacts available at the
same absolute path for producer and consumers.

Normal deployments require a restricted PostgreSQL role with tenant protections.
The configured `intern` superuser exception is development-only; its startup
warning means this account does not enforce tenant isolation through RLS.

## 2. Create a Python environment and install requirements

Use **CPython 3.11 on Linux x86-64** for compatibility with the supplied CUDA
LFM wheel. Create a fresh Conda environment; no pre-existing project environment
is required:

```bash
conda create -n waycon -c conda-forge python=3.11 pip libstdcxx-ng libgcc-ng
conda activate waycon
python --version
export T1_CONSOLE_PYTHON="$(command -v python)"
```

The interpreter export makes the launcher use this environment instead of its
historical interpreter default or a different interpreter in private configuration.
Repeat activation and this export in each new launch terminal. The C++ runtime
packages support the native CUDA binding; they do not install an NVIDIA driver.

### Install requirements.txt

With the `waycon` environment active, run the following from `waycon-main/`
(the directory containing this README and `requirements.txt`):

```bash
python -m pip install -r requirements.txt
python -m pip check
```

The installation command installs the Python dependencies into the active
environment. `pip check` verifies the installed packages' dependency requirements;
it should report `No broken requirements found.` before you continue.
Run from this directory because the requirements include a relative wheel path.

`requirements.txt` merges the two project dependency lists, removes duplicates,
and includes the bundled wheel through its relative path. It excludes the legacy FastAPI server packages because the console uses Django.
It retains TensorRT/export and review-agent packages, so installation includes large
packages beyond those needed by the console alone. Redis's own validation tools
and the vendored DINOv3 training/development requirements are excluded: they are
separate upstream tooling, not console installation requirements. Keep the original
lists as historical references; use this root file for the documented setup.

Two conflicting pins were resolved explicitly: GPU Paddle replaces CPU Paddle,
and NumPy is pinned to `2.3.2` because the bundled LFM wheel requires
`numpy<=2.3.2`, whereas the original lists selected `2.3.5`. The other project
version constraints are preserved. This list is not a complete transitive lockfile.

### Verify the bundled LFM wheel

Manufacturer, colour and body-type recognition require the supplied CUDA-enabled
`llama-cpp-python` build, whose binding files match the revision checked by Waycon.
The requirements file installs it. If another build with version `0.4.6` was already
installed, explicitly replace it with the bundled build:

```bash
python -m pip install --force-reinstall --no-deps ./wheel/llama_cpp_python-0.4.6-cp311-cp311-linux_x86_64.whl
python -m pip check
python -c "from importlib.metadata import version; print(version('llama-cpp-python'))"
```

`--no-deps` is used only for this replacement after the requirements installation
has supplied the wheel's dependencies. The version output should be `0.4.6`;
version alone does not verify the binding revision or CUDA execution. Console
preflight checks native model construction. NVIDIA drivers and model assets must
be installed separately.

The consolidated list has been checked for duplicate declarations and the wheel's
NumPy constraint. Installation into a fresh environment and GPU inference must
still be verified on the target machine; the existing environment was not changed.

## 3. Download and place recognition models

The package layout is described in
[`src/vehicle/recognition/README.md`](docs/vehicle/recognition/README.md).
The destinations below were checked against `recognition/config.py`, the LFM
asset resolver and `plate/license_plate_plugin/configuration/local_reproduction.json`.
All commands in this section run from `waycon-main/`, with the Python environment
activated. Do not download again if the correct assets are already present.

Create the destination directories:

```bash
mkdir -p src/vehicle/recognition/attributes/models
mkdir -p src/vehicle/recognition/plate/models
mkdir -p src/vehicle/recognition/plate/license_plate_plugin/assets/models/dinov3
mkdir -p src/vehicle/recognition/plate/license_plate_plugin/assets/models/arabic_PP-OCRv5_mobile_rec
```

### Model inventory

Paths in this table are relative to `src/vehicle/recognition/`.

| Component | Required destination | Source |
|---|---|---|
| Vehicle detector | `attributes/models/vehicle_yolo26.pt` | Project-trained checkpoint; obtain the exact file from the project maintainer or a working deployment |
| LFM attribute model | `attributes/models/LFM2.5-VL-450M-BF16.gguf` | LiquidAI's GGUF repository, command below |
| LFM vision projector | `attributes/models/mmproj-LFM2.5-VL-450m-BF16.gguf` | Same LiquidAI repository; both files are required |
| Plate detector | `plate/models/plate_detector.onnx` | Open Image Models' YOLOv9-t **640** end-to-end checkpoint, renamed on download |
| Tunis word detector | `plate/models/tounes_word_detector.pt` | Project-trained checkpoint; obtain the exact file from the project maintainer or a working deployment |
| Registration OCR | `plate/models/PP-OCRv6_medium_rec/` | PaddlePaddle's model repository |
| Arabic category OCR | `plate/license_plate_plugin/assets/models/arabic_PP-OCRv5_mobile_rec/` | PaddlePaddle's model repository |
| Visual category encoder | `plate/license_plate_plugin/assets/models/dinov3/dinov3_vits16_pretrain_lvd1689m-08c60483.pth` | Meta DINOv3 access/download process |
| Category reference embeddings | `plate/license_plate_plugin/assets/reference_index/reference_r2.npz` and `reference_r2.json` | Project-specific matched reference bundle; preserve or restore it |

Colour, manufacturer and vehicle body type share the LFM inference result. They
do not require three separate models. ByteTrack uses the existing YAML files in
`attributes/trackers/` and `plate/trackers/`; there is no separate tracking weight
file to download.

### LFM model and vision projector

Download these exact filenames from the
[official LiquidAI GGUF repository](https://huggingface.co/LiquidAI/LFM2.5-VL-450M-GGUF/tree/main):

```bash
wget -O src/vehicle/recognition/attributes/models/LFM2.5-VL-450M-BF16.gguf \
  'https://huggingface.co/LiquidAI/LFM2.5-VL-450M-GGUF/resolve/main/LFM2.5-VL-450M-BF16.gguf'
wget -O src/vehicle/recognition/attributes/models/mmproj-LFM2.5-VL-450m-BF16.gguf \
  'https://huggingface.co/LiquidAI/LFM2.5-VL-450M-GGUF/resolve/main/mmproj-LFM2.5-VL-450m-BF16.gguf'
```

The lowercase `m` in the projector filename is intentional. Retain
`attributes/models/gguf-assets.sha256`; check the files against it:

```bash
(cd src/vehicle/recognition/attributes/models && sha256sum -c gguf-assets.sha256)
```

The optional Hugging Face directory `attributes/models/LFM2.5-VL-450M/` is not
required by the normal llama.cpp backend. If explicitly using the alternative
Hugging Face backend, obtain that complete directory from
[LiquidAI/LFM2.5-VL-450M](https://huggingface.co/LiquidAI/LFM2.5-VL-450M)
and verify its separate backend/dependency requirements; it does not replace the
GGUF files for the default backend.

### CUDA ONNX plate detector

The [Open Image Models release](https://github.com/ankandrew/open-image-models/releases/tag/assets)
contains several input resolutions. Download the exact **t-640** model; the
runtime checks its hash and input shape:

```bash
wget -O src/vehicle/recognition/plate/models/plate_detector.onnx \
  'https://github.com/ankandrew/open-image-models/releases/download/assets/yolo-v9-t-640-license-plates-end2end.onnx'
printf '%s  %s\n' \
  'c3c1026ca7d0585dd88084d68182dd897113712fa734ae1557ca70174440c076' \
  'src/vehicle/recognition/plate/models/plate_detector.onnx' | sha256sum -c -
```

### Registration OCR and Arabic category OCR

Download all three inference files for each OCR model. The weights alone are not
sufficient; the graph and configuration include information needed by Paddle.
Sources: [registration OCR](https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_rec/tree/main)
and [Arabic category OCR](https://huggingface.co/PaddlePaddle/arabic_PP-OCRv5_mobile_rec/tree/main).

```bash
mkdir -p src/vehicle/recognition/plate/models/PP-OCRv6_medium_rec
for model_file in inference.json inference.pdiparams inference.yml; do
  wget -O "src/vehicle/recognition/plate/models/PP-OCRv6_medium_rec/$model_file" \
    "https://huggingface.co/PaddlePaddle/PP-OCRv6_medium_rec/resolve/main/$model_file" || break
done

for model_file in inference.json inference.pdiparams inference.yml; do
  wget -O "src/vehicle/recognition/plate/license_plate_plugin/assets/models/arabic_PP-OCRv5_mobile_rec/$model_file" \
    "https://huggingface.co/PaddlePaddle/arabic_PP-OCRv5_mobile_rec/resolve/main/$model_file" || break
done
```

These links track the upstream `main` revisions. For reproducible deployments,
archive the verified downloaded files and record their hashes/revisions. Do not
silently replace an evaluated OCR bundle with a newer upstream version.

### DINOv3 checkpoint and source

Follow the model access instructions in the
[official DINOv3 repository](https://github.com/facebookresearch/dinov3#pretrained-models).
Meta provides the weight download URLs after access is approved. Select the
**ViT-S/16 LVD-1689M** checkpoint with the filename shown below. The runtime uses
its native `.pth` weights, not a Transformers-format substitute.

Paste the approved download URL when prompted:

```bash
read -r -p 'DINOv3 ViT-S/16 download URL: ' DINOV3_DOWNLOAD_URL
wget -O src/vehicle/recognition/plate/license_plate_plugin/assets/models/dinov3/dinov3_vits16_pretrain_lvd1689m-08c60483.pth \
  "$DINOV3_DOWNLOAD_URL"
unset DINOV3_DOWNLOAD_URL
printf '%s  %s\n' \
  '08c60483bc63c04f533611e34bf70b120eedb7240f469bc16e9e20bf344b941d' \
  'src/vehicle/recognition/plate/license_plate_plugin/assets/models/dinov3/dinov3_vits16_pretrain_lvd1689m-08c60483.pth' | sha256sum -c -
```

Keep the bundled source checkout at
`src/vehicle/recognition/plate/license_plate_plugin/assets/vendor/dinov3/`.
If it is missing, restore the source revision recorded by the current reference
index (run these commands only when that destination does not exist):

```bash
git clone https://github.com/facebookresearch/dinov3.git \
  src/vehicle/recognition/plate/license_plate_plugin/assets/vendor/dinov3
git -C src/vehicle/recognition/plate/license_plate_plugin/assets/vendor/dinov3 \
  checkout 6876159a11b4df116f30f667f8c9888617df0751
```

Changing the source revision, weights or preprocessing can invalidate the saved
reference index. Respect the upstream model license and access terms.

### Project-specific detectors and category reference bundle

No verified public download URL is recorded for `vehicle_yolo26.pt`,
`tounes_word_detector.pt`, or the category reference bundle. Obtain them from the
project maintainer or copy them from a known working deployment. The vehicle
checkpoint is a trained YOLO26m model; the marker checkpoint is a trained YOLO26n
model. Generic upstream YOLO weights are not equivalent replacements.

For example, place the supplied assets into a local `model-backup/` directory,
then copy them to the destinations below:

```bash
cp model-backup/vehicle_yolo26.pt src/vehicle/recognition/attributes/models/
cp model-backup/tounes_word_detector.pt src/vehicle/recognition/plate/models/
mkdir -p src/vehicle/recognition/plate/license_plate_plugin/assets/reference_index
cp model-backup/reference_index/reference_r2.npz \
  model-backup/reference_index/reference_r2.json \
  src/vehicle/recognition/plate/license_plate_plugin/assets/reference_index/
```

Keep `plate/license_plate_plugin/assets/references/manifest.json` with its matching
index. If rebuilding embeddings, also restore the exact `references/images/`
files listed by that manifest. The eight reference images are absent from the
workspace inspected for this guide; the existing precomputed index can be loaded
without them, but rebuilding it requires restoring them. Do not substitute
arbitrary plate pictures for the reviewed reference collection.

The two checkpoint hashes in the inspected deployment are:

```text
vehicle_yolo26.pt       f0574db3428cf12af8c07c40aaa6e042f9cf830f1b22d2ee9ea4dcd370acfc29
tounes_word_detector.pt f8956bd78992661bf5a88905f355b48168c0e5d643c3f7635795cfc266d11293
```

### Verify placement and startup

Inspect the resolved paths without loading models:

```bash
(cd src && python -B - <<'PY'
from vehicle.recognition.config import paths
from vehicle.recognition.attributes.manufacturer.gguf_assets import resolve_gguf_assets
for name, path in paths().items():
    print(name, path, 'OK' if path.exists() else 'MISSING')
print('LFM model/projector:', resolve_gguf_assets())
PY
)
```

Environment overrides can select different assets. The default model paths above
are package-relative; do not move assets back into the removed Django apps.
Launch the console after the system dependencies are configured. Its preflight
performs the native model-loading checks; file presence alone does not prove GPU
inference works. This guide's download URLs were checked against upstream listings,
but the large model downloads were not rerun during the documentation update.

## 4. Run the system

Start PostgreSQL and the configured shared Redis service first, using their
existing service configuration. If Redis runs in the foreground, it occupies a
fourth terminal. The three application terminals below run the two consumers and
the console; the console launches Django and Vite itself. Do not start duplicate
consumers with the same consumer name.

**Terminal 1 — plate consumer**

```bash
cd /home/intern/part-time/waycon-main
conda activate cuda-dev
source runtime/waycon-dev.env
python -B src/scripts/recognition_service.py --service plate --name plate-01
```

**Terminal 2 — attributes consumer**

```bash
cd /home/intern/part-time/waycon-main
conda activate cuda-dev
source runtime/waycon-dev.env
python -B src/scripts/recognition_service.py --service attributes --name attributes-01
```

**Terminal 3 — console**

```bash
cd /home/intern/part-time/waycon-main
conda activate cuda-dev
source runtime/waycon-dev.env
export T1_CONSOLE_PYTHON="$(command -v python)"
bash src/scripts/run_vehicle_console.sh
```

For a fresh installation using the `waycon` environment from section 2, replace
`conda activate cuda-dev` with `conda activate waycon` in all three terminals.
The interpreter export ensures the launcher uses that environment.

The launcher checks CUDA, model assets and shared Redis persistence. By default,
open **http://127.0.0.1:5173/**; Django serves the API at **http://127.0.0.1:8002/**.
No video or camera starts automatically. Select a recording or RTSP source in the
console and start one run. The console does not launch the independent consumers.

A completed inference run means the producer finished, not that PostgreSQL
delivery finished. Leave both consumers running while the backlog drains.
`Ctrl+C` in the console requests an owned shutdown; shared Redis/PostgreSQL and
independently launched consumers remain running. Stop each consumer in its own
terminal when finished. Do not delete pending events to force completion.

### Read the consumer status

- `session_handled_events` counts events handled by this process since startup,
  including lifecycle events. It is not a vehicle count; different session totals
  do not establish missing results.
- `lag` is group work not yet delivered; `pending` is delivered work awaiting ACK.
- `stream_depth` is retained entries across both groups. It can remain positive
  after one group catches up, until the other acknowledges.
- Zero pending/lag and a drained stream indicate an idle transport. The checker
  below verifies run-specific database decisions and receipts.
- Repeated status lines with increasing `redis.read_wait` and no errors are normal
  while waiting. Timers are cumulative and may overlap; their sum is not runtime.

Registration errors require checking the requested catalogue/context against
PostgreSQL. Do not invent mappings, rerun inference or reset Redis to bypass a
failed event. The [offline SQL audit](waycon-shared-delivery.html) provides
read-only checks for explicit run IDs, facts, evidence and missing receipts.

### Benchmark and verify delivery

Keep Redis, PostgreSQL and both CPU consumers running. The benchmark starts the
real inference worker directly, so **the console/Django/Vite terminal is not
needed**. Use the same environment, GPU allocation, models, source video and
sampling as the saved baseline:

```bash
cd /home/intern/part-time/waycon-main
conda activate cuda-dev
source runtime/waycon-dev.env
python -B src/scripts/benchmark_recognition.py \
  --video '/home/intern/part-time/10.0.0.78_01_20261029165418543 - Trim.mp4' \
  --out benchmarks/shared-delivery-gpu-002 \
  --sample-every 1 --manufacturer --db1 off
```

`--out` must be a fresh directory; choose a new suffix if `002` exists. Preserve
`benchmarks/step1-gpu-001` and `benchmarks/shared-delivery-gpu-001` for comparison.
`--db1 off` is a compatibility flag for the old worker mode; it **does not disable**
the independently running PostgreSQL consumers. Do not use fixture mode.

After the producer returns, with both consumers still running:

```bash
python -B src/scripts/check_shared_run.py \
  benchmarks/shared-delivery-gpu-002 \
  --timeout 120
```

To recheck the saved baseline, use `benchmarks/shared-delivery-gpu-001` instead.
The checker reads PostgreSQL and Redis without changing their state. It verifies
producer counters, identical event/track evidence, service decisions, each
service's acceptance receipts, shared vehicle parents and Redis ACKs. Success
requires `database_complete`, `redis_ack_complete`, `delivery_complete`,
`full_video_complete` and `benchmark_complete` to be true (exit code 0). A stopped
partial video is not a completed benchmark. Publication records expire after
seven days; missing records leave ACK proof incomplete.

The saved `shared-delivery-gpu-001` run analyzed **1,412 frames**, with **137.18 s
producer subprocess time**, **102.49 s frame-loop time** and **20.32 s model
loading**. Its delivery audit reported 140 committed inputs per service, 31
decisions and acceptance receipts per service, and 31 shared vehicle parents.
These are one saved measurement and its audit, not guaranteed timings or an
accuracy comparison. Producer time does not measure final PostgreSQL drain
latency. Inspect `benchmark.json`, `benchmark-launch.json`, `workload.json` and
`status.json` in each saved run directory.

### Local storage and retention

| Location | Purpose |
|---|---|
| `runtime/waycon-dev.env` | Local process configuration; source in every terminal |
| `runtime/registrations/` | Run/model/media mappings and coordination locks; not a result outbox |
| `runtime/redis-*/` | Redis persistence directories; retain the active server's configured AOF data |
| `media-objects/waycon-local-media/` | Retained original MP4 bytes organized by organization, camera and source checksum |
| `src/vehicle/media/t1-console/` | Default console run artifacts, selected crops, status and optional previews |
| `benchmarks/<run>/` | Benchmark configuration, workload manifest, timings, status and evidence artifacts |

Optional previews use a bounded background writer; production status is compact
and throttled. Required selected evidence must remain available for pending
delivery and media references. Identical source clips can be reused; RTSP does
not create an original MP4 source copy. Legacy SQLite and recovery files belong
to historical paths; preserve their history and recovery evidence.

## 5. Other dependencies

Python requirements do not install the NVIDIA driver, Redis, PostgreSQL, Node.js,
FFmpeg tools or model assets. Use a CUDA-compatible driver and Node.js compatible
with the installed Vite version. The benchmark requires `ffprobe` on PATH.
For a fresh frontend installation, install locked dependencies before launch:

```bash
npm --prefix src/frontend ci
```

Database/Redis provisioning is an operator task, separate from application
startup. See the [current schema and SQL audit](waycon-shared-delivery.html) and
[shared-parent delivery notes](docs/shared-parent-delivery.md). The older
[technical report](docs/waycon_pipeline_technical_report.md) and
[performance baseline](docs/performance-baseline.md) retain historical context;
do not use them to restore private Redis or SQLite delivery in shared mode.


---

## Authors and license

This project was developed by **Mohamed Mdhaffar** and **Mohamed Aziz Saoudi**.

**Copyright © 2026 Mohamed Mdhaffar and Mohamed Aziz Saoudi. All rights reserved.**
Reuse of the project's original contributions requires permission, subject to
applicable law. See [LICENSE.md](LICENSE.md). Third-party libraries, model weights
and assets retain their own licenses; this notice does not replace them.
