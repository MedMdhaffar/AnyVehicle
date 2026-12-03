# ResNet-18 real-crop evaluation

Checkpoint: best.pt, epoch 16. CPU inference. No weights or thresholds changed.

## Original requested run (unreviewed)

121 plate crops processed; vehicle crop files excluded. Source category reviews are all UNREVIEWED. Accuracy cannot be calculated.

| Top-1 category | Count | Probability >= .60 |
|---|---:|---:|
| normal | 109 | 106 |
| rs_fcr | 5 | 5 |
| official | 5 | 3 |
| police | 2 | 1 |
| rental | 0 | 0 |
| garde_nationale | 0 | 0 |

115 crops pass the provisional .60 threshold; 6 need review. The threshold is not calibrated on real data. All 121 matched the old pipeline evidence by decoded pixels; 29 top-1 predictions disagree. Disagreement is not an error count.

## Separate reviewed recording

18/18 correct, all normal plates (17 vehicle track groups). The previous adapted LCNet also scored 18/18. This confirms no observed regression on this small normal-only set; it does not demonstrate superiority or rare-class accuracy.

## Illustrative visual inspection, not confirmed labels

- Track 2 now predicts RS at 96.3%, consistent with the visible NT marker; adapted LCNet predicted normal.
- Track 77 now predicts official at 92.4%, consistent with the visible two-group dash layout; adapted LCNet predicted normal.
- Tracks 33 and 34 still appear to be NT plates but are predicted normal at 92.7% and 92.4%.
- Track 147 contains a vehicle-sized view; its police prediction is below threshold. Fragments and unsupported plate types remain concerns.

## Outputs

- latest-crops/gallery.html: embedded previews for every prediction.
- latest-crops/predictions.csv: all class probabilities, margins and review flags.
- latest-crops/summary.json: inference metadata and counts.
- latest-crops/comparison_with_lcnet.json: seven changed top-1 labels versus the adapted LCNet.
- real-test/report.json: separate reviewed recording results.

The original 121 crops need confirmed category labels before reporting accuracy or deciding whether ResNet is better than LCNet.
