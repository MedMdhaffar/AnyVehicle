"""Exercise both producer input paths with fake native owners; deny SQLite."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from vehicle.common.runtime_metrics import RuntimeMetrics
from vehicle.common.redis_scalar.codec import pack_life
from vehicle.common.shared_recognition_run import run
from vehicle.common.vehicle_observation import VehicleLifecycle


class Source:
    def __init__(self,path,clock,**kwargs):
        self.clock,self.decoded=clock,0
        self.metadata=dict(fps=25,declared_frames=3,width=64,height=32)
    def __enter__(self):return self
    def read(self):
        from vehicle.common.real_video.input import DecodedFrame
        if self.decoded==3:return None
        receipt=self.clock.capture(self.decoded,media_pts=self.decoded/25)
        self.decoded+=1
        return DecodedFrame(receipt,np.zeros((32,64,3),dtype=np.uint8))
    def counts(self):return dict(decoded_frames=self.decoded,sampling_skips=0,overload_drops=0)
    def close(self):pass


class Engine:
    @staticmethod
    def _hash(path):
        from hashlib import sha256
        return sha256(Path(path).read_bytes()).hexdigest() if Path(path).is_file() else 'a'*64
    def __init__(self,context,clock,directory,**kwargs):
        self.lifecycle=VehicleLifecycle(context,clock)
        self.context=context
        self.calls={};self.models={};self.metrics=RuntimeMetrics()
        self.events=[];self.ready=[];self.crops={};self.event_counts={1:1}
        self.opened_tracks={1};self.closed_tracks={};self.closed_tracks=set()
        self.attribute_events={}
    def process(self,packet):
        self.lifecycle.observe(1,packet.receipt)
        self.calls['vehicle_detection']=self.calls.get('vehicle_detection',0)+1
        return []
    def drain_inference_events(self):
        events,self.events=self.events,[];return events
    def drain(self):
        events,self.ready=self.ready,[];return events
    def finish(self,reason):
        for life in self.lifecycle.end(reason):
            self.ready.append(dict(life=pack_life(life),attributes=dict(manufacturer='unknown',color='unknown',
                recognition_status='disabled',recognition_evidence=[]),plates=[],models={},attributes_enabled=False))
    def close(self):pass


class Publisher:
    instances=[]
    fail=False
    def __init__(self,settings):
        self.published=self.retries=0;self.raws=[];self.closed=False
        self.instances.append(self)
    def publish(self,raw):
        if self.fail:raise RuntimeError('required_publication_unconfirmed')
        self.published+=1;self.raws.append(json.loads(raw))
    def close(self):self.closed=True


class ProducerTests(unittest.TestCase):
    def execute(self,kind,*,fail=False):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            directory=Path(folder)
            source=directory/'input.mp4';source.write_bytes(b'fake-source')
            config=dict(run_id='run',source_kind=kind,source=str(source),sample_every=1,
                        manufacturer=True,max_seconds=None)
            (directory/'config.json').write_text(json.dumps(config))
            (directory/'status.json').write_text(json.dumps(dict(status='starting',rows=[])))
            stack.enter_context(patch.dict(os.environ,dict(WAYCON_SHARED_RUNTIME_ENABLE='1',
                WAYCON_REDIS_URL='redis://unused',WAYCON_ARTIFACT_ROOT=folder,
                WAYCON_ORG_ID='12345678-1234-4234-8234-123456789012',
                WAYCON_IDENTITY_NAMESPACE='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb',
                WAYCON_CAMERA_ID='camera',WAYCON_CAMERA_VALID_FROM='2026-01-01T00:00:00+00:00')))
            stack.enter_context(patch('vehicle.common.console_stack.configure'))
            stack.enter_context(patch('vehicle.common.shared_recognition_run.SharedPublisher',Publisher))
            stack.enter_context(patch('vehicle.common.real_video.recognition_engine.RecognitionEngine',Engine))
            stack.enter_context(patch('vehicle.common.real_video.input.MP4Input',Source))
            stack.enter_context(patch('vehicle.common.real_video.latest_rtsp.LatestRTSPInput',Source))
            stack.enter_context(patch('vehicle.common.real_video.rtsp.private_camera',lambda path:path))
            stack.enter_context(patch('vehicle.common.gpu_lease.GPULease',lambda:SimpleNamespace(close=lambda:None)))
            stack.enter_context(patch('signal.signal'))
            stack.enter_context(patch.object(sqlite3,'connect',side_effect=AssertionError('SQLite runtime access')))
            stack.enter_context(patch.object(Publisher,'fail',fail))
            code=run(directory)
            status=json.loads((directory/'status.json').read_text())
            files=[str(path.relative_to(directory)) for path in directory.rglob('*') if path.is_file()]
            return code,status,files,Publisher.instances[-1]

    def test_mp4_and_rtsp_complete_without_sqlite_or_evaluation_files(self):
        for kind in ('mp4','rtsp'):
            with self.subTest(kind=kind):
                code,status,files,publisher=self.execute(kind)
                self.assertEqual(code,0,status)
                self.assertEqual(status['analyzed_frames'],3)
                self.assertEqual(status['status'],'completed')
                self.assertTrue(publisher.closed)
                self.assertEqual([event['kind'] for event in publisher.raws],['run.started','run.models','track.sealed','run.ended'])
                for name in files:
                    self.assertNotIn('sqlite',name)
                    self.assertNotIn('evaluation',name)
                    self.assertFalse(name.endswith('.jsonl'),name)

    def test_publication_failure_is_visible_without_fallback_or_consumer(self):
        code,status,files,publisher=self.execute('mp4',fail=True)
        self.assertEqual(code,1)
        self.assertEqual(status['error_code'],'required_publication_unconfirmed')
        self.assertEqual(status['analyzed_frames'],0)
        self.assertIn('failure.json',files)
        self.assertTrue(publisher.closed)


if __name__=='__main__':unittest.main()
