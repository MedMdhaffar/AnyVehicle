"""Classification metrics, calibration and reports (NumPy only)."""
from __future__ import annotations

import math

import numpy as np


def log_softmax(logits, temperature: float = 1.0) -> np.ndarray:
    z = np.asarray(logits, dtype=np.float64) / float(temperature)
    z = z - z.max(axis=1, keepdims=True)
    return z - np.log(np.exp(z).sum(axis=1, keepdims=True))


def softmax(logits, temperature: float = 1.0) -> np.ndarray:
    return np.exp(log_softmax(logits, temperature))


def nll(logits, labels, temperature: float = 1.0) -> float:
    labels = np.asarray(labels, dtype=np.int64)
    if not len(labels):
        return 0.0
    return float(-log_softmax(logits, temperature)[np.arange(len(labels)), labels].mean())


def fit_temperature(logits, labels, low: float = 0.05, high: float = 20.0, iterations: int = 80) -> float:
    """Temperature that minimises the negative log-likelihood (golden-section search on log T).

    Fit it on REAL validation crops. On near-perfect synthetic data it only learns
    to sharpen and is meaningless."""
    a, b = math.log(low), math.log(high)
    golden = (math.sqrt(5.0) - 1.0) / 2.0
    c, d = b - golden * (b - a), a + golden * (b - a)
    fc, fd = nll(logits, labels, math.exp(c)), nll(logits, labels, math.exp(d))
    for _ in range(iterations):
        if fc < fd:
            b, d, fd = d, c, fc
            c = b - golden * (b - a)
            fc = nll(logits, labels, math.exp(c))
        else:
            a, c, fc = c, d, fd
            d = a + golden * (b - a)
            fd = nll(logits, labels, math.exp(d))
    return float(math.exp((a + b) / 2.0))


def confusion_matrix(y_true, y_pred, num_classes: int) -> np.ndarray:
    matrix = np.zeros((num_classes, num_classes), dtype=np.int64)
    np.add.at(matrix, (np.asarray(y_true, dtype=np.int64), np.asarray(y_pred, dtype=np.int64)), 1)
    return matrix


def per_class(matrix: np.ndarray) -> list[dict]:
    rows = []
    for i in range(len(matrix)):
        tp, support, predicted = matrix[i, i], matrix[i].sum(), matrix[:, i].sum()
        precision = tp / predicted if predicted else 0.0
        recall = tp / support if support else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        rows.append(dict(precision=float(precision), recall=float(recall), f1=float(f1), support=int(support)))
    return rows


def expected_calibration_error(probs: np.ndarray, labels, bins: int = 15) -> float:
    labels = np.asarray(labels)
    if not len(labels):
        return 0.0
    confidence, correct = probs.max(axis=1), probs.argmax(axis=1) == labels
    edges, ece = np.linspace(0.0, 1.0, bins + 1), 0.0
    for lo, hi in zip(edges[:-1], edges[1:]):
        mask = (confidence > lo) & (confidence <= hi)
        if mask.any():
            ece += mask.mean() * abs(correct[mask].mean() - confidence[mask].mean())
    return float(ece)


def summarize(logits, labels, classes, temperature: float = 1.0) -> dict:
    """Accuracy, macro-F1 (classes present in the labels), per-class scores, confusion."""
    logits = np.asarray(logits, dtype=np.float64).reshape(-1, len(classes))
    labels = np.asarray(labels, dtype=np.int64)
    probs = softmax(logits, temperature) if len(labels) else np.zeros((0, len(classes)))
    predicted = probs.argmax(axis=1) if len(labels) else np.zeros(0, dtype=np.int64)
    matrix = confusion_matrix(labels, predicted, len(classes))
    rows = per_class(matrix)
    present = [row for row in rows if row["support"]]
    return {
        "count": int(len(labels)),
        "accuracy": float((predicted == labels).mean()) if len(labels) else 0.0,
        "macro_f1": float(np.mean([row["f1"] for row in present])) if present else 0.0,
        "balanced_accuracy": float(np.mean([row["recall"] for row in present])) if present else 0.0,
        "nll": nll(logits, labels, temperature),
        "ece": expected_calibration_error(probs, labels),
        "temperature": float(temperature),
        "per_class": {name: row for name, row in zip(classes, rows)},
        "confusion": matrix.tolist(),
    }


def abstention_table(probs: np.ndarray, labels, thresholds=(0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99)) -> list[dict]:
    """What a minimum-probability rule keeps and rejects (rejected = category_uncertain)."""
    labels = np.asarray(labels)
    confidence = probs.max(axis=1) if len(labels) else np.zeros(0)
    correct = probs.argmax(axis=1) == labels if len(labels) else np.zeros(0, dtype=bool)
    rows = []
    for threshold in thresholds:
        kept = confidence >= threshold
        rows.append(dict(threshold=float(threshold),
                         coverage=float(kept.mean()) if len(labels) else 0.0,
                         accuracy_on_kept=float(correct[kept].mean()) if kept.any() else None,
                         errors_kept=int((kept & ~correct).sum()),
                         errors_rejected=int((~kept & ~correct).sum())))
    return rows


def format_report(summary: dict, classes, title: str = "") -> str:
    width = max(len(name) for name in classes) + 2
    lines = [title] if title else []
    lines.append(f"  images {summary['count']}  accuracy {summary['accuracy']:.4f}  macro-F1 {summary['macro_f1']:.4f}"
                 f"  balanced-acc {summary['balanced_accuracy']:.4f}  NLL {summary['nll']:.4f}"
                 f"  ECE {summary['ece']:.4f}  T {summary['temperature']:.3f}")
    lines.append(f"  {'class':<{width}}{'precision':>10}{'recall':>10}{'f1':>10}{'support':>9}")
    for name in classes:
        row = summary["per_class"][name]
        lines.append(f"  {name:<{width}}{row['precision']:>10.4f}{row['recall']:>10.4f}{row['f1']:>10.4f}{row['support']:>9d}")
    lines.append("  confusion matrix (rows = true class, columns = predicted, same order):")
    for name, row in zip(classes, summary["confusion"]):
        lines.append(f"  {name:<{width}}" + "".join(f"{value:>8d}" for value in row))
    return "\n".join(lines)


def format_abstention(rows: list[dict]) -> str:
    lines = ["  min-prob  coverage  acc-on-kept  errors-kept  errors-rejected"]
    for row in rows:
        acc = "-" if row["accuracy_on_kept"] is None else f"{row['accuracy_on_kept']:.4f}"
        lines.append(f"  {row['threshold']:>8.2f}  {row['coverage']:>8.4f}  {acc:>11}"
                     f"  {row['errors_kept']:>11d}  {row['errors_rejected']:>15d}")
    return "\n".join(lines)
