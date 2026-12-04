"""Native import order must match the worker without enabling SQLite storage."""
from importlib.util import find_spec
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from vehicle.common import native_runtime


class NativeRuntimeTests(unittest.TestCase):
    def test_virtualenv_uses_base_environment_library_once(self):
        with tempfile.TemporaryDirectory() as root:
            base=Path(root)/'base';venv=Path(root)/'venv'
            (base/'lib').mkdir(parents=True)
            library=base/'lib/libstdc++.so.6';library.write_bytes(b'library fixture')
            with patch.object(native_runtime,'_runtime',None), \
                 patch.object(sys,'prefix',str(venv)),patch.object(sys,'base_prefix',str(base)), \
                 patch.object(native_runtime.ctypes,'CDLL') as load:
                native_runtime.prepare();native_runtime.prepare()
                load.assert_called_once_with(str(library.resolve()),mode=native_runtime.ctypes.RTLD_GLOBAL)

    def test_actual_worker_import_order_retains_sqlite_guard_without_loading_models(self):
        if not all(find_spec(name) for name in ('torch','cv2','llama_cpp')):
            self.skipTest('Native runtime packages are not installed')
        code='''
from vehicle.common.runtime_guard import install
install()
from vehicle.common.native_runtime import prepare
prepare()
from vehicle.common.recognition_run import run
import torch,cv2
from llama_cpp.llama_multimodal import LFM25VLChatHandler
import sqlite3
try:
    sqlite3.connect(':memory:')
except RuntimeError as error:
    assert str(error)=='sqlite_forbidden_in_shared_runtime'
else:
    raise AssertionError('SQLite database guard was bypassed')
print('Native imports succeeded; SQLite database access stays blocked; no model constructed')
'''
        result=subprocess.run([sys.executable,'-B','-c',code],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('Native imports succeeded',result.stdout)


if __name__=='__main__':unittest.main()
