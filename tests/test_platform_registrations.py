"""Exact existing-record resolution and delivery retry boundaries; no servers."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID
import unittest

from vehicle.common.db1_context import CameraRegistration, ModelRegistration, ResolutionInfo, RunContext
from vehicle.common.frame_receipt import FrameReceiptClock, ClockPolicy
from vehicle.common.vehicle_observation import VehicleLifecycle, RunEnd
from vehicle.common.redis_scalar.codec import pack_life
from vehicle.common.recognition_transport import RecognitionCodec, ResolvedRecognitionCodec, aggregate
from vehicle.common.db1_consumer import NaturalConsumer
from vehicle.common.db1_adapter import TrustedTenant
from vehicle.common.platform_registrations import resolve, RegistrationUnavailable
from vehicle.common.shared_consumer import SharedConsumer
from vehicle.common.shared_delivery import ProductionDelivery

ORG='12345678-1234-4234-8234-123456789012'
NS='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb'


def fixture(source='file'):
    now=datetime(2026,12,4,23,30,tzinfo=timezone.utc)
    camera=CameraRegistration(UUID(ORG),'camera',None,'Africa/Tunis',now-timedelta(days=1),None)
    detector=ModelRegistration(None,'detector-sha256:verified',1,'detect')
    context=RunContext(UUID(ORG),camera,'run',source,now,'vehicle-recognition-v3',
        ResolutionInfo(None,None,'vehicle',detector,None,'original inference',False),'development')
    clock=FrameReceiptClock(context,utc_clock=lambda:now,monotonic_clock=lambda:1,policy=ClockPolicy())
    lifecycle=VehicleLifecycle(context,clock);lifecycle.observe(1,clock.capture(0,media_pts=0))
    life=lifecycle.end(RunEnd.END_OF_INPUT)[0]
    evidence=dict(life=pack_life(life),attributes=dict(manufacturer='unknown',color='unknown',
        recognition_status='disabled',recognition_evidence=[]),plates=[],models={},attributes_enabled=False)
    bundle=aggregate(evidence,RecognitionCodec(ORG,NS))
    run=dict(run_key=51,org_id=UUID(ORG),run_id='run',lane_key=5,source_kind='file' if source=='file' else 'stream',
        source_media_key=101 if source=='file' else None,started_at=now,service_version=context.service_version,
        camera_key=41,camera_id='camera',timezone=camera.timezone,valid_from=camera.valid_from,valid_to=None,
        lane_name='vehicle',lane_service='vehicle_service',model_key=91,model_name=detector.model_name,version=1,task='detect')
    tables=dict(dim_run=[run],dim_date=[dict(date_key=20261205)],
        dim_class=[dict(key=11,name='unknown',class_group='vehicle')],
        dim_model=[dict(model_key=92)],dim_colour=[dict(key=21,name='white')],
        dim_manufacturer=[dict(key=31,name='Peugeot')],dim_plate_category=[dict(key=32,name='normal')],
        media_object=[dict(media_key=101,org_id=UUID(ORG),run_key=None,camera_key=41,ts=now,kind='clip',
            bucket='registered-inputs',object_key='input.mp4',content_type='video/mp4',bytes=10,
            width=1920,height=1080,sha256='a'*64)])
    connection=MagicMock();cursor=connection.cursor.return_value.__enter__.return_value
    queries=[]
    def execute(query,parameters=None):
        queries.append((query,parameters))
        if query.startswith('SELECT set_config') or query.startswith('SET '):
            cursor.fetchall.return_value=[];return
        table=next(name for name in tables if f'FROM public.{name}' in query)
        cursor.fetchall.return_value=tables[table]
    cursor.execute.side_effect=execute
    return evidence,bundle,connection,tables,queries


class PlatformRegistrationTests(unittest.TestCase):
    def test_file_run_uses_existing_keys_and_prepares_original_adapter_payload(self):
        evidence,bundle,connection,tables,queries=fixture()
        result=resolve(connection,evidence,bundle,org_id=ORG)
        self.assertEqual((result.run.run_key,result.run.camera.camera_key,result.run.detector.model_key),(51,41,91))
        self.assertEqual(result.run.date_keys,(20261205,))  # Camera-local date, not UTC date.
        self.assertEqual(result.media[0].sha256,'a'*64)
        self.assertFalse(result.run.synthetic)
        codec=ResolvedRecognitionCodec(ORG,NS,evidence=evidence,bundle=bundle)
        natural=NaturalConsumer(codec=codec,tenant=TrustedTenant(UUID(ORG),'existing registrations'),
            trusted_run='run',trusted_camera='camera',resolutions=result,connection_factory=lambda:connection,
            environment='production')
        entry=natural.prepare(codec.make('db1.delivery.v1',evidence))
        self.assertEqual(entry.construction.ready_rows[0].sql.value()['run_key'],51)
        self.assertTrue(all(query.startswith(('SELECT ','SET ')) for query,_ in queries))
        self.assertIn('READ ONLY',queries[0][0])
        self.assertIn((UUID(ORG),'run','camera'),[parameters for _,parameters in queries])

    def test_rtsp_run_requires_no_source_clip(self):
        evidence,bundle,connection,tables,queries=fixture('rtsp')
        tables['media_object']=[]
        result=resolve(connection,evidence,bundle,org_id=ORG)
        self.assertEqual(result.run.source_kind,'stream')
        self.assertEqual(result.media,())
        self.assertFalse(any('FROM public.media_object' in query for query,_ in queries))

    def test_missing_or_ambiguous_entries_fail_without_creating_records(self):
        for table,code in (('dim_run','registered_run_missing_or_ambiguous'),
                           ('dim_date','registered_calendar_date_missing'),
                           ('dim_class','registered_classes_entry_missing_or_ambiguous'),
                           ('media_object','registered_source_clip_missing_or_mismatched')):
            for duplicate in (False,True) if table!='dim_date' else (False,):
                with self.subTest(table=table,duplicate=duplicate):
                    evidence,bundle,connection,tables,queries=fixture()
                    tables[table]=tables[table]*2 if duplicate else []
                    with self.assertRaises(RegistrationUnavailable) as error:
                        resolve(connection,evidence,bundle,org_id=ORG)
                    self.assertEqual(error.exception.code,code)
                    self.assertTrue(all(query.startswith(('SELECT ','SET ')) for query,_ in queries))

    def test_run_context_and_tenant_are_never_inferred_from_latest_registration(self):
        for change in ('tenant','started_at','camera','model'):
            with self.subTest(change=change):
                evidence,bundle,connection,tables,queries=fixture()
                if change=='started_at':tables['dim_run'][0]['started_at']+=timedelta(seconds=1)
                if change=='camera':tables['dim_run'][0]['camera_id']='another-camera'
                if change=='model':tables['dim_run'][0]['model_name']='another-model'
                with self.assertRaises(ValueError):
                    resolve(connection,evidence,bundle,org_id=str(UUID(int=2)) if change=='tenant' else ORG)
                if change=='tenant':self.assertEqual(queries,[])

    def test_model_and_dimension_resolution_is_exact_and_deduplicated(self):
        evidence,bundle,connection,tables,queries=fixture()
        model=dict(model_name='attributes-sha256:verified',version=1,task='vlm')
        bundle['facts'] += [dict(row_kind='fact_vehicle_colour',delivery=dict(model=model,colour='white')),
            dict(row_kind='fact_vehicle_make',delivery=dict(model=model,manufacturer='Peugeot'))]
        result=resolve(connection,evidence,bundle,org_id=ORG)
        self.assertEqual(len(result.models),1)
        self.assertEqual(result.models[0].key,92)
        self.assertEqual(result.colours[0].name,'white')
        self.assertEqual(result.manufacturers[0].name,'Peugeot')
        self.assertEqual(sum('FROM public.dim_model' in query for query,_ in queries),1)
        self.assertIn(('attributes-sha256:verified',1,'vlm'),[parameters for _,parameters in queries])
        tables['dim_model']=[]
        with self.assertRaisesRegex(RegistrationUnavailable,'registered_recognition_model_missing'):
            resolve(connection,evidence,bundle,org_id=ORG)

    def test_failed_registration_keeps_seal_unacknowledged(self):
        evidence,bundle,connection,tables,queries=fixture()
        tables['dim_run']=[]
        settings=SimpleNamespace(org_id=ORG,namespace=NS,artifact_root=__import__('pathlib').Path('/tmp'))
        state=SimpleNamespace(connection=connection,allow_development_intern=False,
            decision=lambda service,event:(evidence,dict(bundle=bundle,attributes=evidence['attributes'])),run_source=lambda event:None)
        delivery=ProductionDelivery(settings,state,service='attributes')
        consumer=SharedConsumer.__new__(SharedConsumer)
        from vehicle.common.runtime_metrics import RuntimeMetrics
        event=dict(event_id='test-event',kind='track.sealed',run_id='run',camera_id='camera',track_id=1)
        consumer.metrics=RuntimeMetrics();consumer.last_event_id=consumer.last_entry_id=None
        consumer.read=lambda:[(b'1-0',{b'json':b'fake-envelope'})]
        consumer.state=SimpleNamespace(transaction=MagicMock(),apply=MagicMock())
        consumer.hook=lambda phase:None;consumer.deliver=delivery;consumer.settings=settings;consumer.service='plate'
        with patch('vehicle.common.shared_consumer.decode_event',return_value=event), \
             patch('vehicle.common.shared_consumer.acknowledge') as ack, \
             patch.object(delivery.registrar,'settled',side_effect=RegistrationUnavailable('registered_camera_missing_or_mismatched')):
            with self.assertRaises(RegistrationUnavailable):consumer.step()
            ack.assert_not_called()

    def test_plate_category_uses_existing_composite_model_registration(self):
        evidence,bundle,connection,tables,queries=fixture()
        model=dict(model_name='plate-recognition-sha256:verified',version=1,task='ocr')
        bundle['facts'].append(dict(row_kind='fact_plate_read',
            delivery=dict(selected_attempt=dict(model=model,plate_category='normal'))))
        result=resolve(connection,evidence,bundle,org_id=ORG)
        self.assertEqual(result.models[0].identity.policy(),model)
        self.assertEqual(result.plate_categories[0].name,'normal')
        self.assertIn(('plate-recognition-sha256:verified',1,'ocr'),[parameters for _,parameters in queries])


if __name__=='__main__':unittest.main()
