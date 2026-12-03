"""Read platform-approved registrations. No provisioning, DDL or fixtures."""
from datetime import datetime
from pathlib import Path
import json
import re
from uuid import UUID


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
