"""Resolve existing platform registrations. No provisioning, DDL or fixtures."""
from datetime import datetime
from pathlib import Path
import json
import re
from uuid import UUID


class RegistrationUnavailable(ValueError):
    """Safe actionable error; no SQL, credentials or recognition values."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def resolve(connection, evidence, bundle, *, org_id):
    from .redis_scalar.codec import unpack_life
    return resolve_context(connection,unpack_life(evidence['life']).context,bundle,org_id=org_id)


def resolve_context(connection, original, bundle, *, org_id, shared_parent=False):
    """Read exact DB1 registrations for one committed CPU decision bundle.

    Existing catalogue membership approves an exact name/key mapping. No fuzzy
    labels, model-name fallback, latest-run selection or database writes occur.
    The caller must supply an idle autocommit connection, as for DB1Adapter.
    """
    from psycopg.rows import dict_row
    from contracts.db1.reference import derive_date_key
    from .db1_context import CameraRegistration, ModelRegistration
    from .db1_rows.records import Resolutions, RunResolution, Dimension, ResolvedModel, MediaResolution
    from .observation_evidence import RecognitionIdentity
    from .db1_consumer import registered_context
    from .db1_rows.core import Blocked
    if str(original.org_id) != str(UUID(org_id)) or bundle['org_id'] != str(original.org_id):
        raise RegistrationUnavailable('registration_tenant_mismatch')

    def one(cursor, query, parameters, code):
        cursor.execute(query, parameters)
        rows = cursor.fetchall()
        if len(rows) != 1:
            raise RegistrationUnavailable(code)
        return rows[0]

    with connection.transaction(), connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SELECT set_config('app.org_id',%s,true)", (str(original.org_id),))
        cursor.execute("SELECT set_config('statement_timeout','10s',true)")
        detector_column = 'detector_model_key' if shared_parent else 'model_key'
        row = one(cursor, f'''SELECT r.run_key,r.org_id,r.run_id,r.lane_key,
            r.source_kind,r.source_media_key,r.started_at,r.service_version,
            c.camera_key,c.camera_id,c.timezone,c.valid_from,c.valid_to,
            l.name AS lane_name,l.service AS lane_service,
            m.model_key,m.model_name,m.version,m.task
            FROM public.dim_run r
            JOIN public.dim_camera c ON c.camera_key=r.camera_key AND c.org_id=r.org_id
            JOIN public.dim_lane l ON l.lane_key=r.lane_key
            JOIN public.dim_model m ON m.model_key=r.{detector_column}
            WHERE r.org_id=%s AND r.run_id=%s AND c.camera_id=%s''',
            (original.org_id,original.run_id,original.camera.camera_id),
            'registered_run_missing_or_ambiguous')
        if row['lane_service'] != 'vehicle_service':
            raise RegistrationUnavailable('registered_vehicle_lane_mismatch')
        camera = CameraRegistration(row['org_id'],row['camera_id'],row['camera_key'],
            row['timezone'],row['valid_from'],row['valid_to'])
        detector = ModelRegistration(row['model_key'],row['model_name'],row['version'],row['task'])
        dates = sorted({derive_date_key(original.started_at.isoformat(),camera.timezone)} |
            {derive_date_key(fact['delivery'][key],camera.timezone)
            for fact in bundle['facts'] for key in ('ts','first_ts','last_ts') if key in fact['delivery']})
        cursor.execute('SELECT date_key FROM public.dim_date WHERE date_key=ANY(%s)', (dates,))
        if {item['date_key'] for item in cursor.fetchall()} != set(dates):
            raise RegistrationUnavailable('registered_calendar_date_missing')
        run = RunResolution(row['org_id'],row['run_id'],row['run_key'],camera,row['lane_key'],
            row['lane_name'],detector,row['source_kind'],row['source_media_key'],row['started_at'],
            row['service_version'],tuple(dates),'existing platform PostgreSQL registrations',False)
        # Verify exact original run/camera/model/time context before using keys.
        empty = Resolutions(run,(),(),(),(),())
        try: registered_context(original,empty,environment='production')
        except Blocked:
            raise RegistrationUnavailable('registered_run_context_mismatch') from None
        if (original.started_at < camera.valid_from or
                camera.valid_to is not None and original.started_at >= camera.valid_to):
            raise RegistrationUnavailable('registered_camera_not_valid_for_run')

        media = []
        if run.source_kind == 'file':
            clip = one(cursor, '''SELECT media_key,org_id,run_key,camera_key,ts,kind,
                bucket,object_key,content_type,bytes,width,height,sha256 FROM public.media_object
                WHERE media_key=%s AND org_id=%s AND camera_key=%s AND kind='clip'
                  AND (run_key IS NULL OR run_key=%s)''',
                (run.source_media_key,run.org_id,camera.camera_key,run.run_key),
                'registered_source_clip_missing_or_mismatched')
            media.append(MediaResolution(**clip,run_id=run.run_id,camera_id=camera.camera_id,
                service_track_id=None,frame_index=None,crop_sha256=None))

        models = {}
        requested = {key:set() for key in ('classes','colours','plate_categories','manufacturers')}
        for fact in bundle['facts']:
            delivery = fact['delivery']
            if fact['row_kind'] == 'fact_vehicle':
                if delivery['class']['class_group'] != 'vehicle':
                    raise RegistrationUnavailable('registered_class_group_mismatch')
                requested['classes'].add(delivery['class']['name'])
            else:
                identity = RecognitionIdentity(**(delivery['selected_attempt']['model']
                    if fact['row_kind'] == 'fact_plate_read' else delivery['model']))
                key = (identity.model_name,identity.version,identity.task)
                if key not in models:
                    model = one(cursor, '''SELECT model_key FROM public.dim_model
                        WHERE model_name=%s AND version=%s AND task=%s''', key,
                        'registered_recognition_model_missing_or_ambiguous')
                    models[key] = ResolvedModel(identity,model['model_key'])
                if fact['row_kind'] == 'fact_vehicle_colour' and delivery['colour'] is not None:
                    requested['colours'].add(delivery['colour'])
                if fact['row_kind'] == 'fact_vehicle_make' and delivery['manufacturer'] is not None:
                    requested['manufacturers'].add(delivery['manufacturer'])
                if fact['row_kind'] == 'fact_plate_read' and delivery['selected_attempt']['plate_category'] is not None:
                    requested['plate_categories'].add(delivery['selected_attempt']['plate_category'])
        queries = dict(
            classes="SELECT class_key AS key,name,class_group FROM public.dim_class WHERE name=%s AND class_group='vehicle'",
            colours='SELECT colour_key AS key,name FROM public.dim_colour WHERE name=%s',
            plate_categories='SELECT plate_category_key AS key,name FROM public.dim_plate_category WHERE name=%s',
            manufacturers='SELECT manufacturer_key AS key,name FROM public.dim_manufacturer WHERE name=%s')
        dimensions = {}
        for kind,names in requested.items():
            values = []
            for name in sorted(names):
                item = one(cursor,queries[kind],(name,),f'registered_{kind}_entry_missing_or_ambiguous')
                values.append(Dimension(item['name'],item['key'],True,item.get('class_group')))
            dimensions[kind] = tuple(values)
        return Resolutions(run=run,models=tuple(models.values()),media=tuple(media),**dimensions)


def load(directory, run_id):
    from .console_stack import private_file
    from .db1_rows.records import Resolutions, RunResolution, Dimension, ResolvedModel, MediaResolution
    from .db1_context import CameraRegistration, ModelRegistration
    from .observation_evidence import RecognitionIdentity
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', run_id):
        raise ValueError('invalid_registered_run_id')
    directory = Path(directory).resolve(strict=True)
    path = directory / (run_id + '.json')
    data = json.loads(private_file(path).read_text())
    run = data['run']; camera = run['camera']
    camera.update(org_id=UUID(camera['org_id']), valid_from=datetime.fromisoformat(camera['valid_from']),
                  valid_to=datetime.fromisoformat(camera['valid_to']) if camera['valid_to'] else None)
    run.update(org_id=UUID(run['org_id']), camera=CameraRegistration(**camera),
        detector=ModelRegistration(**run['detector']), started_at=datetime.fromisoformat(run['started_at']),
        date_keys=tuple(run['date_keys']))
    media = []
    for item in data['media']:
        item.update(org_id=UUID(item['org_id']), ts=datetime.fromisoformat(item['ts']))
        media.append(MediaResolution(**item))
    result = Resolutions(run=RunResolution(**run),
        models=tuple(ResolvedModel(RecognitionIdentity(**item['identity']),item['key']) for item in data['models']),
        media=tuple(media), **{key:tuple(Dimension(**item) for item in data[key])
                             for key in ('classes','colours','plate_categories','manufacturers')})
    if result.run.run_id != run_id or result.run.synthetic:
        raise ValueError('platform_production_registration_required')
    return result
