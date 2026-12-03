# Tunisian plate-category classifier: dataset, model, training and AnyVehicle integration

For the current diverse-data and ResNet-18 experiments, verified real-data splits,
and commands, see [classifier/README.md](../README.md). The guide below describes
the original synthetic PP-LCNet baseline and planned application integration.

**Audience:** the engineer or AI assistant on the GPU server who trains this model and integrates it
into AnyVehicle (`github.com/MedMdhaffar/AnyVehicle`). Read the whole document before changing code.
Every number below was measured or verified in this project unless marked *estimate*.

## 0. Summary and order of work

The plate category decides which number-reading policy AnyVehicle applies. The current
category classifier is the pipeline's weakest output (84.87%) and its most expensive plate step.
This project replaces it with **one small trained CNN: PP-LCNet x0.5** (timm `lcnet_050`),
trained on a 60,000-image synthetic dataset that imitates the user's roadside camera.

1. Copy `waycon-main/classifier/` to the server, preserving `plate_classifier/`, `tests/`,
   and `dataset/` (labels.json + images/). All training commands run from `classifier/`.
2. Install (section 5.1) and run the tests.
3. Smoke-train for one epoch, then train stage 1 (synthetic only).
4. Evaluate, then export to ONNX (export verifies ONNX against PyTorch and fails loudly).
5. Build a **real** labelled set from AnyVehicle reviews (section 5.6) and compare old vs new
   classifiers on it. Real accuracy is the only number that matters; synthetic accuracy will look
   near-perfect.
6. Integrate (section 7), fine-tune on real crops (stage 2), calibrate thresholds, re-export.

## 1. The six plate categories

| id | dataset `class_name` | AnyVehicle label | Look (colour, layout left to right) | Number format in the dataset |
|---|---|---|---|---|
| 1 | `rental` | `kraa` (new) | white on **blue**, silver rim: series, تونس, number | series 100-300, number 1000-9999 |
| 2 | `normal` | `tunis` | white on **black**, silver rim: series, تونس, number | series 100-300, number 1000-9999 |
| 3 | `rs_fcr` | `nt` | white on black, silver rim: 6 digits, then ن ت at the right | 100000-999999 |
| 4 | `garde_nationale` | `haras` (new) | black on white, black border: 5 digits, الحرس الوطني, red flag panel at the right | 10000-99999 |
| 5 | `police` | `shorta` | black on light grey, no border: شرطة at the left, 5 digits | 10000-99999 |
| 6 | `official` | `idara` | **red** on white, red border: 2-digit ministry code, dash, 6 digits | code 01-23, number 100000-999999 |

Background facts (sources: Wikipedia EN/FR/AR "Vehicle registration plates of Tunisia",
olavsplates.com, tunisienumerique.com):
- Rear plate 520 x 110 mm; front 450 x 100 mm. All dataset images use the rear size.
- ن ت = نظام توقيفي, *régime suspensif* (RS): vehicles under the suspensive import/VAT regime.
- Ministry codes 01-23 are listed on French and Arabic Wikipedia (03 Justice, 15 Transport, ...).
- **Blue rental plates were discontinued around 2019** (FR Wikipedia: since then, rental cars carry
  black plates plus a green "L" sticker). Class 1 is a legacy class, rare on today's roads, and a
  plate-only classifier will call modern rental cars `normal`.
- Real normal plates also carry registration numbers below 1000 (one in the user's video ends in
  "41"); the dataset only has 1000-9999, as the user specified.
- Police / National Guard designs are not described in any source found; they come from the user's
  reference photos.

## 2. The synthetic dataset

### 2.1 Layout
```
dataset/
  labels.json                      JSON array, one record per line, 60,000 records
  images/class_1_rental/rental_00001.png ... rental_10000.png
  images/class_2_normal/...  class_3_rs_fcr/...  class_4_garde_nationale/...
  images/class_5_police/...  class_6_official/...
```
- 60,000 PNG images, **exactly 10,000 per class**, RGB, **144 x 40 px**, about 478 MB.
- Each image is one frontal plate (**130 x 28 px**, 0.25 px/mm) centred on a dark bumper margin
  (plate spans x 7-137, y 6-34).
