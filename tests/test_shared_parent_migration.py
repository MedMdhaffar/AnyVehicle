"""Apply the migration to a private offline PostgreSQL, without opening sockets.

Single-user PostgreSQL validates SQL constraints/data preservation, not concurrent
consumers, network recovery, RLS application roles or production PG16 delivery.
"""
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]


class SharedParentMigrationTests(unittest.TestCase):
    def test_private_migration_keeps_legacy_rows_and_allows_both_result_groups(self):
        binary=Path(os.environ.get('WAYCON_TEST_PG_BIN',Path(sys.executable).parent))
        if not (binary/'postgres').is_file() or not (binary/'initdb').is_file():
            self.skipTest('local PostgreSQL binaries unavailable')
        with tempfile.TemporaryDirectory(prefix='waycon-offline-schema-') as root:
            data=Path(root)/'data'
            subprocess.run([str(binary/'initdb'),'-D',str(data),'-A','trust','-U','runtime_admin','--no-locale','-E','UTF8'],
                check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            scripts=[(ROOT/'src/db1_contract'/name).read_text() for name in ('01_shared.sql','02_vehicle.sql')]
            scripts += [(ROOT/'src/contracts/shared_runtime_v4.sql').read_text(),
                (ROOT/'tests/fixtures/platform_service_groups.sql').read_text(),
                (ROOT/'tests/fixtures/shared_parent_assertions.sql').read_text().split('-- MIGRATE HERE')[0],
                (ROOT/'src/contracts/shared_parent_delivery_v1.sql').read_text(),
                (ROOT/'tests/fixtures/shared_parent_assertions.sql').read_text().split('-- MIGRATE HERE')[1]]
            script='\n'.join(line for line in '\n'.join(scripts).splitlines() if line.strip())+'\n\n'
            result=subprocess.run([str(binary/'postgres'),'--single','-j','-D',str(data),'postgres'],
                input=script,text=True,capture_output=True,timeout=45)
            errors='\n'.join(line for line in result.stderr.splitlines() if any(word in line for word in ('ERROR:','FATAL:','CONTEXT:','DETAIL:')))
            self.assertEqual(result.returncode,0,errors or result.stderr[-1000:])
            self.assertEqual(errors,'')
            output=result.stdout+result.stderr
            self.assertIn('SHARED_PARENT_SCHEMA_OK',output)
            print('Isolated PostgreSQL migration evidence:',output.split('SHARED_PARENT_SCHEMA_OK',1)[1].splitlines()[0])


if __name__=='__main__':unittest.main()
