"""Process-local fail-closed guard for inference workers and CPU consumers."""
import sys

_installed=False


def install():
    global _installed
    if _installed:return
    def audit(event, args):
        if event == 'sqlite3.connect':
            raise RuntimeError('sqlite_forbidden_in_shared_runtime')
    sys.addaudithook(audit)
    _installed=True