- Paths in labels.json are relative to the dataset folder, so the folder can be moved anywhere.

Record format (exact first records of the file):
```json
{"image": "images/class_1_rental/rental_00001.png", "class_id": 1, "class_name": "rental", "text_ar": "127 تونس 7812", "text_fr": "127 TU 7812", "description": "Tunisian rental car license plate: white characters on a blue background with a silver border. Left to right: series 127, the Arabic word تونس (Tunisia, TU) and registration number 7812."}
{"image": "images/class_3_rs_fcr/rs_fcr_00001.png", "class_id": 3, "class_name": "rs_fcr", "text_ar": "617970 ن ت", "text_fr": "617970 RS", "description": "..."}
{"image": "images/class_6_official/official_00001.png", "class_id": 6, "class_name": "official", "text_ar": "04-141402", "text_fr": "04-141402", "description": "..."}
```
- `text_ar` / `text_fr` list the parts **left to right as on the plate**. Editors that apply the
  Unicode bidi algorithm may *display* classes 1, 2 and 5 with parts swapped; the stored order is right.
- `text_fr` uses the French abbreviations TU (تونس) and RS (ن ت).
- Only the **numbers** vary within a class: design, digit font, angle, lighting and camera are fixed.
  Numbers are drawn uniformly at random, without repeats inside a class, in random order (seed 2026).

### 2.2 How it was made (code in `src/`, regenerate with `python3 src/make_dataset.py`)
1. `rectify.py`, `extract_masks.py`: the user's six reference photos were flattened to 520 x 110 mm;
   the Arabic words were lifted from them as masks (شرطة was redrawn: the photo was too blurry).
2. `glyphs.py`, `render.py`: digits are vector glyphs matched per class (stroke width, proportions,
   spacing measured on the photos); plates are rendered at 4 px/mm with embossing.
3. `camera.py`: a simulated roadside camera, **fitted to 12 real class-2 plates** from the user's
   video (fixed roadside camera, 1080p25, H.264 Main, about 2 Mb/s):

| Measured on plates | Video median | Synthetic |
|---|---|---|
| plate scale | 0.255 px/mm | 0.25 px/mm |
| flat black R / B | 12.4 / 31 | 12.5 / 28 |
| luma p50 / p98 / brightest 0.5% | 15 / 160 / 181 | 15.5 / 166 / 176 |
| crushed (near-black) pixels | 29% | 25% |
| vertical gradient / high-frequency ratio | 0.109 / 0.566 | 0.110 / 0.572 |

   Light is handled in linear units, then a tone curve with bluish blacks, optical blur, in-camera
   sharpening, sensor noise, and real H.264 compression (x264 Main profile, QP 37, 4:2:0) of
   1920 x 1024 frames holding 192 plates each.
4. `verify_dataset.py` (independent of the generator) checked the full dataset: 60,000 labels =
   60,000 files, 10,000 per class, no duplicates, all numbers in range, and **all 380,000 digits read
   back from the pixels** (template matching; the labelled digit won every time, smallest lead 2.24,
   median 14.55). It caught 16 of 16 deliberately planted errors in a test copy.

### 2.3 Known limits of the dataset (why real crops are still needed)
- One digit font and one layout per class; real plates come from many makers (condensed, thin,
  bold digits; smaller Arabic; thin or no rim). Side-by-side checks against the video confirmed this.
- Frontal only; the video's plates are rolled -5.6 to +6.1 degrees and squeezed by side views
  (width/height 3.20-4.88, median 3.90, versus 4.73 frontal).
- One exposure (the video median); real white lettering ranges from about 80 to 240.
- No "other" plates (diplomatic, dealer, military, foreign, motorcycle).
Training augmentation (section 5.3) covers angle, crop, exposure, blur and compression; fonts and
layouts need real crops (stage 2).

