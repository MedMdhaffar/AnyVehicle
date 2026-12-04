"""Automatic DB1 run/model registration and private per-run mapping files.

No DDL, role changes, fixture setup, evaluation or accepted-result journal.
Source clips use an explicit local filesystem media namespace, not an S3 upload.
"""
from dataclasses import asdict, replace
from datetime import datetime
from functools import lru_cache
from hashlib import file_digest, sha256
from pathlib import Path
import fcntl
import json
import mimetypes
import os
import re
import tempfile
import time
from uuid import UUID

from contracts.db1.reference import canonical_json_bytes
from .platform_registrations import RegistrationUnavailable, load, resolve_context
from .runtime_crops import durable_bytes

BUCKET='waycon-local-media'


@lru_cache(maxsize=16)
def _verified(path, digest, signature):
    with Path(path).open('rb') as stream:
        if file_digest(stream,'sha256').hexdigest() != digest:
            raise RegistrationUnavailable('registered_source_bytes_changed')


def _source_path(settings, digest, camera_id):
    if not re.fullmatch('[0-9a-f]{64}',digest):
        raise RegistrationUnavailable('registration_source_hash_invalid')
    camera=sha256(camera_id.encode()).hexdigest()[:32]
    key=f'{settings.org_id}/{camera}/clips/{digest}.video'
    return settings.artifact_root/'media-objects'/BUCKET/key,key


def stage_source(settings, source, digest, camera_id, metadata, content_type=None):
    """Retain one verified source object before publishing its reference."""
    target,key=_source_path(settings,digest,camera_id)
    target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    if not target.exists():
        temporary=None
        try:
            with Path(source).open('rb') as stream, tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as output:
                temporary=Path(output.name);checksum=sha256()
                for chunk in iter(lambda:stream.read(1024*1024),b''):
                    output.write(chunk);checksum.update(chunk)
                output.flush();os.fsync(output.fileno())
            if checksum.hexdigest()!=digest:
                raise RegistrationUnavailable('source_changed_during_registration_copy')
            os.replace(temporary,target)
            descriptor=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(descriptor)
            finally:os.close(descriptor)
        finally:
            if temporary is not None:temporary.unlink(missing_ok=True)
    info=target.stat()
    _verified(str(target),digest,(info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns))
    return dict(bucket=BUCKET,object_key=key,uri=target.resolve().as_uri(),sha256=digest,bytes=info.st_size,
        width=int(metadata['width']),height=int(metadata['height']),
        content_type=content_type or mimetypes.guess_type(str(source))[0] or 'application/octet-stream')


def context_from_start(event):
    from .db1_context import CameraRegistration, ModelRegistration, ResolutionInfo, RunContext
    body=event['body'];values=body['context'];org=UUID(event['org_id'])
    if not {'camera_timezone','camera_valid_from','camera_valid_to','started_at','service_version'} <= values.keys():
        raise RegistrationUnavailable('registration_start_metadata_missing_rerun_required')
    camera=CameraRegistration(org,event['camera_id'],None,values['camera_timezone'],
        datetime.fromisoformat(values['camera_valid_from']),
        datetime.fromisoformat(values['camera_valid_to']) if values['camera_valid_to'] else None)
    return RunContext(org,camera,event['run_id'],'file' if body['source_kind']=='mp4' else 'rtsp',
        datetime.fromisoformat(values['started_at']),values['service_version'],
        ResolutionInfo(None,None,'vehicle',ModelRegistration(None,**body['detector']),None,
            'platform registration pending',False),'development')


