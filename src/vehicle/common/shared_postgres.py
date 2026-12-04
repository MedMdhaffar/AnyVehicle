"""Durable CPU aggregation state. Runtime performs no DDL or fixture setup."""
from hashlib import sha256
from functools import partial

from contracts.db1.reference import canonical_json_bytes, strict_loads
from .shared_rules import project
from .db1_rows import FrozenJSON
from .db1_adapter import require_database_roles


def json_value(text):
    return FrozenJSON.of(strict_loads(text)).value()


class SchemaSetupRequired(RuntimeError):
    def __init__(self, tables):
        self.tables=tuple(tables)
        super().__init__('database_schema_setup_required')


def require_tables(cursor, tables):
    missing=[]
    for table in tables:
        cursor.execute('SELECT to_regclass(%s)::text',(table,))
        if cursor.fetchone()[0] is None:missing.append(table)
    if missing:raise SchemaSetupRequired(missing)


class PostgresState:
    def __init__(self, connection, org, *, namespace, projection=None, allow_development_intern=False):
        if type(allow_development_intern) is not bool:
            raise ValueError('explicit boolean development role exception required')
        self.allow_development_intern = allow_development_intern
        self.connection, self.org = connection, org
        self.projection = projection or partial(project,namespace=namespace)

    def check(self):
        with self.connection.cursor() as cursor:
            require_tables(cursor,tuple('waycon_runtime.'+name for name in
                ('compatibility','inbox','track_state','results','accepted')))
            cursor.execute('SELECT version FROM waycon_runtime.compatibility WHERE singleton=true')
            if cursor.fetchone() != ('waycon-inference-v4',):
                raise RuntimeError('runtime_schema_not_installed')
            require_database_roles(cursor, allow_development_intern=self.allow_development_intern)

    def check_delivery_tables(self):
        with self.connection.cursor() as cursor:
            require_tables(cursor,('waycon_runtime.delivery_compatibility','waycon_runtime.service_acceptance')+tuple('db1_delivery.'+name for name in
                ('compatibility','acceptance','row_receipt')) + tuple('public.'+name for name in
                ('dim_org','dim_camera','dim_lane','dim_model','dim_run','dim_class','dim_date',
                 'dim_colour','dim_plate_category','dim_manufacturer','media_object',
                 'fact_vehicle','fact_vehicle_colour','fact_plate_read','fact_vehicle_make')))
            cursor.execute('SELECT version FROM waycon_runtime.delivery_compatibility WHERE singleton=true')
            if cursor.fetchone()!=('shared-parent-delivery-v1',):raise RuntimeError('shared_parent_migration_required')

    def transaction(self):
        return self.connection.transaction()

    def _tenant(self, cursor):
        cursor.execute("SELECT set_config('app.org_id',%s,true)", (self.org,))
        cursor.execute("SELECT set_config('synchronous_commit','on',true)")
        cursor.execute("SELECT set_config('lock_timeout','2s',true),set_config('statement_timeout','15s',true)")

    def apply(self, service, event, raw):
        """Called inside the batch transaction. Never ACK from this method."""
        digest = sha256(raw).hexdigest()
        identity = (self.org, service, event['run_id'], event['camera_id'], event['track_id'])
        lock = int.from_bytes(sha256(canonical_json_bytes(list(identity))).digest()[:8], 'big', signed=True)
        with self.connection.cursor() as cursor:
            self._tenant(cursor)
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', (lock,))
            cursor.execute('SELECT digest FROM waycon_runtime.inbox WHERE org_id=%s AND service=%s AND event_id=%s',
                           (self.org, service, event['event_id']))
            prior = cursor.fetchone()
            if prior:
                if prior != (digest,): raise ValueError('committed_event_conflict')
                return
            cursor.execute('SELECT state::text FROM waycon_runtime.track_state WHERE org_id=%s AND service=%s AND run_id=%s AND camera_id=%s AND track_id=%s', identity)
            previous = cursor.fetchone()
            state = json_value(previous[0]) if previous else dict(closed=False, sealed_sequence=None, attempts={})
            sealed = state['sealed_sequence']
            if sealed is not None and event['sequence'] > sealed:
                raise ValueError('inference_after_track_sealed')
            if sealed is not None and event['kind'] == 'track.sealed':
                cursor.execute('SELECT source_digest FROM waycon_runtime.results WHERE org_id=%s AND service=%s AND run_id=%s AND camera_id=%s AND track_id=%s', identity)
                frozen = cursor.fetchone()
                if frozen != (sha256(canonical_json_bytes(event['body']['evidence'])).hexdigest(),):
                    raise ValueError('sealed_result_conflict')
            if sealed is None:
                kind = event['kind']
                if kind == 'run.started':state['run_source']=event['body']
                if kind == 'track.closed': state['closed'] = True
                if kind == ('plate.inferred' if service == 'plate' else 'attributes.inferred'):
                    # Bounds are independent of unbounded stream/run duration.
                    if len(state['attempts']) >= 128: raise ValueError('track_attempt_capacity')
                    state['attempts'][event['event_id']] = event['body']
                if kind == 'track.sealed':
                    evidence = event['body']['evidence']
                    from .redis_scalar.codec import unpack_life
                    life = unpack_life(evidence['life'])
                    if life.closure is None or life.service_track_id != event['track_id'] or life.context.run_id != event['run_id'] or life.context.camera.camera_id != event['camera_id'] or str(life.context.org_id) != self.org:
                        raise ValueError('sealed_lifetime_mismatch')
                    result = self.projection(service, evidence)
                    result['crop_references'] = event['body'].get('crops',[])
                    source_digest = sha256(canonical_json_bytes(evidence)).hexdigest()
                    cursor.execute('INSERT INTO waycon_runtime.results(org_id,service,run_id,camera_id,track_id,source_digest,evidence,result) VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)',
                        (*identity, source_digest, canonical_json_bytes(evidence).decode(), canonical_json_bytes(result).decode()))
                    state.update(closed=True, sealed_sequence=event['sequence'], attempts={})
            cursor.execute('INSERT INTO waycon_runtime.track_state VALUES (%s,%s,%s,%s,%s,%s::jsonb) ON CONFLICT(org_id,service,run_id,camera_id,track_id) DO UPDATE SET state=EXCLUDED.state',
                           (*identity, canonical_json_bytes(state).decode()))
            cursor.execute('INSERT INTO waycon_runtime.inbox VALUES (%s,%s,%s,%s,%s,%s,%s)',
                (self.org,service,event['event_id'],digest,event['run_id'],event['camera_id'],event['track_id']))

    def run_source(self, event):
        from .platform_registrations import RegistrationUnavailable
        with self.connection.transaction(),self.connection.cursor() as cursor:
            self._tenant(cursor)
            cursor.execute('''SELECT state::text FROM waycon_runtime.track_state
                WHERE org_id=%s AND run_id=%s AND camera_id=%s AND track_id=0''',
                (self.org,event['run_id'],event['camera_id']))
            sources=[json_value(row[0]).get('run_source') for row in cursor.fetchall()]
            sources=[source for source in sources if source is not None]
            if not sources:raise RegistrationUnavailable('registration_source_metadata_missing_rerun_required')
            if any(canonical_json_bytes(source)!=canonical_json_bytes(sources[0]) for source in sources):
                raise RegistrationUnavailable('registration_source_metadata_conflict')
            return sources[0]

    def joined(self, event):
        with self.connection.transaction(), self.connection.cursor() as cursor:
            self._tenant(cursor)
            cursor.execute('SELECT service,source_digest,evidence::text,result::text FROM waycon_runtime.results WHERE org_id=%s AND run_id=%s AND camera_id=%s AND track_id=%s',
                           (self.org,event['run_id'],event['camera_id'],event['track_id']))
            rows = cursor.fetchall()
            if len(rows) != 2: return None
            if rows[0][1] != rows[1][1]: raise ValueError('service_source_conflict')
            results = {row[0]:json_value(row[3]) for row in rows}
            from .shared_rules import combine,join_bundles
            return dict(evidence=combine(json_value(rows[0][2]), results['plate'], results['attributes']),
                        bundle=join_bundles(results['plate'],results['attributes']))

    def decision(self,service,event):
        """Read only this service's committed decision; never wait for its peer."""
        with self.connection.transaction(),self.connection.cursor() as cursor:
            self._tenant(cursor)
            cursor.execute('''SELECT evidence::text,result::text FROM waycon_runtime.results
                WHERE org_id=%s AND service=%s AND run_id=%s AND camera_id=%s AND track_id=%s''',
                (self.org,service,event['run_id'],event['camera_id'],event['track_id']))
            row=cursor.fetchone()
            if row is None:raise ValueError('committed_service_decision_missing')
            return json_value(row[0]),json_value(row[1])

    def accepted(self, event, proposed=None):
        """Freeze the fully resolved adapter projection before its fact commit."""
        identity = (self.org,event['run_id'],event['camera_id'],event['track_id'])
        with self.connection.transaction(), self.connection.cursor() as cursor:
            self._tenant(cursor)
            if proposed is not None:
                cursor.execute('INSERT INTO waycon_runtime.accepted VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING',
                    (*identity, proposed, sha256(proposed).hexdigest()))
            cursor.execute('SELECT payload,digest FROM waycon_runtime.accepted WHERE org_id=%s AND run_id=%s AND camera_id=%s AND track_id=%s', identity)
            row = cursor.fetchone()
            if row is None: return None
            raw = bytes(row[0])
            if sha256(raw).hexdigest() != row[1] or (proposed is not None and raw != proposed):
                raise ValueError('accepted_projection_conflict')
            return raw
