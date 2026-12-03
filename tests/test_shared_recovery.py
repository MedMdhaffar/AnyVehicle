"""Real isolated Redis/AOF and PostgreSQL state/ACK recovery; no models.

The operational-state tests support the installed PostgreSQL. They do not claim
PG16 DB1 analytical-adapter coverage: that cutover has a separate prerequisite.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from uuid import UUID

import redis
import psycopg

from vehicle.common.shared_transport import SharedSettings,SharedPublisher,GROUPS,acknowledge,encode_event
from vehicle.common.shared_consumer import SharedConsumer
from vehicle.common.shared_postgres import PostgresState

ROOT=Path(__file__).resolve().parents[1]
ORG='12345678-1234-4234-8234-123456789012'
NS='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb'


def closed_evidence():
    from vehicle.common.db1_context import RunContext,CameraRegistration,ModelRegistration,ResolutionInfo
    from vehicle.common.frame_receipt import FrameReceiptClock,ClockPolicy
    from vehicle.common.vehicle_observation import VehicleLifecycle,RunEnd
    from vehicle.common.redis_scalar.codec import pack_life
    now=datetime.now(timezone.utc);org=UUID(ORG)
    detector=ModelRegistration(None,'detector',1,'detect')
    context=RunContext(org,CameraRegistration(org,'camera',None,'Africa/Tunis',now,None),'run','file',now,
        'vehicle-recognition-v3',ResolutionInfo(None,None,'vehicle',detector,None,'test',False),'development')
    clock=FrameReceiptClock(context,utc_clock=lambda:now,monotonic_clock=lambda:1,policy=ClockPolicy())
    lifecycle=VehicleLifecycle(context,clock);lifecycle.observe(1,clock.capture(0,media_pts=0))
    life=lifecycle.end(RunEnd.END_OF_INPUT)[0]
    return dict(life=pack_life(life),attributes=dict(recognition_evidence=[]),plates=[],attributes_enabled=False,
        manufacturer_policy='recognized-name-v1',models=dict(plate_policy={},plate_cache_policy=dict(replacement_confidence_gain=.02)))


class Broker:
    def __init__(self):
        self.temp=tempfile.TemporaryDirectory(prefix='waycon-redis-recovery-')
        self.path=Path(self.temp.name)
        self.binary=Path(os.environ.get('WAYCON_TEST_REDIS_SERVER',ROOT/'redis-8.2.11/src/redis-server'))
        self.process=None
        self.settings=SharedSettings('unix://'+str(self.path/'redis.sock'),ORG,NS,self.path,
                                     max_pending=100,retry_seconds=.15)
        self.start()

    def start(self):
        with (self.path/'server.log').open('ab') as log:
            self.process=subprocess.Popen([str(self.binary),'--port','0','--unixsocket',str(self.path/'redis.sock'),
                '--dir',str(self.path),'--appendonly','yes','--appendfsync','always','--save','',
                '--maxmemory','64mb','--maxmemory-policy','noeviction','--no-appendfsync-on-rewrite','no'],
                stdout=log,stderr=subprocess.STDOUT)
        self.client=self.settings.client()
        deadline=time.monotonic()+5
        while True:
            try:
                if self.client.ping():break
            except redis.RedisError:pass
            if self.process.poll() is not None or time.monotonic()>deadline:
                detail=(self.path/'server.log').read_text()[-1500:]
                self.close()
                if 'Operation not permitted' in detail:
                    raise unittest.SkipTest('Infrastructure blocked: Redis Unix socket bind returns Operation not permitted')
                raise RuntimeError('isolated_redis_start_failed: '+detail)
            time.sleep(.02)
        self.publisher=SharedPublisher(self.settings,self.client)

    def stop(self,abrupt=False):
        if self.process is not None and self.process.poll() is None:
            self.process.kill() if abrupt else self.process.terminate()
            self.process.wait(timeout=5)
        self.client.close()

    def close(self):
        self.stop()
        self.temp.cleanup()

    def publish(self,kind='run.started',sequence=1,body=None,track=0):
        raw=encode_event(self.settings,run_id='run',camera_id='camera',track_id=track,
            kind=kind,sequence=sequence,body=body or {})
        return self.publisher.publish(raw),raw


class RedisRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.broker=Broker();self.addCleanup(self.broker.close)

    def test_stable_publish_conflict_and_all_groups_retention(self):
        broker=self.broker;entry,raw=broker.publish()
        self.assertEqual(broker.publisher.publish(raw),entry)
        with self.assertRaisesRegex(RuntimeError,'conflict'):broker.publish(body={'changed':True})
        for index,group in enumerate(GROUPS):
            # An ACK of an undelivered entry must not retire it.
            self.assertEqual(acknowledge(broker.client,broker.settings,group,entry),0)
            broker.client.xreadgroup(group,'worker',{broker.settings.stream:'>'},count=1)
            acknowledge(broker.client,broker.settings,group,entry)
            self.assertEqual(broker.client.xlen(broker.settings.stream),1-index)
        self.assertEqual(broker.client.hlen(broker.settings.stream+':acks'),0)

    def test_capacity_is_bounded_and_required_publish_fails_visibly(self):
        broker=self.broker
        settings=SharedSettings(broker.settings.redis_url,ORG,NS,broker.path,max_pending=1,retry_seconds=.1)
        publisher=SharedPublisher(settings,broker.client)
        _,raw=broker.publish();publisher.publish(raw)
        second=encode_event(settings,run_id='run',camera_id='camera',track_id=0,kind='run.ended',sequence=2,body={})
        with self.assertRaisesRegex(RuntimeError,'unconfirmed'):publisher.publish(second)
        self.assertEqual(broker.client.xlen(settings.stream),1)

    def test_aof_restart_keeps_entries_pending_and_first_group_ack(self):
        broker=self.broker;entry,_=broker.publish()
        for group in GROUPS:broker.client.xreadgroup(group,'old',{broker.settings.stream:'>'},count=1)
        acknowledge(broker.client,broker.settings,GROUPS[0],entry)
        broker.stop(abrupt=True);broker.start()
        self.assertEqual(broker.client.xlen(broker.settings.stream),1)
        self.assertEqual(broker.client.xpending(broker.settings.stream,GROUPS[1])['pending'],1)
        acknowledge(broker.client,broker.settings,GROUPS[1],entry)
        self.assertEqual(broker.client.xlen(broker.settings.stream),0)

    def test_eof_and_producer_exit_do_not_remove_work(self):
        broker=self.broker;broker.publish();broker.publish('run.ended',2)
        broker.publisher.close()
        client=broker.settings.client()
        self.assertEqual(client.xlen(broker.settings.stream),2)
        client.close()


class PostgresRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary=Path(os.environ.get('WAYCON_TEST_PG_BIN',Path(__import__('sys').executable).parent))
        if not (cls.binary/'initdb').exists() or os.getuid()==0:
            raise unittest.SkipTest('An executable local PostgreSQL initdb and non-root user are required')
        cls.temp=tempfile.TemporaryDirectory(prefix='waycon-pg-recovery-')
        cls.root=Path(cls.temp.name);cls.data=cls.root/'data'
        cls.addClassCleanup(cls.cleanup)
        subprocess.run([str(cls.binary/'initdb'),'-D',str(cls.data),'-A','trust','-U','runtime_admin','--no-locale','-E','UTF8'],
            check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        cls.start_server()
        cls.admin=psycopg.connect(host=str(cls.root),port=55432,user='runtime_admin',dbname='postgres',autocommit=True)
        cls.admin.execute('CREATE ROLE runtime_app LOGIN NOSUPERUSER NOBYPASSRLS')
        cls.admin.execute((ROOT/'src/contracts/shared_runtime_v4.sql').read_text())
        cls.admin.execute('GRANT USAGE ON SCHEMA waycon_runtime TO runtime_app')
        cls.admin.execute('GRANT SELECT ON waycon_runtime.compatibility TO runtime_app')
        cls.admin.execute('GRANT SELECT,INSERT,UPDATE ON waycon_runtime.inbox,waycon_runtime.track_state,waycon_runtime.results,waycon_runtime.accepted TO runtime_app')

    @classmethod
    def start_server(cls):
        result=subprocess.run([str(cls.binary/'pg_ctl'),'-D',str(cls.data),'-l',str(cls.root/'postgres.log'),
            '-o',f"-k {cls.root} -p 55432 -h ''",'-w','-t','15','start'],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if result.returncode:
            detail=(cls.root/'postgres.log').read_text()[-1500:]
            if 'Operation not permitted' in detail or 'Permission denied' in detail:
                raise unittest.SkipTest('Infrastructure blocked: PostgreSQL Unix socket bind returns Operation not permitted')
            raise RuntimeError('isolated_postgresql_start_failed: '+detail)

    @classmethod
    def cleanup(cls):
        if hasattr(cls,'admin'):cls.admin.close()
        if (cls.data/'postmaster.pid').exists():
            subprocess.run([str(cls.binary/'pg_ctl'),'-D',str(cls.data),'-m','immediate','-w','stop'],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        cls.temp.cleanup()

    def setUp(self):
        self.broker=Broker();self.addCleanup(self.broker.close)
        self.admin=psycopg.connect(host=str(self.root),port=55432,user='runtime_admin',dbname='postgres',autocommit=True)
        self.addCleanup(self.admin.close)
        self.admin.execute('TRUNCATE waycon_runtime.inbox,waycon_runtime.track_state,waycon_runtime.results,waycon_runtime.accepted')

    def state(self):
        connection=psycopg.connect(host=str(self.root),port=55432,user='runtime_app',dbname='postgres',autocommit=True)
        self.addCleanup(connection.close)
        state=PostgresState(connection,ORG,namespace=NS)
        state.check();return state

    def consumer(self,name='consumer',hook=lambda phase:None):
        consumer=SharedConsumer(self.broker.settings,'plate',name,self.state(),lambda event:None,
            client=self.broker.settings.client(),reclaim_ms=1,hook=hook)
        self.addCleanup(consumer.close);return consumer

    def count(self,table):
        if table not in ('inbox','results','track_state','accepted'):raise AssertionError('table')
        return self.admin.execute('SELECT count(*) FROM waycon_runtime.'+table).fetchone()[0]

    def test_crash_before_commit_rolls_back_and_reclaims_pending(self):
        self.broker.publish()
        def crash(phase):
            if phase=='before_state_commit':raise RuntimeError('simulated crash')
        with self.assertRaises(RuntimeError):self.consumer(hook=crash).step()
        self.assertEqual(self.count('inbox'),0)
        self.assertEqual(self.broker.client.xpending(self.broker.settings.stream,GROUPS[0])['pending'],1)
        time.sleep(.01)
        self.assertEqual(self.consumer(name='replacement').step(),1)
        self.assertEqual(self.count('inbox'),1)

    def test_commit_before_ack_retries_without_duplicate_state(self):
        self.broker.publish('track.sealed',3,dict(evidence=closed_evidence()),track=1)
        def crash(phase):
            if phase=='committed_before_ack':raise RuntimeError('simulated crash')
        with self.assertRaises(RuntimeError):self.consumer(hook=crash).step()
        self.assertEqual(self.count('inbox'),1)
        self.assertEqual(self.count('results'),1)
        self.assertEqual(self.broker.client.xpending(self.broker.settings.stream,GROUPS[0])['pending'],1)
        time.sleep(.01)
        self.consumer(name='replacement').step()
        self.assertEqual(self.count('inbox'),1)
        self.assertEqual(self.count('track_state'),1)
        self.assertEqual(self.count('results'),1)

    def test_both_cpu_domain_results_exist_before_eof(self):
        self.broker.publish('track.sealed',3,dict(evidence=closed_evidence()),track=1)
        self.consumer().step()
        attributes=SharedConsumer(self.broker.settings,'attributes','attributes',self.state(),lambda event:None,
            client=self.broker.settings.client(),reclaim_ms=1)
        self.addCleanup(attributes.close)
        attributes.step()
        self.assertEqual(self.count('results'),2)
        self.assertEqual(self.broker.client.xlen(self.broker.settings.stream),0)
        # No run.ended event has been published. This checks durable domain
        # results, not the separately gated PG16 analytical adapter transaction.

    def test_redis_restart_after_postgres_commit_preserves_pending_retry(self):
        self.broker.publish('track.sealed',3,dict(evidence=closed_evidence()),track=1)
        def crash(phase):
            if phase=='committed_before_ack':
                self.broker.stop(abrupt=True)
                raise RuntimeError('crashed before ACK')
        with self.assertRaises(RuntimeError):self.consumer(hook=crash).step()
        self.assertEqual(self.count('results'),1)
        self.broker.start()
        time.sleep(.01)
        self.consumer(name='replacement').step()
        self.assertEqual(self.count('results'),1)

    def test_postgresql_outage_keeps_events_pending(self):
        self.broker.publish();consumer=self.consumer()
        subprocess.run([str(self.binary/'pg_ctl'),'-D',str(self.data),'-m','immediate','-w','stop'],
            check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            with self.assertRaises(psycopg.Error):consumer.step()
            self.assertEqual(self.broker.client.xlen(self.broker.settings.stream),1)
            self.assertEqual(self.broker.client.xpending(self.broker.settings.stream,GROUPS[0])['pending'],1)
        finally:self.start_server()
        self.admin.close()
        self.admin=psycopg.connect(host=str(self.root),port=55432,user='runtime_admin',dbname='postgres',autocommit=True)
        self.addCleanup(self.admin.close)
        time.sleep(.01)
        self.consumer(name='replacement').step()
        self.assertEqual(self.count('inbox'),1)

    def test_prepared_projection_is_immutable_and_transactional(self):
        event=dict(run_id='run',camera_id='camera',track_id=1)
        state=self.state()
        self.assertEqual(state.accepted(event,b'accepted-projection'),b'accepted-projection')
        self.assertEqual(self.state().accepted(event),b'accepted-projection')
        with self.assertRaisesRegex(ValueError,'conflict'):self.state().accepted(event,b'changed')
        self.assertEqual(self.count('accepted'),1)

    def test_pg16_analytical_commit_before_ack_has_one_fact_after_retry(self):
        """Real production adapter; setup is confined to this private cluster."""
        if not 160000 <= self.admin.info.server_version < 170000:
            self.skipTest('Analytical delivery requires PostgreSQL 16, not the installed server version')
        from dataclasses import asdict, replace
        from vehicle.common.db1_adapter import DB1Adapter
        from vehicle.common.recognition_transport import RecognitionCodec
        from vehicle.common.redis_scalar.codec import unpack_life
        from vehicle.common.db1_rows.records import Resolutions, RunResolution, Dimension, MediaResolution
        from vehicle.common.shared_delivery import ProductionDelivery
        evidence=closed_evidence();context=unpack_life(evidence['life']).context
        camera=replace(context.camera,camera_key=41)
        detector=replace(context.resolution.detector,model_key=91)
        date_key=int(context.started_at.astimezone(__import__('zoneinfo').ZoneInfo(camera.timezone)).strftime('%Y%m%d'))
        run=RunResolution(context.org_id,context.run_id,51,camera,5,'vehicle',detector,'file',101,
            context.started_at,context.service_version,(date_key,),'isolated test authority',False)
        clip=MediaResolution(101,context.org_id,None,41,'run','camera',context.started_at,'clip',
            'isolated-test','input.mp4','video/mp4',0,None,None,'a'*64,None,None,None)
        resolutions=Resolutions(run=run,classes=(Dimension('unknown',11,True,'vehicle'),),
            colours=(),plate_categories=(),models=(),media=(clip,),manufacturers=())
        for name in ('01_shared.sql','02_vehicle.sql'):
            self.admin.execute((ROOT/'src/db1_contract'/name).read_text())
        self.admin.execute((ROOT/'src/tests/db1_integration/acceptance_proposal.sql').read_text())
        adapter=DB1Adapter(validation=RecognitionCodec(ORG,NS).validation)
        self.admin.execute('INSERT INTO db1_delivery.compatibility(metadata) VALUES (%s)',(adapter.compatibility,))
        self.admin.execute('GRANT USAGE ON SCHEMA public,db1_delivery TO runtime_app')
        self.admin.execute('GRANT SELECT ON ALL TABLES IN SCHEMA public,db1_delivery TO runtime_app')
        self.admin.execute('GRANT INSERT ON public.fact_vehicle,public.fact_vehicle_colour,public.fact_plate_read,public.fact_vehicle_make,db1_delivery.acceptance,db1_delivery.row_receipt TO runtime_app')
        self.admin.execute('GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO runtime_app')
        self.admin.execute('INSERT INTO public.dim_org VALUES (%s,%s)',(ORG,'isolated test'))
        self.admin.execute('INSERT INTO public.dim_camera(camera_key,camera_id,org_id,timezone,valid_from) OVERRIDING SYSTEM VALUE VALUES (41,%s,%s,%s,%s)',
            (camera.camera_id,ORG,camera.timezone,camera.valid_from))
        self.admin.execute("INSERT INTO public.dim_model(model_key,model_name,version,task) OVERRIDING SYSTEM VALUE VALUES (91,'detector',1,'detect')")
        self.admin.execute("INSERT INTO public.dim_class(class_key,name,class_group) OVERRIDING SYSTEM VALUE VALUES (11,'unknown','vehicle')")
        self.admin.execute("INSERT INTO public.media_object(media_key,org_id,camera_key,ts,kind,bucket,object_key,content_type,bytes,sha256) OVERRIDING SYSTEM VALUE VALUES (101,%s,41,%s,'clip','isolated-test','input.mp4','video/mp4',0,%s)",
            (ORG,context.started_at,'a'*64))
        self.admin.execute("INSERT INTO public.dim_run(run_key,run_id,org_id,lane_key,camera_key,model_key,source_kind,source_media_key,started_at,service_version) OVERRIDING SYSTEM VALUE VALUES (51,'run',%s,5,41,91,'file',101,%s,%s)",
            (ORG,context.started_at,context.service_version))
        registrations=self.broker.path/'registrations';registrations.mkdir()
        path=registrations/'run.json'
        path.write_text(json.dumps(asdict(resolutions),default=lambda item:item.isoformat() if isinstance(item,datetime) else str(item)))
        path.chmod(0o600)
        self.broker.publish('track.sealed',3,dict(evidence=evidence),track=1)
        def make(service,name,hook=lambda phase:None):
            state=self.state()
            consumer=SharedConsumer(self.broker.settings,service,name,state,
                ProductionDelivery(self.broker.settings,state,registrations),reclaim_ms=1,hook=hook)
            self.addCleanup(consumer.close);return consumer
        make('plate','plate').step()
        def crash(phase):
            if phase=='committed_before_ack':raise RuntimeError('crash after analytical commit')
        with self.assertRaisesRegex(RuntimeError,'analytical'):make('attributes','old',crash).step()
        self.assertEqual(self.admin.execute('SELECT count(*) FROM public.fact_vehicle').fetchone()[0],1)
        self.assertEqual(self.broker.client.xpending(self.broker.settings.stream,GROUPS[1])['pending'],1)
        self.broker.stop(abrupt=True);self.broker.start();time.sleep(.01)
        make('attributes','replacement').step()
        for table in ('public.fact_vehicle','db1_delivery.acceptance'):
            self.assertEqual(self.admin.execute('SELECT count(*) FROM '+table).fetchone()[0],1)
        self.assertEqual(self.broker.client.xlen(self.broker.settings.stream),0)


if __name__=='__main__':unittest.main()
