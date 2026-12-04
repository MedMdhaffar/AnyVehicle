"""Missing schema is a clear startup failure, never an endless retry."""
from contextlib import ExitStack, redirect_stderr
from io import StringIO
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from vehicle.common.shared_postgres import require_tables, SchemaSetupRequired


class SchemaStartupTests(unittest.TestCase):
    def test_error_locations_do_not_expose_exception_text_or_locals(self):
        from scripts.recognition_service import error_locations, ROOT
        private_value='private credential and recognition data'
        namespace={'__file__':str(ROOT/'vehicle/common/runtime_registration.py')}
        exec(compile('def failing(value):\n    raise TypeError(value)\n',namespace['__file__'],'exec'),namespace)
        try:
            namespace['failing'](private_value)
        except TypeError as error:
            locations=error_locations(error)
        self.assertEqual(locations,[dict(file='vehicle/common/runtime_registration.py',line=2,function='failing')])
        self.assertNotIn(private_value,json.dumps(locations))

    def test_redis_auth_and_acl_fail_once_without_logging_driver_details(self):
        from scripts.recognition_service import main
        from redis.exceptions import AuthenticationError, NoPermissionError
        for error,code in ((AuthenticationError,'redis_authentication_failed'),
                           (NoPermissionError,'redis_acl_permission_denied')):
            with self.subTest(error=error),tempfile.TemporaryDirectory() as root,ExitStack() as stack:
                dsn=Path(root)/'dsn';dsn.write_text('dbname=unused');dsn.chmod(0o600)
                stack.enter_context(patch.dict(os.environ,dict(WAYCON_SHARED_RUNTIME_ENABLE='1',
                    WAYCON_DEV_ALLOW_INTERN_SUPERUSER='0',WAYCON_REDIS_URL='redis://unused',
                    WAYCON_ORG_ID='12345678-1234-4234-8234-123456789012',
                    WAYCON_IDENTITY_NAMESPACE='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb',
                    WAYCON_ARTIFACT_ROOT=root,WAYCON_DATABASE_DSN_FILE=str(dsn))))
                stack.enter_context(patch('sys.argv',['recognition_service.py','--service','plate','--name','auth-test']))
                stack.enter_context(patch('signal.signal'))
                stack.enter_context(patch('vehicle.common.runtime_guard.install'))
                connection=MagicMock();connection.info.server_version=160014
                connect=stack.enter_context(patch('psycopg.connect',return_value=connection))
                stack.enter_context(patch('vehicle.common.shared_postgres.PostgresState.check'))
                stack.enter_context(patch('vehicle.common.shared_postgres.PostgresState.check_delivery_tables'))
                stack.enter_context(patch('vehicle.common.shared_consumer.SharedConsumer',side_effect=error('private driver details')))
                output=stack.enter_context(redirect_stderr(StringIO()))
                self.assertEqual(main(),2)
                report=json.loads(output.getvalue())
                self.assertEqual(report['error_code'],code)
                self.assertFalse(report['retry'])
                self.assertNotIn('private driver details',output.getvalue())
                connect.assert_called_once();connection.close.assert_called_once()

    def test_presence_probe_reports_every_missing_relation_without_ddl(self):
        cursor=MagicMock()
        cursor.fetchone.side_effect=[(None,),('existing',),(None,)]
        with self.assertRaises(SchemaSetupRequired) as error:
            require_tables(cursor,('waycon_runtime.compatibility','waycon_runtime.inbox','db1_delivery.acceptance'))
        self.assertEqual(error.exception.tables,('waycon_runtime.compatibility','db1_delivery.acceptance'))
        self.assertTrue(all(call.args[0]=='SELECT to_regclass(%s)::text' for call in cursor.execute.call_args_list))

    def test_service_exits_once_before_redis_on_missing_schema(self):
        from scripts.recognition_service import main
        with tempfile.TemporaryDirectory() as root,ExitStack() as stack:
            dsn=Path(root)/'dsn';dsn.write_text('dbname=unused');dsn.chmod(0o600)
            stack.enter_context(patch.dict(os.environ,dict(WAYCON_SHARED_RUNTIME_ENABLE='1',
                WAYCON_DEV_ALLOW_INTERN_SUPERUSER='0',WAYCON_REDIS_URL='redis://unused',
                WAYCON_ORG_ID='12345678-1234-4234-8234-123456789012',
                WAYCON_IDENTITY_NAMESPACE='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb',
                WAYCON_ARTIFACT_ROOT=root,WAYCON_DATABASE_DSN_FILE=str(dsn))))
            stack.enter_context(patch('sys.argv',['recognition_service.py','--service','plate','--name','schema-test']))
            stack.enter_context(patch('signal.signal'))
            stack.enter_context(patch('vehicle.common.runtime_guard.install'))
            connection=MagicMock();connection.info.server_version=160014
            connect=stack.enter_context(patch('psycopg.connect',return_value=connection))
            stack.enter_context(patch('vehicle.common.shared_postgres.PostgresState.check',
                side_effect=SchemaSetupRequired(('waycon_runtime.compatibility',))))
            consumer=stack.enter_context(patch('vehicle.common.shared_consumer.SharedConsumer'))
            output=stack.enter_context(redirect_stderr(StringIO()))
            self.assertEqual(main(),2)
            report=json.loads(output.getvalue())
            self.assertFalse(report['retry'])
            self.assertEqual(report['missing_tables'],['waycon_runtime.compatibility'])
            connect.assert_called_once();consumer.assert_not_called();connection.close.assert_called_once()


if __name__=='__main__':unittest.main()
