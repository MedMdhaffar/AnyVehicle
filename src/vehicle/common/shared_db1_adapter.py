"""Independent service transactions over one shared PostgreSQL vehicle parent."""
from dataclasses import replace
from hashlib import sha256

from psycopg import sql

from .db1_adapter import DB1Adapter, DeliveryConflict, HistoryMismatch, ReferenceRejected, require, one
from .db1_rows import FrozenJSON


class SharedDB1Adapter(DB1Adapter):
    run_detector_column='detector_model_key'

    def __init__(self, *, service, **kwargs):
        if service not in ('plate','attributes'):raise ValueError('unknown_recognition_service')
        self.service=service
        super().__init__(**kwargs)

    def validate_references(self,cursor,entry,resolutions):
        super().validate_references(cursor,entry,resolutions)
        run=one(cursor,'dim_run','run_key',resolutions.run.run_key)
        require(run['model_key'] is None,ReferenceRejected,'shared run must not claim a single service group')
        allowed={'fact_vehicle','fact_plate_read'} if self.service=='plate' else {'fact_vehicle','fact_vehicle_colour','fact_vehicle_make'}
        for fact in entry.construction.ready_rows:
            require(fact.row_kind in allowed,ReferenceRejected,'cross-service fact rejected')
            if fact.row_kind!='fact_vehicle':
                model=one(cursor,'dim_model','model_key',fact.sql.value()['model_key'])
                require(model['models_id']==(1 if self.service=='plate' else 2),ReferenceRejected,'model service group mismatch')

    def _verify_parent(self,cursor,fact):
        # Plate owns lifetime/identity, attributes owns the classified type.
        row=fact.sql.value()
        if self.service=='plate':
            row.pop('class_key');row.pop('class_conf')
        self._verify_fact(cursor,replace(fact,sql=FrozenJSON.of(row)))

    def _apply(self,cursor,entry,payload):
        identity=entry.logical_identity.canonical
        org=entry.logical_identity.value()[0]
        lock=int.from_bytes(sha256(b'vehicle:'+identity).digest()[:8],'big',signed=True)
        cursor.execute('SELECT pg_advisory_xact_lock(%s)',(lock,))
        # Historical joined deliveries remain protected; never reinterpret them.
        cursor.execute('SELECT 1 FROM db1_delivery.acceptance WHERE org_id=%s AND logical_identity=%s',(org,identity))
        require(cursor.fetchone() is None,HistoryMismatch,'legacy joined acceptance requires reviewed reconciliation')
        scope=entry.logical_identity.value()
        cursor.execute('''SELECT 1 FROM waycon_runtime.accepted
            WHERE org_id=%s AND run_id=%s AND camera_id=%s AND track_id=%s''',tuple(scope))
        require(cursor.fetchone() is None,HistoryMismatch,'legacy frozen projection requires reviewed reconciliation')
        cursor.execute('SELECT payload,digest FROM waycon_runtime.service_acceptance WHERE org_id=%s AND service=%s AND identity=%s',
            (org,self.service,identity))
        prior=cursor.fetchone();digest=sha256(payload).hexdigest()
        facts=entry.construction.ready_rows;parent=facts[0]
        if prior:
            require(bytes(prior[0])==payload and prior[1]==digest,DeliveryConflict,'service acceptance payload conflict')
            self._verify_parent(cursor,parent)
            actual=one(cursor,'fact_vehicle','uid',parent.sql.value()['uid'])
            require(actual['models_id'] is None,HistoryMismatch,'stored parent group changed')
            for fact in facts[1:]:
                self._verify_fact(cursor,fact)
                row=one(cursor,fact.row_kind,'uid',fact.sql.value()['uid'])
                require(row['models_id']==(1 if self.service=='plate' else 2),HistoryMismatch,'stored result group changed')
            return 'identical'
        row=parent.sql.value()
        cursor.execute('SELECT vehicle_id FROM public.fact_vehicle WHERE run_key=%s AND track_id=%s',(row['run_key'],row['track_id']))
        existing=cursor.fetchone()
        if existing:
            cursor.execute('SELECT 1 FROM waycon_runtime.service_acceptance WHERE org_id=%s AND identity=%s',(org,identity))
            require(cursor.fetchone() is not None,HistoryMismatch,'vehicle exists without service acceptance')
            # Check all shared fields before allowing attributes to enrich type.
            common={k:v for k,v in row.items() if k not in ('class_key','class_conf')}
            self._verify_fact(cursor,replace(parent,sql=FrozenJSON.of(common)))
            actual=one(cursor,'fact_vehicle','vehicle_id',existing[0])
            require(actual['models_id'] is None,HistoryMismatch,'vehicle is not a shared parent')
            if self.service=='attributes':
                cursor.execute('UPDATE public.fact_vehicle SET class_key=%s,class_conf=%s WHERE vehicle_id=%s',
                    (row['class_key'],row['class_conf'],existing[0]))
        else:
            self._insert(cursor,'fact_vehicle',dict(row,models_id=None))
        for fact in facts[1:]:
            row=fact.sql.value()
            cursor.execute(sql.SQL('SELECT 1 FROM public.{} WHERE uid=%s').format(sql.Identifier(fact.row_kind)),(row['uid'],))
            require(cursor.fetchone() is None,HistoryMismatch,'result exists without service acceptance')
            self._insert(cursor,fact.row_kind,dict(row,models_id=1 if self.service=='plate' else 2))
        cursor.execute('INSERT INTO waycon_runtime.service_acceptance VALUES(%s,%s,%s,%s,%s)',
            (org,self.service,identity,payload,digest))
        return 'new'

    @staticmethod
    def _insert(cursor,table,row):
        cursor.execute(sql.SQL('INSERT INTO public.{} ({}) VALUES ({})').format(sql.Identifier(table),
            sql.SQL(',').join(map(sql.Identifier,row)),sql.SQL(',').join(sql.Placeholder() for _ in row)),tuple(row.values()))
