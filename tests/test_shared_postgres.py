"""Exercise state persistence without requiring a live database or broker."""
from hashlib import sha256
import unittest
from unittest.mock import MagicMock

from contracts.db1.reference import canonical_json_bytes
from vehicle.common.shared_postgres import PostgresState, json_value


class PostgresStateTests(unittest.TestCase):
    def test_run_started_hashes_json_identity_and_persists_source_for_both_services(self):
        org='12345678-1234-4234-8234-123456789012'
        event=dict(event_id='event',run_id='run',camera_id='camera',track_id=0,
            kind='run.started',sequence=1,body=dict(source_kind='mp4',source_sha256='a'*64))
        raw=canonical_json_bytes(event)
        for service in ('plate','attributes'):
            with self.subTest(service=service):
                connection=MagicMock()
                cursor=connection.cursor.return_value.__enter__.return_value
                cursor.fetchone.side_effect=[None,None]
                state=PostgresState(connection,org,namespace='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb')
                state.apply(service,event,raw)
                calls=cursor.execute.call_args_list
                lock_call=next(call for call in calls if 'pg_advisory_xact_lock' in call.args[0])
                identity=[org,service,'run','camera',0]
                expected=int.from_bytes(sha256(canonical_json_bytes(identity)).digest()[:8],'big',signed=True)
                self.assertEqual(lock_call.args[1],(expected,))
                write=next(call for call in calls if 'INSERT INTO waycon_runtime.track_state' in call.args[0])
                self.assertEqual(write.args[1][:5],tuple(identity))
                self.assertEqual(json_value(write.args[1][5])['run_source'],event['body'])
                self.assertTrue(any('INSERT INTO waycon_runtime.inbox' in call.args[0] for call in calls))


if __name__=='__main__':unittest.main()
