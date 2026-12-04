"""Completion must match independent receipts and run-scoped Redis ACKs."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from contracts.db1.reference import canonical_json_bytes
from scripts import check_shared_run as check
from vehicle.common.shared_transport import SharedSettings, GROUPS, VERSION

ORG='12345678-1234-4234-8234-123456789012'
NS='98c2adf9-264e-4ac2-b6a1-3239fa02ecbb'
SETTINGS=SharedSettings('redis://unused',ORG,NS,Path('/tmp'))
CONFIG=dict(run_id='run',source_kind='mp4')
STATUS=dict(run_id='run',runtime_version=VERSION,org_id=ORG,camera_id='camera',
    status='completed',end_reason='eof',full_video_complete=True,
    counters=dict(published_events=3,tracks=1))


def database(tracks=(10,)):
    inbox=[(service,'event-'+str(i),'a'*64,'camera')
           for service in check.SERVICES for i in range(3)]
    results=[(service,'camera',track,'b'*64) for service in check.SERVICES for track in tracks]
    receipts=[(service,canonical_json_bytes([ORG,'run','camera',track]))
              for service in check.SERVICES for track in tracks]
    rows=[inbox,results,receipts,[(None,42,'camera')],[('camera',track,None) for track in tracks]]
    connection=MagicMock()
    cursor=connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.side_effect=rows
    return connection,cursor,rows


def broker():
    client=MagicMock()
    client.mget.side_effect=lambda keys:[b'a'*64+b'|100-'+key.rsplit('-',1)[-1].encode() for key in keys]
    client.xinfo_groups.return_value=[dict(name=group.encode(),**{'last-delivered-id':b'100-2'}) for group in GROUPS]
    client.xpending_range.return_value=[]
    return client


class DatabaseCompletionTests(unittest.TestCase):
    def inspect(self,rows_change=None,status=None,tracks=(10,)):
        connection,cursor,rows=database(tracks)
        if rows_change:rows_change(rows)
        report,events=check.database_report(connection,SETTINGS,CONFIG,status or STATUS)
        queries=[call.args[0] for call in cursor.execute.call_args_list]
        self.assertIn('READ ONLY',queries[0])
        self.assertTrue(all(query.startswith(('SELECT','SET')) for query in queries))
        self.assertFalse(any('db1_delivery' in query or 'waycon_runtime.accepted' in query for query in queries))
        return report,events

    def test_independent_service_receipts_complete_without_old_joined_acceptances(self):
        report,events=self.inspect()
        self.assertTrue(report['database_complete'])
        self.assertEqual(report['service_acceptances'],dict(plate=1,attributes=1))
        self.assertEqual(len(events),3)

    def test_zero_track_run_still_requires_registered_run_and_published_events(self):
        report,_=self.inspect(tracks=(),status=dict(STATUS,counters=dict(published_events=3,tracks=0)))
        self.assertTrue(report['database_complete'])
        report,_=self.inspect(lambda rows:rows[3].clear(),tracks=(),
            status=dict(STATUS,counters=dict(published_events=3,tracks=0)))
        self.assertFalse(report['database_complete'])

    def test_missing_counters_do_not_turn_empty_run_into_success(self):
        report,_=self.inspect(status=dict(STATUS,counters={}),tracks=())
        self.assertFalse(report['database_complete'])
        self.assertFalse(report['producer_counters_available'])

    def test_each_service_requires_its_own_receipt(self):
        for service in check.SERVICES:
            with self.subTest(service=service):
                def remove(rows):rows[2][:]=[row for row in rows[2] if row[0]!=service]
                report,_=self.inspect(remove)
                self.assertFalse(report['database_complete'])

    def test_equal_counts_cannot_hide_wrong_receipt_identity(self):
        for scope in ([ORG,'run','camera',11],[ORG,'run','wrong-camera',10],
                      ['other-org','run','camera',10]):
            with self.subTest(scope=scope):
                report,_=self.inspect(lambda rows:rows[2].__setitem__(1,('attributes',canonical_json_bytes(scope))))
                self.assertFalse(report['database_complete'])

    def test_equal_counts_cannot_hide_wrong_parent_or_peer_evidence(self):
        changes=[lambda rows:rows[4].__setitem__(0,('camera',11,None)),
                 lambda rows:rows[4].__setitem__(0,('wrong-camera',10,None)),
                 lambda rows:rows[4].__setitem__(0,('camera',10,1)),
                 lambda rows:rows[4].append(('camera',10,None)),
                 lambda rows:rows[1].__setitem__(1,('attributes','camera',11,'b'*64)),
                 lambda rows:rows[1].__setitem__(1,('attributes','camera',10,'c'*64)),
                 lambda rows:rows[0].__setitem__(3,('attributes','wrong-event','a'*64,'camera')),
                 lambda rows:rows[0].__setitem__(3,('attributes','event-0','c'*64,'camera')),
                 lambda rows:rows[3].__setitem__(0,(1,None,'camera'))]
        for i,change in enumerate(changes):
            with self.subTest(change=i):
                report,_=self.inspect(change)
                self.assertFalse(report['database_complete'])

    def test_canonical_exponent_track_identity_matches_integer_database_key(self):
        # canonical_json_bytes serializes 10 as 1e1; strict_loads must retain exact numbers.
        track=10**16+10
        report,_=self.inspect(tracks=(track,))
        self.assertTrue(report['database_complete'])


class RedisCompletionTests(unittest.TestCase):
    def inspect(self,client=None):
        return check.redis_report(client or broker(),SETTINGS,{'event-'+str(i):'a'*64 for i in range(3)})

    def test_deleted_entries_still_verify_via_publication_records_and_group_pels(self):
        client=broker();report=self.inspect(client)
        self.assertTrue(report['redis_ack_complete'])
        self.assertEqual(report['acknowledged_events'],dict(plate=3,attributes=3))
        self.assertEqual({call[0] for call in client.method_calls},{'mget','xinfo_groups','xpending_range'})

    def test_commit_before_ack_remains_incomplete(self):
        client=broker()
        client.xpending_range.side_effect=lambda stream,group,*args:[{'message_id':b'100-1'}] if group==GROUPS[1] else []
        report=self.inspect(client)
        self.assertFalse(report['redis_ack_complete'])
        self.assertEqual(report['acknowledged_events']['attributes'],2)

    def test_undelivered_entries_are_not_acknowledged_even_with_empty_pel(self):
        client=broker();client.xinfo_groups.return_value[1]['last-delivered-id']=b'100-0'
        report=self.inspect(client)
        self.assertFalse(report['redis_ack_complete'])
        self.assertEqual(report['acknowledged_events']['attributes'],1)

    def test_other_runs_pending_entries_do_not_block_target(self):
        client=broker();client.xpending_range.return_value=[{'message_id':b'100-99'}]
        self.assertTrue(self.inspect(client)['redis_ack_complete'])

    def test_missing_group_or_expired_publication_mapping_cannot_pass(self):
        client=broker();client.xinfo_groups.return_value.pop()
        self.assertFalse(self.inspect(client)['redis_ack_complete'])
        client=broker();client.mget.side_effect=None;client.mget.return_value=[None]*3
        report=self.inspect(client)
        self.assertFalse(report['redis_ack_complete'])
        self.assertEqual(report['missing_publication_records'],3)

    def test_publication_digest_conflict_is_rejected(self):
        client=broker();client.mget.side_effect=None;client.mget.return_value=[b'c'*64+b'|100-0']*3
        with self.assertRaisesRegex(ValueError,'redis_publication_digest_mismatch'):self.inspect(client)

    def test_pending_scan_paginates_past_other_runs(self):
        client=broker()
        # IDs from another interleaved run fill the first page; target is on page two.
        client.mget.side_effect=lambda keys:[b'a'*64+f'|100-{int(key.rsplit("-",1)[-1])*300}'.encode() for key in keys]
        for group in client.xinfo_groups.return_value:group['last-delivered-id']=b'100-600'
        entries=[{'message_id':f'100-{i}'.encode()} for i in range(1,257)]
        client.xpending_range.side_effect=[entries,[{'message_id':b'100-300'}],[]]
        report=self.inspect(client)
        self.assertFalse(report['redis_ack_complete'])
        self.assertEqual(client.xpending_range.call_args_list[1].args[2],'(100-256')


class RealRedisCompletionTests(unittest.TestCase):
    def test_commit_before_ack_then_drain_and_ignore_unrelated_run(self):
        from hashlib import sha256
        from test_shared_recovery import Broker
        from vehicle.common.shared_transport import acknowledge,decode_event,encode_event
        broker_=Broker()
        self.addCleanup(broker_.close)
        client,settings=broker_.client,broker_.settings
        events={}
        for sequence,kind in enumerate(('run.started','run.models','run.ended'),1):
            _,raw=broker_.publish(kind=kind,sequence=sequence)
            events[decode_event(raw,settings)['event_id']]=sha256(raw).hexdigest()
        for group in GROUPS:
            rows=client.xreadgroup(group,'checker-test',{settings.stream:'>'},count=32)[0][1]
            for entry,_ in rows[:-1] if group==GROUPS[1] else rows:
                acknowledge(client,settings,group,entry)
        report=check.redis_report(client,settings,events)
        self.assertFalse(report['redis_ack_complete'])
        self.assertEqual(report['acknowledged_events'],dict(plate=3,attributes=2))
        acknowledge(client,settings,GROUPS[1],rows[-1][0])
        self.assertEqual(client.xlen(settings.stream),0)
        self.assertTrue(check.redis_report(client,settings,events)['redis_ack_complete'])
        other=encode_event(settings,run_id='other-run',camera_id='camera',track_id=0,
            kind='run.started',sequence=1,body={})
        broker_.publisher.publish(other)
        for group in GROUPS:client.xreadgroup(group,'other-consumer',{settings.stream:'>'},count=32)
        before=client.xinfo_groups(settings.stream)
        self.assertTrue(check.redis_report(client,settings,events)['redis_ack_complete'])
        self.assertEqual(client.xinfo_groups(settings.stream),before)
        self.assertEqual(client.xlen(settings.stream),1)


class CompletionCLITests(unittest.TestCase):
    def run_check(self,status,db_complete=True,ack_complete=True):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'config.json').write_text(json.dumps(CONFIG))
            (root/'status.json').write_text(json.dumps(status))
            private=MagicMock();private.read_text.return_value='not-a-real-dsn'
            client=MagicMock()
            report=dict(database_complete=db_complete)
            output=StringIO()
            with patch.dict(os.environ,WAYCON_DATABASE_DSN_FILE='/unused'), \
                 patch('vehicle.common.console_stack.private_file',return_value=private), \
                 patch.object(SharedSettings,'from_env',return_value=SETTINGS), \
                 patch.object(SharedSettings,'client',return_value=client), \
                 patch('psycopg.connect') as connect, \
                 patch.object(check,'database_report',return_value=(report,{})), \
                 patch.object(check,'redis_report',return_value=dict(redis_ack_complete=ack_complete)), \
                 patch.object(check.time,'monotonic',side_effect=[0,2]), \
                 patch.object(check.time,'sleep') as sleep,redirect_stdout(output):
                code=check.main([str(root),'--timeout','1'])
                sleep.assert_not_called()
                connect.assert_called_once_with('not-a-real-dsn',autocommit=True,connect_timeout=5)
            client.close.assert_called_once()
            return code,json.loads(output.getvalue())

    def test_complete_full_video_exits_success(self):
        code,report=self.run_check(STATUS)
        self.assertEqual(code,0)
        self.assertTrue(report['benchmark_complete'])
        self.assertTrue(report['delivery_complete'])

    def test_stopped_partial_failed_and_running_do_not_pass_benchmark(self):
        for state in ('stopped','partial','failed','running'):
            with self.subTest(state=state):
                code,report=self.run_check(dict(STATUS,status=state))
                self.assertEqual(code,1)
                self.assertFalse(report['benchmark_complete'])

    def test_non_eof_or_incomplete_video_cannot_pass_benchmark(self):
        for change in (dict(end_reason='time_limit'),dict(full_video_complete=False)):
            with self.subTest(change=change):
                code,report=self.run_check(dict(STATUS,**change))
                self.assertEqual(code,1)
                self.assertTrue(report['delivery_complete'])
                self.assertFalse(report['benchmark_complete'])

    def test_timeout_with_missing_receipt_or_ack_exits_failure(self):
        for database_complete,ack_complete in ((False,True),(True,False)):
            with self.subTest(database=database_complete,ack=ack_complete):
                code,report=self.run_check(STATUS,database_complete,ack_complete)
                self.assertEqual(code,1)
                self.assertFalse(report['delivery_complete'])


if __name__=='__main__':unittest.main()
