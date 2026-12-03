# Real-crop baseline inference

Checkpoint: stage1/best.pt, epoch 1. CPU inference; no weights or thresholds were fitted to these crops.

121 selected plate crops processed; vehicle crops excluded.
All 124 category entries in the source evaluation database are UNREVIEWED. Accuracy, precision, recall and F1 cannot be measured from these records.

| Predicted class | Top-1 count | Probability >= 0.60 |
|---|---:|---:|
| normal | 104 | 92 |
| rs_fcr | 2 | 1 |
| police | 7 | 5 |
| official | 1 | 0 |
| rental | 2 | 0 |
| garde_nationale | 5 | 1 |

22 crops are below the provisional 0.60 threshold; 99 pass (81.8% coverage). Confidence is not calibrated on real data.

All 121 crops matched previous category evidence by identical decoded RGB pixels. There are 33 top-1 disagreements. Disagreement is not an error metric.

## Illustrative visual inspection (not ground truth labels)

- Tracks 34 and 38 visibly show six digits and an NT marker but the CNN predicts normal at 94.6% and 78.7%.
- Track 90 shows a normal Tunis plate in red surrounding bodywork but is predicted National Guard at 70.5%.
- Tracks 36, 96 and 134 show similar sensitivity to surrounding vehicle colour, although their predictions are below threshold.
- Tracks 129 and 165 appear to be normal plates but are predicted police at 61.7% and 62.2%.
- Track 147 contains a vehicle-sized view rather than a tight plate crop. Some other crops contain only fragments. Crop quality needs independent review.

These examples show that perfect synthetic test accuracy has not established reliable real-world classification. Review gallery.html, label the real crops, and keep a separate real test set before fine-tuning.

## Files

- predictions.csv: every crop, six class probabilities, top-1, runner-up, margin, threshold flag and old prediction.
- gallery.html: standalone visual gallery with embedded crop previews.
- contact_sheet_1.png through contact_sheet_4.png: visual overviews.
- summary.json: counts, checkpoint SHA-256 and evaluation limitations.

Reproduce from classifier/ with the cuda-dev Python environment:

```bash
PYTHONDONTWRITEBYTECODE=1 python predict_crops.py \
  --crops ../src/vehicle/media/t1-console/08c33301-0c4b-4aaf-97c2-a89aac039b27/crops \
  --checkpoint runs/stage1/best.pt --out runs/real-08c33301
```
