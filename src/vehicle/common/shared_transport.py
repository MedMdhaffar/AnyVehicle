"""Versioned producer/consumer transport; never owns the Redis server."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import time
from uuid import UUID, uuid5

from contracts.db1.reference import canonical_json_bytes
from .redis_scalar.codec import bounded_json
from .recognition_transport import scalarize
from .runtime_metrics import without_measurements


def raw_attempt(attempt):
    result = dict(attempt)
    if 'result' in result:
        result['model_output'] = result.pop('result')['raw_output']
    return result


def raw_plate(result):
    fields = ('sample_id','timestamp','bbox','detector_confidence','crop_path',
              'original_image_ref','camera_id','track_id')
    output = {key:result[key] for key in fields if key in result}
    source = result['evidence']
    evidence = {key:source[key] for key in ('engine_input','inference_trace','engine_operations','quality','crop_reference') if key in source}
    if 'cache_history' in source:
        evidence['cache_history'] = [raw_plate(item) for item in source['cache_history']]
    output['evidence'] = evidence
    return output


def producer_body(kind, body):
    """Do not publish the engine planner's provisional CPU decisions."""
    from copy import deepcopy
    body = deepcopy(body)
    def plate(item):
        return {**{key:value for key,value in item.items() if key not in ('result','selected')},
                'result':raw_plate(item['result'])}
    if kind == 'attributes.inferred': body['data']['attempt'] = raw_attempt(body['data']['attempt'])
    if kind == 'plate.inferred': body['data']['attempt'] = plate(body['data']['attempt'])
    if kind == 'track.sealed':
        snapshot=body['evidence']
        attrs=snapshot['attributes']
        snapshot['attributes'] = dict(recognition_evidence=[raw_attempt(item) for item in attrs['recognition_evidence']],
            recognition_failure=attrs.get('recognition_failure',''),crop_quality=attrs.get('crop_quality',{}))
        snapshot['plates'] = [plate(item) for item in snapshot['plates']]
    return body

VERSION = 'waycon-inference-v4'
GROUPS = ('waycon-plate-v4', 'waycon-attributes-v4')
KINDS = ('run.started', 'run.models', 'track.opened', 'attributes.inferred', 'plate.inferred',
         'track.closed', 'track.sealed', 'run.ended')

PUBLISH = '''
local previous=redis.call('GET',KEYS[2])
if previous then
 if string.sub(previous,1,64)~=ARGV[1] then return redis.error_reply('EVENT_CONFLICT') end
 return string.sub(previous,66)
end
if redis.call('XLEN',KEYS[1])>=tonumber(ARGV[3]) then return redis.error_reply('BROKER_BACKPRESSURE') end
local id=redis.call('XADD',KEYS[1],'*','json',ARGV[2])
redis.call('SET',KEYS[2],ARGV[1]..'|'..id,'EX',ARGV[4])
return id
'''

ACK = '''
local group=ARGV[1]
if group~='waycon-plate-v4' and group~='waycon-attributes-v4' then return redis.error_reply('WRONG_GROUP') end
local acked=redis.call('XACK',KEYS[1],group,ARGV[2])
if acked==0 then return 0 end
local flag=group=='waycon-plate-v4' and 1 or 2
local old=tonumber(redis.call('HGET',KEYS[2],ARGV[2]) or '0')
local state=bit.bor(old,flag)
if state==3 then
 redis.call('XDEL',KEYS[1],ARGV[2])
 redis.call('HDEL',KEYS[2],ARGV[2])
else
 redis.call('HSET',KEYS[2],ARGV[2],state)
end
return acked
'''


@dataclass(frozen=True)
class SharedSettings:
    redis_url: str
    org_id: str
    namespace: str
    artifact_root: Path
    max_pending: int = 50000
    retry_seconds: float = 30

    def __post_init__(self):
        UUID(self.org_id);UUID(self.namespace)
        if self.max_pending < 1 or not 0 < self.retry_seconds <= 300:
            raise ValueError('bounded_publisher_configuration')

    @classmethod
    def from_env(cls):
        return cls(os.environ['WAYCON_REDIS_URL'], str(UUID(os.environ['WAYCON_ORG_ID'])),
            str(UUID(os.environ['WAYCON_IDENTITY_NAMESPACE'])),
            Path(os.environ['WAYCON_ARTIFACT_ROOT']).expanduser().resolve())

    @property
    def stream(self):
        return 'waycon:{' + self.org_id + '}:inference:v4'

    def client(self):
        import redis
        return redis.Redis.from_url(self.redis_url, socket_timeout=5, socket_connect_timeout=5)