## 3. The current AnyVehicle classifier and why it is replaced

Code: `src/vehicle/recognition/plate/license_plate_plugin/` (classifier.py, dinov3.py,
representations.py, reference_index.py, ocr.py, parser.py), created by
`src/vehicle/recognition/plate/classification.py::create_classifier()`.

How it works today:
1. Arabic OCR (`arabic_PP-OCRv5_mobile_rec`) reads the crop; if the parser finds ن ت the category
   is `nt`.
2. Otherwise **DINOv3 ViT-S/16 runs four times** (whole, left, centre, right; about 224 x 224 each),
   the 4 embeddings form a 1,536-d vector, matched by cosine similarity to **8 reference crops**
   (3 `tunis`, 2 `shorta`, 3 `idara`).

Problems, from the repository's technical report (`docs/waycon_pipeline_technical_report.md`),
recounted from its review export `docs/waycon_video_12_fusion.csv`:
- **Accuracy 101/119 = 84.87%**, the weakest output with manufacturer. The true categories of the
  119 reviewed crops are tunis 109, nt 5, idara 3, shorta 2 (real traffic is mostly normal plates).
- Errors as predicted -> corrected: **12 nt -> tunis** (normal plates wrongly called RS),
  **3 shorta -> idara** (all 3 official plates called police), 1 tunis -> nt (a missed RS plate),
  2 contradictory reviews.
- The false-RS errors come from the OCR-first rule: the parser accepts a complete ن ت **or an
  isolated ن or ت**, and تونس itself contains both letters. A partial OCR reading of تونس on a normal
  plate therefore becomes `nt` and skips the visual check. The opposite case is structural: the
  gallery has no `nt` references, so a missed ن ت can never become `nt`.
- Official vs police: two whitish plate types, separated only by nearest-neighbour matching against
  3 + 2 references. A trained colour-aware model separates red from black lettering directly.
- **Cost:** one ViT-S/16 view = 21.6 M parameters, **4.70 G MACs** (measured on an exact replica),
  so **18.8 G MACs per plate**, plus the OCR call. The recorded R2 run made 344 DINOv3 calls and
  100 category-OCR calls. Both models refuse to run without CUDA.
- Only 4 categories: rental and National Guard are unsupported.

## 4. The new model

| Item | Value |
|---|---|
| Architecture | PP-LCNet x0.5 = timm `lcnet_050`, ImageNet-1k pretrained (timm downloads it from the Hugging Face Hub) |
| Size | about 0.6 M parameters with a 6-class head (*estimate*: published 1.9 M includes a 1000-class head; train.py logs the exact count) |
| Compute | about 15 M MACs per crop at 64 x 256 (*estimate*: published 47 M at 224 x 224, scaled by pixel count), roughly 1,000x less than the 4 DINOv3 views |
| Input | float32 NCHW (N, 3, 64, 256), RGB, 0..1 |
| Outputs | `probs` = softmax(logits / temperature) and `logits`, both (N, classes); batch dimension dynamic |
| Classes | read from `labels.json` by class_id: rental, normal, rs_fcr, garde_nationale, police, official (+ `other` with `--with-other`) |

**Preprocessing contract** (`classifier/plate_classifier/deploy/preprocess.py`, version 1, shared by
training and deployment): convert to RGB, resize with Pillow bilinear keeping the aspect ratio so
the crop fits 256 x 64, centre on grey (114, 114, 114), scale to 0..1. ImageNet mean/std
normalisation is **inside the model** (and so inside the ONNX graph).
- Never centre-crop to a square: it cuts off ن ت (right), شرطة (left) and the flag (right).
- Never flip horizontally: left/right layout is what separates classes 2/3 and 4/5.
- Never convert to greyscale or shift hue strongly: colour separates classes 1/2 and 6.

## 5. Training on the GPU server

