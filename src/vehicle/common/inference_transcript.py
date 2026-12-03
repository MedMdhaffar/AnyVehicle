"""Raw model-return transcripts for CPU policy replay, never image pixels."""
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from copy import deepcopy
import threading


class InferenceTranscript:
    def __init__(self):
        self.local = threading.local()

    @contextmanager
    def recording(self):
        self.local.calls = []
        try:
            yield self.local.calls
        finally:
            del self.local.calls

    def wrap(self, target, method, kind):
        original = getattr(target, method)
        def invoke(*args, **kwargs):
            calls = getattr(self.local, 'calls', None)
            event = dict(kind=kind, shape=list(args[0].shape))
            try:
                value = original(*args, **kwargs)
            except Exception:
                event['error'] = True
                if calls is not None:
                    calls.append(event)
                raise
            if calls is not None:
                if kind == 'category':
                    # Native text and visual matches suffice; omit model-internal
                    # tensor payloads and producer's category decision.
                    event['value'] = dict(visual=value['visual'],
                        ocr={k: value['ocr'][k] for k in ('raw_text', 'inference_status')},
                        timing=value['timing'])
                    if hasattr(target,'last_inference'):
                        event['value']['inference'] = deepcopy(target.last_inference)
                        event['value']['inference']['gallery'] = target.runtime_gallery
                else:
                    event['value'] = asdict(value) if is_dataclass(value) else value
                calls.append(event)
            return value
        setattr(target, method, invoke)


def replay_plate(attempt, policy, *, require_raw_visual=False):
    """Run the existing CPU policies against raw, ordered model returns.

    A zero-pixel geometry carrier is used only for the original split geometry.
    Every model call is replaced by a transcript lookup with shape validation.
    """
    import numpy as np
    from math import prod
    from types import SimpleNamespace
    from ..recognition.config import plate_config
    from ..recognition.plate.plate_detector import PlateCrop
    from ..recognition.plate.ocr import OCRResult
    from ..recognition.plate.marker_localizer import MarkerLocalization
    from ..recognition.plate.pipeline import analyze_plate_crop
    from ..recognition.plate.policies import PUBLIC_CATEGORY
    from ..recognition.plate.routing import route_plate
    from ..recognition.plate.license_plate_plugin.parser import parse_nt_evidence
    result = deepcopy(attempt['result'])
    calls = iter(result['evidence']['inference_trace'])
    def integer(value):
        if isinstance(value,bool) or value != int(value):raise ValueError('non_integer_inference_geometry')
        return int(value)
    def take(kind, pixels):
        event = next(calls)
        if event['kind'] != kind or event['shape'] != list(pixels.shape):
            raise ValueError('inference_transcript_order_or_shape')
        if event.get('error'):
            raise RuntimeError('recorded_model_failure')
        return deepcopy(event['value'])
    class Reader:
        def read_result(self, pixels):
            value=take('ocr', pixels)
            value['confidence']=float(value['confidence'])
            if value.get('native_confidence') is not None:value['native_confidence']=float(value['native_confidence'])
            return OCRResult(**value)
    class Marker:
        def locate(self, pixels, **kwargs):
            value=take('marker', pixels)
            value['confidence']=float(value['confidence'])
            if value.get('center_x') is not None:value['center_x']=float(value['center_x'])
            if value.get('bbox') is not None:value['bbox']=tuple(integer(v) for v in value['bbox'])
            return MarkerLocalization(**value)
    class Classifier:
        def classify_bgr(self, pixels):
            value = take('category', pixels)
            ocr, visual = value['ocr'], value['visual']
            parsed = parse_nt_evidence(ocr['raw_text']) if ocr['inference_status'] == 'completed' else None
            nt = parsed is not None and parsed['matches']['nt']
            inference = value.get('inference')
            if require_raw_visual and inference is None:
                raise ValueError('raw_visual_inference_missing')
            if not nt and inference is not None:
                from .runtime_gallery import match
                visual = match(inference)
                value['visual'] = visual
            ocr.update(nt_evidence='unavailable' if parsed is None else parsed['decision'],
                       conflicting_categories=[] if parsed is None else parsed['conflicting_categories'])
            value['decision'] = dict(final_category='nt' if nt else visual['visual_category'],
                visual_category=visual['visual_category'], source='ocr_nt_evidence' if nt else 'visual_r2',
                conflict_flag=parsed is not None and parsed['decision'] == 'conflicting',
                ocr_failure_flag=ocr['inference_status'] == 'failed')
            value.setdefault('timing',dict(visual_feature_and_match_seconds=0,ocr_recognition_seconds=0))
            return value
    shape = tuple(integer(v) for v in result['evidence']['engine_input']['shape'])
    if len(shape) != 3 or shape[2] != 3 or min(shape) <= 0 or prod(shape) > 32 * 1024 * 1024:
        raise ValueError('inference_geometry_budget')
    detection = PlateCrop(np.zeros(shape, dtype=np.uint8), tuple(integer(v) for v in result['bbox']),
        float(result['detector_confidence']) if result['detector_confidence'] is not None else None)
    configuration = SimpleNamespace(**{**vars(plate_config()), **policy})
    local = analyze_plate_crop(detection, Reader(), Marker(), classifier=Classifier(), config=configuration)
    if next(calls, None) is not None:
        raise ValueError('inference_transcript_unused_calls')
    category, number = local.classification, local.number
    route = route_plate(detection.crop, local)
    recognized = number.outcome == 'recognized'
    result.update(classification=category.model_dump(mode='json') if category else None,
        number=number.model_dump(mode='json'), predicted_category=category.final_category if category else None,
        category_decision_source=category.decision_source if category else None,
        plate_category=PUBLIC_CATEGORY.get(category.final_category, 'unknown') if category else 'unknown',
        normalized_number=number.normalized_number, recognition_status=number.outcome,
        recognition_policy=number.policy, registration_fields=number.fields, unresolved_reason=number.reason,
        plate_text_raw=local.raw_ocr, plate_text_normalized=number.normalized_number,
        text_confidence=local.ocr_confidence, route=route.route, route_confidence=route.confidence,
        route_reason=route.reason, status='accepted' if recognized else number.outcome,
        source='local_ocr' if local.raw_ocr else 'none',model_version='PP-OCRv6_medium_rec',
        category_confidence=(min(local.ocr_confidence,local.marker_confidence)
            if number.policy=='tunis_private' else local.ocr_confidence) if recognized else 0,
        marker=dict(detected=local.marker_detected,reliable=local.marker_reliable,
            confidence=local.marker_confidence,bbox=local.marker_bbox),
        warning=local.parser_reason if number.outcome=='error' else number.reason)
    output = deepcopy(attempt)
    output['result'] = result
    return output
