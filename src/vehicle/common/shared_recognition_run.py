"""MP4/RTSP inference producer. No local Redis, consumers, SQL or evaluation."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import threading
import time
from uuid import UUID

from .shared_transport import SharedSettings, SharedPublisher, encode_event


def preflight(directory):
    from .console_stack import StackUnavailable
    if os.environ.get('WAYCON_SHARED_RUNTIME_ENABLE') != '1':
        raise StackUnavailable('Shared runtime cutover is blocked pending platform recovery validation.')
    try: settings = SharedSettings.from_env()
    except (KeyError,ValueError):
        raise StackUnavailable('Shared Redis, tenant, identity namespace and durable artifact root must be configured.') from None
    if not Path(directory).resolve().is_relative_to(settings.artifact_root):
        raise StackUnavailable('The run directory must be inside the durable shared artifact root.')
    if not os.environ.get('WAYCON_CAMERA_ID') or not os.environ.get('WAYCON_CAMERA_VALID_FROM'):
        raise StackUnavailable('A registered camera identity and validity timestamp are required.')
    try:
        value=datetime.fromisoformat(os.environ['WAYCON_CAMERA_VALID_FROM'])
        if value.utcoffset() is None or len(os.environ['WAYCON_CAMERA_ID'])>100 or '://' in os.environ['WAYCON_CAMERA_ID']:
            raise ValueError()
    except ValueError:
        raise StackUnavailable('Camera identity must be logical and its validity timestamp timezone-aware.') from None
    return settings


def run(directory):
    from .console_stack import configure
    from .console_runs import atomic_json, timestamp
    from .db1_context import CameraRegistration, ModelRegistration, ResolutionInfo, RunContext
    from .frame_receipt import FrameReceiptClock, ClockPolicy
    from .real_video.input import MP4Input
    from .real_video.latest_rtsp import LatestRTSPInput
    from .real_video.rtsp import private_camera, RTSPBounds, InputStopped, InputFault
    from .real_video.recognition_engine import RecognitionEngine
    from .vehicle_observation import RunEnd
    from .runtime_metrics import RuntimeMetrics
    from .runtime_preview import PreviewWriter
    from .runtime_registration import stage_source
    from . import recognition_benchmark as benchmark
    from .gpu_lease import GPULease
    from ..recognition.config import paths
    directory = Path(directory).resolve(strict=True)
    configure(load_dsn=False)
    settings = preflight(directory)
    config = json.loads((directory/'config.json').read_text())
    status = json.loads((directory/'status.json').read_text())
    metrics = RuntimeMetrics()
    stop, watcher_done = threading.Event(), threading.Event()
    source = engine = publisher = gpu = preview = None
    analyzed = skips = tracks = 0
    state, reason, error_code = 'failed', 'error', None
    next_status = 0
    def save(force=False, **changes):
        nonlocal next_status
        status.update(changes)
        now = time.monotonic()
        if force or now >= next_status:
            if engine is not None and hasattr(engine,'queue_counts'):status['queues']=engine.queue_counts()
            with metrics.span('status.write'): atomic_json(directory/'status.json',status)
            next_status = now + 1
    def watch():
        while not watcher_done.wait(.03):
            if (directory/'stop').exists():
                stop.set()
                if source is not None and hasattr(source,'halt'): source.halt.set()
                return
    def publish(kind, track_id, sequence, body):
        with metrics.span('redis.encode'):
            raw = encode_event(settings, run_id=config['run_id'],camera_id=os.environ['WAYCON_CAMERA_ID'],
                track_id=track_id,kind=kind,sequence=sequence,body=body)
        with metrics.span('redis.publish'): publisher.publish(raw)
    def collect():
        nonlocal tracks
        for event in engine.drain_inference_events():
            publish(event['kind'],event['life']['service_track_id'],event['sequence'],
                    dict(life=event['life'],data=event['body']))
        for evidence in engine.drain():
            sid = evidence['life']['service_track_id']
            crops = []
            for kind, item in engine.crops.get(str(sid),{}).items():
                item = item if kind == 'vehicle' else item['crop']
                path = directory/'crops'/f'track-{sid}-{kind}.png'
                crops.append(dict(kind=kind,uri=path.as_uri(),sha256=item['sha256']))
            sequence = engine.event_counts.pop(sid,0) + 1
            publish('track.sealed',sid,sequence,dict(evidence=evidence,crops=crops))
            engine.opened_tracks.discard(sid);engine.closed_tracks.discard(sid)
            engine.attribute_events.pop(sid,None)
            engine.crops.pop(str(sid),None)
            tracks += 1
    threading.Thread(target=watch,daemon=True).start()
    for sig in (signal.SIGINT,signal.SIGTERM): signal.signal(sig,lambda *_:stop.set())
    try:
        save(True,runtime_version='waycon-inference-v4',rows=[],phase='Connecting shared Redis',
             evaluation_available=False,delivery=dict(mode='independent_shared_consumers'),
             org_id=settings.org_id,camera_id=os.environ['WAYCON_CAMERA_ID'],identity_namespace=settings.namespace)
        publisher = SharedPublisher(settings)
        if (directory/'stop').exists(): stop.set()
        if stop.is_set(): raise InputStopped('controlled_stop')
        gpu = GPULease()
        import torch
        import cv2
        torch.set_num_threads(1);cv2.setNumThreads(1)
        os.environ.update(YOLO_OFFLINE='true',YOLO_AUTOINSTALL='false',PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK='True')
        now = datetime.now(timezone.utc)
        org = UUID(settings.org_id)
        detector = ModelRegistration(None,'vehicle_yolo26.pt-sha256:'+RecognitionEngine._hash(paths()['vehicle_model']),1,'detect')
        camera = CameraRegistration(org,os.environ['WAYCON_CAMERA_ID'],None,'Africa/Tunis',
            datetime.fromisoformat(os.environ['WAYCON_CAMERA_VALID_FROM']),None)
        context = RunContext(org,camera,config['run_id'],'file' if config['source_kind']=='mp4' else 'rtsp',now,
            'vehicle-recognition-v3',ResolutionInfo(None,None,'vehicle',detector,None,'platform registration pending',False),'development')
        save(True,context_started_at=now.isoformat(),camera_valid_from=camera.valid_from.isoformat())
        clock = FrameReceiptClock(context,utc_clock=lambda:datetime.now(timezone.utc),monotonic_clock=time.monotonic,policy=ClockPolicy())
        deadline = time.monotonic()+config['max_seconds'] if config.get('max_seconds') else float('inf')
        every = config['sample_every']
        source = MP4Input(config['source'],clock,strict_eof=status.get('upload',{}).get('frame_count_exact',True)) if config['source_kind']=='mp4' else LatestRTSPInput(
            private_camera(config['source']),clock,deadline=deadline,stop=stop,every=every,directory=directory,
            bounds=RTSPBounds(open_seconds=12,transport=config.get('rtsp_transport','tcp')))
        source.__enter__()
        source_hash = RecognitionEngine._hash(config['source']) if config['source_kind']=='mp4' else None
        if status.get('upload') and source_hash != status['upload']['sha256']: raise RuntimeError('uploaded_video_changed')
        source_media=None
        if source_hash:
            with metrics.span('source.persist'):
                source_media=stage_source(settings,config['source'],source_hash,camera.camera_id,source.metadata,
                    status.get('upload',{}).get('content_type'))
        publish('run.started',0,1,dict(source_kind=config['source_kind'],source_sha256=source_hash,source_media=source_media,
            source_metadata=source.metadata,context=dict(started_at=now.isoformat(),camera_valid_from=camera.valid_from.isoformat(),
                camera_valid_to=camera.valid_to.isoformat() if camera.valid_to else None,
                camera_timezone=camera.timezone,service_version=context.service_version),
            detector=dict(model_name=detector.model_name,version=detector.version,task=detector.task),
            artifact_root=settings.artifact_root.as_uri(),manufacturer=config['manufacturer'],sample_every=every))
        save(True,phase='Loading inference models')
        engine = RecognitionEngine(context,clock,directory,attributes=config['manufacturer'],
            fps=source.metadata.get('fps') or 25,stop=stop,source_id='video-sha256:'+source_hash if source_hash else None)
        publish('run.models',0,2,dict(models=engine.models))
        preview = PreviewWriter(directory,metrics)
        deadline = time.monotonic()+config['max_seconds'] if config.get('max_seconds') else float('inf')
        if config['source_kind']=='rtsp': source.deadline = deadline
        save(True,status='running',phase='Publishing inference events',models=engine.models)
        benchmark.mark('frame_loop_start')
        while not stop.is_set():
            if time.monotonic() >= deadline: reason='time_limit';break
            try:
                with metrics.span('input.decode_receipt'): packet = source.read()
            except InputStopped:
                stop.set();reason='controlled_stop';break
            except InputFault:
                reason='camera_outage';break
            if packet is None: reason='eof';break
            if config['source_kind']=='mp4' and packet.receipt.frame_index % every:
                skips += 1;continue
            try: boxes = engine.process(packet)
            except InputStopped:
                stop.set();reason='controlled_stop';break
            analyzed += 1
            preview.offer(packet.pixels,boxes)
            collect()
            counts = source.counts() if config['source_kind']=='rtsp' else dict(decoded_frames=source.decoded,sampling_skips=skips,overload_drops=0)
            save(frames=source.decoded,analyzed_frames=analyzed,**counts,
                preview_revision=preview.revision,counters=dict(engine.calls,tracks=tracks,published_events=publisher.published),
                broker_retries=publisher.retries,preview_errors=preview.errors)
        benchmark.mark('frame_loop_end')
        source.close()
        save(True,status='settling',phase='Settling inference work')
        with metrics.span('engine.settlement'):
            engine.finish(RunEnd.END_OF_INPUT if reason=='eof' else RunEnd.CAMERA_OUTAGE if reason=='camera_outage' else RunEnd.SERVICE_STOP)
            collect()
        publish('run.ended',0,3,dict(reason=reason,decoded_frames=source.decoded,analyzed_frames=analyzed,tracks=tracks))
        benchmark.mark('settlement_delivery_end')
        state = 'completed' if reason=='eof' else 'stopped' if stop.is_set() else 'partial'
    except Exception as error:
        import traceback
        if isinstance(error,InputStopped): state,reason='stopped','controlled_stop'
        else: error_code='required_publication_unconfirmed' if str(error)=='required_publication_unconfirmed' else 'runtime_execution_failed'
        atomic_json(directory/'failure.json',dict(type=type(error).__name__,code=error_code,
            frames=[dict(file=Path(frame.filename).name,line=frame.lineno,function=frame.name)
                    for frame in traceback.extract_tb(error.__traceback__)]))
    finally:
        watcher_done.set()
        cleanup = {}
        for value,name in ((preview,'preview'),(source,'decoder'),(engine,'models'),(publisher,'redis_connection'),(gpu,'gpu_lease')):
            if value is not None:
                try: value.close();cleanup[name]=True
                except Exception: cleanup[name]=False
        if config['source_kind']=='rtsp':
            path=Path(config['source'])
            if path.name=='camera.json' and path.parent.name.startswith('waycon-camera-'):
                try:
                    path.unlink(missing_ok=True)
                    path.parent.rmdir()
                    cleanup['private_camera']=True
                except Exception: cleanup['private_camera']=False
        if not all(cleanup.values()): state,error_code='failed','cleanup_incomplete'
        counts = source.counts() if source and config['source_kind']=='rtsp' else dict(
            decoded_frames=source.decoded if source else 0,sampling_skips=skips,overload_drops=0)
        save(True,status=state,phase='Recognition '+state,end_reason=reason,error_code=error_code,
            ended_at=timestamp(),full_video_complete=config['source_kind']=='mp4' and reason=='eof' and state=='completed',
            analyzed_frames=analyzed,frames=source.decoded if source else 0,**counts,cleanup=cleanup,
            counters=dict(engine.calls if engine else {},tracks=tracks,published_events=publisher.published if publisher else 0),
            broker_retries=publisher.retries if publisher else 0,
            operational_metrics=metrics.snapshot(),model_metrics=engine.metrics.snapshot() if engine else {})
    return 1 if state=='failed' else 0
