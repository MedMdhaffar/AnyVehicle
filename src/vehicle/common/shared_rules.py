"""CPU-only authoritative service decisions over model-return events."""
from copy import deepcopy
from functools import lru_cache

from .inference_transcript import replay_plate
from .runtime_metrics import without_measurements


@lru_cache(maxsize=16)
def _codec(org, namespace):
    from .recognition_transport import RecognitionCodec
    return RecognitionCodec(org,namespace)


def project(service, evidence, *, namespace):
    from .recognition_transport import aggregate
    codec=_codec(evidence['life']['context']['org_id'],namespace)
    if service == 'plate':
        from types import SimpleNamespace
        from ..recognition.plate.run_video_prototype import TrackState
        from ..recognition.plate.schemas import UnifiedPlateResult
        policy = evidence['models'].get('inference_policy', evidence['models']['plate_policy'])
        gain = float(evidence['models']['plate_cache_policy']['replacement_confidence_gain'])
        plates = []
        winners = {}
        for attempt in evidence['plates']:
            track = attempt['plate_track_id']
            if track not in winners:
                state = TrackState(track,0,0)
                for result in attempt['result']['evidence']['cache_history']:
                    replayed = replay_plate({'result':result},policy,require_raw_visual=True)['result']
                    state.record_attempt(SimpleNamespace(result=UnifiedPlateResult.model_validate(replayed)),gain)
                winners[track] = state.final_result.sample_id if state.final_result else None
            item = replay_plate(attempt,policy,require_raw_visual=True)
            item['selected'] = item['result']['sample_id'] == winners[track]
            plates.append(item)
        source=deepcopy(evidence);source['plates']=plates
        return without_measurements(dict(plates=plates,bundle=aggregate(source,codec,domain='plate')))
    if service != 'attributes':
        raise ValueError('unknown_recognition_service')
    from ..recognition.attributes.manufacturer.schemas import parse_result
    attributes = deepcopy(evidence['attributes'])
    successful = []
    for attempt in attributes['recognition_evidence']:
        if 'model_output' in attempt:
            # Apply the same taxonomy/normalization to the raw model JSON.
            attempt['result'] = parse_result(attempt.pop('model_output')).to_dict()
            successful.append(attempt)
    selected = successful[-1]['result'] if successful else {}
    attributes.update(manufacturer=selected.get('manufacturer','unknown'),
        vlm_vehicle_type=selected.get('vehicle_type','unknown'), color=selected.get('color','unknown'))
    attributes['recognition_attempts'] = len(attributes['recognition_evidence'])
    attributes['supporting_crops'] = len(successful)
    attributes['decision_source'] = 'local_lfm' if successful else 'none'
    if successful:
        attributes['recognition_status'] = 'recognized' if any(selected.get(key,'unknown')!='unknown'
            for key in ('manufacturer','vehicle_type','color')) else 'unknown'
    else:
        attributes['recognition_status'] = 'disabled' if not evidence['attributes_enabled'] else 'error' if attributes['recognition_evidence'] else 'unknown'
    source=deepcopy(evidence);source['attributes']=attributes
    return dict(attributes=attributes,bundle=aggregate(source,codec,domain='attributes'))


def combine(evidence, plate, attributes):
    result = deepcopy(evidence)
    result['plates'] = plate['plates']
    result['attributes'] = attributes['attributes']
    return result


def join_bundles(plate, attributes):
    first,second=attributes['bundle'],plate['bundle']
    if (first['schema_version'],first['org_id']) != (second['schema_version'],second['org_id']):
        raise ValueError('service_bundle_scope_conflict')
    return dict(schema_version=first['schema_version'],org_id=first['org_id'],
        facts=first['facts']+second['facts'],omissions=first['omissions']+second['omissions'])
