"""Read-only delivery completion check, independent of engine lifetime."""
import argparse
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--timeout',type=float,default=120)
    args=parser.parse_args()
    if not 0 < args.timeout <= 3600:parser.error('timeout must be in (0,3600]')
    from vehicle.common.console_stack import private_file
    from vehicle.common.shared_transport import SharedSettings
    import psycopg
    settings=SharedSettings.from_env()
    dsn=private_file(os.environ['WAYCON_DATABASE_DSN_FILE']).read_text().strip()
    config=json.loads((args.directory/'config.json').read_text())
    deadline=time.monotonic()+args.timeout
    report={}
    with psycopg.connect(dsn,autocommit=True,connect_timeout=5) as connection:
        while True:
            status=json.loads((args.directory/'status.json').read_text())
            if status.get('org_id') != settings.org_id:
                raise ValueError('configured_tenant_differs_from_run')
            expected=status.get('counters',{}).get('published_events',0)
            tracks=status.get('counters',{}).get('tracks',0)
            identity=(settings.org_id,config['run_id'],status['camera_id'])
            with connection.transaction(),connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION READ ONLY')
                cursor.execute("SELECT set_config('app.org_id',%s,true)",(settings.org_id,))
                cursor.execute('SELECT service,count(*) FROM waycon_runtime.inbox WHERE org_id=%s AND run_id=%s AND camera_id=%s GROUP BY service',identity)
                inbox=dict(cursor.fetchall())
                cursor.execute('SELECT service,count(*) FROM waycon_runtime.results WHERE org_id=%s AND run_id=%s AND camera_id=%s GROUP BY service',identity)
                results=dict(cursor.fetchall())
                cursor.execute('SELECT count(*) FROM waycon_runtime.accepted WHERE org_id=%s AND run_id=%s AND camera_id=%s',identity)
                prepared=cursor.fetchone()[0]
                cursor.execute("SELECT count(*) FROM db1_delivery.acceptance WHERE org_id=%s AND convert_from(logical_identity,'UTF8')::jsonb->>1=%s",identity[:2])
                committed=cursor.fetchone()[0]
                facts=0
                if tracks:
                    cursor.execute('''SELECT count(*) FROM public.fact_vehicle f
                        JOIN public.dim_run r ON r.run_key=f.run_key AND r.org_id=f.org_id AND r.camera_key=f.camera_key
                        JOIN public.dim_camera c ON c.camera_key=r.camera_key AND c.org_id=r.org_id
                        WHERE r.org_id=%s AND r.run_id=%s AND c.camera_id=%s''',identity)
                    facts=cursor.fetchone()[0]
            report=dict(producer_status=status['status'],expected_events_per_group=expected,tracks=tracks,
                committed_inputs=inbox,service_results=results,prepared_acceptances=prepared,
                db1_acceptances=committed,vehicle_facts=facts)
            complete=(status['status'] in ('completed','stopped','partial') and
                all(inbox.get(service,0)==expected and results.get(service,0)==tracks for service in ('plate','attributes'))
                and prepared==committed==facts==tracks)
            if complete or status['status']=='failed' or time.monotonic()>=deadline:
                report['delivery_complete']=complete
                print(json.dumps(report,indent=2))
                return 0 if complete else 1
            time.sleep(.5)


if __name__=='__main__':raise SystemExit(main())
