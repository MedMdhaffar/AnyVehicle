"""Independent delivery, original event contracts and shared-parent recovery."""
from copy import deepcopy
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import MagicMock,patch
from concurrent.futures import ThreadPoolExecutor

from vehicle.common.shared_delivery import ProductionDelivery,service_bundle
from vehicle.common.shared_rules import project
from vehicle.common.recognition_transport import RecognitionCodec,ResolvedRecognitionCodec
from vehicle.common.shared_transport import SharedSettings,encode_event,decode_event,GROUPS
from vehicle.common.shared_consumer import SharedConsumer
from vehicle.common.shared_postgres import PostgresState
from vehicle.common.db1_consumer import NaturalConsumer
from vehicle.common.db1_adapter import TrustedTenant
from vehicle.common.redis_scalar.codec import unpack_life,pack_receipt
from vehicle.common.platform_registrations import resolve
from test_shared_recovery import closed_evidence,Broker,ORG,NS,ROOT
import test_shared_recovery as recovery
from test_shared_runtime import plate_result
from test_platform_registrations import fixture


def inference(root,settings):
    evidence=closed_evidence()
    life=unpack_life(evidence['life']);receipt=pack_receipt(life.first_receipt)
    result,configuration=plate_result(str(root),raw_visual=True)
    raw=result.model_dump(mode='json')
    raw['evidence']['engine_operations']=[dict(kind='registration_ocr',outcome='succeeded',model_call=True,
        model=dict(model_name='ocr',version=1,task='ocr'))]
    raw['evidence']['cache_history']=[deepcopy(raw)]
    evidence.update(attributes_enabled=True,attributes=dict(recognition_evidence=[dict(frame_index=0,receipt=receipt,
        result=dict(raw_output='{"manufacturer":"peugeot","vehicle_type":"sedan","color":"white"}'))]),
        plates=[dict(ordinal=1,plate_track_id=1,receipt=receipt,result=raw,selected=False,crop_quality=100)])
    evidence['models'].update(attributes=dict(model_name='vlm',version=1,task='vlm'),
        inference_policy={k:v for k,v in vars(configuration).items() if isinstance(v,(str,int,float,bool,type(None)))})
    raw=encode_event(settings,run_id='run',camera_id='camera',track_id=1,kind='track.sealed',sequence=3,body=dict(evidence=evidence))
    return decode_event(raw,settings)['body']['evidence']


