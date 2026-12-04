"""Delivery setup has the exact adapter marker and touches only its own schema."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from scripts.prepare_delivery_schema import render
from vehicle.common.db1_adapter import DB1Adapter
from vehicle.common.recognition_transport import RecognitionValidation


class DeliverySetupTests(unittest.TestCase):
    def test_render_includes_exact_marker_and_three_tables_in_one_transaction(self):
        sql=render()
        marker=re.search(r"decode\('([0-9a-f]+)','hex'\)",sql).group(1)
        self.assertEqual(bytes.fromhex(marker),DB1Adapter(validation=RecognitionValidation()).compatibility)
        self.assertEqual(re.findall(r'CREATE TABLE ([a-z0-9_.]+)',sql),
            ['db1_delivery.compatibility','db1_delivery.acceptance','db1_delivery.row_receipt'])
        self.assertNotIn('{{COMPATIBILITY_HEX}}',sql)
        self.assertIn('BEGIN;',sql);self.assertTrue(sql.rstrip().endswith('COMMIT;'))
        self.assertNotRegex(sql,r'(?:ALTER|DROP|INSERT INTO) (?:TABLE )?public\.')
        self.assertNotIn('CREATE ROLE',sql)

    def test_generation_is_repeatable_and_never_connects(self):
        with tempfile.TemporaryDirectory() as root:
            output=Path(root)/'setup.sql'
            code="from unittest.mock import patch; import sys; from scripts.prepare_delivery_schema import main; sys.argv=['prepare_delivery_schema.py','--out',sys.argv[1]];\nwith patch('psycopg.connect',side_effect=AssertionError('unexpected database connection')): main()"
            for _ in range(2):
                result=subprocess.run([sys.executable,'-B','-c',code,str(output)],capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(output.read_text(),render())
            self.assertEqual(output.stat().st_mode&0o777,0o600)


if __name__=='__main__':unittest.main()
