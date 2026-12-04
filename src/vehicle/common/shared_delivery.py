"""Join CPU decisions and reuse the production DB1 transaction/identity rules."""
from .db1_adapter import TrustedTenant, DB1Adapter
from .db1_consumer import NaturalConsumer
from .db1_delivery import _pack, unpack_accepted
from .recognition_transport import RecognitionCodec,ResolvedRecognitionCodec
from .runtime_registration import AutomaticRegistrations


class ProductionDelivery:
    def __init__(self, settings, state, registrations=None):
        self.settings, self.state, self.registrations = settings, state, registrations
        self.codec = RecognitionCodec(settings.org_id, settings.namespace)
        self.registrar = AutomaticRegistrations(settings,registrations)
        self.adapter = DB1Adapter(validation=self.codec.validation,
            allow_development_intern=state.allow_development_intern)

    def __call__(self, event):
        if event['kind']=='run.started':
            self.registrar.started(self.state.connection,event)
            return
        if event['kind'] != 'track.sealed':
            return
        joined = self.state.joined(event)
        if joined is None:
            # This service's own committed aggregation state is sufficient for
            # its ACK. The second group's seal remains pending through fact commit.
            return
        resolutions = self.registrar.settled(self.state.connection,joined['evidence'],joined['bundle'],self.state.run_source(event))
        tenant = TrustedTenant(resolutions.run.org_id, 'platform-approved recognition registration')
        raw = self.state.accepted(event)
        if raw is None:
            codec=ResolvedRecognitionCodec(self.settings.org_id,self.settings.namespace,**joined)
            delivery = codec.make('db1.delivery.v1', joined['evidence'])
            natural = NaturalConsumer(codec=codec, tenant=tenant,
                trusted_run=event['run_id'], trusted_camera=event['camera_id'], resolutions=resolutions,
                connection_factory=lambda:self.state.connection, environment='production', adapter=self.adapter)
            entry = natural.prepare(delivery)
            raw = self.state.accepted(event, _pack(entry.logical_identity, entry.construction))
        entry = unpack_accepted(raw)
        # deliver() returns only after its PostgreSQL transaction commits; its
        # acceptance history reconciles an ambiguous commit/commit-before-ACK.
        return self.adapter.deliver(self.state.connection, entry, tenant=tenant, resolutions=resolutions)
