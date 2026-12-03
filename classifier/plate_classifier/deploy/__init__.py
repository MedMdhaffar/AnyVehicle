"""Code copied into AnyVehicle. Needs only numpy, Pillow and onnxruntime(-gpu).

    from .cnn_classifier import CnnPlateClassifier   # imports onnxruntime when constructed
"""
from .labels import DATASET_CLASSES, OTHER, REPO_LABELS, to_model_class
from .preprocess import (INPUT_HEIGHT, INPUT_WIDTH, PAD_RGB, PREPROCESS_VERSION, letterbox, preprocess_bgr,
                         preprocess_pil)

__all__ = ["DATASET_CLASSES", "OTHER", "REPO_LABELS", "to_model_class", "INPUT_HEIGHT", "INPUT_WIDTH",
           "PAD_RGB", "PREPROCESS_VERSION", "letterbox", "preprocess_bgr", "preprocess_pil"]