class IndependentDeliveryTests(unittest.TestCase):
    def test_both_services_prepare_separately_without_peer_decisions(self):
        with tempfile.TemporaryDirectory() as directory,patch.dict(os.environ,WAYCON_ARTIFACT_ROOT=directory):
            settings=SharedSettings('redis://unused',ORG,NS,Path(directory))
            evidence=inference(Path(directory),settings)
            codec=RecognitionCodec(ORG,NS)
            for service in ('plate','attributes'):
                decision=project(service,evidence,namespace=NS)
                bundle=service_bundle(service,evidence,decision,codec)
                kinds={row['row_kind'] for row in bundle['facts']}
                self.assertIn('fact_vehicle',kinds)
                self.assertEqual(kinds,{'fact_vehicle','fact_plate_read'} if service=='plate' else
                    {'fact_vehicle','fact_vehicle_colour','fact_vehicle_make'})
                self.assertEqual(len(bundle['omissions']),len({x['domain'] for x in bundle['omissions']}))
                self.assertEqual(bundle['facts'][0]['delivery']['track_id'],1)
                self.assertEqual(bundle['facts'][0]['delivery']['run_id'],'run')

    def test_each_domain_passes_real_adapter_preparation_without_the_other(self):
        with tempfile.TemporaryDirectory() as directory,patch.dict(os.environ,WAYCON_ARTIFACT_ROOT=directory):
            settings=SharedSettings('redis://unused',ORG,NS,Path(directory))
            original=inference(Path(directory),settings)
            for service in ('plate','attributes'):
                evidence,_,connection,tables,_=fixture()
                source=deepcopy(original);source['life']=evidence['life']
                receipt=pack_receipt(unpack_life(evidence['life']).first_receipt)
                for attempt in (*source['plates'],*source['attributes']['recognition_evidence']):
                    attempt['receipt']=receipt
                wire_source=deepcopy(source)
                decision=project(service,source,namespace=NS)
                field='plates' if service=='plate' else 'attributes'
                source[field]=decision[field]
                if service=='plate':
                    source['attributes']=dict(manufacturer='unknown',color='unknown',recognition_status='disabled',recognition_evidence=[])
                    source['attributes_enabled']=False
                else:source['plates']=[]
                codec=RecognitionCodec(ORG,NS)
                bundle=service_bundle(service,source,decision,codec)
                if service=='attributes':tables['dim_class']=[dict(key=12,name='sedan',class_group='vehicle')]
                else:tables['dim_plate_category']=[dict(key=32,name='private')]
                resolutions=resolve(connection,source,bundle,org_id=ORG)
                from vehicle.common.shared_db1_adapter import SharedDB1Adapter
                bound=ResolvedRecognitionCodec(ORG,NS,evidence=source,bundle=bundle)
                tenant=TrustedTenant(resolutions.run.org_id,'isolated registrations')
                consumer=NaturalConsumer(codec=bound,tenant=tenant,trusted_run='run',trusted_camera='camera',
                    resolutions=resolutions,connection_factory=lambda:connection,environment='production',
                    adapter=SharedDB1Adapter(service=service,validation=bound.validation))
                entry=consumer.prepare(bound.make('db1.delivery.v1',source))
                self.assertEqual(len(entry.construction.ready_rows),2 if service=='plate' else 3)
                state=MagicMock();state.allow_development_intern=False
                state.decision.return_value=(wire_source,decision)
                delivery=ProductionDelivery(settings,state,service=service)
                with patch.object(delivery.registrar,'settled',return_value=resolutions),patch.object(delivery.adapter,'deliver') as commit:
                    delivery(dict(kind='track.sealed',run_id='run',camera_id='camera',track_id=1))
                committed=commit.call_args.args[1]
                self.assertEqual(len(committed.construction.ready_rows),len(entry.construction.ready_rows))
                from hashlib import sha256
                from contracts.db1.reference import canonical_json_bytes
                metadata=committed.construction.facts[0].metadata.value()
                self.assertEqual(metadata['inference_source_sha256'],sha256(canonical_json_bytes(wire_source)).hexdigest())
                self.assertEqual(metadata['service'],service)
                state.joined.assert_not_called()

    def test_existing_pending_source_can_prepare_using_only_its_domain(self):
        evidence,bundle,connection,tables,_=fixture()
        resolutions=resolve(connection,evidence,bundle,org_id=ORG)
        state=MagicMock();state.allow_development_intern=False
        state.decision.return_value=(evidence,dict(attributes=evidence['attributes'],bundle=bundle))
        settings=SharedSettings('redis://unused',ORG,NS,Path('/tmp'))
        delivery=ProductionDelivery(settings,state,service='attributes')
        with patch.object(delivery.registrar,'settled',return_value=resolutions),patch.object(delivery.adapter,'deliver') as commit:
            delivery(dict(kind='track.sealed',run_id='run',camera_id='camera',track_id=1))
        state.joined.assert_not_called();state.accepted.assert_not_called()
        commit.assert_called_once()