def check_server(client):
    """Verify rather than change operator-owned persistence settings."""
    expected = {'appendonly': 'yes', 'appendfsync': 'always', 'maxmemory-policy': 'noeviction',
                'no-appendfsync-on-rewrite': 'no'}
    for key, value in expected.items():
        actual = client.config_get(key)
        observed = actual.get(key, actual.get(key.encode()))
        if isinstance(observed, bytes): observed = observed.decode()
        if observed != value:
            raise RuntimeError('shared_redis_persistence_required:' + key)
    limit=client.config_get('maxmemory')
    if int(limit.get('maxmemory',limit.get(b'maxmemory',0))) <= 0:
        raise RuntimeError('shared_redis_bounded_maxmemory_required')
    if client.info('persistence').get('aof_last_write_status') != 'ok':
        raise RuntimeError('shared_redis_aof_unhealthy')
    if client.info('replication').get('role') != 'master':
        raise RuntimeError('shared_redis_writable_primary_required')


def ensure_groups(client, stream):
    from redis.exceptions import ResponseError
    for group in GROUPS:
        try:
            client.xgroup_create(stream, group, id='0-0', mkstream=True)
        except ResponseError as error:
            if not str(error).startswith('BUSYGROUP'):
                raise


def event_id(event, namespace):
    key = [VERSION, event['org_id'], event['run_id'], event['camera_id'], event['track_id'],
           event['kind'], event['sequence']]
    return str(uuid5(UUID(namespace), canonical_json_bytes(key).decode()))


def encode_event(settings, *, run_id, camera_id, track_id, kind, sequence, body):
    value = dict(schema_version=VERSION, org_id=settings.org_id, run_id=run_id,
        camera_id=camera_id, track_id=track_id, kind=kind, sequence=sequence,
        body=without_measurements(scalarize(producer_body(kind,body))))
    value['event_id'] = event_id(value, settings.namespace)
    raw = canonical_json_bytes(value)
    decode_event(raw, settings)
    return raw


def decode_event(raw, settings):
    value = bounded_json(raw, max_bytes=8 * 1024 * 1024, max_depth=40,
                         max_nodes=300000, max_string=65536)
    if set(value) != {'schema_version','org_id','run_id','camera_id','track_id','kind','sequence','body','event_id'}:
        raise ValueError('inference_envelope_fields')
    if value['schema_version'] != VERSION or value['kind'] not in KINDS or value['org_id'] != settings.org_id:
        raise ValueError('inference_version_kind_or_tenant')
    if type(value['sequence']) is not int or value['sequence'] < 1 or type(value['track_id']) is not int or value['track_id'] < 0:
        raise ValueError('inference_sequence_or_track')
    if not all(isinstance(value[key],str) and 0 < len(value[key]) <= 100 for key in ('run_id','camera_id')) or not isinstance(value['body'], dict):
        raise ValueError('inference_identity_or_body')
    if max(value['track_id'],value['sequence']) > 2**63-1:
        raise ValueError('inference_integer_limit')
    if value['kind'].startswith('run.') != (value['track_id'] == 0):
        raise ValueError('inference_run_or_track_scope')
    if value['event_id'] != event_id(value, settings.namespace):
        raise ValueError('inference_event_identity')
    return value


class SharedPublisher:
    def __init__(self, settings, client=None):
        self.settings = settings
        self.client = client or settings.client()
        check_server(self.client)
        ensure_groups(self.client, settings.stream)
        self.published = self.retries = 0

    def publish(self, raw):
        from redis.exceptions import RedisError
        event = decode_event(raw, self.settings)
        digest = sha256(raw).hexdigest()
        key = self.settings.stream + ':event:' + event['event_id']
        deadline, delay = time.monotonic() + self.settings.retry_seconds, .05
        while True:
            try:
                result = self.client.eval(PUBLISH, 2, self.settings.stream, key,
                    digest, raw, self.settings.max_pending, 7 * 86400)
                self.published += 1
                return result
            except RedisError as error:
                if 'EVENT_CONFLICT' in str(error):
                    raise RuntimeError('inference_event_conflict') from None
                if time.monotonic() >= deadline:
                    raise RuntimeError('required_publication_unconfirmed') from None
                self.retries += 1
                time.sleep(min(delay, max(0, deadline - time.monotonic())))
                delay = min(1, delay * 2)

    def close(self):
        self.client.close()  # No SHUTDOWN, DEL, expiry or epoch cleanup.


def acknowledge(client, settings, group, entry_id):
    return client.eval(ACK, 2, settings.stream, settings.stream + ':acks', group, entry_id)


def historical_only(directory):
    status=Path(directory)/'status.json'
    if status.exists() and json.loads(status.read_text()).get('runtime_version') == VERSION:
        raise RuntimeError('v4_delivery_requires_shared_consumers_not_legacy_replay')
