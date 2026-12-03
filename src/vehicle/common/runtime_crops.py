"""Required crops only. Lossless bounded retention; no evaluation/debug writer."""
from hashlib import sha256
from pathlib import Path
import os
import threading


def durable_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name(path.name + '.pending')
    with temporary.open('wb') as stream:
        os.chmod(temporary, 0o600)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class RequiredCropStore:
    def __init__(self, directory, *, max_bytes=128 * 1024 * 1024):
        self.directory, self.max_bytes = Path(directory), max_bytes
        self.bytes = 0
        self.lock = threading.Lock()
        self.counter = 0

    def retain(self, pixels):
        import cv2
        digest = sha256(pixels.tobytes()).hexdigest()
        item = dict(sha256=digest, shape=list(pixels.shape))
        with self.lock:
            if self.bytes + pixels.nbytes <= self.max_bytes:
                item['pixels'] = pixels.copy()
                self.bytes += item['pixels'].nbytes
            else:
                self.counter += 1
                item['path'] = self.directory / 'required-spill' / f'{self.counter}.png'
                ok, encoded = cv2.imencode('.png', pixels)
                if not ok:
                    raise RuntimeError('required_crop_encoding_failed')
                durable_bytes(item['path'], encoded.tobytes())
        return item

    def read(self, item):
        if 'pixels' in item:
            return item['pixels']
        import cv2
        pixels = cv2.imread(str(item['path']))
        if pixels is None or sha256(pixels.tobytes()).hexdigest() != item['sha256']:
            raise RuntimeError('required_crop_changed')
        return pixels

    def release(self, item):
        with self.lock:
            pixels = item.pop('pixels', None)
            if pixels is not None:
                self.bytes -= pixels.nbytes
            if 'path' in item:
                item['path'].unlink(missing_ok=True)


class RuntimePlateStore:
    """Preserve published crop_path references without prediction/debug JSONL."""
    def __init__(self, directory):
        self.directory = Path(directory)

    def capture(self, result, crop):
        if result.model_version == 'not_run':
            return result  # Scheduling expiry has no published model crop.
        import cv2
        target = self.directory / 'crops' / (result.sample_id + '.jpg')
        ok, encoded = cv2.imencode('.jpg', crop)
        if not ok:
            raise RuntimeError('required_plate_crop_encoding_failed')
        durable_bytes(target, encoded.tobytes())
        evidence = dict(result.evidence, crop_reference=dict(uri=target.resolve().as_uri(),
            sha256=sha256(encoded.tobytes()).hexdigest(), bytes=len(encoded)))
        return result.model_copy(update={'crop_path': str(target), 'evidence':evidence})

    def record_event(self, payload):
        # Scheduling outcomes remain in the in-memory recognition state/result.
        pass

    def mark_track_final(self, sample_id):
        pass