### 5.1 Environment
```bash
cd /home/intern/part-time/waycon-main/classifier
python3.11 -m venv .venv
source .venv/bin/activate
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128   # match the driver
pip install -r plate_classifier/requirements.txt
python -m pytest -q tests/test_plate_classifier.py
```
The AnyVehicle environment (torch 2.11 cu128, timm 1.0.25) also works; add `onnx` and keep its
`onnxruntime-gpu` (never install `onnxruntime` and `onnxruntime-gpu` together).
Offline server: download `lcnet_050.ra2_in1k` weights elsewhere and pass `--weights-file`.

### 5.2 Commands (run from `waycon-main/classifier/`)
```bash
# Confirm that the active environment can use the GPU.
python -c "import torch; assert torch.cuda.is_available(), 'CUDA is unavailable'; print(torch.cuda.get_device_name(0))"
# smoke run: one epoch on 200 images per class
python -m plate_classifier.train --data dataset --out runs/smoke --epochs 1 --limit-per-class 200
# stage 1: synthetic dataset
python -m plate_classifier.train --data dataset --out runs/stage1
python -m plate_classifier.evaluate --checkpoint runs/stage1/best.pt --data dataset --split test \
    --device cuda --out runs/stage1/eval_test
python -m plate_classifier.export_onnx --checkpoint runs/stage1/best.pt --data dataset --check-cuda
python -m plate_classifier.evaluate --onnx runs/stage1/export/plate_classifier.onnx \
    --data dataset --split test --latency
```
The smoke run writes to `classifier/runs/smoke/`; the baseline writes to
`classifier/runs/stage1/`. The baseline uses 30 epochs, batch size 256 and CUDA by
default. Do not pass `--extra-train` or `--real-val` for this synthetic baseline.
If CUDA runs out of memory, lower `--batch-size` to 128 or 64. ImageNet weights
are downloaded on the first run unless `--weights-file` is supplied.

Run outputs: `best.pt` (EMA weights plus temperature), `last.pt`, `history.csv`, `report.json`,
`train.log`, `splits/*.json`. The export writes `export/plate_classifier.onnx` and
`export/plate_classifier.json` (sidecar: classes, AnyVehicle labels, preprocessing contract,
temperature, thresholds, sha256, verification results).

### 5.3 Defaults and why
| Setting | Default | Reason |
|---|---|---|
| optimiser | AdamW, lr 1e-3, weight decay 0.05 (none on norms/biases) | standard for fine-tuning small pretrained CNNs |
| schedule | 1 warm-up epoch, cosine to 1% | stable start, smooth convergence |
| epochs / batch | 30 / 256 | 48k training images; the model is tiny |
| loss | cross-entropy, label smoothing 0.1 | softer, better-calibrated outputs on synthetic data |
| regularisation | dropout 0.2, weight EMA 0.998, grad-norm clip 5 | robustness; the EMA weights are evaluated and saved |
| precision | bf16/fp16 autocast, channels_last | speed on the GPU |
| split | deterministic hash of the image path: 80/10/10 | identical on every machine, no leakage |
| checkpoint choice | best macro-F1 (ties: lower NLL) on real validation if given, else synthetic | synthetic accuracy saturates; real data is the true target |

Augmentation (`data.py::TrainAugment`, `--aug-strength` scales all of it), aimed at the measured
gaps between the dataset and real crops:

| Augmentation | Range | Covers |
|---|---|---|
| crop jitter per side | cut up to 6%, pad up to 10% | imprecise detector boxes |
| width squeeze (p 0.5) | 0.65-1.0 | side views (measured width/height 3.2 vs 4.7) |
| rotation / shear (p 0.5) | +/-7 deg / +/-6 deg | measured roll -5.6 to +6.1 deg |
| perspective (p 0.3) | corners moved up to 7.5% | pitch/yaw |
| brightness, contrast, saturation, gamma | x0.5-1.6, x0.6-1.4, x0.7-1.3, 0.7-1.5 | exposure range in the video |
| hue | +/-0.02 only | keeps blue/black/red distinguishable |
| Gaussian blur / unsharp / motion blur | sigma 0.3-1.2 / 50-150% / 3-5 px | focus, in-camera sharpening, moving cars |
| resolution loss, JPEG, noise, small erasing | x0.45-0.9, q 25-90, sigma <= 0.03, 1-5% area | distance, compression, sensor noise, dirt |

