"""Automatic registration: generated files, retries, conflicts and real media bytes."""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_platform_registrations import fixture, ORG, NS
from vehicle.common.redis_scalar.codec import unpack_life
from vehicle.common.shared_transport import SharedSettings
from vehicle.common.runtime_registration import AutomaticRegistrations, stage_source
from vehicle.common.platform_registrations import RegistrationUnavailable, load


class Database:
    """Contract-shaped SQL double; real PostgreSQL is covered separately."""
    def __init__(self, original, tables):
        self.original,self.tables=original,tables
        self.models={};self.runs={};self.media={};self.rows=[];self.statements=[]

    @contextmanager
    def transaction(self):
        previous=deepcopy((self.models,self.runs,self.media))
        try:yield
        except Exception:
            self.models,self.runs,self.media=previous
            raise

    @contextmanager
    def cursor(self, **kwargs):yield self

    def fetchall(self):return deepcopy(self.rows)

    def execute(self, query, parameters=None):
        self.statements.append(query);self.rows=[]
        if query.startswith('SET ') or 'SELECT set_config' in query or 'pg_advisory_xact_lock' in query:return
        if 'INSERT INTO public.dim_model' in query:
            name,version,task,*group=parameters
            self.models.setdefault((name,version),dict(model_key=100+len(self.models),task=task,
                **(dict(models_id=group[0]) if group else {})))
        elif 'INSERT INTO public.media_object' in query:
            item=dict(zip(('org_id','camera_key','ts','kind','bucket','object_key','content_type','bytes','width','height','sha256'),parameters))
            self.media.setdefault((item['bucket'],item['object_key']),dict(item,media_key=101+len(self.media),run_key=None))
        elif 'INSERT INTO public.dim_run' in query:
            columns=query.split('(',1)[1].split(')',1)[0].split(',')
            item=dict(zip(columns,parameters))
            self.runs.setdefault(item['run_id'],dict(item,run_key=51+len(self.runs)))
        elif 'FROM public.run_models' in query:self.rows=[dict(models_id=parameters[0])]
        elif 'FROM public.dim_camera' in query:self.rows=[dict(camera_key=41)]
        elif 'FROM public.dim_lane' in query:self.rows=[dict(lane_key=5)]
        elif 'FROM public.dim_model' in query:
            item=self.models.get(tuple(parameters[:2]))
            if item and (len(parameters)<3 or item['task']==parameters[2]):self.rows=[item]
        elif 'FROM public.dim_run r' in query:
            item=self.runs.get(parameters[1])
            if item and item['org_id']==parameters[0] and parameters[2]==self.original.camera.camera_id:
                detector_key=item.get('detector_model_key',item['model_key'])
                name,version=next(key for key,value in self.models.items() if value['model_key']==detector_key)
                self.rows=[dict(item,camera_id=self.original.camera.camera_id,camera_key=41,
                    timezone=self.original.camera.timezone,valid_from=self.original.camera.valid_from,valid_to=self.original.camera.valid_to,
                    lane_name='vehicle',lane_service='vehicle_service',model_key=detector_key,model_name=name,version=version,task=self.models[name,version]['task'])]
        elif 'FROM public.dim_run WHERE' in query:
            item=self.runs.get(parameters[1])
            if item and item['org_id']==parameters[0]:self.rows=[{key:value for key,value in item.items() if key not in ('run_id','run_key')}]
        elif 'FROM public.media_object WHERE bucket' in query:
            item=self.media.get(tuple(parameters))
            if item:self.rows=[{key:value for key,value in item.items() if key!='ts'}]
        elif 'FROM public.media_object' in query:
            self.rows=[item for item in self.media.values() if item['media_key']==parameters[0] and item['org_id']==parameters[1] and item['camera_key']==parameters[2]]
        else:
            table=next(name for name in self.tables if f'FROM public.{name}' in query)
            self.rows=self.tables[table]


