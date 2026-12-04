"""Select the interpreter environment's C++ runtime before native imports.

OpenCV/torch can otherwise load the older system libstdc++ before Conda ICU
(an indirect llama_cpp dependency), causing a CXXABI import failure. This loads
no inference models and opens no databases. Nothing in the environment is edited.
"""
import ctypes
from pathlib import Path
import sys

_runtime=None


def prepare():
    global _runtime
    if _runtime is None:
        for prefix in (sys.prefix,sys.base_prefix):
            library=Path(prefix)/'lib/libstdc++.so.6'
            if library.is_file():
                _runtime=ctypes.CDLL(str(library.resolve()),mode=ctypes.RTLD_GLOBAL)
                break
    return _runtime