### 5.4 What to expect
- Synthetic validation/test accuracy will reach about 100% quickly. **This proves nothing about
  real plates**; it only shows the model learned the synthetic designs.
- Watch on real crops: normal plates predicted as `rs_fcr` (the old classifier's 12 false-RS
  errors), recall of `official` (the old one called all 3 official plates police), recall of
  `rs_fcr`, and macro-F1. Real traffic is about 90% normal plates, so judge per class, not only
  overall accuracy.

### 5.5 Calibration and thresholds
- `train.py` fits a temperature on `--real-val` crops when there are at least 50 of them (stored in
  best.pt and exported into `probs`). Fitting on synthetic data is meaningless and is not done.
- `evaluate.py` prints an abstention table (coverage and accuracy for each minimum probability).
  Pick `--min-probability` at export (default 0.6) or `PLATE_CNN_MIN_PROB` at runtime from it.
  Below the threshold the plate becomes `category_uncertain` in AnyVehicle instead of a wrong
  category being forced.

### 5.6 Real crops and stage 2
`python -m plate_classifier.import_anyvehicle_reviews` builds labelled JSON from AnyVehicle reviews:
- `--evaluation-csv export.csv --console-url http://127.0.0.1:8000`: the console's evaluation
  export (columns `domain, predicted_label, correct_label, review_verdict, run_id, track_id,
  crop_reference`). Truth = prediction for TRUE reviews, correction for FALSE ones; contradictory
  rows are skipped. Crops are downloaded from `crop_reference` (add `--http-header` if the API needs
  auth).
- `--capture-root <run_dir>/plate-evidence`: ReviewStore folders (crops/, predictions.jsonl,
  reviews.jsonl with `human_verified`).
- Output: `train.json`, `val.json`, `test.json`, `all.json`, `summary.json`, split by run + track
  so no vehicle is in two splits. Label files accept AnyVehicle labels (`tunis`, `nt`, ...) and
  public categories (`private`, `temporary`, ...).

Stage 2 (fine-tune; keep a real test split that is never trained on):
```bash
python -m plate_classifier.train --data dataset --extra-train /data/real/train.json \
    --real-val /data/real/val.json --init-from runs/stage1/best.pt \
    --epochs 15 --lr 3e-4 --warmup-epochs 0.5 --real-fraction 0.3 --out runs/stage2
python -m plate_classifier.evaluate --checkpoint runs/stage2/best.pt --labels /data/real/test.json --out runs/stage2/eval_real
```
Add `--with-other` once real non-standard plates (diplomatic, dealer, military, foreign) are
labelled `other`; the head is extended without losing learned classes.

## 6. Deployment artefacts
- `plate_classifier.onnx`, opset 17, input `input`, outputs `probs` and `logits`, dynamic batch.
  Export tries the TorchScript exporter, then the torch.export-based one, and checks ONNX Runtime
  against PyTorch at batch sizes 1, 8 and N (CPU tolerance 1e-4 on probabilities; CUDA 2e-3).
- `plate_classifier.json`: the sidecar the runtime reads (must stay next to the .onnx).
- Runtime dependencies: numpy, Pillow, onnxruntime or onnxruntime-gpu. No torch, no Paddle.

## 7. Integration into AnyVehicle

Integration paths below are relative to the AnyVehicle repository root (training commands
above are relative to `classifier/`); line numbers refer to commit 2cde470 and may
drift, so search for the quoted code.

### 7.1 Files
1. Copy `classifier/plate_classifier/deploy/` to `src/vehicle/recognition/plate/plate_cnn/` (four files:
   `__init__.py`, `labels.py`, `preprocess.py`, `cnn_classifier.py`).