class AutomaticRegistrationTests(unittest.TestCase):
    def test_shared_run_keeps_original_id_and_separate_detector_and_group_fields(self):
        with tempfile.TemporaryDirectory() as root:
            registrar,db,event,evidence,bundle=self.setup_run(root)
            registrar=AutomaticRegistrations(registrar.settings,shared_parent=True)
            result=registrar.started(db,event)
            self.assertEqual(list(db.runs),['run'])
            self.assertIsNone(db.runs['run']['model_key'])
            self.assertEqual(db.runs['run']['detector_model_key'],result.run.detector.model_key)
            self.assertEqual(db.models[next(iter(db.models))]['models_id'],2)
            model=dict(model_name='plate',version=1,task='ocr')
            key=registrar._model(db,model,group=1)
            self.assertEqual(db.models['plate',1],dict(model_key=key,task='ocr',models_id=1))
            with self.assertRaisesRegex(RegistrationUnavailable,'registered_model_identity_conflict'):
                registrar._model(db,model,group=2)

    def setup_run(self, root, source='file'):
        evidence,bundle,_,tables,_=fixture(source)
        original=unpack_life(evidence['life']).context
        settings=SharedSettings('redis://unused',ORG,NS,Path(root))
        media=None
        if source=='file':
            path=Path(root)/'input.mp4';path.write_bytes(b'actual source bytes')
            digest=sha256(path.read_bytes()).hexdigest()
            media=stage_source(settings,path,digest,original.camera.camera_id,dict(width=1920,height=1080))
        body=dict(source_kind='mp4' if source=='file' else 'rtsp',source_sha256=media['sha256'] if media else None,
            source_media=media,detector=dict(model_name=original.resolution.detector.model_name,version=1,task='detect'),
            context=dict(started_at=original.started_at.isoformat(),camera_timezone=original.camera.timezone,
                camera_valid_from=original.camera.valid_from.isoformat(),camera_valid_to=None,service_version=original.service_version))
        event=dict(org_id=ORG,run_id='run',camera_id='camera',body=body)
        return AutomaticRegistrations(settings),Database(original,tables),event,evidence,bundle

    def test_creates_run_source_and_private_json_then_reuses_them(self):
        with tempfile.TemporaryDirectory() as root:
            registrar,db,event,evidence,bundle=self.setup_run(root)
            initial=registrar.started(db,event)
            settled=registrar.settled(db,evidence,bundle,event['body'])
            registrar.started(db,event);registrar.settled(db,evidence,bundle,event['body'])
            self.assertEqual((len(db.models),len(db.runs),len(db.media)),(1,1,1))
            path=Path(root)/'runtime/registrations/run.json'
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            self.assertEqual(load(path.parent,'run'),settled)
            self.assertEqual(initial.run.run_key,settled.run.run_key)
            self.assertEqual(settled.media[0].sha256,event['body']['source_media']['sha256'])
            self.assertEqual(len(list((Path(root)/'media-objects').rglob('*.video'))),1)
            self.assertFalse(any('CREATE ' in query or 'ALTER ' in query for query in db.statements))

    def test_rtsp_registers_without_copying_source_or_creating_media(self):
        with tempfile.TemporaryDirectory() as root:
            registrar,db,event,evidence,bundle=self.setup_run(root,'rtsp')
            result=registrar.started(db,event)
            self.assertEqual(result.run.source_kind,'stream')
            self.assertIsNone(result.run.source_media_key)
            self.assertEqual(db.media,{})
            self.assertFalse((Path(root)/'media-objects').exists())

    def test_late_models_merge_into_same_file_without_losing_previous_mapping(self):
        with tempfile.TemporaryDirectory() as root:
            registrar,db,event,evidence,bundle=self.setup_run(root)
            registrar.started(db,event)
            for name in ('model-A','model-B'):
                current=deepcopy(bundle)
                current['facts'].append(dict(row_kind='fact_vehicle_colour',delivery=dict(
                    model=dict(model_name=name,version=1,task='vlm'),colour='white')))
                result=registrar.settled(db,evidence,current,event['body'])
            self.assertEqual({model.identity.model_name for model in result.models},{'model-A','model-B'})
            self.assertEqual(len(db.runs),1)

    def test_concurrent_service_writers_keep_both_model_mappings(self):
        from concurrent.futures import ThreadPoolExecutor
        with tempfile.TemporaryDirectory() as root:
            registrar,db,event,evidence,bundle=self.setup_run(root)
            registrar.started(db,event)
            def register(name):
                current=deepcopy(bundle)
                current['facts'].append(dict(row_kind='fact_vehicle_colour',delivery=dict(
                    model=dict(model_name=name,version=1,task='vlm'),colour='white')))
                AutomaticRegistrations(registrar.settings).settled(db,evidence,current,event['body'])
            with ThreadPoolExecutor(max_workers=2) as executor:
                list(executor.map(register,('concurrent-A','concurrent-B')))
            result=load(registrar.directory,'run')
            self.assertEqual({model.identity.model_name for model in result.models},{'concurrent-A','concurrent-B'})

    def test_database_commit_survives_file_write_failure_and_retry_is_idempotent(self):
        with tempfile.TemporaryDirectory() as root:
            registrar,db,event,evidence,bundle=self.setup_run(root)
            with patch('vehicle.common.runtime_registration.durable_bytes',side_effect=OSError('disk unavailable')):
                with self.assertRaises(OSError):registrar.started(db,event)
            self.assertEqual(len(db.runs),1)
            self.assertFalse((registrar.directory/'run.json').exists())
            result=registrar.started(db,event)
            self.assertEqual(result.run.run_key,51)
            self.assertEqual((len(db.runs),len(db.media)),(1,1))

    def test_conflicting_existing_model_or_run_is_never_overwritten(self):
        for conflict in ('model','run'):
            with self.subTest(conflict=conflict),tempfile.TemporaryDirectory() as root:
                registrar,db,event,evidence,bundle=self.setup_run(root)
                registrar.started(db,event)
                if conflict=='model':db.models[next(iter(db.models))]['task']='ocr'
                else:db.runs['run']['service_version']='another-version'
                previous=deepcopy((db.models,db.runs,db.media))
                with self.assertRaises(RegistrationUnavailable):registrar.started(db,event)
                self.assertEqual((db.models,db.runs,db.media),previous)

    def test_corrupted_retained_source_is_rejected_before_registration(self):
        with tempfile.TemporaryDirectory() as root:
            registrar,db,event,evidence,bundle=self.setup_run(root)
            from urllib.parse import urlsplit,unquote
            path=Path(unquote(urlsplit(event['body']['source_media']['uri']).path))
            path.write_bytes(b'corrupt source')
            with self.assertRaises(RegistrationUnavailable):registrar.started(db,event)
            self.assertEqual(db.runs,{})
            self.assertEqual(db.models,{})


if __name__=='__main__':unittest.main()
