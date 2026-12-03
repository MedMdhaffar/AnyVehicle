"""Tunisian plate-category classifier: PP-LCNet x0.5 trained on the synthetic dataset.

    deploy/                    preprocessing, labels and the ONNX classifier copied into AnyVehicle
    labelfiles.py              label files and deterministic splits (standard library only)
    data.py                    augmentation, Dataset and loaders (PyTorch)
    model.py                   timm lcnet_050 with normalisation and temperature; checkpoints
    metrics.py                 accuracy, macro-F1, calibration, abstention (NumPy)
    train.py                   python -m plate_classifier.train --help
    evaluate.py                python -m plate_classifier.evaluate --help
    export_onnx.py             python -m plate_classifier.export_onnx --help
    import_anyvehicle_reviews.py  reviewed AnyVehicle crops -> labelled JSON for fine-tuning

Full guide: docs/PLATE_CLASSIFIER.md
"""