class SharedParentPostgresTests(unittest.TestCase):
    # All infrastructure is created in a temporary private cluster, never DSN env.
    start_server=classmethod(recovery.PostgresRecoveryTests.start_server.__func__)
    cleanup=classmethod(recovery.PostgresRecoveryTests.cleanup.__func__)

    @classmethod
    def setUpClass(cls):
        recovery.PostgresRecoveryTests.setUpClass.__func__(cls)
        for name in ('01_shared.sql','02_vehicle.sql'):
            cls.admin.execute((ROOT/'src/db1_contract'/name).read_text())
        cls.admin.execute((ROOT/'src/tests/db1_integration/acceptance_proposal.sql').read_text())
        cls.admin.execute((ROOT/'tests/fixtures/platform_service_groups.sql').read_text())
        cls.admin.execute((ROOT/'src/contracts/shared_parent_delivery_v1.sql').read_text())
        codec=RecognitionCodec(ORG,NS)
        from vehicle.common.db1_adapter import DB1Adapter
        cls.admin.execute('INSERT INTO db1_delivery.compatibility(metadata) VALUES(%s)',(DB1Adapter(validation=codec.validation).compatibility,))
        cls.admin.execute('GRANT USAGE ON SCHEMA public,db1_delivery TO runtime_app')
        cls.admin.execute('GRANT SELECT,INSERT,UPDATE ON ALL TABLES IN SCHEMA public,waycon_runtime TO runtime_app')
        cls.admin.execute('GRANT SELECT ON ALL TABLES IN SCHEMA db1_delivery TO runtime_app')
        cls.admin.execute('GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO runtime_app')

    def setUp(self):
        if not 160000<=self.admin.info.server_version<170000:
            self.skipTest('Full production adapter requires PG16; migration fixture can run on the installed version')
        self.admin.execute('TRUNCATE public.dim_org,public.dim_camera,public.dim_model,public.dim_run,public.media_object,public.fact_vehicle,public.dim_class,public.dim_colour,public.dim_manufacturer,public.dim_plate_category,waycon_runtime.inbox,waycon_runtime.track_state,waycon_runtime.results,waycon_runtime.accepted,waycon_runtime.service_acceptance CASCADE')
        self.broker=Broker();self.addCleanup(self.broker.close)
        self.settings=self.broker.settings
        self.environment=patch.dict(os.environ,WAYCON_ARTIFACT_ROOT=str(self.broker.path));self.environment.start();self.addCleanup(self.environment.stop)
        self.evidence=inference(self.broker.path,self.settings)
        life=unpack_life(self.evidence['life']);context=life.context
        self.admin.execute('INSERT INTO public.dim_org VALUES(%s,%s)',(ORG,'isolated'))
        self.admin.execute('INSERT INTO public.dim_camera(camera_id,org_id,timezone,valid_from) VALUES(%s,%s,%s,%s)',
            ('camera',ORG,context.camera.timezone,context.camera.valid_from))
        for name in ('unknown','sedan'):
            self.admin.execute("INSERT INTO public.dim_class(name,class_group) VALUES(%s,'vehicle')",(name,))
        self.admin.execute("INSERT INTO public.dim_colour(name) VALUES('white')")
        self.admin.execute("INSERT INTO public.dim_manufacturer(name) VALUES('Peugeot')")
        self.admin.execute("INSERT INTO public.dim_plate_category(name) VALUES('private')")
        from vehicle.common.runtime_registration import stage_source
        from hashlib import sha256
        source=self.broker.path/'input.mp4';source.write_bytes(b'isolated video')
        self.source_media=stage_source(self.settings,source,sha256(source.read_bytes()).hexdigest(),'camera',dict(width=128,height=32))
        self.start=dict(kind='run.started',org_id=ORG,run_id='run',camera_id='camera',body=dict(source_kind='mp4',
            source_sha256=self.source_media['sha256'],source_media=self.source_media,
            detector=dict(model_name='detector',version=1,task='detect'),context=dict(started_at=context.started_at.isoformat(),
            camera_timezone=context.camera.timezone,camera_valid_from=context.camera.valid_from.isoformat(),camera_valid_to=None,
            service_version=context.service_version)))
        self.broker.publish('run.started',1,self.start['body'])

    def consumer(self,service,hook=lambda phase:None,name=None):
        import psycopg
        conn=psycopg.connect(host=str(self.root),port=55432,user='runtime_app',dbname='postgres',autocommit=True)
        self.addCleanup(conn.close)
        state=PostgresState(conn,ORG,namespace=NS);state.check_delivery_tables()
        consumer=SharedConsumer(self.settings,service,name or service,state,
            ProductionDelivery(self.settings,state,service=service),reclaim_ms=1,hook=hook)
        self.addCleanup(consumer.close);return consumer

    def assert_shared(self,receipts=2):
        self.assertEqual(self.admin.execute('SELECT run_id FROM public.dim_run').fetchall(),[('run',)])
        self.assertEqual(self.admin.execute('SELECT count(*) FROM public.fact_vehicle').fetchone()[0],1)
        self.assertEqual(self.admin.execute('SELECT count(*) FROM waycon_runtime.service_acceptance').fetchone()[0],receipts)
        rows=self.admin.execute('''SELECT v.vehicle_id,p.run_key,c.run_key,m.run_key,v.run_key
            FROM public.fact_vehicle v JOIN public.fact_plate_read p USING(run_key,track_id,org_id,camera_key)
            JOIN public.fact_vehicle_colour c USING(run_key,track_id,org_id,camera_key)
            JOIN public.fact_vehicle_make m USING(run_key,track_id,org_id,camera_key)''').fetchall()
        if receipts==2:
            self.assertEqual(len(rows),1);self.assertEqual(len(set(rows[0][1:])),1)

    def test_arrival_orders_and_offline_peer_before_eof(self):
        for first in ('plate','attributes'):
            # Each order uses a fresh isolated fixture.
            if first=='attributes':self.tearDown();self.doCleanups();self.setUp()
            a=self.consumer(first);b=self.consumer('attributes' if first=='plate' else 'plate')
            a.step();b.step()
            self.broker.publish('track.sealed',3,dict(evidence=self.evidence),track=1)
            a.step();self.assert_shared(receipts=1)
            self.assertGreater(self.broker.client.xlen(self.settings.stream),0)
            b.step();self.assert_shared()
            self.assertEqual(self.broker.client.xlen(self.settings.stream),0)

    def test_concurrent_parent_creation(self):
        a=self.consumer('plate');b=self.consumer('attributes')
        with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda consumer:consumer.step(),(a,b)))
        self.broker.publish('track.sealed',3,dict(evidence=self.evidence),track=1)
        with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(lambda consumer:consumer.step(),(a,b)))
        self.assert_shared()

    def test_crash_before_fact_commit_rolls_back_and_after_commit_retries(self):
        a=self.consumer('plate');b=self.consumer('attributes');a.step();b.step()
        self.broker.publish('track.sealed',3,dict(evidence=self.evidence),track=1)
        original=a.deliver.adapter._apply
        def crash(cursor,entry,payload):
            original(cursor,entry,payload);raise RuntimeError('before commit')
        with patch.object(a.deliver.adapter,'_apply',side_effect=crash):
            with self.assertRaises(RuntimeError):a.step()
        self.assertEqual(self.admin.execute('SELECT count(*) FROM public.fact_vehicle').fetchone()[0],0)
        self.assertEqual(self.broker.client.xpending(self.settings.stream,GROUPS[0])['pending'],1)
        a.step()
        def crash_after(phase):
            if phase=='committed_before_ack':raise RuntimeError('after commit')
        b.hook=crash_after
        with self.assertRaises(RuntimeError):b.step()
        self.assert_shared()
        self.assertEqual(self.broker.client.xpending(self.settings.stream,GROUPS[1])['pending'],1)
        b.hook=lambda phase:None;b.step();self.assert_shared()
        self.assertEqual(self.broker.client.xlen(self.settings.stream),0)


if __name__=='__main__':unittest.main()
