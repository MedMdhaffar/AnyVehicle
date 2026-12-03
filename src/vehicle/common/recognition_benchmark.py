"""Opt-in, aggregate observations of the unchanged console worker pipeline.

No samples or payloads are retained. Timers are inclusive and may overlap across
threads; model durations come from the pipeline's existing evaluation events.
"""
from contextlib import contextmanager, nullcontext
from functools import wraps
import json
import os
from pathlib import Path
import resource
import threading
import time

_active = None


def call(name, function, *args, **kwargs):
    if _active is None:
        return function(*args, **kwargs)
    with _active.span(name):
        return function(*args, **kwargs)


def mark(name):
    if _active is not None:
        _active.marks[name] = time.perf_counter() - _active.started


def span(name):
    return _active.span(name) if _active is not None else nullcontext()


class Benchmark:
    def __init__(self, directory, role='recognition'):
        self.directory, self.role = Path(directory), role
        self.started = time.perf_counter()
        self.metrics, self.marks, self.observed = {}, {}, {}
        self.lock = threading.Lock()
        self.restores = []
        self.queued = self.peak_queued = self.outstanding = self.peak_outstanding = 0

    def observe(self, name, seconds):
        with self.lock:
            item = self.metrics.setdefault(name, dict(count=0, seconds=0.0, max_seconds=0.0))
            item['count'] += 1
            item['seconds'] += seconds
            item['max_seconds'] = max(item['max_seconds'], seconds)

    @contextmanager
    def span(self, name):
        started = time.perf_counter()
        try:
            yield
        finally:
            self.observe(name, time.perf_counter() - started)

    def patch(self, target, method, name, *, before=None, after=None):
        original = getattr(target, method)
        # Instance methods normally live on the class; restore that distinction.
        owned = method in vars(target)
        @wraps(original)
        def measured(*args, **kwargs):
            if before is not None:
                before(*args, **kwargs)
            with self.span(name):
                value = original(*args, **kwargs)
            if after is not None:
                after(value, *args, **kwargs)
            return value
        setattr(target, method, measured)
        self.restores.append((target, method, original, owned))

    def executor(self, executor):
        """Observe actual submitted plate tasks, without another queue/thread."""
        submit = executor.submit
        def measured(function, *args, **kwargs):
            queued_at = time.perf_counter()
            with self.lock:
                self.queued += 1
                self.outstanding += 1
                self.peak_queued = max(self.peak_queued, self.queued)
                self.peak_outstanding = max(self.peak_outstanding, self.outstanding)
            state = {'started': False}
            def invoke():
                with self.lock:
                    state['started'] = True
                    self.queued -= 1
                self.observe('queue.plate_executor.wait', time.perf_counter() - queued_at)
                return function(*args, **kwargs)
            def completed(future):
                with self.lock:
                    if not state['started']:
                        self.queued -= 1  # Cancelled before it could start.
                    self.outstanding -= 1
            try:
                future = submit(invoke)
            except BaseException:
                completed(None)
                raise
            future.add_done_callback(completed)
            return future
        executor.submit = measured
        self.restores.append((executor, 'submit', submit, False))

    def install(self):
        from .console_runs import atomic_json
        from . import console_runs
        from .runtime_metrics import RuntimeMetrics
        from .recognition_transport import RecognitionCodec, RecognitionWorker
        from .real_video.input import MP4Input
        from .real_video.recognition_engine import RecognitionEngine
        from ..recognition.plate.onnx_detector import StrictSession
        from ultralytics import YOLO
        import cv2

        self.patch(RuntimeMetrics, 'observe', 'metrics.account',
            before=lambda metrics,stage,seconds,**kwargs:self.observe('operational.'+stage,seconds))
        self.patch(RecognitionCodec, 'make', 'redis.encode_validate_aggregate')
        self.patch(RecognitionCodec, 'decode', 'redis.decode_validate')
        self.patch(RecognitionWorker, 'step', 'redis.worker_step')
        self.patch(StrictSession, 'run', 'model.plate_ort_session_host')
        def yolo_speed(results, *args, **kwargs):
            model = Path(str(getattr(args[0], 'ckpt_path', 'unknown'))).name
            if isinstance(results, (list, tuple)):
                for result in results:
                    for stage, milliseconds in (getattr(result, 'speed', None) or {}).items():
                        if milliseconds is not None:
                            self.observe('ultralytics.' + model + '.' + stage, milliseconds / 1000)
        self.patch(YOLO, 'predict', 'model.yolo_predict_host', after=yolo_speed)
        self.patch(MP4Input, 'read', 'input.decode_receipt')
        self.patch(MP4Input, '__enter__', 'input.open',
                   after=lambda value, source: self.observed.update(source_metadata=dict(source.metadata)))
        self.patch(RecognitionEngine, '__init__', 'engine.load', after=self.engine_loaded)
        for method in ('process', 'drain', 'finish', '_save_crop', '_attribute_crop'):
            self.patch(RecognitionEngine, method, 'engine.' + method)
        self.patch(RecognitionEngine, 'close', 'engine.close', before=self.engine_closing)

        # Reuse the existing writer/encoder, without extra writes or fsyncs.
        def save(path, value):
            name = 'status.write' if Path(path).name == 'status.json' else 'evidence.atomic_json'
            return call(name, atomic_json, path, value)
        console_runs.atomic_json = save
        self.restores.append((console_runs, 'atomic_json', atomic_json, True))
        encode = cv2.imencode
        def encoding(extension, *args, **kwargs):
            name = 'preview.jpeg_encode' if extension in ('.jpg', '.jpeg') else 'evidence.image_encode'
            return call(name, encode, extension, *args, **kwargs)
        cv2.imencode = encoding
        self.restores.append((cv2, 'imencode', encode, True))
        self.patch(cv2, 'imwrite', 'evidence.image_write')

    def engine_loaded(self, value, engine, *args, **kwargs):
        from ..recognition.config import plate_config
        from ..recognition.plate.run_video_prototype import RUNNER_DEFAULTS
        from ..recognition.attributes import detector
        self.observed['models'] = engine.models
        self.observed['vehicle_settings'] = dict(input_size=detector.IMGSZ,
            confidence=detector.TRACK_CONF, classes=list(detector.VEHICLE_DETECTION_CLASS_IDS))
        self.observed['plate_runtime'] = engine.plate.detector.metadata
        self.observed['plate_attempt_limit_per_track'] = 2
        self.observed['plate_settings'] = {
            k: v for k, v in vars(plate_config()).items()
            if isinstance(v, (str, int, float, bool, type(None)))
        }
        self.observed['admission_settings'] = {
            k: getattr(engine.plate, k) for k in (*RUNNER_DEFAULTS, 'max_pending')
            if hasattr(engine.plate, k)
        }
        if engine.attribute_service is not None:
            self.observed['manufacturer_settings'] = dict(vars(engine.attribute_service.config))
        self.executor(engine.plate.executor)
        self.patch(engine.plate, 'record_capacity_expiry', 'plate.capacity_expiry')
        self.patch(engine.plate.pipeline.store, 'capture', 'evidence.plate_store')
        self.patch(engine.plate, '_recognize', 'plate.recognition_attempt',
                   after=lambda result, *args, **kwargs:
                       self.observe('queue.plate_eligibility_to_start', result.queue_wait_ms / 1000))

    def engine_closing(self, engine):
        self.observed['inference_attempts'] = dict(engine.calls)
        if engine.plate is not None:
            self.observed['plate_deferred_events'] = engine.plate.deferred_events

    def install_db1(self):
        from . import console_runs
        from .db1_consumer import NaturalConsumer, RedisDB1Consumer
        from .db1_outbox import LocalOutbox
        from .db1_adapter import DB1Adapter
        self.patch(RedisDB1Consumer, 'step', 'db1.worker_step')
        self.patch(NaturalConsumer, 'prepare', 'db1.prepare')
        self.patch(NaturalConsumer, 'process', 'db1.process_including_checks_ack')
        self.patch(LocalOutbox, 'accept_entry', 'db1.outbox_accept')
        self.patch(DB1Adapter, 'deliver', 'db1.postgres_deliver')
        self.patch(console_runs, 'atomic_json', 'db1.progress_or_registration_write')

    def finish(self, exit_code):
        wall = time.perf_counter() - self.started
        status_path = self.directory / 'status.json'
        status = json.loads(status_path.read_text()) if self.role == 'recognition' and status_path.exists() else {}
        metadata = self.observed.get('source_metadata', {})
        fps, frames = metadata.get('fps'), metadata.get('declared_frames')
        duration = frames / fps if fps and frames else None
        usage = resource.getrusage(resource.RUSAGE_SELF)
        memory = dict(cpu_peak_rss_bytes=usage.ru_maxrss * 1024,
                      scope='This process only; Linux ru_maxrss includes startup/imports.',
                      gpu_process_peak_bytes=None,
                      gpu_process_peak_reason='No allocator-independent GPU peak sampler installed.')
        torch = __import__('sys').modules.get('torch')
        if torch is not None and torch.cuda.is_initialized():
            memory.update(torch_peak_allocated_bytes=torch.cuda.max_memory_allocated(),
                          torch_peak_reserved_bytes=torch.cuda.max_memory_reserved(),
                          torch_scope='PyTorch allocator only; excludes ORT, Paddle and llama.cpp allocations.')
            self.observed['torch_runtime'] = dict(threads=torch.get_num_threads(),
                interop_threads=torch.get_num_interop_threads(), cuda=torch.version.cuda,
                cudnn=torch.backends.cudnn.version(), device=torch.cuda.get_device_name())
        report = dict(schema_version='waycon-baseline-v1', role=self.role, exit_code=exit_code,
            runtime_version=status.get('runtime_version','historical-v3'),
            independent_consumer_delivery_included=False,
            wall_seconds=wall, video_duration_seconds=duration,
            decoded_fps=status.get('decoded_frames', 0) / wall if self.role == 'recognition' else None,
            analyzed_fps=status.get('analyzed_frames', 0) / wall if self.role == 'recognition' else None,
            realtime_speed=duration / wall if duration and status.get('full_video_complete') else None,
            wall_per_video_second=wall / duration if duration and status.get('full_video_complete') else None,
            counters={k: status.get(k) for k in ('decoded_frames', 'analyzed_frames', 'sampling_skips',
                'overload_drops', 'counters', 'status', 'end_reason', 'full_video_complete')},
            plate_capacity_expiries=self.metrics.get('plate.capacity_expiry', {}).get('count', 0),
            metrics=self.metrics, marks_seconds=self.marks, observed=self.observed, memory=memory,
            queues=dict(plate_executor=dict(peak_waiting=self.peak_queued,
                peak_outstanding_including_running=self.peak_outstanding, waiting_at_end=self.queued,
                outstanding_at_end=self.outstanding, initialization_excluded=True),
                manufacturer=dict(depth=None, wait_seconds=None, reason='Synchronous; no queue.'),
                redis=dict(depth=None, wait_seconds=None,
                    reason='Independent services report stream depth, group lag and pending count. Redis message dwell is unavailable.')),
            unavailable=dict(gpu_kernel_seconds='Existing synchronized model wall times include host work; no new CUDA events.',
                native_lane_wait='Existing model durations start after the native RLock is acquired; lock wait is not separated.',
                per_model_preprocessing='Ultralytics exposes preprocess/inference/postprocess. Other native model APIs combine these in synchronized host wall times.',
                rtsp_queue='This reproducible file benchmark does not instrument LatestRTSPInput.',
                child_memory='Independent services/decoder are outside the producer RSS measurement; no simultaneous process-tree peak.'),
            timing_semantics='Inclusive host wall times overlap/nest and MUST NOT be summed. Operational counters reuse existing model synchronizations. No new GPU synchronization. Report serialization excluded from wall. Settlement excludes independent PostgreSQL delivery.')
        for name, start, end in (('frame_loop', 'frame_loop_start', 'frame_loop_end'),
                                 ('settlement_and_delivery', 'frame_loop_end', 'settlement_delivery_end')):
            report[name + '_seconds'] = (self.marks[end] - self.marks[start]
                if start in self.marks and end in self.marks else None)
        if status.get('runtime_version') == 'waycon-inference-v4':
            report['producer_settlement_seconds'] = report['settlement_and_delivery_seconds']
        filename = 'benchmark.json' if self.role == 'recognition' else 'benchmark-db1-' + self.role + '.json'
        target = self.directory / filename
        target.write_text(json.dumps(report, indent=2, default=str) + '\n')
        target.chmod(0o600)

    def restore(self):
        for target, method, original, owned in reversed(self.restores):
            if owned:
                setattr(target, method, original)
            else:
                delattr(target, method)


def execute(function, directory, *, role='recognition'):
    global _active
    if os.environ.get('WAYCON_BENCHMARK') != '1':
        return function(directory)
    benchmark = Benchmark(directory, role)
    _active = benchmark
    profiler = None
    code = 1
    try:
        if role == 'recognition':
            benchmark.install()
        else:
            benchmark.install_db1()
        mark('instrumentation_ready')
        if os.environ.get('WAYCON_BENCHMARK_PROFILE') == '1':
            import cProfile
            profiler = cProfile.Profile()
            profiler.enable()
        result = function(directory)
        code = 0 if result is None else result
        return result
    finally:
        if profiler is not None:
            profiler.disable()
        try:
            benchmark.finish(code)
            if profiler is not None:
                profiler.dump_stats(str(Path(directory) / ('benchmark-' + role + '.pstats')))
        finally:
            benchmark.restore()
            _active = None
