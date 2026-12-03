"""Model class names and how they map to AnyVehicle category labels.

Standard library only: shared by training and by the deployed classifier that is
copied into AnyVehicle.
"""
from __future__ import annotations

# Dataset classes in class_id order (1..6), exactly as in dataset/labels.json.
# A trained model stores its own class order in the checkpoint and ONNX sidecar
# JSON; read it from there at runtime instead of assuming this tuple.
DATASET_CLASSES = ("rental", "normal", "rs_fcr", "garde_nationale", "police", "official")

# Optional 7th class for plates outside the six types (diplomatic, dealer,
# military, foreign...). It needs real examples; see train.py --with-other.
OTHER = "other"

# Model class -> AnyVehicle `final_category`.
# tunis / nt / idara / shorta already exist in AnyVehicle. kraa (كراء, rental)
# and haras (الحرس, National Guard) are the proposed new labels.
# None means "no number policy": AnyVehicle reports the plate as category_uncertain.
REPO_LABELS = {
    "normal": "tunis",
    "rs_fcr": "nt",
    "official": "idara",
    "police": "shorta",
    "rental": "kraa",
    "garde_nationale": "haras",
    OTHER: None,
}

# Any name a label file may use -> model class: dataset names, AnyVehicle labels
# and AnyVehicle public categories (schemas.PlateCategory).
ALIASES = {name: name for name in (*DATASET_CLASSES, OTHER)}
ALIASES.update({
    "tunis": "normal", "private": "normal", "tn": "normal",
    "nt": "rs_fcr", "rs": "rs_fcr", "temporary": "rs_fcr",
    "idara": "official", "administrative": "official", "administration": "official",
    "shorta": "police",
    "kraa": "rental",
    "haras": "garde_nationale", "national_guard": "garde_nationale",
    "diplomatic": OTHER, "military": OTHER, "foreign": OTHER,
})


def to_model_class(name) -> str | None:
    """Normalise a label from any source to a model class name, or None if unknown."""
    if name is None:
        return None
    return ALIASES.get(str(name).strip().lower())