2. Copy `plate_classifier.onnx` and `plate_classifier.json` to `src/vehicle/recognition/plate/models/`.

### 7.2 Swap the classifier (`src/vehicle/recognition/plate/classification.py`)
Replace the body of `create_classifier()`; keep `classify_crop()` unchanged, since
`CnnPlateClassifier.classify_bgr()` returns every key it reads:
```python
def create_classifier():
    """Called once on each recognition worker, before processing any frames."""
    import os
    from pathlib import Path
    from .plate_cnn.cnn_classifier import CnnPlateClassifier
    os.environ.setdefault("PLATE_CNN_MODEL", str(Path(__file__).resolve().parent / "models" / "plate_classifier.onnx"))
    return CnnPlateClassifier.from_env()
```
Environment: `PLATE_CNN_MODEL`, `PLATE_CNN_METADATA` (default: the .json next to the model),
`PLATE_CNN_DEVICE` (`cpu` default, or `cuda:0`), `PLATE_CNN_MIN_PROB` (default from the sidecar,
else 0.6), `PLATE_CNN_MIN_MARGIN`, `PLATE_CNN_THREADS` (1). CPU is recommended on the constrained
machine: it frees GPU memory and the model is tiny. Measure with `evaluate.py --latency`.
Result mapping: `nearest_similarity` = calibrated top-1 probability, `category_margin` = top-1
minus top-2 probability, `decision_source` = `cnn_pp_lcnet_x0_5` (or `..._abstained`), full
probabilities in `result["visual"]["probabilities"]`, OCR fields empty (`nt_evidence="unavailable"`).
For an A/B period, keep the old factory behind an environment switch.

