"""Role checks: production defaults and the explicitly enabled intern exception."""
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock

from vehicle.common.db1_adapter import DB1Adapter, InvalidAcceptance, require_database_roles
from vehicle.common.recognition_transport import RecognitionCodec
from vehicle.common.shared_postgres import PostgresState
from vehicle.common.shared_delivery import ProductionDelivery


ORG='12345678-1234-4234-8234-123456789012'
NAMESPACE='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb'


class DatabaseRoleTests(unittest.TestCase):
    def test_production_accepts_only_unprivileged_roles(self):
        for rows,allowed in (([('app',False,False)],True),
                             ([('intern',False,False)],True),
                             ([('intern',True,True)],False),
                             ([('app',False,True)],False),([],False)):
            with self.subTest(rows=rows):
                cursor=MagicMock();cursor.fetchall.return_value=rows
                if allowed:require_database_roles(cursor)
                else:
                    with self.assertRaises(InvalidAcceptance):require_database_roles(cursor)

    def test_development_exception_requires_intern_for_both_identities(self):
        for rows,allowed in (([('intern',True,True)],True),
                             ([('other_admin',True,True)],False),
                             ([('intern',True,True),('app',False,False)],False),
                             ([('app',False,False)],True),([],False)):
            with self.subTest(rows=rows):
                cursor=MagicMock();cursor.fetchall.return_value=rows
                if allowed:require_database_roles(cursor,allow_development_intern=True)
                else:
                    with self.assertRaises(InvalidAcceptance):
                        require_database_roles(cursor,allow_development_intern=True)

    def test_shared_state_and_delivery_use_the_same_explicit_exception(self):
        settings=SimpleNamespace(org_id=ORG,namespace=NAMESPACE)
        for enabled in (False,True):
            with self.subTest(enabled=enabled):
                connection=MagicMock()
                cursor=connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value=('waycon-inference-v4',)
                cursor.fetchall.return_value=[('intern',True,True)]
                state=PostgresState(connection,ORG,namespace=NAMESPACE,allow_development_intern=enabled)
                if enabled:state.check()
                else:
                    with self.assertRaises(InvalidAcceptance):state.check()
                delivery=ProductionDelivery(settings,state,'/unused',service='plate')
                self.assertIs(delivery.adapter.allow_development_intern,enabled)

    def test_adapter_default_is_strict_and_non_boolean_flags_are_rejected(self):
        validation=RecognitionCodec(ORG,NAMESPACE).validation
        self.assertFalse(DB1Adapter(validation=validation).allow_development_intern)
        with self.assertRaises(ValueError):
            DB1Adapter(validation=validation,allow_development_intern='1')
        with self.assertRaises(ValueError):
            PostgresState(None,ORG,namespace=NAMESPACE,allow_development_intern='1')


if __name__=='__main__':unittest.main()
