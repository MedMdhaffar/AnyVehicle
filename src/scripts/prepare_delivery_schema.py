"""Generate reviewable one-time SQL; never connects to PostgreSQL or Redis."""
import argparse
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'src'))


def render():
    from vehicle.common.db1_adapter import DB1Adapter
    from vehicle.common.recognition_transport import RecognitionValidation
    adapter=DB1Adapter(validation=RecognitionValidation())
    template=(ROOT/'src/contracts/db1_delivery_v1.sql').read_text()
    return template.replace('-- TEMPLATE: render with src/scripts/prepare_delivery_schema.py; do not apply directly.',
        '-- Generated for this checkout by prepare_delivery_schema.py; apply once after review.').replace(
            '{{COMPATIBILITY_HEX}}',adapter.compatibility.hex())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out',type=Path,default=ROOT/'runtime/db1-delivery-setup.sql')
    args=parser.parse_args()
    output=args.out.expanduser().resolve()
    raw=render().encode()
    if output.exists() and output.read_bytes()!=raw:
        parser.error('Output exists with different contents; choose a fresh --out path.')
    if not output.exists():
        from vehicle.common.runtime_crops import durable_bytes
        durable_bytes(output,raw)
    print(f'SQL prepared: {output}')
    print('No database changes made. Review and apply once with psql -v ON_ERROR_STOP=1 -f <file>.')
    return 0


if __name__=='__main__':raise SystemExit(main())
