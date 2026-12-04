"""CPU gallery matching using the unchanged frozen ReferenceIndex policy."""
from functools import lru_cache
from hashlib import file_digest
import os
from pathlib import Path
from urllib.parse import urlsplit, unquote


@lru_cache(maxsize=8)
def _load(path, digest, metadata_digest, signature):
    from ..recognition.plate.license_plate_plugin.reference_index import ReferenceIndex
    path=Path(path)
    for source,expected in ((path,digest),(path.with_suffix('.json'),metadata_digest)):
        with source.open('rb') as stream:
            if file_digest(stream,'sha256').hexdigest()!=expected:
                raise ValueError('runtime_gallery_digest')
    return ReferenceIndex.load(path)


def match(inference):
    import numpy as np
    gallery=inference['gallery']
    uri=urlsplit(gallery['uri'])
    if uri.scheme!='file' or uri.netloc:
        raise ValueError('mounted_runtime_gallery_required')
    path=Path(unquote(uri.path)).resolve(strict=True)
    root=Path(os.environ['WAYCON_ARTIFACT_ROOT']).resolve(strict=True)
    if not path.is_relative_to(root) or path.is_symlink() or not path.with_suffix('.json').resolve().is_relative_to(root):
        raise ValueError('runtime_gallery_outside_artifact_root')
    signature=tuple((p.stat().st_ino,p.stat().st_size,p.stat().st_mtime_ns,p.stat().st_ctime_ns)
        for p in (path,path.with_suffix('.json')))
    index=_load(str(path),gallery['sha256'],gallery['metadata_sha256'],signature)
    return index.match(np.asarray(inference['query'],dtype=np.float32).reshape(-1),
        exclude_ids=inference['exclude_reference_ids'],exclude_groups=inference['exclude_groups'],
        tie_tolerance=float(inference['tie_tolerance']))
