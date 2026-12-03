"""Train the PP-LCNet x0.5 plate-category classifier (PyTorch + timm).

Run from waycon-main/classifier/ (or with PYTHONPATH=classifier from the repository root).

Stage 1, synthetic dataset only:
    python -m plate_classifier.train --data dataset --out runs/stage1

Stage 2, fine-tune with reviewed real crops (see import_anyvehicle_reviews.py):
    python -m plate_classifier.train --data dataset \
        --extra-train /data/real/train.json --real-val /data/real/val.json \
        --init-from runs/stage1/best.pt --epochs 15 --lr 3e-4 --warmup-epochs 0.5 \
        --out runs/stage2

Writes to --out: best.pt (EMA weights + calibrated temperature), last.pt,
history.csv, report.json, train.log and splits/*.json.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import platform
import random
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import timm
import torch
import torch.nn as nn

from .data import PlateDataset, TrainAugment, balanced_sampler, make_loader
from .deploy.labels import OTHER
from .deploy.preprocess import INPUT_HEIGHT, INPUT_WIDTH, PAD_RGB, PREPROCESS_VERSION
from .labelfiles import (class_counts, dataset_classes, limit_per_class, read_label_file,
                         split_samples, write_split_file)
from .metrics import abstention_table, fit_temperature, format_abstention, format_report, softmax, summarize
from .model import PlateClassifier, load_checkpoint, load_matching_weights, save_checkpoint

MIN_CALIBRATION_CROPS = 50


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Train a pretrained plate-category classifier.")
    p.add_argument("--data", required=True, type=Path, help="dataset folder with labels.json and images/")
    p.add_argument("--out", type=Path, default=None, help="run folder (default runs/<arch>_<time>)")
    p.add_argument("--arch", default="lcnet_050", help="timm model name: lcnet_050 or resnet18")
    p.add_argument("--epochs", type=int, default=30)
    p.add_argument("--batch-size", type=int, default=256)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--min-lr-ratio", type=float, default=0.01, help="final LR as a fraction of --lr")
    p.add_argument("--weight-decay", type=float, default=0.05)
    p.add_argument("--warmup-epochs", type=float, default=1.0)
    p.add_argument("--label-smoothing", type=float, default=0.1)
    p.add_argument("--drop-rate", type=float, default=0.2, help="dropout before the classifier")
    p.add_argument("--clip-grad", type=float, default=5.0, help="max gradient norm (0 disables)")
    p.add_argument("--ema-decay", type=float, default=0.998, help="weight EMA decay (0 disables)")
    p.add_argument("--aug-strength", type=float, default=1.0, help="0 disables augmentation, 1 is the default")
    p.add_argument("--val-pct", type=float, default=10.0, help="synthetic validation share, percent")
    p.add_argument("--test-pct", type=float, default=10.0, help="synthetic test share, percent")
    p.add_argument("--extra-train", type=Path, action="append", default=[],
                   help="labelled real crops (JSON list) added to training; repeatable")
    p.add_argument("--extra-synthetic", type=Path, action="append", default=[],
                   help="additional synthetic labels.json, split by group before mixing; repeatable")
    p.add_argument("--real-val", type=Path, default=None,
                   help="labelled real crops used to pick the best epoch and to calibrate")
    p.add_argument("--real-fraction", type=float, default=0.3, help="share of training draws from --extra-train")
    p.add_argument("--with-other", action="store_true", help="add an 'other' class (needs real examples)")
    p.add_argument("--init-from", type=Path, default=None, help="checkpoint to fine-tune from (stage 2)")
    p.add_argument("--no-pretrained", action="store_true", help="start from random weights, not ImageNet")
    p.add_argument("--weights-file", type=Path, default=None, help="local timm weights file for offline servers")
    p.add_argument("--patience", type=int, default=0, help="stop after N epochs without improvement (0: never)")
    p.add_argument("--limit-per-class", type=int, default=0, help="N images per class per split (smoke tests)")
    p.add_argument("--workers", type=int, default=8, help="data-loading processes")
    p.add_argument("--device", default="cuda", help="cuda, cuda:1 or cpu (cpu only for smoke tests)")
    p.add_argument("--no-amp", action="store_true", help="disable mixed precision")
    p.add_argument("--compile", action="store_true", help="torch.compile the model")
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args(argv)
    if args.epochs < 1 or args.batch_size < 1:
        p.error("--epochs and --batch-size must be at least 1")
    if not 0.0 < args.real_fraction < 1.0:
        p.error("--real-fraction must be between 0 and 1")
    if args.val_pct < 0 or args.test_pct < 0 or args.val_pct + args.test_pct >= 100:
        p.error("--val-pct and --test-pct must be >= 0 and sum to less than 100")
    if not (args.data / "labels.json").is_file():
        p.error(f"{args.data / 'labels.json'} not found")
    return args


class Log:
    """Print a line and append it to train.log."""

    def __init__(self, path: Path):
        self.path = path

    def __call__(self, *parts) -> None:
        line = " ".join(str(part) for part in parts)
        print(line, flush=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


class WeightEMA:
    """Exponential moving average of the weights, evaluated and saved instead of the raw model."""

    def __init__(self, model: nn.Module, decay: float):
        self.decay = decay
        self.updates = 0
        self.module = copy.deepcopy(model).eval()
        for parameter in self.module.parameters():
            parameter.requires_grad_(False)

    @torch.no_grad()
    def update(self, model: nn.Module) -> None:
        self.updates += 1
        decay = min(self.decay, (1 + self.updates) / (10 + self.updates))
        source = model.state_dict()
        for key, value in self.module.state_dict().items():
            if value.dtype.is_floating_point:
                value.mul_(decay).add_(source[key].detach(), alpha=1.0 - decay)
            else:
                value.copy_(source[key])


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def json_safe(value):
    return json.loads(json.dumps(value, default=str))


def build_data(args, classes: list[str], log: Log) -> dict:
    synthetic, skipped = read_label_file(args.data / "labels.json", classes, "synthetic")
    if skipped:
        log("ignored dataset records with unknown classes:", dict(skipped))
    for path in args.extra_synthetic:
        extra, ignored = read_label_file(path, classes, "synthetic")
        if ignored:
            raise SystemExit(f"unknown synthetic classes in {path}: {dict(ignored)}")
        synthetic += extra
    parts = split_samples(synthetic, args.val_pct, args.test_pct)
    data = {name: limit_per_class(parts[name], args.limit_per_class) for name in ("train", "val", "test")}
    real_train = []
    for path in args.extra_train:
        samples, skipped = read_label_file(path, classes, "real")
        log(f"real training crops from {path}: {len(samples)}" + (f", ignored {dict(skipped)}" if skipped else ""))
        real_train += samples
    real_val = []
    if args.real_val:
        real_val, skipped = read_label_file(args.real_val, classes, "real")
        log(f"real validation crops from {args.real_val}: {len(real_val)}" + (f", ignored {dict(skipped)}" if skipped else ""))
    shared = {s.group for s in real_train} & {s.group for s in real_val}
    if shared:
        raise SystemExit(f"{len(shared)} vehicle/track groups are in both --extra-train and --real-val; "
                         "split real crops by group (import_anyvehicle_reviews.py does this)")
    # Group names can be changed accidentally when labels are combined. Check
    # actual pixels too, so copied/re-encoded crops cannot cross the split.
    from PIL import Image
    def real_hash(sample):
        with Image.open(sample.path) as image:
            image = image.convert("RGB")
            return hashlib.sha256(str(image.size).encode() + image.tobytes()).hexdigest()
    if real_train and real_val:
        overlap = {real_hash(s) for s in real_train} & {real_hash(s) for s in real_val}
        if overlap:
            raise SystemExit(f"{len(overlap)} identical real crops cross the training/validation split")
    data["train"] = data["train"] + real_train
    data["real_val"] = real_val
    missing = [s.path for samples in data.values() for s in samples if not Path(s.path).is_file()]
    if missing:
        raise SystemExit(f"{len(missing)} image files are missing, for example {missing[:3]}")
    if not data["train"]:
        raise SystemExit("no training images")
    missing_classes = set(range(len(classes))) - {s.label for s in data["train"]}
    if missing_classes:
        raise SystemExit(f"no training examples for classes {[classes[i] for i in sorted(missing_classes)]}")
    if not data["val"] and not data["real_val"]:
        raise SystemExit("no validation images: lower --limit-per-class or give --real-val")
    return data


def param_groups(model: nn.Module, weight_decay: float) -> list[dict]:
    """No weight decay on biases and normalisation parameters."""
    decay, no_decay = [], []
    for name, parameter in model.named_parameters():
        if parameter.requires_grad:
            (no_decay if parameter.ndim <= 1 or name.endswith(".bias") else decay).append(parameter)
    return [{"params": decay, "weight_decay": weight_decay}, {"params": no_decay, "weight_decay": 0.0}]


def cosine_with_warmup(total_steps: int, warmup_steps: int, min_ratio: float):
    def factor(step: int) -> float:
        if warmup_steps and step < warmup_steps:
            return (step + 1) / warmup_steps
        progress = min(1.0, (step - warmup_steps) / max(1, total_steps - warmup_steps))
        return min_ratio + (1.0 - min_ratio) * 0.5 * (1.0 + math.cos(math.pi * progress))
    return factor


@torch.no_grad()
def predict(model: nn.Module, loader, device, use_amp: bool, amp_dtype, num_classes: int):
    """Logits (float64 NumPy) and labels for a whole loader."""
    model.eval()
    if loader is None or len(loader.dataset) == 0:
        return np.zeros((0, num_classes)), np.zeros(0, dtype=np.int64)
    outputs, labels = [], []
    for x, y in loader:
        x = x.to(device, non_blocking=True).contiguous(memory_format=torch.channels_last)
        with torch.autocast(device_type=device.type, dtype=amp_dtype, enabled=use_amp):
            logits = model(x)
        outputs.append(logits.float().cpu())
        labels.append(y)
    return torch.cat(outputs).numpy().astype(np.float64), torch.cat(labels).numpy()


def selection_key(summary: dict) -> tuple:
    """Higher macro-F1 first; lower NLL breaks ties (synthetic accuracy saturates near 100%)."""
    return (round(summary["macro_f1"], 6), -summary["nll"])


def checkpoint_meta(args, epoch: int, metrics: dict, dataset_sha256: str) -> dict:
    return json_safe({
        "epoch": epoch,
        "metrics": metrics,
        "args": vars(args),
        "dataset_sha256": dataset_sha256,
        "preprocess": {"version": PREPROCESS_VERSION, "height": INPUT_HEIGHT, "width": INPUT_WIDTH,
                       "pad_rgb": list(PAD_RGB)},
        "split": {"val_pct": args.val_pct, "test_pct": args.test_pct,
                  "rule": "sha1(group)[:8] as int % 10000 / 100 < test_pct -> test, < test+val -> val"},
        "versions": {"torch": torch.__version__, "timm": timm.__version__, "python": platform.python_version()},
        "created_at": datetime.now(timezone.utc).isoformat(),
    })


def main(argv=None) -> None:
    args = parse_args(argv)
    out = args.out or Path("runs") / f"{args.arch}_{datetime.now():%Y%m%d_%H%M%S}"
    if (out / "best.pt").exists():
        raise SystemExit(f"{out}/best.pt already exists; choose a new --out to preserve that experiment")
    out.mkdir(parents=True, exist_ok=True)
    log = Log(out / "train.log")
    seed_everything(args.seed)

    device = torch.device(args.device)
    if device.type == "cuda":
        if not torch.cuda.is_available():
            raise SystemExit("CUDA is not available on this machine; --device cpu is only meant for smoke tests")
        torch.backends.cudnn.benchmark = True
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
    use_amp = not args.no_amp and device.type == "cuda"
    amp_dtype = torch.bfloat16 if use_amp and torch.cuda.is_bf16_supported() else torch.float16

    classes = dataset_classes(args.data / "labels.json")
    if args.with_other and OTHER not in classes:
        classes.append(OTHER)
    data = build_data(args, classes, log)
    for name, samples in data.items():
        write_split_file(out / "splits" / f"{name}.json", samples, classes)
    log(f"classes: {classes}")
    for name, samples in data.items():
        log(f"{name:>9}: {len(samples):6d} {class_counts(samples, classes)}")

    train_set = PlateDataset(data["train"], TrainAugment(args.aug_strength))
    sampler = None
    if any(s.domain == "real" for s in data["train"]):
        sampler = balanced_sampler(data["train"], args.real_fraction, num_samples=len(data["train"]))
    train_loader = make_loader(train_set, args.batch_size, args.workers, shuffle=True, sampler=sampler,
                               drop_last=len(train_set) >= 2 * args.batch_size, seed=args.seed)
    eval_workers = min(args.workers, 4)  # three persistent evaluation loaders: keep them light
    eval_loader = lambda samples: make_loader(PlateDataset(samples), 2 * args.batch_size, eval_workers) if samples else None  # noqa: E731
    val_loader, real_loader, test_loader = eval_loader(data["val"]), eval_loader(data["real_val"]), eval_loader(data["test"])

    model = PlateClassifier(len(classes), arch=args.arch, drop_rate=args.drop_rate,
                            pretrained=not args.no_pretrained and args.init_from is None,
                            weights_file=args.weights_file)
    if args.init_from:
        start = torch.load(args.init_from, map_location="cpu", weights_only=True)
        if start.get("arch") != args.arch:
            raise SystemExit(f"--init-from is a {start.get('arch')} checkpoint, not {args.arch}")
        added = load_matching_weights(model, start, classes)
        log(f"fine-tuning from {args.init_from}" + (f"; new untrained classes: {added}" if added else ""))
    model = model.to(device, memory_format=torch.channels_last)
    train_model = torch.compile(model) if args.compile else model
    ema = WeightEMA(model, args.ema_decay) if args.ema_decay > 0 else None
    parameters = sum(p.numel() for p in model.parameters())
    log(f"model {args.arch}: {parameters / 1e6:.2f} M parameters, input 3x{INPUT_HEIGHT}x{INPUT_WIDTH}, "
        f"device {device}, amp {amp_dtype if use_amp else 'off'}")

    optimizer = torch.optim.AdamW(param_groups(model, args.weight_decay), lr=args.lr)
    steps_per_epoch = len(train_loader)
    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, cosine_with_warmup(
        args.epochs * steps_per_epoch, round(args.warmup_epochs * steps_per_epoch), args.min_lr_ratio))
    scaler = torch.amp.GradScaler("cuda", enabled=use_amp and amp_dtype == torch.float16)
    criterion = nn.CrossEntropyLoss(label_smoothing=args.label_smoothing)
    dataset_sha256 = sha256_file(args.data / "labels.json")

    history_path = out / "history.csv"
    columns = ["epoch", "lr", "train_loss", "train_acc", "val_acc", "val_f1", "val_nll",
               "real_acc", "real_f1", "real_nll", "seconds"]
    with history_path.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerow(columns)

    best_key, best_epoch, stale = None, -1, 0
    try:
        for epoch in range(1, args.epochs + 1):
            started = time.time()
            train_model.train()
            loss_sum = torch.zeros((), device=device)
            correct = torch.zeros((), device=device)
            seen = 0
            for step, (x, y) in enumerate(train_loader):
                x = x.to(device, non_blocking=True).contiguous(memory_format=torch.channels_last)
                y = y.to(device, non_blocking=True)
                with torch.autocast(device_type=device.type, dtype=amp_dtype, enabled=use_amp):
                    logits = train_model(x)
                    loss = criterion(logits.float(), y)
                optimizer.zero_grad(set_to_none=True)
                scaler.scale(loss).backward()
                if args.clip_grad > 0:
                    scaler.unscale_(optimizer)
                    torch.nn.utils.clip_grad_norm_(model.parameters(), args.clip_grad)
                scaler.step(optimizer)
                scaler.update()
                scheduler.step()
                if ema is not None:
                    ema.update(model)
                loss_sum += loss.detach() * y.numel()
                correct += (logits.detach().argmax(dim=1) == y).sum()
                seen += y.numel()
                if step % 50 == 0 and not torch.isfinite(loss):
                    raise RuntimeError(f"non-finite loss at epoch {epoch} step {step}; lower --lr")

            evaluated = ema.module if ema is not None else model
            val = summarize(*predict(evaluated, val_loader, device, use_amp, amp_dtype, len(classes)), classes)
            real = summarize(*predict(evaluated, real_loader, device, use_amp, amp_dtype, len(classes)), classes) \
                if real_loader is not None else None
            chosen = real if real is not None else val
            row = [epoch, optimizer.param_groups[0]["lr"], float(loss_sum) / max(1, seen), float(correct) / max(1, seen),
                   val["accuracy"], val["macro_f1"], val["nll"],
                   real["accuracy"] if real else "", real["macro_f1"] if real else "", real["nll"] if real else "",
                   round(time.time() - started, 1)]
            with history_path.open("a", newline="", encoding="utf-8") as handle:
                csv.writer(handle).writerow(row)
            log(f"epoch {epoch:3d}/{args.epochs}  loss {row[2]:.4f}  train-acc {row[3]:.4f}  "
                f"val-acc {val['accuracy']:.4f}  val-F1 {val['macro_f1']:.4f}  val-NLL {val['nll']:.4f}"
                + (f"  real-acc {real['accuracy']:.4f}  real-F1 {real['macro_f1']:.4f}" if real else "")
                + f"  {row[-1]}s")

            metrics = {"val_synthetic": val, "val_real": real}
            save_checkpoint(out / "last.pt", evaluated, classes, checkpoint_meta(args, epoch, metrics, dataset_sha256))
            key = selection_key(chosen)
            if best_key is None or key > best_key:
                best_key, best_epoch, stale = key, epoch, 0
                save_checkpoint(out / "best.pt", evaluated, classes, checkpoint_meta(args, epoch, metrics, dataset_sha256))
                log(f"  new best (epoch {epoch}, selected on {'real' if real else 'synthetic'} validation)")
            else:
                stale += 1
                if args.patience and stale >= args.patience:
                    log(f"no improvement for {stale} epochs: stopping early")
                    break
    except KeyboardInterrupt:
        log("interrupted: last.pt holds the most recent completed epoch")

    if not (out / "best.pt").is_file():
        raise SystemExit("no epoch finished; nothing to report")
    final_report(args, out, log, classes, best_epoch, test_loader, real_loader, device, use_amp, amp_dtype)


def final_report(args, out: Path, log: Log, classes, best_epoch: int, test_loader, real_loader,
                 device, use_amp: bool, amp_dtype) -> None:
    """Score the best epoch, calibrate on real crops when there are enough, write report.json."""
    model, ckpt = load_checkpoint(out / "best.pt", device)
    model = model.to(memory_format=torch.channels_last)
    report = {"best_epoch": best_epoch, "classes": classes}
    test_logits, test_labels = predict(model, test_loader, device, use_amp, amp_dtype, len(classes))
    report["synthetic_test"] = summarize(test_logits, test_labels, classes)
    log(format_report(report["synthetic_test"], classes, "synthetic test split (does not establish real-world accuracy):"))

    temperature, source = 1.0, "none (no real validation crops)"
    real_logits, real_labels = predict(model, real_loader, device, use_amp, amp_dtype, len(classes))
    if len(real_labels):
        report["real_val_uncalibrated"] = summarize(real_logits, real_labels, classes)
        if len(real_labels) >= MIN_CALIBRATION_CROPS:
            temperature = fit_temperature(real_logits, real_labels)
            source = f"fitted on {len(real_labels)} real validation crops"
        else:
            source = f"none (only {len(real_labels)} real crops; need {MIN_CALIBRATION_CROPS})"
        report["real_val"] = summarize(real_logits, real_labels, classes, temperature)
        report["real_val_abstention"] = abstention_table(softmax(real_logits, temperature), real_labels)
        log(format_report(report["real_val"], classes, "real validation crops (the number that matters):"))
        log(format_abstention(report["real_val_abstention"]))
    report["temperature"] = {"value": temperature, "source": source}
    log(f"temperature {temperature:.3f}: {source}")

    with torch.no_grad():
        model.temperature.fill_(temperature)
    meta = {k: v for k, v in ckpt.items() if k not in ("format", "arch", "classes", "temperature", "state_dict")}
    meta["temperature_source"] = source
    save_checkpoint(out / "best.pt", model, classes, meta)
    (out / "report.json").write_text(json.dumps(json_safe(report), indent=2, ensure_ascii=False), encoding="utf-8")
    log(f"\nbest.pt and report.json written to {out}")
    log(f"next: python -m plate_classifier.evaluate --checkpoint {out / 'best.pt'} --data {args.data} --split test")
    log(f"      python -m plate_classifier.export_onnx --checkpoint {out / 'best.pt'} --data {args.data}")


if __name__ == "__main__":
    main()
