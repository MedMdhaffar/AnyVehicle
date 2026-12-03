"""Reusable Tunisian plate-category classification package."""

from .config import PluginConfig, load_config, load_default_config
from .errors import PluginError
from .parser import normalize_arabic_marker, parse_nt_evidence


def __getattr__(name):
    # CPU consumers import the parser without importing torch/model owners.
    if name == 'PlateCategoryClassifier':
        from .classifier import PlateCategoryClassifier
        return PlateCategoryClassifier
    if name == 'ReferenceIndex':
        from .reference_index import ReferenceIndex
        return ReferenceIndex
    raise AttributeError(name)

__all__ = [
    "PlateCategoryClassifier",
    "PluginConfig",
    "PluginError",
    "ReferenceIndex",
    "load_config",
    "load_default_config",
    "normalize_arabic_marker",
    "parse_nt_evidence",
]

__version__ = "0.1.0"

