"""Create an offline label review page or import its explicitly confirmed labels.

python review_crops.py --predictions runs/real-08c33301/predictions.csv --out real/review
python review_crops.py --import-labels real/review/reviewed.json --out real/labelled
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
import csv
import hashlib
import io
import json
from pathlib import Path

from PIL import Image

from plate_classifier.deploy.labels import DATASET_CLASSES
from plate_classifier.deploy.preprocess import letterbox
from plate_classifier.labelfiles import split_of


def import_labels(path, out):
    records = json.loads(path.read_text())
    accepted, excluded, seen = [], Counter(), {}
    for row in records:
        if row.get("human_verified") is not True:
            excluded["unconfirmed"] += 1
            continue
        label = row.get("class_name")
        if label in ("invalid", "uncertain", None, ""):
            excluded[label or "unlabelled"] += 1
            continue
        if label not in (*DATASET_CLASSES, "other"):
            raise ValueError(f"unknown reviewed label {label!r}")
        image = Path(row["image"])
        if not image.is_absolute():
            image = path.parent / image
        image = image.resolve()
        if not image.is_file() or not row.get("group"):
            raise ValueError(f"missing image or vehicle group: {row}")
        with Image.open(image) as im:
            im = im.convert("RGB")
            digest = hashlib.sha256(str(im.size).encode() + im.tobytes()).hexdigest()
        if digest in seen:
            if seen[digest] != label:
                raise ValueError(f"conflicting labels for identical pixels: {image}")
            excluded["duplicate_pixels"] += 1
            continue
        seen[digest] = label
        accepted.append({"image": str(image), "class_name": label, "group": row["group"],
                         "human_verified": True, "pixel_sha256": digest})
    if not accepted:
        raise ValueError("no confirmed usable labels; label the crops in review.html first")
    # This already inspected run is a development set, not a fresh final test.
    parts = {"train": [], "val": []}
    for row in accepted:
        parts[split_of(row["group"], val_pct=25, test_pct=0)].append(row)
    out.mkdir(parents=True, exist_ok=True)
    for name, rows in {**parts, "all": accepted}.items():
        (out / f"{name}.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    summary = {"counts": {name: dict(Counter(r["class_name"] for r in rows)) for name, rows in parts.items()},
               "excluded": dict(excluded), "missing_classes": sorted(set(DATASET_CLASSES) - {r["class_name"] for r in accepted}),
               "note": "Development train/validation only. Collect another recording for a final test. "
                       "Check rare-class support before fine-tuning; use --with-other when other is present."}
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


def make_page(predictions, out):
    with predictions.open() as handle:
        rows = list(csv.DictReader(handle))
    items = []
    for row in rows:
        path = Path(row["image"]).resolve()
        with Image.open(path) as image:
            preview = letterbox(image.convert("RGB"))
        buffer = io.BytesIO()
        preview.save(buffer, format="PNG")
        items.append({"image": str(path), "group": f"{path.parent.parent.name}:{row['track_id']}",
                      "track_id": row["track_id"], "suggestion": row["predicted"],
                      "probability": float(row["probability"]), "class_name": "", "human_verified": False,
                      "preview": base64.b64encode(buffer.getvalue()).decode()})
    page = '''<!doctype html><meta charset="utf-8"><title>Confirm real plate labels</title>
<style>body{font:16px sans-serif;background:#eee;margin:20px}header{position:sticky;top:0;background:white;padding:12px}
main{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}article{background:white;padding:12px}
select{display:block;width:100%;padding:8px}button{padding:10px}p{margin:6px 0}</style>
<header><b>Confirm real plate labels</b><p>Choose from the visible plate, not the prediction. Leave ambiguous plates uncertain.
Invalid = vehicle view, non-plate, or insufficient plate content. Other = clearly visible unsupported plate type.</p>
<button id="save">Download reviewed.json</button> <input type="file" id="load" accept=".json"> <span id="count"></span></header>
<main id="cards"></main><script>
const rows=__ROWS__, classes=__CLASSES__;
const key='waycon-plate-review-'+rows.map(r=>r.group).join('|');
try { const saved=JSON.parse(localStorage.getItem(key)||'{}'); rows.forEach(r=>{if(saved[r.image]) r.class_name=saved[r.image];}); } catch(e) {}
function persist(){try{localStorage.setItem(key,JSON.stringify(Object.fromEntries(rows.map(r=>[r.image,r.class_name]))));}catch(e){}
 document.querySelector('#count').textContent=rows.filter(r=>r.class_name).length+' / '+rows.length+' reviewed';}
function render(){document.querySelector('#cards').replaceChildren(); rows.forEach(r=>{
 const card=document.createElement('article'), image=document.createElement('img'), title=document.createElement('p'), select=document.createElement('select');
 image.src='data:image/png;base64,'+r.preview;
 title.textContent='Track '+r.track_id+' | suggestion: '+r.suggestion+' '+(100*r.probability).toFixed(1)+'%';
 ['',...classes,'other','invalid','uncertain'].forEach(c=>{const o=document.createElement('option');o.value=c;o.textContent=c||'Choose a confirmed label';select.append(o);});
 select.value=r.class_name;select.onchange=()=>{r.class_name=select.value;persist();};card.append(image,title,select);document.querySelector('#cards').append(card);
 });persist();}
document.querySelector('#save').onclick=()=>{const exported=rows.map(({preview,suggestion,probability,...r})=>({...r,human_verified:Boolean(r.class_name)}));
 const link=document.createElement('a');link.href=URL.createObjectURL(new Blob([JSON.stringify(exported,null,2)],{type:'application/json'}));link.download='reviewed.json';link.click();URL.revokeObjectURL(link.href);};
document.querySelector('#load').onchange=async(e)=>{try{const saved=JSON.parse(await e.target.files[0].text());
 const byImage=new Map(saved.map(r=>[r.image,r.class_name]));rows.forEach(r=>{if(byImage.has(r.image))r.class_name=byImage.get(r.image);});render();}catch(err){alert('Could not load labels: '+err.message);}};
render();</script>'''
    page = page.replace("__ROWS__", json.dumps(items).replace("<", "\\u003c"))
    page = page.replace("__CLASSES__", json.dumps(DATASET_CLASSES))
    out.mkdir(parents=True, exist_ok=True)
    (out / "review.html").write_text(page)
    print(f"Review {len(items)} crops in {out / 'review.html'}; save downloaded reviewed.json inside classifier/.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--predictions", type=Path)
    source.add_argument("--import-labels", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.predictions:
        make_page(args.predictions, args.out)
    else:
        import_labels(args.import_labels, args.out)


if __name__ == "__main__":
    main()
