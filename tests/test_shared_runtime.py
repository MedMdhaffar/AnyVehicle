"""No models: contract, CPU policy replay, lifecycle and required-crop checks."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

import numpy as np

from vehicle.common.shared_transport import SharedSettings, encode_event, decode_event
from vehicle.common.inference_transcript import InferenceTranscript, replay_plate
from vehicle.common.runtime_crops import RequiredCropStore, RuntimePlateStore

ORG='12345678-1234-4234-8234-123456789012'
NAMESPACE='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb'


def category(category='tunis'):
    from vehicle.recognition.plate.license_plate_plugin.parser import parse_nt_evidence
    text={'tunis':'تونس','shorta':'شرطة','idara':'ادارة','nt':'ن ت'}.get(category,'')
    parsed=parse_nt_evidence(text)
    visual=None if category=='nt' else category
    return dict(visual=dict(visual_category=visual,nearest_reference_id='ref',nearest_similarity=.95,
        predicted_category_margin=.2),ocr=dict(raw_text=text,inference_status='completed',
        nt_evidence=parsed['decision'],conflicting_categories=parsed['conflicting_categories']),
        decision=dict(final_category=category,visual_category=visual,source='ocr_nt_evidence' if category=='nt' else 'visual_r2',
        conflict_flag=parsed['decision']=='conflicting',ocr_failure_flag=False),
        timing=dict(visual_feature_and_match_seconds=.01,ocr_recognition_seconds=.01))


def plate_result(directory, *, marker=True, fail_ocr=False, category_name='tunis', legacy=False, raw_visual=False):
    from vehicle.recognition.config import plate_config
    from vehicle.recognition.plate.plate_detector import PlateCrop
    from vehicle.recognition.plate.ocr import OCRResult
    from vehicle.recognition.plate.marker_localizer import MarkerLocalization
    from vehicle.recognition.plate.prototype_pipeline import PrototypePlatePipeline
    class Reader:
        def __init__(self): self.count=0
        def read_result(self,pixels):
            self.count+=1
            if fail_ocr: raise RuntimeError('fixture OCR failure')
            text = ('123','4567')[min(self.count-1,1)]
            return OCRResult(text,text,.98,.981)
    class Marker:
        def locate(self,pixels,**kwargs):
            return MarkerLocalization(marker,.99 if marker else 0,(40,0,60,32) if marker else None,50 if marker else None)
    class Classifier:
        def classify_bgr(self,pixels):return category(category_name)
    reader,localizer,classifier = Reader(),Marker(),Classifier()
    if raw_visual:
        from hashlib import sha256
        from vehicle.recognition.plate.license_plate_plugin.utils import canonical_sha256
        gallery=Path(directory)/'reference-index.npz'
        vectors=np.zeros((2,1536),dtype=np.float32);vectors[0,0]=1;vectors[1,1]=1
        np.savez_compressed(gallery,embeddings=vectors)
        compatibility=dict(test_policy=1)
        metadata=dict(compatibility=compatibility,compatibility_fingerprint=canonical_sha256(compatibility),
            references=[dict(id='1',category='tunis'),dict(id='2',category='idara')])
        gallery.with_suffix('.json').write_text(json.dumps(metadata))
        classifier.last_inference=dict(query=vectors[0].reshape(12,128).tolist(),exclude_reference_ids=[],exclude_groups=None,tie_tolerance=1e-12)
        classifier.runtime_gallery=dict(uri=gallery.as_uri(),sha256=sha256(gallery.read_bytes()).hexdigest(),
            metadata_sha256=sha256(gallery.with_suffix('.json').read_bytes()).hexdigest())
    transcript=InferenceTranscript()
    for target,method,kind in ((reader,'read_result','ocr'),(localizer,'locate','marker'),(classifier,'classify_bgr','category')):
        transcript.wrap(target,method,kind)
    configuration=plate_config();configuration.TUNIS_USE_LEGACY_WHOLE_OCR=legacy
    pipeline=PrototypePlatePipeline(reader,localizer,RuntimePlateStore(Path(directory)/'plate-evidence'),
        classifier_factory=lambda:classifier,config=configuration)
    pipeline.initialize_classifier()
    pixels=np.zeros((32,128,3),dtype=np.uint8)
    with transcript.recording() as calls:
        result=pipeline.process_crop(PlateCrop(pixels,(0,0,128,32),.9))
    result.evidence.update(inference_trace=calls,engine_input=dict(shape=list(pixels.shape),sha256='a'*64))
    return result,configuration


class SharedRuntimeTests(unittest.TestCase):
    def test_event_identity_is_stable_and_bound_to_tenant(self):
        settings=SharedSettings('redis://unused',ORG,NAMESPACE,Path('/tmp'))
        args=dict(run_id='run',camera_id='camera',track_id=1,kind='track.opened',sequence=1,body={})
        first=encode_event(settings,**args)
        self.assertEqual(first,encode_event(settings,**args))
        value=json.loads(first);value['track_id']=2
        with self.assertRaises(ValueError):decode_event(json.dumps(value).encode(),settings)
        with self.assertRaises(Exception):encode_event(settings,**{**args,'body':dict(pixels=np.zeros((2,2)))})

    def test_replay_uses_same_policies_and_never_calls_models(self):
        fields=('recognition_status','normalized_number','predicted_category','plate_category','registration_fields','unresolved_reason')
        with tempfile.TemporaryDirectory() as directory:
            for options in ({},{'marker':False},{'fail_ocr':True},{'category_name':'unknown'},
                            {'category_name':'shorta'},{'category_name':'idara'},{'category_name':'nt'},{'legacy':True}):
                with self.subTest(options=options):
                    result,configuration=plate_result(directory,**options)
                    attempt=dict(result=result.model_dump(mode='json'))
                    replayed=replay_plate(attempt,vars(configuration))['result']
                    for field in fields:self.assertEqual(replayed[field],attempt['result'][field],field)
                    self.assertTrue(Path(result.crop_path).is_file())
                    from hashlib import sha256
                    reference=result.evidence['crop_reference']
                    self.assertEqual(sha256(Path(result.crop_path).read_bytes()).hexdigest(),reference['sha256'])
                    self.assertEqual(Path(result.crop_path).as_uri(),reference['uri'])
                    self.assertFalse(list(Path(directory).rglob('*.jsonl')))

    def test_replay_decoded_numbers_with_multiple_references_per_category(self):
        from hashlib import sha256
        from contracts.db1.reference import canonical_json_bytes, strict_loads
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{'WAYCON_ARTIFACT_ROOT':directory}):
            result,configuration=plate_result(directory,raw_visual=True)
            gallery=Path(directory)/'reference-index.npz'
            with np.load(gallery) as payload:
                vectors=payload['embeddings']
            np.savez_compressed(gallery,embeddings=np.vstack((vectors,vectors[0])))
            metadata=json.loads(gallery.with_suffix('.json').read_text())
            metadata['references'].append(dict(id='3',category='tunis'))
            gallery.with_suffix('.json').write_text(json.dumps(metadata))
            attempt=dict(result=result.model_dump(mode='json'))
            inference=attempt['result']['evidence']['inference_trace'][0]['value']['inference']
            inference['gallery'].update(sha256=sha256(gallery.read_bytes()).hexdigest(),
                metadata_sha256=sha256(gallery.with_suffix('.json').read_bytes()).hexdigest())
            decoded=strict_loads(canonical_json_bytes(attempt))
            replayed=replay_plate(decoded,vars(configuration),require_raw_visual=True)['result']
            self.assertEqual(replayed['predicted_category'],'tunis')
            self.assertEqual(replayed['normalized_number'],result.normalized_number)
            self.assertEqual(replayed['recognition_status'],result.recognition_status)

    def test_required_memory_spill_is_lossless_and_released(self):
        with tempfile.TemporaryDirectory() as directory:
            store=RequiredCropStore(directory,max_bytes=12)
            pixels=np.arange(12,dtype=np.uint8).reshape(2,2,3)
            first=store.retain(pixels);second=store.retain(pixels)
            pixels[:]=0
            self.assertIn('pixels',first);self.assertIn('path',second)
            np.testing.assert_array_equal(store.read(first),store.read(second))
            store.release(first);store.release(second)
            self.assertEqual(store.bytes,0)
            self.assertFalse(list(Path(directory).rglob('*.png')))
            from vehicle.common.real_video.recognition_engine import RecognitionEngine
            from hashlib import sha256
            engine=RecognitionEngine.__new__(RecognitionEngine)
            engine.directory=Path(directory);engine.crops={}
            engine._save_crop(1,'vehicle',pixels,0)
            reference=engine.crops['1']['vehicle']
            path=Path(directory)/'crops/track-1-vehicle.png'
            self.assertEqual(sha256(path.read_bytes()).hexdigest(),reference['sha256'])

    def test_service_imports_do_not_load_gpu_or_sqlite_owners(self):
        code="from vehicle.common.shared_delivery import ProductionDelivery; from vehicle.common.shared_rules import project; import sys; assert not {'torch','paddle','sqlite3'} & set(sys.modules)"
        completed=subprocess.run([sys.executable,'-B','-c',code],capture_output=True,text=True)
        self.assertEqual(completed.returncode,0,completed.stderr)

    def test_normal_console_ignores_inherited_fixture_delivery_flag(self):
        from vehicle.common import console_stack
        with patch.dict(os.environ,{'T1_CONSOLE_DB1':'fixture','WAYCON_SHARED_RUNTIME_ENABLE':'1'}), \
             patch.object(console_stack,'database_probe',side_effect=AssertionError('fixture runtime access')), \
             patch.object(console_stack,'_CACHE',None):
            self.assertEqual(console_stack.readiness(fresh=True)['mode'],'shared')
            console_stack.require_delivery()

    def test_runtime_guard_denies_sqlite_before_file_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/'forbidden.sqlite'
            code="from vehicle.common.runtime_guard import install; install(); import sqlite3,sys; sqlite3.connect(sys.argv[1])"
            completed=subprocess.run([sys.executable,'-B','-c',code,str(target)],capture_output=True,text=True)
            self.assertNotEqual(completed.returncode,0)
            self.assertIn('sqlite_forbidden_in_shared_runtime',completed.stderr)
            self.assertFalse(target.exists())

    def test_new_runs_are_not_opened_by_evaluation_catalog(self):
        from vehicle.common.evaluation_catalog import EvaluationCatalog
        with tempfile.TemporaryDirectory() as directory:
            run=Path(directory)/'run';run.mkdir()
            (run/'status.json').write_text(json.dumps(dict(run_id='run',source_kind='mp4',runtime_version='waycon-inference-v4')))
            catalog=EvaluationCatalog(directory)
            self.assertEqual(catalog.runs(),[])
            with self.assertRaises(FileNotFoundError):catalog.open('run')
            self.assertFalse(list(run.glob('*.sqlite*')))

    def test_open_lifecycle_serialization_is_explicit(self):
        from vehicle.common.db1_context import RunContext,CameraRegistration,ModelRegistration,ResolutionInfo
        from vehicle.common.frame_receipt import FrameReceiptClock,ClockPolicy
        from vehicle.common.vehicle_observation import VehicleLifecycle
        from vehicle.common.redis_scalar.codec import pack_life
        now=datetime.now(timezone.utc);org=UUID(ORG)
        detector=ModelRegistration(None,'detector',1,'detect')
        context=RunContext(org,CameraRegistration(org,'camera',None,'Africa/Tunis',now,None),'run','file',now,
            'vehicle-recognition-v3',ResolutionInfo(None,None,'vehicle',detector,None,'test',False),'development')
        clock=FrameReceiptClock(context,utc_clock=lambda:now,monotonic_clock=lambda:1,policy=ClockPolicy())
        life=VehicleLifecycle(context,clock).observe(1,clock.capture(0,media_pts=0))
        self.assertIsNone(pack_life(life,allow_open=True)['closure'])
        with self.assertRaises(Exception):pack_life(life)

    def test_services_decide_from_raw_model_outputs_not_planner_claims(self):
        from vehicle.common.db1_context import RunContext,CameraRegistration,ModelRegistration,ResolutionInfo
        from vehicle.common.frame_receipt import FrameReceiptClock,ClockPolicy
        from vehicle.common.vehicle_observation import VehicleLifecycle,RunEnd
        from vehicle.common.redis_scalar.codec import pack_life,pack_receipt
        from vehicle.common.shared_rules import project,combine
        from vehicle.common.recognition_transport import RecognitionCodec
        with tempfile.TemporaryDirectory() as directory,patch.dict(os.environ,{'WAYCON_ARTIFACT_ROOT':''}):
            os.environ['WAYCON_ARTIFACT_ROOT']=directory
            result,configuration=plate_result(directory,raw_visual=True)
            raw=result.model_dump(mode='json')
            raw['evidence']['engine_operations']=[dict(kind='registration_ocr',outcome='succeeded',model_call=True,
                model=dict(model_name='ocr',version=1,task='ocr'))]
            history=json.loads(json.dumps(raw))
            raw['evidence']['cache_history']=[history]
            now=datetime.now(timezone.utc);org=UUID(ORG)
            detector=ModelRegistration(None,'detector',1,'detect')
            context=RunContext(org,CameraRegistration(org,'camera',None,'Africa/Tunis',now,None),'run','file',now,
                'vehicle-recognition-v3',ResolutionInfo(None,None,'vehicle',detector,None,'test',False),'development')
            clock=FrameReceiptClock(context,utc_clock=lambda:now,monotonic_clock=lambda:1,policy=ClockPolicy())
            receipt=clock.capture(0,media_pts=0)
            lifecycle=VehicleLifecycle(context,clock);lifecycle.observe(1,receipt)
            life=lifecycle.end(RunEnd.END_OF_INPUT)[0]
            evidence=dict(life=pack_life(life),attributes_enabled=True,manufacturer_policy='recognized-name-v1',
                attributes=dict(manufacturer='WRONG',color='WRONG',recognition_status='recognized',recognition_evidence=[dict(
                    frame_index=0,receipt=pack_receipt(receipt),result=dict(raw_output='{"manufacturer":"peugeot","vehicle_type":"sedan","color":"gray"}'))]),
                plates=[dict(ordinal=1,plate_track_id=1,receipt=pack_receipt(receipt),result=raw,selected=False,crop_quality=100)],
                models=dict(attributes=dict(model_name='vlm',version=1,task='vlm'),plate_policy={},
                    inference_policy={key:value for key,value in vars(configuration).items() if isinstance(value,(str,int,float,bool,type(None)))},
                    plate_cache_policy=dict(replacement_confidence_gain=.02)))
            settings=SharedSettings('redis://unused',ORG,NAMESPACE,Path(directory))
            event=decode_event(encode_event(settings,run_id='run',camera_id='camera',track_id=1,
                kind='track.sealed',sequence=3,body=dict(evidence=evidence)),settings)
            inference=event['body']['evidence']
            self.assertNotIn('manufacturer',inference['attributes'])
            self.assertNotIn('normalized_number',inference['plates'][0]['result'])
            self.assertNotIn('timing',inference['plates'][0]['result'])
            plate=project('plate',inference,namespace=NAMESPACE);attributes=project('attributes',inference,namespace=NAMESPACE)
            self.assertEqual(attributes['attributes']['manufacturer'],'peugeot')
            self.assertEqual(attributes['attributes']['color'],'white')
            self.assertTrue(plate['plates'][0]['selected'])
            self.assertEqual(plate['plates'][0]['result']['normalized_number'],raw['normalized_number'])
            combined=combine(inference,plate,attributes)
            codec=RecognitionCodec(ORG,NAMESPACE)
            codec.decode(codec.make('db1.delivery.v1',combined))
            from vehicle.common.shared_rules import join_bundles
            from vehicle.common.recognition_transport import ResolvedRecognitionCodec,aggregate
            bundle=join_bundles(plate,attributes)
            self.assertEqual(bundle,aggregate(combined,codec))
            bound=ResolvedRecognitionCodec(ORG,NAMESPACE,evidence=combined,bundle=bundle)
            with patch('vehicle.common.aggregator.Aggregator.join_recognition',side_effect=AssertionError('policy executed in joiner')):
                bound.decode(bound.make('db1.delivery.v1',combined))
            from contracts.db1.reference import canonical_json_bytes
            fixture=Path(directory)/'raw.json'
            fixture.write_bytes(canonical_json_bytes(inference))
            code="from contracts.db1.reference import strict_loads; from pathlib import Path; import sys; from vehicle.common.shared_rules import project; e=strict_loads(Path(sys.argv[1]).read_bytes()); project('plate',e,namespace=sys.argv[2]); project('attributes',e,namespace=sys.argv[2]); assert not {'torch','paddle','sqlite3'} & set(sys.modules)"
            completed=subprocess.run([sys.executable,'-B','-c',code,str(fixture),NAMESPACE],capture_output=True,text=True)
            self.assertEqual(completed.returncode,0,completed.stderr)

    def test_accepted_adapter_projection_roundtrip_without_sqlite(self):
        from vehicle.common.db1_delivery import AcceptedEntry,_pack,unpack_accepted
        from vehicle.common.db1_rows import FrozenJSON,Construction
        entry=AcceptedEntry(1,FrozenJSON.of([ORG,'run','camera',1]),Construction(()),0)
        raw=_pack(entry.logical_identity,entry.construction)
        self.assertEqual(_pack(unpack_accepted(raw).logical_identity,unpack_accepted(raw).construction),raw)


if __name__=='__main__':unittest.main()
