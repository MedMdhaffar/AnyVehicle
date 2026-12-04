"""Read-only full-video benchmark completion check for shared delivery."""
import argparse
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
SERVICES=('plate','attributes')


def database_report(connection, settings, config, status):
    from contracts.db1.reference import strict_loads
    expected=status.get('counters',{}).get('published_events')
    tracks=status.get('counters',{}).get('tracks')
    identity=(settings.org_id,config['run_id'])
    inbox={service:{} for service in SERVICES}
    results={service:{} for service in SERVICES}
    receipts={service:[] for service in SERVICES}
    with connection.transaction(),connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SELECT set_config('app.org_id',%s,true),set_config('statement_timeout','10s',true)",(settings.org_id,))
        cursor.execute('SELECT service,event_id,digest,camera_id FROM waycon_runtime.inbox WHERE org_id=%s AND run_id=%s',identity)
        for service,event,digest,camera in cursor.fetchall():
            inbox[service][str(event)]=(digest,camera)
        cursor.execute('SELECT service,camera_id,track_id,source_digest FROM waycon_runtime.results WHERE org_id=%s AND run_id=%s',identity)
        for service,camera,track,digest in cursor.fetchall():
            results[service][(*identity,camera,track)]=digest
        cursor.execute("""SELECT service,identity FROM waycon_runtime.service_acceptance
            WHERE org_id=%s AND convert_from(identity,'UTF8')::jsonb->>1=%s""",identity)
        for service,scope in cursor.fetchall():
            receipts[service].append(tuple(strict_loads(bytes(scope))))
        cursor.execute('''SELECT r.model_key,r.detector_model_key,c.camera_id
            FROM public.dim_run r JOIN public.dim_camera c USING(camera_key,org_id)
            WHERE r.org_id=%s AND r.run_id=%s''',identity)
        runs=cursor.fetchall()
        cursor.execute('''SELECT c.camera_id,f.track_id,f.models_id
            FROM public.fact_vehicle f
            JOIN public.dim_run r USING(run_key,org_id,camera_key)
            JOIN public.dim_camera c USING(camera_key,org_id)
            WHERE r.org_id=%s AND r.run_id=%s''',identity)
        vehicles=cursor.fetchall()
    parents={(*identity,camera,track) for camera,track,_ in vehicles}
    shared_run=(len(runs)==1 and runs[0][0] is None and runs[0][1] is not None
                and runs[0][2]==status['camera_id'])
    counters_valid=type(expected) is int and expected>=3 and type(tracks) is int and tracks>=0
    checks=dict(producer_counters=counters_valid,shared_run=shared_run,
        shared_vehicle_parents=(len(vehicles)==len(parents)==tracks
            and all(group is None for _,_,group in vehicles)),
        identical_event_evidence=inbox['plate']==inbox['attributes'],
        identical_track_evidence=results['plate']==results['attributes'],
        event_counts_and_camera=all(len(inbox[service])==expected
            and all(camera==status['camera_id'] for _,camera in inbox[service].values())
            for service in SERVICES),
        decisions_receipts_and_parents=all(len(results[service])==len(receipts[service])==tracks
            and set(receipts[service])==set(results[service])==parents for service in SERVICES))
    report=dict(producer_status=status['status'],expected_events_per_group=expected,tracks=tracks,
        producer_counters_available=counters_valid,shared_run=shared_run,
        committed_inputs={service:len(inbox[service]) for service in SERVICES},
        service_results={service:len(results[service]) for service in SERVICES},
        service_acceptances={service:len(receipts[service]) for service in SERVICES},
        vehicle_facts=len(vehicles),database_checks=checks,database_complete=all(checks.values()))
    return report,{event:digest for event,(digest,_) in inbox['plate'].items()}


def redis_report(client, settings, events):
    """Verify this run's ACKs without fetching model payloads or changing Redis.

    Group lag can include other runs. A target entry must have been delivered
    and be absent from each PEL. Producer dedup records supply its stream ID;
    missing/expired records (seven-day TTL) cannot establish acknowledgment.
    """
    from vehicle.common.shared_transport import GROUPS
    def stream_id(value):
        if isinstance(value,bytes):value=value.decode()
        return tuple(map(int,value.split('-')))
    entries=set()
    missing=0
    items=list(events.items())
    for start in range(0,len(items),256):
        batch=items[start:start+256]
        values=client.mget([settings.stream+':event:'+event for event,_ in batch])
        for (_,digest),value in zip(batch,values):
            if value is None:
                missing+=1
                continue
            recorded,entry=value.decode().split('|')
            if recorded!=digest:raise ValueError('redis_publication_digest_mismatch')
            entries.add(stream_id(entry))
    groups={row['name'].decode():row for row in client.xinfo_groups(settings.stream)}
    acknowledgments={}
    for service,group in zip(SERVICES,GROUPS):
        acknowledged=0
        if group in groups and entries:
            first,last=min(entries),max(entries)
            minimum='-'.join(map(str,first))
            maximum='-'.join(map(str,last))
            pending=set()
            while True:
                rows=client.xpending_range(settings.stream,group,minimum,maximum,256)
                pending.update(stream_id(row['message_id']) for row in rows)
                if len(rows)<256:break
                minimum='('+rows[-1]['message_id'].decode()
            delivered=stream_id(groups[group]['last-delivered-id'])
            acknowledged=sum(entry<=delivered and entry not in pending for entry in entries)
        acknowledgments[service]=acknowledged
    return dict(acknowledged_events=acknowledgments,missing_publication_records=missing,
        missing_consumer_groups=[group for group in GROUPS if group not in groups],
        redis_ack_complete=(not missing and len(entries)==len(events)>0
            and all(value==len(events) for value in acknowledgments.values())))


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--timeout',type=float,default=120)
    args=parser.parse_args(argv)
    if not 0 < args.timeout <= 3600:parser.error('timeout must be in (0,3600]')
    from vehicle.common.console_stack import private_file
    from vehicle.common.shared_transport import SharedSettings, VERSION
    import psycopg
    settings=SharedSettings.from_env()
    dsn=private_file(os.environ['WAYCON_DATABASE_DSN_FILE']).read_text().strip()
    config=json.loads((args.directory/'config.json').read_text())
    deadline=time.monotonic()+args.timeout
    client=settings.client()
    try:
        with psycopg.connect(dsn,autocommit=True,connect_timeout=5) as connection:
            while True:
                status=json.loads((args.directory/'status.json').read_text())
                if status.get('org_id') != settings.org_id:
                    raise ValueError('configured_tenant_differs_from_run')
                if status.get('run_id') != config['run_id'] or status.get('runtime_version') != VERSION:
                    raise ValueError('shared_run_identity_or_version_mismatch')
                report,events=database_report(connection,settings,config,status)
                report.update(redis_ack_complete=False)
                if report['database_complete']:
                    report.update(redis_report(client,settings,events))
                terminal=status['status'] in ('completed','stopped','partial')
                complete=terminal and report['database_complete'] and report['redis_ack_complete']
                report.update(delivery_complete=complete,
                    full_video_complete=status.get('full_video_complete') is True,
                    benchmark_complete=(complete and config['source_kind']=='mp4'
                        and status['status']=='completed' and status.get('end_reason')=='eof'
                        and status.get('full_video_complete') is True))
                if complete or status['status']=='failed' or time.monotonic()>=deadline:
                    print(json.dumps(report,indent=2))
                    return 0 if report['benchmark_complete'] else 1
                time.sleep(.5)
    finally:
        client.close()


if __name__=='__main__':raise SystemExit(main())
