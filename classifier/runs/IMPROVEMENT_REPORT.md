# Classifier improvement experiment

All new/modified files are inside waycon-main/classifier. Application inference was not switched.

## Results

| Experiment | Real validation correct | Validation macro-F1 | Separate normal-only recording correct |
|---|---:|---:|---:|
| stage1 | 17/19 | 0.5359 | 15/18 |
| lcnet-real-adapt | 18/19 | 0.6571 | 17/18 |
| lcnet-diverse-real | 19/19 | 1.0000 | 18/18 |

The separate recording has only normal plates (18 crops, 17 track groups). These numbers do not establish six-category accuracy. Physical vehicle independence across recordings is unverified. Both candidates were selected on validation macro-F1, with validation NLL breaking ties; the separate recording was not supplied to training or checkpoint selection.

## Data and training

- Original stage1 checkpoint is unchanged (SHA-256 c916b8fbd583147a817263b98e1d6eab720b1a24b2e9f95c70385ed45e4504a0).
- Recovered 70 consistent existing manual category reviews and corresponding saved historical crops.
- Split by vehicle groups: 51 real training crops, 19 validation crops. Rare-class training support is only one RS, one official and one police crop.
- Reserved another recording with 18 reviewed normal crops for comparison. No rental or National Guard real examples exist in these splits.
- Verified disjoint vehicle group IDs and decoded-pixel hashes across training, validation and test.
- Rendered 6,000 diverse synthetic crops (1,000/class) using digit-capable fonts, short numbers, variable spacing/borders/lighting/resolution, and independently varied surrounding colours. Arabic masks remain fixed.
- The first draft renderer included unsuitable fonts; its incomplete output was removed. dataset-diverse-v2 is the checked dataset.
- lcnet-real-adapt: 10 CPU epochs, 300 original synthetic training samples/class plus 51 real crops; batch 64, lr 3e-4, label smoothing .05.
- lcnet-diverse-real: 8 CPU epochs, 500 diverse synthetic training samples/class plus 51 real crops; batch 64, lr 3e-4, label smoothing .05. Selected epoch 3. This combines data and augmentation changes; it is not an isolated architecture ablation.
- Both adaptations start from stage1/best.pt. Real sampling fraction .3, with classes balanced within each domain.

## Candidate artifacts

- runs/lcnet-diverse-real/best.pt
- runs/lcnet-diverse-real/export/plate_classifier.onnx and plate_classifier.json
- runs/lcnet-diverse-real/latest-crops/gallery.html and predictions.csv
- real/review/review.html: explicit human labelling tool for the original 121 crops; labels start blank.

The candidate predicts 112 normal, 3 RS, 4 official, 1 police and 1 rental crop in the original unreviewed set. Nine crops are below the provisional .60 threshold. Neither the distribution nor confidence is an accuracy measurement.

Visual inspection still finds errors: track 34 shows an NT marker but is classified normal at 94.9%; track 33 is also predicted normal despite an apparent NT marker. Track 77 appears to be official but is classified normal. Conversely, the spurious National Guard prediction at track 90 is corrected to normal, and the official-looking track 193 is now classified official. These are illustrative assistant observations, not confirmed human labels or a formal accuracy calculation.

## Larger model and verification

- ResNet-18 implementation passed an optimization/checkpoint reload test and a separate one-epoch random-initialization CPU smoke run (11.18M parameters). The random-weight smoke model is not an accuracy candidate.
- ResNet ONNX export passed CPU parity at batch sizes 1 and 8. Adapter provenance correctly reports cnn_resnet18.
- The adapted LCNet ONNX export passed CPU parity at batches 1, 8 and 32 (top-1 agreement 100%).
- 21 automated tests passed; only existing legacy ONNX exporter deprecation warnings were emitted.
- CUDA is unavailable in this assistant session. Network DNS restriction prevented downloading ResNet ImageNet weights. The pretrained larger-model quality experiment remains to run in the GPU environment using bash train_resnet18.sh.

## Remaining evidence needed

Confirm additional real RS, official, police, rental and National Guard labels using the review page, and collect representative rare-category crops from additional cameras/recordings. Use a new final test recording for further iterative experiments. Real validation has only 19 crops, so calibration remains disabled (temperature 1); .60 is a provisional threshold. Do not deploy as a reliable six-category replacement based on this small evaluation.
