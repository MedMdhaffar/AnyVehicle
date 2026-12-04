"""Prepare a repeatable MP4 workload and launch the real console worker."""
import argparse
from hashlib import file_digest, sha256
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'src'))


def checksum(path):
    with Path(path).open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def output(command):
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def manifest(video, config, environment):
    probe = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
        'stream=width,height,r_frame_rate,avg_frame_rate,nb_frames,duration:format=duration',
        '-of', 'json', str(video)], text=True))
    packages = {}
    for name in ('torch', 'torchvision', 'ultralytics', 'onnxruntime-gpu', 'paddlepaddle-gpu',
                 'opencv-python', 'numpy', 'transformers', 'llama-cpp-python', 'redis', 'psycopg'):
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    # Include dirty/untracked source content, since a commit alone is insufficient.
    source_hash = sha256()
    for path in sorted((ROOT / 'src').rglob('*')):
        if path.is_file() and path.suffix in ('.py', '.yaml', '.json', '.sql') and not any(
                part in ('media', 'models', '__pycache__', 'node_modules', 'assets') for part in path.parts):
            source_hash.update(str(path.relative_to(ROOT)).encode())
            source_hash.update(bytes.fromhex(checksum(path)))
    from vehicle.recognition.config import paths
    models = {}
    for name, path in paths().items():
        models[name] = dict(path=str(path), exists=path.exists(),
                           sha256=checksum(path) if path.is_file() else None,
                           directory_hash='Recorded by engine.models after load' if path.is_dir() else None)
    names = ('CUDA_VISIBLE_DEVICES', 'T1_CONSOLE_DEVICE', 'OMP_NUM_THREADS', 'MKL_NUM_THREADS',
        'OPENBLAS_NUM_THREADS', 'COLOR_AGENT_ENABLED', 'T1_CONSOLE_DB1', 'WAYCON_BENCHMARK_PROFILE',
        'PLATE_MAX_PENDING', 'PLATE_DETECTOR_INTRA_OP_THREADS', 'PLATE_DETECTOR_INTER_OP_THREADS',
        'YOLO_OFFLINE', 'YOLO_AUTOINSTALL', 'PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK',
        'WAYCON_SHARED_RUNTIME_ENABLE','WAYCON_ORG_ID','WAYCON_IDENTITY_NAMESPACE',
        'WAYCON_CAMERA_ID','WAYCON_CAMERA_VALID_FROM','WAYCON_ARTIFACT_ROOT')
    gpu = output(['nvidia-smi', '--query-gpu=name,uuid,driver_version,memory.total,power.limit',
                  '--format=csv,noheader']) if shutil.which('nvidia-smi') else None
    return dict(schema_version='waycon-workload-v1', git_revision=output(['git', 'rev-parse', 'HEAD']),
        git_status=output(['git', 'status', '--short']), source_tree_sha256=source_hash.hexdigest(),
        input=dict(path=str(video), sha256=checksum(video), bytes=video.stat().st_size, ffprobe=probe),
        run_config=config, model_artifacts=models, packages=packages,
        runtime=dict(python=sys.version, executable=sys.executable, os=platform.platform(),
            machine=platform.machine(), cpu_count=os.cpu_count(),
            cpu_affinity=sorted(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else None,
            cpu_model=next((line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines()
                            if line.startswith('model name')), None),
            memory_total=next((line for line in Path('/proc/meminfo').read_text().splitlines()
                               if line.startswith('MemTotal:')), None), nvidia_smi=gpu,
            environment={name: environment.get(name) for name in names}),
        historical_reference=dict(run_prefix='f9fe5f04', date='2026-12-01', frames=10722,
            fps=25, video_seconds=10722 / 25, wall_seconds=1824, frame_loop_seconds=1662,
            model_seconds_approximate=650, postgres_tail_seconds=148,
            original_video_and_config_verified=False,
            comparison='Original input/config not recovered. This supplied video is a separate workload; no speedup claim is valid.',
            differences=['Current dirty source revision recorded above.',
                'No browser polling or Django server is launched; the actual console worker is used.',
                'Fresh worker/model load; shared persistent Redis; OS/GPU filesystem caches are not cleared.',
                'Automatic MP4 registration retains a source copy on first use; later identical sources reuse it. See source.persist.',
                '--db1 off does not stop independent consumers. Isolate the benchmark stream for the processing-only comparison.']),
        step1_reference=dict(frames=1412,wall_seconds=732.0308718,
            evaluation_sqlite_seconds=367.161431,evaluation_sqlite_transactions=14617,
            db1='off',input_sha256='8c097c19bba46de4d63ef13045ac5f80c9c276d81642e376f8c7601dbe48df10',
            comparison='Compare only the same video/models/sample-every=1/manufacturer enabled. No measured new result yet.'),
        measurement_notes='Manifest hashing/probing and preflight are outside worker wall time. Worker imports, model load and cleanup are included. No warmup or repeated decoding.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True, help='New run directory; must not exist')
    parser.add_argument('--sample-every', type=int, default=1)
    parser.add_argument('--max-seconds', type=float, default=None)
    parser.add_argument('--manufacturer', action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument('--db1', choices=('off', 'fixture'), default='off',
                        help='Explicitly select existing console DB1 mode; no new DB implementation')
    parser.add_argument('--profile', action='store_true', help='Optional main-thread cProfile; changes timing overhead')
    parser.add_argument('--prepare-only', action='store_true', help='Write workload only; do not start worker')
    args = parser.parse_args(argv)
    if args.db1 != 'off':
        parser.error('Shared runtime has independent PostgreSQL consumers; fixture delivery is historical only.')
    if args.sample_every < 1 or (args.max_seconds is not None and args.max_seconds <= 0):
        parser.error('Sampling must be positive and any time limit must be positive')
    video = args.video.expanduser().resolve(strict=True)
    directory = args.out.expanduser().resolve()
    if directory.exists():
        parser.error('--out must be a fresh directory; existing runs are never reused')
    from vehicle.common.console_stack import configure
    configure(load_dsn=False)
    environment = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', WAYCON_BENCHMARK='1',
        WAYCON_BENCHMARK_PROFILE='1' if args.profile else '0', YOLO_OFFLINE='true',
        YOLO_AUTOINSTALL='false', COLOR_AGENT_ENABLED='false', PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK='True',
        OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1', MKL_NUM_THREADS='1', T1_CONSOLE_DB1=args.db1)
    environment.pop('T1_CONSOLE_LAUNCH_FD', None)
    if environment.get('WAYCON_DSN_FROM_FILE') == '1':
        environment.pop('DB1_P4_ADMIN_DSN', None)
    config = dict(run_id=str(uuid4()), source_kind='mp4', source=str(video), upload_id=None,
        rtsp_transport='tcp', manufacturer=args.manufacturer, sample_every=args.sample_every,
        max_seconds=args.max_seconds)
    workload = manifest(video, config, environment)
    command = [sys.executable, '-B', str(ROOT / 'src/scripts/vehicle_console_worker.py'), str(directory)]
    workload['worker_command'] = command
    directory.mkdir(parents=True, mode=0o700)
    from vehicle.common.console_runs import atomic_json, initial_status
    atomic_json(directory / 'benchmark-workload.json', workload)
    if args.prepare_only:
        print(f'Prepared only: {directory / "benchmark-workload.json"}')
        return 0
    # The probe is isolated: loading torch here must not initialize the worker CUDA context.
    probe = subprocess.run([sys.executable, '-B', '-c',
        'import torch; raise SystemExit(0 if torch.cuda.is_available() else 1)'],
        env=environment, capture_output=True)
    blockers = []
    if probe.returncode:
        blockers.append('CUDA unavailable to the selected Python interpreter (or torch import failed).')
    if environment.get('WAYCON_SHARED_RUNTIME_ENABLE') != '1':
        blockers.append('Shared runtime cutover is gated until platform recovery/PG16 and real GPU validation pass.')
    required=('WAYCON_REDIS_URL','WAYCON_ORG_ID','WAYCON_IDENTITY_NAMESPACE','WAYCON_CAMERA_ID',
              'WAYCON_CAMERA_VALID_FROM','WAYCON_ARTIFACT_ROOT')
    missing=[name for name in required if not environment.get(name)]
    if missing:blockers.append('Missing shared runtime configuration: '+', '.join(missing))
    if args.db1 == 'fixture' and not (ROOT / 'src/vehicle/common/tests/test_db1_consumer.py').is_file():
        blockers.append('Existing DB1 delivery imports deleted vehicle.common.tests.test_db1_consumer.')
    if blockers:
        atomic_json(directory / 'benchmark-blocked.json', dict(started=False, blockers=blockers))
        print('\n'.join(blockers))
        print(f'Workload: {directory / "benchmark-workload.json"}')
        return 2
    # Same config/status schema and pipe launch gate as RunStore.start; no web server.
    os.environ['T1_CONSOLE_DB1'] = args.db1
    atomic_json(directory / 'config.json', config)
    atomic_json(directory / 'status.json', initial_status(config['run_id'], 'mp4',
        args.manufacturer, args.sample_every, args.max_seconds))
    read_fd, write_fd = os.pipe()
    environment['T1_CONSOLE_LAUNCH_FD'] = str(read_fd)
    started = time.perf_counter()
    try:
        child = subprocess.Popen(command, cwd=ROOT / 'src', env=environment,
            stdin=subprocess.DEVNULL, pass_fds=(read_fd,))
        os.close(read_fd)
        read_fd = None
        os.write(write_fd, b'1')
    finally:
        if read_fd is not None:
            os.close(read_fd)
        os.close(write_fd)
    code = child.wait()
    elapsed = time.perf_counter() - started
    atomic_json(directory / 'benchmark-launch.json', dict(worker_exit_code=code,
        subprocess_wall_seconds=elapsed, worker_command=command,
        scope='Popen through wait, including interpreter startup and benchmark output; excludes manifest/preflight.'))
    print(f'Worker exit {code}; baseline: {directory / "benchmark.json"}')
    return code


if __name__ == '__main__':
    raise SystemExit(main())
