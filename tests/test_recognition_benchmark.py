"""Baseline observer tests; no models, Redis or PostgreSQL are executed."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from vehicle.common import recognition_benchmark as module


class BenchmarkTests(unittest.TestCase):
    def test_disabled_execution_preserves_return_and_does_not_install(self):
        with patch.dict(os.environ, {'WAYCON_BENCHMARK': '0'}), patch.object(module.Benchmark, 'install') as install:
            value = object()
            self.assertIs(module.execute(lambda directory: value, '/unused'), value)
            install.assert_not_called()

    def test_failed_span_is_counted_and_exception_is_preserved(self):
        observer = module.Benchmark('/unused')
        with patch.object(module.time, 'perf_counter', side_effect=[10, 12]):
            with self.assertRaisesRegex(ValueError, 'same failure'):
                with observer.span('decode'):
                    raise ValueError('same failure')
        self.assertEqual(observer.metrics['decode'], dict(count=1, seconds=2, max_seconds=2))

    def test_queue_tracks_waiting_running_cancellation_and_results(self):
        observer = module.Benchmark('/unused')
        entered, release = threading.Event(), threading.Event()
        def slow():
            entered.set()
            if not release.wait(5):
                raise RuntimeError('test release missing')
            return 'unchanged'
        with ThreadPoolExecutor(max_workers=1) as executor:
            observer.executor(executor)
            first = executor.submit(slow)
            try:
                self.assertTrue(entered.wait(5))
                cancelled = executor.submit(lambda: 'cancelled')
                third = executor.submit(lambda: 42)
                self.assertEqual(observer.queued, 2)
                self.assertEqual(observer.outstanding, 3)
                self.assertTrue(cancelled.cancel())
                release.set()
                self.assertEqual(first.result(timeout=5), 'unchanged')
                self.assertEqual(third.result(timeout=5), 42)
            finally:
                release.set()
        observer.restore()
        self.assertEqual((observer.queued, observer.outstanding), (0, 0))
        self.assertEqual(observer.peak_queued, 2)
        self.assertEqual(observer.metrics['queue.plate_executor.wait']['count'], 2)

    def test_report_realtime_ratio_only_for_complete_input(self):
        with tempfile.TemporaryDirectory() as directory:
            observer = module.Benchmark(directory)
            observer.observed['source_metadata'] = dict(fps=25, declared_frames=100)
            (Path(directory) / 'status.json').write_text(json.dumps(dict(
                full_video_complete=True, decoded_frames=100, analyzed_frames=50)))
            with patch.object(module.time, 'perf_counter', return_value=observer.started + 8):
                observer.finish(0)
            report = json.loads((Path(directory) / 'benchmark.json').read_text())
            self.assertEqual(report['video_duration_seconds'], 4)
            self.assertEqual(report['realtime_speed'], .5)
            self.assertEqual(report['wall_per_video_second'], 2)
            self.assertEqual(report['decoded_fps'], 12.5)
            (Path(directory) / 'status.json').write_text('{"full_video_complete":false}')
            observer.finish(1)
            report = json.loads((Path(directory) / 'benchmark.json').read_text())
            self.assertIsNone(report['realtime_speed'])

    def test_instance_wrapper_restores_class_method_and_counts_failed_call(self):
        class Target:
            def run(self):
                raise ValueError('native failure')
        target = Target()
        observer = module.Benchmark('/unused')
        observer.patch(target, 'run', 'native')
        try:
            with self.assertRaisesRegex(ValueError, 'native failure'):
                target.run()
            self.assertEqual(observer.metrics['native']['count'], 1)
        finally:
            observer.restore()
        self.assertNotIn('run', vars(target))

    def test_enabled_exception_still_writes_report_and_restores(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'WAYCON_BENCHMARK': '1'}):
            with patch.object(module.Benchmark, 'install'):
                with self.assertRaisesRegex(RuntimeError, 'original'):
                    module.execute(lambda directory: (_ for _ in ()).throw(RuntimeError('original')), directory)
            report = json.loads((Path(directory) / 'benchmark.json').read_text())
            self.assertEqual(report['exit_code'], 1)
            self.assertIsNone(module._active)

    def test_real_hooks_observe_operational_metrics_without_sqlite(self):
        from vehicle.common.runtime_metrics import RuntimeMetrics
        original = RuntimeMetrics.observe
        with tempfile.TemporaryDirectory() as directory:
            observer = module.Benchmark(directory)
            try:
                observer.install()
                metrics = RuntimeMetrics()
                metrics.observe('test_model', .0125)
                self.assertEqual(metrics.snapshot()['test_model']['count'], 1)
                self.assertEqual(observer.metrics['operational.test_model']['seconds'], .0125)
                self.assertNotIn('evidence.sqlite_transaction', observer.metrics)
            finally:
                observer.restore()
        self.assertIs(RuntimeMetrics.observe, original)


if __name__ == '__main__':
    unittest.main()
