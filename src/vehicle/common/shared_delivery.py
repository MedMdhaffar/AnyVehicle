"""Commit each CPU service's facts independently against a shared parent."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256

from contracts.db1.reference import canonical_json_bytes

from .db1_adapter import TrustedTenant
from .db1_consumer import NaturalConsumer
from .recognition_transport import RecognitionCodec,ResolvedRecognitionCodec,aggregate
from .runtime_registration import AutomaticRegistrations
from .shared_db1_adapter import SharedDB1Adapter
from .db1_rows import FrozenJSON
from .db1_delivery import _pack


def service_bundle(service,evidence,decision,codec):
    bundle=deepcopy(decision['bundle'])
    if service=='plate':
        # Parent identity and lifetime do not depend on the attribute service.
        source=deepcopy(evidence)
        source['attributes']=dict(recognition_evidence=[])
        source['attributes_enabled']=False
        parent=aggregate(source,codec,domain='attributes')
        bundle['facts']=parent['facts']+bundle['facts']
        bundle['omissions']+=parent['omissions']
    else:
        if not any(item['domain']=='plate' for item in bundle['omissions']):
            bundle['omissions'].append(dict(domain='plate',reason='disabled_capability'))
    return bundle


class ProductionDelivery:
    def __init__(self, settings, state, registrations=None, *, service):
        self.settings,self.state,self.service=settings,state,service
        self.codec=RecognitionCodec(settings.org_id,settings.namespace)
        self.registrar=AutomaticRegistrations(settings,registrations,shared_parent=True)
        self.adapter=SharedDB1Adapter(service=service,validation=self.codec.validation,
            allow_development_intern=state.allow_development_intern)

    def __call__(self,event):
        if event['kind']=='run.started':
            self.registrar.started(self.state.connection,event)
            return
        if event['kind']!='track.sealed':return
        evidence,decision=self.state.decision(self.service,event)
        source_digest=sha256(canonical_json_bytes(evidence)).hexdigest()
        evidence=deepcopy(evidence)
        field='plates' if self.service=='plate' else 'attributes'
        evidence[field]=decision[field]
        if self.service=='plate':
            evidence['attributes']=dict(manufacturer='unknown',color='unknown',recognition_status='disabled',recognition_evidence=[])
            evidence['attributes_enabled']=False
        else:evidence['plates']=[]
        bundle=service_bundle(self.service,evidence,decision,self.codec)
        resolutions=self.registrar.settled(self.state.connection,evidence,bundle,self.state.run_source(event))
        codec=ResolvedRecognitionCodec(self.settings.org_id,self.settings.namespace,evidence=evidence,bundle=bundle)
        tenant=TrustedTenant(resolutions.run.org_id,'platform-approved recognition registration')
        natural=NaturalConsumer(codec=codec,tenant=tenant,trusted_run=event['run_id'],trusted_camera=event['camera_id'],
            resolutions=resolutions,connection_factory=lambda:self.state.connection,environment='production',adapter=self.adapter)
        entry=natural.prepare(codec.make('db1.delivery.v1',evidence))
        parent=entry.construction.facts[0]
        metadata=dict(parent.metadata.value(),inference_source_sha256=source_digest,service=self.service)
        construction=replace(entry.construction,facts=(replace(parent,metadata=FrozenJSON.of(metadata)),*entry.construction.facts[1:]))
        entry=replace(entry,construction=construction,stored_bytes=len(_pack(entry.logical_identity,construction)))
        # Facts and service receipt commit together before SharedConsumer XACK.
        return self.adapter.deliver(self.state.connection,entry,tenant=tenant,resolutions=resolutions)