### 7.3 Add the two new categories
Label names `kraa` and `haras` are proposals; any other name works if
`deploy/labels.py::REPO_LABELS` (or the sidecar's `repo_labels`) uses the same names.

| File | Change |
|---|---|
| `src/vehicle/recognition/plate/policies.py` (`NUMBER_POLICIES`) | add `"kraa": NumberPolicy("kraa_private", "rental", True, "marker then left/right OCR, same layout as tunis", ...)` and `"haras": NumberPolicy("haras_whole_plate", "national_guard", True, "unchanged whole crop", ...)` |
| `src/vehicle/recognition/plate/schemas.py` (`PlateCategory`) | add `"rental"` and `"national_guard"` to the Literal |
| `src/vehicle/recognition/plate/pipeline.py` | `final_category == 'tunis' and not config.TUNIS_USE_LEGACY_WHOLE_OCR` (about line 220) -> `in ('tunis', 'kraa')`; `final_category in ('nt', 'idara', 'shorta')` (about line 230) -> add `'haras'`; both `sides_only = ... final_category == "tunis" ...` (about lines 291 and 317) -> `in ("tunis", "kraa")`; the error-path tuple `("nt", "idara", "shorta")` (about line 326) -> add `"haras"` |
| `src/vehicle/recognition/plate/whole_plate_numbers.py` | add `'haras': r'HARAS|GARDE|الحرس\s*الوطني|الحرس'` to `LABELS`; **replace** `display = f'{body} nt' if category == 'nt' else f'shorta {body}'` with a per-category mapping (`nt`: `f'{body} nt'`, `shorta`: `f'shorta {body}'`, `haras`: `f'{body} haras'`); otherwise haras numbers are printed as `shorta ...`; add `'haras'` to the `label_source` tuple |
| `src/vehicle/recognition/plate/routing.py` | decide whether `kraa` routes like `tunis` (`private_local`) |
| `src/vehicle/common/plate_category_metrics.py`, `src/frontend/src/Evaluation.jsx` | add `kraa`, `haras` to `PLATE_CATEGORIES`; aliases `rental -> kraa`, `national_guard -> haras` |
| `src/vehicle/common/mohamed_lpr_stream_codec.py` (allowed review categories), `mohamed_plate_policy.py` (`CATEGORIES`), `src/contracts/vehicle_mohamed_lpr_v3.schema.json` (category enums) | add the new labels if that LPR contract path is in use |
| database `dim_plate_category` | add rows for the public names `rental` and `national_guard` (the delivery code resolves the public category name; note the dev seed `03_dev_seed.sql` uses other names: TN, RS, foreign, diplomatic) |

Rental plates go through the tunis marker/left-right OCR path, so their number policy record will
say `tunis_private` unless `validate_tunis` is parameterised.

### 7.4 Remove what is no longer used
With the new factory, DINOv3 (vendored repo + checkpoint), the reference index and the Arabic
category OCR model are no longer loaded: less GPU memory, no CUDA requirement for this step.
Update the README model table. Keep `license_plate_plugin/` only while A/B testing.

### 7.5 Recommended follow-ups
- **Track-level fusion:** AnyVehicle makes several attempts per plate track. Averaging
  `visual.probabilities` over a track's attempts before deciding is cheap and more robust than one
  crop. Put it where attempts are aggregated per track.
- **Cross-check with the digits:** PaddleOCR reads the digits anyway. A class whose digit count
  contradicts the reading (e.g. `nt` with 3+4 digits) should be flagged for review rather than accepted.

### 7.6 Acceptance test
1. Build `all.json` from the console export of the reviewed runs (section 5.6), using a stage-1
   model that never saw those crops.
2. Run `evaluate.py --onnx ... --labels /data/real/all.json --out ...`. Compare with the old
   classifier on the same crops: 84.87% overall, 12 normal plates called RS, all 3 official plates
   called police, 1 RS plate missed.
3. Accept if overall accuracy and macro-F1 beat the old classifier, false RS on normal plates drops
   clearly, official/police are separated, and RS recall does not get worse. Then fine-tune on the
   real train split and confirm on the real test split. With only 5 RS, 3 official and 2 police
   crops in that export, review more of the rare classes before trusting per-class numbers.

## 8. Risks and open points
- **Synthetic-to-real gap** (fonts, layouts, rims, cameras): mitigated by augmentation; solved only
  by real crops from the deployment cameras.
- **Rare classes:** rental (blue, legacy), National Guard, police and official are rare in traffic;
  collect and review them deliberately. Report per-class recall, not only overall accuracy.
- **Unknown plates:** until an `other` class is trained, rely on the abstain threshold.
- **Label names** `kraa` / `haras` and their public names `rental` / `national_guard` are proposals.
- **Preprocessing drift:** any change to `deploy/preprocess.py` requires retraining; the runtime
  refuses a sidecar with another `preprocess_version` or input size.

## 9. File inventory (this project)
| Path | Purpose |
|---|---|
| `classifier/plate_classifier/deploy/` | runtime code copied into AnyVehicle (labels, preprocessing, ONNX classifier) |
| `classifier/plate_classifier/labelfiles.py` | label files, deterministic splits (standard library only) |
| `classifier/plate_classifier/data.py` | augmentation, Dataset, balanced sampler, loaders |
| `classifier/plate_classifier/model.py` | PlateClassifier (timm + normalisation + temperature), checkpoints |
| `classifier/plate_classifier/metrics.py` | accuracy, macro-F1, NLL, ECE, temperature fitting, abstention |
| `classifier/plate_classifier/train.py`, `evaluate.py`, `export_onnx.py` | command-line tools |
| `classifier/plate_classifier/import_anyvehicle_reviews.py` | reviewed AnyVehicle crops -> labelled JSON |
| `classifier/plate_classifier/requirements.txt` | Python dependencies |
| `classifier/tests/test_plate_classifier.py` | tests (preprocessing, labels, splits, metrics, augmentation, export parity, AnyVehicle contract) |
| `classifier/make_dataset.py`, `classifier/verify_dataset.py`, `classifier/camera.py`, `classifier/render.py`, ... | dataset generator and checker |
