# Plate classifier experiments

Run every command from `waycon-main/classifier/` with the `cuda-dev` environment
active. The recognition application is not modified or switched to these models.

## What changed

- `make_diverse_dataset.py` renders new synthetic crops with several digit fonts,
  shorter registrations, varied layouts, borders, exposures, resolutions and
  independently coloured surroundings. Existing Arabic masks are reused; these
  are still approximations, not six fully representative real-world datasets.
- Training supports `--arch resnet18` and `--extra-synthetic <labels.json>`.
  Model choice uses real validation macro-F1 when real validation is supplied.
- Existing checkpoints cannot be accidentally overwritten by another training run.
  Copied real-image pixels cannot cross the training/validation split, even if
  someone changes their group IDs. Every output class needs training examples.
- ResNet export records its architecture in the deployed classifier's provenance.
- `review_crops.py` makes an offline review page. Predictions are suggestions;
  labels start blank and require an explicit selection. Invalid and uncertain
  inputs are excluded from training. The importer deduplicates identical pixels.

## Existing reviewed real crops

`real/verified/` recovers existing manual reviews without changing source data:

| Split | Normal | RS | Official | Police | Total |
|---|---:|---:|---:|---:|---:|
| Training | 48 | 1 | 1 | 1 | 51 |
| Validation | 17 | 0 | 1 | 1 | 19 |
| Separate recording test | 18 | 0 | 0 | 0 | 18 |

No rental or National Guard real examples are present. This test measures normal
plate recall only. It cannot establish six-class accuracy. Vehicles may recur
across recordings; physical-vehicle independence is unverified. The 121 crops in
the original requested run remain unlabelled and are not used for training.

To reproduce the manifests:

```bash
python prepare_reviewed_data.py \
  --evaluation-csv ../docs/waycon_video_12_fusion.csv \
  --historical-run /home/intern/part-time/aziz/pipeline/vehicle/media/t1-console/e4b3a022-5531-4fc8-ac86-c24fddc6b185 \
  --holdout-run ../src/vehicle/media/t1-console/b55c8b6f-f758-4978-a188-5fb9ccbeea79 \
  --out real/verified
```

## Train the larger pretrained model on the GPU

The prepared diverse set is `dataset-diverse-v2/` (1,000 images per class).
To create another set, choose an empty output folder:

```bash
python make_diverse_dataset.py --out dataset-diverse-large --per-class 5000
```

Keep caches and temporary files inside this directory:

```bash
export PYTHONDONTWRITEBYTECODE=1
export XDG_CACHE_HOME="$PWD/.cache"
export HF_HOME="$PWD/.cache/huggingface"
export TORCH_HOME="$PWD/.cache/torch"
export TMPDIR="$PWD/.cache/tmp"
mkdir -p "$TMPDIR"
python -c "import torch; assert torch.cuda.is_available(), 'CUDA unavailable'"
```

Run `bash train_resnet18.sh` for the prepared GPU experiment, or use the explicit
command below. Train ResNet-18 (about 11.18 million parameters with a six-class head), mixing
the original synthetic crops, diverse synthetic crops and reviewed real crops:

```bash
python -m plate_classifier.train \
  --arch resnet18 \
  --data dataset-diverse-v2 \
  --extra-synthetic dataset/labels.json \
  --extra-train real/verified/train.json \
  --real-val real/verified/val.json \
  --out runs/resnet18-diverse-real \
  --epochs 20 --batch-size 128 --workers 8 \
  --lr 0.0003 --label-smoothing 0.05 --device cuda
```

The first run downloads ImageNet weights. Offline, provide `--weights-file` with
compatible local ResNet-18 weights. Do not use `--no-pretrained` for the intended
accuracy experiment. `runs/resnet18-smoke/` uses random initialization purely to
check execution and export; it is not an accuracy candidate.

The default sampler gives real crops 30% of training draws, balanced within the
real domain. Because rare classes currently have only one real training example,
this may overfit those examples. More rare-class data is essential.

Run the smaller-model comparison with the same data/flags and a fresh output
folder, replacing `--arch resnet18` with `--arch lcnet_050`. To continue the
existing small-model baseline, also pass `--init-from runs/stage1/best.pt`.

## Evaluate, then export

Choose checkpoints/settings on validation; use the separate recording to report
results, not to choose learning rates or thresholds. Additional iterations after
looking at that test require a new final recording.

```bash
python -m plate_classifier.evaluate \
  --checkpoint runs/resnet18-diverse-real/best.pt \
  --labels real/verified/test.json --device cuda \
  --out runs/resnet18-diverse-real/real-test

python predict_crops.py \
  --checkpoint runs/resnet18-diverse-real/best.pt \
  --crops ../src/vehicle/media/t1-console/08c33301-0c4b-4aaf-97c2-a89aac039b27/crops \
  --device cuda --out runs/resnet18-diverse-real/latest-crops

python -m plate_classifier.export_onnx \
  --checkpoint runs/resnet18-diverse-real/best.pt \
  --data dataset-diverse-v2 --check-cuda
```

There are too few real validation crops for the existing calibration guard
(minimum 50). Confidence stays uncalibrated on real data; 0.60 is provisional.

## Confirm labels for the 121 latest crops

Open `real/review/review.html`, choose categories from the visible plates, and
save `reviewed.json` into `classifier/real/review/`. Use `invalid` for non-plate
or unusable fragmented crops, `uncertain` for ambiguous crops, and `other` only
for a clear unsupported plate type. No preselected model label is treated as truth.

```bash
python review_crops.py \
  --import-labels real/review/reviewed.json --out real/latest-labelled
```

These are development train/validation splits, not a fresh final test. Collect
another recording and rare-category crops before claiming deployment readiness.
If confirmed `other` examples are included in training, add `--with-other` and
review whether the new class has enough distinct examples.

## Checks

```bash
python -m pytest -q tests
```

Tests exercise preprocessing, augmentation, checkpoint round trips, one ResNet
optimization step, ONNX parity, reviewed-label handling and duplicate-pixel leakage
protection. Actual experiment results are summarized in `runs/IMPROVEMENT_REPORT.md`.
