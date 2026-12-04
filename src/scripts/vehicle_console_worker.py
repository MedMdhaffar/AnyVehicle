"""Console worker entry point; recognition_run owns normal run execution."""
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def run(directory):
    from vehicle.common.runtime_guard import install
    install()
    from vehicle.common.native_runtime import prepare
    prepare()
    from vehicle.common.recognition_run import run as recognition_run
    return recognition_run(directory)


if __name__=='__main__':
    launch_fd = os.environ.pop('T1_CONSOLE_LAUNCH_FD', None)
    if launch_fd is not None:
        with os.fdopen(int(launch_fd), 'rb') as gate:
            if gate.read(1) != b'1':
                raise SystemExit(1)
    raise SystemExit(run(sys.argv[1]))