class AutomaticRegistrations:
    def __init__(self, settings, directory=None, *, shared_parent=False):
        self.settings=settings
        self.shared_parent=shared_parent
        self.directory=Path(directory) if directory is not None else settings.artifact_root/'runtime'/'registrations'

    def started(self, connection, event):
        original=context_from_start(event)
        return self.ensure(connection,original,dict(org_id=event['org_id'],facts=[]),event['body'])

    def settled(self, connection, evidence, bundle, source):
        from .redis_scalar.codec import unpack_life
        return self.ensure(connection,unpack_life(evidence['life']).context,bundle,source)

    def ensure(self, connection, original, bundle, source):
        from psycopg.rows import dict_row
        if str(original.org_id)!=self.settings.org_id or bundle['org_id']!=self.settings.org_id:
            raise RegistrationUnavailable('registration_tenant_mismatch')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',original.run_id):
            raise RegistrationUnavailable('invalid_registered_run_id')
        self.directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        path=self.directory/(original.run_id+'.json')
        # Serialize the mapping union across both services sharing this directory.
        descriptor=os.open(self.directory/('.'+original.run_id+'.lock'),os.O_CREAT|os.O_RDWR,0o600)
        with os.fdopen(descriptor,'a+b') as lock:
            deadline=time.monotonic()+5
            while True:
                try:
                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic()>=deadline:raise RegistrationUnavailable('registration_file_lock_timeout')
                    time.sleep(.05)
            with connection.transaction(),connection.cursor(row_factory=dict_row) as cursor:
                cursor.execute("SELECT set_config('app.org_id',%s,true)",(self.settings.org_id,))
                cursor.execute("SELECT set_config('synchronous_commit','on',true),set_config('lock_timeout','2s',true),set_config('statement_timeout','10s',true)")
                identity=[self.settings.org_id,original.run_id]
                key=int.from_bytes(sha256(canonical_json_bytes(identity)).digest()[:8],'big',signed=True)
                cursor.execute('SELECT pg_advisory_xact_lock(%s)',(key,))
                camera=self._one(cursor,'''SELECT camera_key FROM public.dim_camera
                    WHERE org_id=%s AND camera_id=%s AND timezone=%s AND valid_from=%s
                      AND valid_to IS NOT DISTINCT FROM %s''',
                    (original.org_id,original.camera.camera_id,original.camera.timezone,
                     original.camera.valid_from,original.camera.valid_to),'registered_camera_missing_or_mismatched')
                lane=self._one(cursor,"SELECT lane_key FROM public.dim_lane WHERE name='vehicle' AND service='vehicle_service'",(),
                    'registered_vehicle_lane_missing')
                detector=original.resolution.detector
                detector_key=self._model(cursor,dict(model_name=detector.model_name,version=detector.version,task=detector.task),group=2)
                media_key=None
                if original.source_kind=='file':
                    if source is None or not source.get('source_media'):
                        raise RegistrationUnavailable('registration_source_metadata_missing_rerun_required')
                    media=source['source_media'];expected,key=_source_path(self.settings,media['sha256'],original.camera.camera_id)
                    if (media['bucket']!=BUCKET or media['object_key']!=key or media['uri']!=expected.resolve().as_uri()
                            or source['source_sha256']!=media['sha256']):
                        raise RegistrationUnavailable('registration_source_reference_mismatch')
                    info=expected.stat()
                    if info.st_size!=media['bytes']:
                        raise RegistrationUnavailable('registered_source_bytes_changed')
                    _verified(str(expected),media['sha256'],(info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns))
                    fields=dict(org_id=original.org_id,camera_key=camera['camera_key'],kind='clip',
                        **{name:media[name] for name in ('bucket','object_key','content_type','bytes','width','height','sha256')})
                    cursor.execute('''INSERT INTO public.media_object(org_id,camera_key,ts,kind,bucket,object_key,content_type,bytes,width,height,sha256)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(bucket,object_key) DO NOTHING''',
                        (original.org_id,camera['camera_key'],original.started_at,*[fields[name] for name in
                            ('kind','bucket','object_key','content_type','bytes','width','height','sha256')]))
                    stored=self._one(cursor,'''SELECT media_key,run_key,org_id,camera_key,kind,bucket,object_key,
                        content_type,bytes,width,height,sha256 FROM public.media_object WHERE bucket=%s AND object_key=%s''',
                        (media['bucket'],media['object_key']),'registered_source_clip_missing')
                    if stored['run_key'] is not None or any(stored[name]!=value for name,value in fields.items()):
                        raise RegistrationUnavailable('registered_source_clip_conflict')
                    media_key=stored['media_key']
                expected=dict(org_id=original.org_id,camera_key=camera['camera_key'],lane_key=lane['lane_key'],
                    model_key=detector_key,source_kind='file' if original.source_kind=='file' else 'stream',
                    source_media_key=media_key,started_at=original.started_at,service_version=original.service_version)
                if self.shared_parent:
                    expected['model_key']=None
                    expected['detector_model_key']=detector_key
                columns=','.join(expected)
                placeholders=','.join(['%s']*(len(expected)+1))
                cursor.execute(f'''INSERT INTO public.dim_run(run_id,{columns})
                    VALUES ({placeholders}) ON CONFLICT(run_id) DO NOTHING''',(original.run_id,*expected.values()))
                stored=self._one(cursor,f'''SELECT {columns}
                    FROM public.dim_run WHERE org_id=%s AND run_id=%s''',(original.org_id,original.run_id),'registered_run_missing')
                if stored!=expected:
                    raise RegistrationUnavailable('registered_run_context_conflict')
                for fact in bundle['facts']:
                    delivery=fact['delivery']
                    if fact['row_kind']!='fact_vehicle':
                        self._model(cursor,delivery['selected_attempt']['model'] if fact['row_kind']=='fact_plate_read' else delivery['model'],
                            group=1 if fact['row_kind']=='fact_plate_read' else 2)
            # DB metadata must commit before its mapping is made visible.
            current=resolve_context(connection,original,bundle,org_id=self.settings.org_id,shared_parent=self.shared_parent)
            if path.exists():
                previous=load(self.directory,original.run_id)
                if replace(previous.run,date_keys=current.run.date_keys,provenance=current.run.provenance)!=current.run:
                    raise RegistrationUnavailable('registration_file_run_conflict')
                fields={}
                for name in ('classes','colours','plate_categories','models','manufacturers','media'):
                    values={}
                    for item in (*getattr(previous,name),*getattr(current,name)):
                        key=(item.identity.model_name,item.identity.version,item.identity.task) if name=='models' else item.media_key if name=='media' else item.name
                        if key in values and values[key]!=item:
                            raise RegistrationUnavailable('registration_file_mapping_conflict')
                        values[key]=item
                    fields[name]=tuple(values[key] for key in sorted(values))
                current=replace(current,run=replace(current.run,date_keys=tuple(sorted(set(previous.run.date_keys)|set(current.run.date_keys)))),**fields)
            raw=json.dumps(asdict(current),default=lambda value:value.isoformat() if isinstance(value,datetime) else str(value),
                ensure_ascii=False,separators=(',',':')).encode()
            if not path.exists() or path.read_bytes()!=raw:durable_bytes(path,raw)
            return load(self.directory,original.run_id)

    @staticmethod
    def _one(cursor, query, parameters, code):
        cursor.execute(query,parameters);rows=cursor.fetchall()
        if len(rows)!=1:raise RegistrationUnavailable(code)
        return rows[0]

    def _model(self, cursor, identity, *, group=2):
        columns='model_name,version,task';values=tuple(identity[name] for name in ('model_name','version','task'))
        if self.shared_parent:
            role={1:'license plate recognition',2:'vehicle recognition (manufacturer, color, and type)'}[group]
            self._one(cursor,'SELECT models_id FROM public.run_models WHERE models_id=%s AND role=%s',
                (group,role),'registered_service_group_missing')
            columns+=',models_id';values+= (group,)
        cursor.execute(f'''INSERT INTO public.dim_model({columns}) VALUES ({','.join(['%s']*len(values))})
            ON CONFLICT(model_name,version) DO NOTHING''',values)
        stored=self._one(cursor,f'''SELECT model_key,task{',models_id' if self.shared_parent else ''} FROM public.dim_model WHERE model_name=%s AND version=%s''',
            (identity['model_name'],identity['version']),'registered_model_missing')
        if stored['task']!=identity['task'] or self.shared_parent and stored['models_id']!=group:
            raise RegistrationUnavailable('registered_model_identity_conflict')
        return stored['model_key']
