# Step 1: reproducible recognition baseline

Historical Step 1 documentation: the current shared-runtime implementation has
superseded the private-Redis, evaluation and fixture-delivery paths described
below. See [shared-runtime.md](shared-runtime.md) for the current commands,
validation gate, retained baseline and measurement semantics.

This measures the current pipeline. It does not change CPU thread limits, model
selection, admission policies, CUDA synchronization, evidence, previews, status
frequency, Redis durability or DB1 delivery. Instrumentation is enabled only by
`WAYCON_BENCHMARK=1`; the benchmark launcher sets it in the worker environment.

## Workload and command

Activate the GPU environment, then run from `waycon-main`:

```bash
python -B src/scripts/benchmark_recognition.py \
  --video '/home/intern/part-time/Projet vidéo 12.mp4' \
  --out benchmarks/step1-gpu-001 \
  --sample-every 1 --manufacturer --db1 off
```

Every repetition needs a fresh `--out` directory. Do not change models, sampling,
features or environment between repetitions. Do not run another GPU job at the
same time. The launcher uses the active Python interpreter; it does not switch
environments. Input paths may be replaced, but that creates a different workload.
No maximum run duration is imposed unless `--max-seconds` is supplied. A time
limit produces a partial run, for which full-video real-time ratios are null.

This launches the actual `src/scripts/vehicle_console_worker.py` with the same
config/status schema, thread environment and pipe launch gate as `RunStore.start`.
The gate is released once the workload and configuration are written. No browser
or Django server is involved, so browser polling/contention is not measured.
It is an MP4 benchmark; RTSP decoder buffering/drop behavior is not benchmarked.
Fresh models and a fresh private Redis are used. Filesystem caches are not reset.
Hashing before launch can warm the filesystem cache; this is recorded, repeatable
setup, not a claim of a cold-disk workload.

`--db1 off` explicitly measures recognition through Redis without PostgreSQL.
For a complete delivery benchmark, use `--db1 fixture` only with the existing
authorized disposable DB1 fixture configuration. In this checkout its import
`vehicle.common.tests.test_db1_consumer` is deleted, so the launcher blocks that
mode before starting expensive recognition. Step 1 does not restore or replace
that delivery implementation. Other DB1 readiness checks remain unchanged.

`--prepare-only` writes the workload without starting anything. `--profile`
additionally writes main-thread cProfile files (including a separate DB1 profile
when enabled). Those runs incur extra overhead and should not be mixed with the
lightweight baseline. cProfile does not capture plate executor thread stacks.

## Output

All files are under the chosen run directory:

| File | Contents |
| --- | --- |
| `benchmark-workload.json` | Git revision/status and source content fingerprint, input SHA-256, ffprobe metadata, model/tracker hashes, package versions, CPU/RAM/GPU identity, safe environment settings, exact worker command and historical comparison caveats. |
| `benchmark-blocked.json` | Preflight blockers; `started=false`. No pipeline timing is claimed. |
| `benchmark.json` | Aggregate worker timings, counters, effective model identities/configuration, actual admission budgets, queue observations, memory high-water marks and explicitly unavailable metrics. |
| `benchmark-launch.json` | Total subprocess wall time from Popen to wait, including interpreter startup and benchmark report writing. Manifest generation and readiness checks are excluded. |
| `benchmark-db1-recognition-…-eN.json` | Separate CPU delivery process measurements per Redis epoch, when DB1 is enabled and starts. |
| `benchmark-*.pstats` | Optional cProfile output. |

The existing `status.json`, evidence files, preview and model timing records are
still produced normally. Aggregate benchmark output is written once at exit,
not once per frame. An abrupt SIGKILL/power loss can prevent the aggregate report.

## Measurements and interpretation

