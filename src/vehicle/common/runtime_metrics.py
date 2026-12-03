"""Bounded operational statistics. No evaluation records, SQL or image capture."""
import threading
import time
from contextlib import contextmanager


def without_measurements(value):
    """Keep inference evidence, not per-attempt performance/evaluation records."""
    if isinstance(value, dict):
        return {key:without_measurements(item) for key,item in value.items()
            if key not in {'timing','seconds','recognition_seconds','quality_seconds'}
            and not key.endswith('_ms')}
    if isinstance(value, (list, tuple)):
        return [without_measurements(item) for item in value]
    return value


class RuntimeMetrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.stages = {}

    def observe(self, stage, seconds, *, failed=False):
        with self.lock:
            value = self.stages.setdefault(stage, dict(count=0, seconds=0.0, max_seconds=0.0, errors=0))
            value['count'] += 1
            value['seconds'] += seconds
            value['max_seconds'] = max(value['max_seconds'], seconds)
            value['errors'] += int(failed)

    @contextmanager
    def span(self, stage):
        start, failed = time.perf_counter(), False
        try:
            yield
        except BaseException:
            failed = True
            raise
        finally:
            self.observe(stage, time.perf_counter() - start, failed=failed)

    def snapshot(self):
        with self.lock:
            return {key: dict(value) for key, value in self.stages.items()}
