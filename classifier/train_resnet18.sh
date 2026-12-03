#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

# Keep downloads and temporary artifacts inside classifier/.
export PYTHONDONTWRITEBYTECODE=1
export XDG_CACHE_HOME="$PWD/.cache"
export HF_HOME="$PWD/.cache/huggingface"
export TORCH_HOME="$PWD/.cache/torch"
export TMPDIR="$PWD/.cache/tmp"
mkdir -p "$TMPDIR"

python -c "import torch; assert torch.cuda.is_available(), 'Activate the GPU environment and check the NVIDIA driver first'"

python -m plate_classifier.train \
  --arch resnet18 \
  --data dataset-diverse-v2 \
  --extra-synthetic dataset/labels.json \
  --extra-train real/verified/train.json \
  --real-val real/verified/val.json \
  --out "${1:-runs/resnet18-diverse-real}" \
  --epochs 20 --batch-size 128 --workers 8 \
  --lr 0.0003 --label-smoothing 0.05 --device cuda