| Area | Measurement |
| --- | --- |
| End to end | `wall_seconds`: recognition entry through cleanup, including hook setup/imports, excluding aggregate serialization. `subprocess_wall_seconds` additionally includes interpreter startup, early entry imports and report writing. |
| Throughput | Video duration from decoder FPS/frame count; decoded/analyzed FPS. `realtime_speed=video_duration/wall` (>1 means faster than real time), and inverse `wall_per_video_second`, only for completed EOF runs. |
| Frame loop / tail | Marks bracket the frame loop; `settlement_and_delivery_seconds` runs from its end through finish/drain/final epoch delivery. Cleanup remains in total wall time. |
| Models | `evaluation.<stage>` reuses existing evaluation durations and existing synchronization, including failures when durations are available. Manufacturer preprocessing/native generation stages remain separate. These are elapsed host times, not CUDA kernel time. Quality stages are also retained and must not be counted as model inference. |
| Preprocessing / inference | `ultralytics.<checkpoint>.<stage>` uses existing result speed fields; `model.plate_ort_session_host` measures ORT session calls. Other Paddle/DINO/marker/ORT outer stages include their preprocessing/postprocessing; inaccessible internals are explicitly unavailable, not estimated by subtraction. |
| Evidence | SQLite connection/transaction/commit spans, including reads and pending manufacturer evidence; image encode/write/capture, atomic JSON, immutable recognition files and analyzed-source log. These nested scopes are not one additive “total evidence” figure. |
| Console projection | `preview.prepare`, `preview.jpeg_encode`, `preview.write`, `status.write` (includes existing fsync/replace). |
| Redis | Encoding/validation/aggregation and decoding/validation, producer Lua EVAL, inline `RecognitionWorker.step`, including empty polling calls. No stream-depth polling is added to the hot path; Redis backlog/PEL depth and per-entry dwell are explicitly unavailable. |
| Plate queue | Executor submission-to-start wait, peak waiting/outstanding task depth, final outstanding count; initialization excluded, model-release tasks included. Existing eligibility-to-start wait also includes admission deferral. Deferred events and capacity expiry counts distinguish skipped work from sampled-out frames. |
| Other queues | Manufacturer is synchronous and has no queue. No artificial decoder/model queues are added. |
| DB1 | Parent epoch delivery includes lease release, child startup, progress polling and wait. Child reports fixture/reconnect setup, preparation, outbox accept, PostgreSQL adapter delivery, complete worker steps and progress writes. PostgreSQL adapter timing is not server-only SQL execution time. |
| Counts / memory | Existing decoded/analyzed/skipped/dropped counters and inference attempts; this process's Linux peak RSS. PyTorch allocated/reserved high-water marks exclude other GPU allocators. Whole-process GPU peak and simultaneous process-tree peak are unavailable. DB1 has its own process RSS. |

Timers are inclusive. Parent/child, nested scopes and plate-thread work overlap;
**do not sum them to obtain wall time or calculate GPU utilization**. In particular
codec `make` calls `decode`, and worker steps include encoding/decoding. No extra
GPU synchronization or CUDA profiling events are added. Memory peaks are observed
without resetting global allocator counters. Benchmark overhead is not estimated.

## Historical reference and local verification

The report describes run `f9fe5f04` on 2026-12-01: 10,722 frames, 25 FPS,
428.88 video seconds, 1,824 wall seconds, 1,662 frame-loop seconds, approximately
650 model seconds and a 148-second PostgreSQL tail. These are historical reference
values, not measurements of this checkout.

The original run/config and a matching input were not recovered. Existing run
directories `08c33301-…` and `b55c8b6f-…` use different inputs. The selected
substitute, `Projet vidéo 12.mp4`, is the first run's available video: 1,920×1,080,
10,302 frames, 30 FPS, 343.4 seconds. Its saved settings use sampling 1,
manufacturer enabled, no time limit; the command above matches those settings.
DB1-off differs from the historical delivery-enabled run, and the current source
revision differs; results cannot establish a historical speedup.

On this session's machine the NVIDIA driver cannot communicate with nvidia-smi,
and CUDA preflight fails. `benchmarks/step1-local` contains the real workload and
blocker records, not an inference result. No recognition latency, throughput or
GPU memory measurement is claimed. Run the command above on the GPU machine and
return `benchmark.json`, `benchmark-workload.json`, `benchmark-launch.json` and,
when applicable, the DB1 benchmark files. These aggregate files contain no plates
or camera/database credentials; ordinary recognition evidence can contain plates.

Focused checks (no inference or service startup):

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python -B -m unittest discover \
  -s tests -p test_recognition_benchmark.py -v
```
