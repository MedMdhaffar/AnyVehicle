"""Pure accepted delivery DTO/serializer shared with the historical outbox.

The byte format remains db1-local-outbox-v1 for adapter receipt compatibility;
using this DTO neither imports nor opens a SQLite target.
"""
from dataclasses import dataclass
from contracts.db1.reference import canonical_json_bytes
from .db1_rows import FrozenJSON, Construction


@dataclass(frozen=True, slots=True)
class AcceptedEntry:
    sequence: int
    logical_identity: FrozenJSON
    construction: Construction
    stored_bytes: int
    acceptance: str = 'accepted_pending_transport'



def _pack(identity, construction):
    facts = []
    for fact in construction.facts:
        channels = {}
        for name in ('delivery', 'sql', 'diagnostic', 'metadata'):
            value = getattr(fact, name)
            channels[name] = None if value is None else dict(
                canonical=value.canonical.decode('utf-8'), sha256=value.digest)
        facts.append(dict(row_kind=fact.row_kind, **channels,
                          issues=list(fact.issues), retry=fact.retry,
                          decision='row' if fact.ready else 'terminal_omission'))
    return canonical_json_bytes(dict(format='db1-local-outbox-v1',
                                    acceptance='accepted_pending_transport',
                                    identity=identity.value(), facts=facts))


def unpack_accepted(raw):
    """Decode a PostgreSQL-retained adapter projection without LocalOutbox."""
    from .redis_scalar.codec import bounded_json
    from .db1_rows.builder import FactResult
    from contracts.db1.reference import strict_loads
    value = bounded_json(raw, max_bytes=16*1024*1024, max_depth=40,
                         max_nodes=300000, max_string=16*1024*1024)
    if value['format'] != 'db1-local-outbox-v1' or value['acceptance'] != 'accepted_pending_transport':
        raise ValueError('accepted_projection_format')
    facts = []
    for record in value['facts']:
        channels = {}
        for key in ('delivery','sql','diagnostic','metadata'):
            item = record[key]
            channels[key] = None if item is None else FrozenJSON.of(strict_loads(item['canonical']))
            if item is not None and channels[key].digest != item['sha256']:
                raise ValueError('accepted_channel_digest')
        facts.append(FactResult(record['row_kind'], **channels,
            issues=tuple(record['issues']), retry=record['retry']))
    entry = AcceptedEntry(1, FrozenJSON.of(value['identity']), Construction(tuple(facts)), len(raw))
    if _pack(entry.logical_identity, entry.construction) != raw:
        raise ValueError('accepted_projection_canonical')
    return entry

