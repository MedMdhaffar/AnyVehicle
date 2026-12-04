"""Start one long-lived CPU recognition service; never loads inference models."""
import argparse
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time
import traceback

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def error_locations(error):
    """Report code locations only; exception messages and locals stay private."""
    return [dict(file=str(Path(frame.filename).relative_to(ROOT)),line=frame.lineno,function=frame.name)
            for frame in traceback.extract_tb(error.__traceback__)
            if Path(frame.filename).is_relative_to(ROOT)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--service', choices=('plate','attributes'), required=True)
    parser.add_argument('--name', required=True, help='Unique, stable process identity')
    args = parser.parse_args()
    if not 0 < len(args.name) <= 64:parser.error('consumer name must have 1..64 characters')
    from vehicle.common.runtime_guard import install
    install()
    # Match the producer's numerical CPU path for frozen-gallery tie handling.
    os.environ.update(OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1')
    from vehicle.common.shared_transport import SharedSettings
    from vehicle.common.shared_postgres import PostgresState, SchemaSetupRequired
    from vehicle.common.shared_consumer import SharedConsumer
    from vehicle.common.shared_delivery import ProductionDelivery
    from vehicle.common.console_stack import private_file
    from vehicle.common.platform_registrations import RegistrationUnavailable
    from redis.exceptions import AuthenticationError, NoPermissionError
    import psycopg
    if os.environ.get('WAYCON_SHARED_RUNTIME_ENABLE') != '1':
        raise RuntimeError('shared_runtime_cutover_not_enabled')
    settings = SharedSettings.from_env()
    dsn = private_file(os.environ['WAYCON_DATABASE_DSN_FILE']).read_text().strip()
    registration_path = os.environ.get('WAYCON_REGISTRATIONS_DIR')
    registrations = Path(registration_path).expanduser().resolve() if registration_path else settings.artifact_root/'runtime'/'registrations'
    allow_development_intern = os.environ.get('WAYCON_DEV_ALLOW_INTERN_SUPERUSER') == '1'
    if allow_development_intern:
        print(json.dumps(dict(service=args.service,development_role_exception='intern',
            warning='PostgreSQL tenant RLS is not enforced for a superuser or BYPASSRLS account.')),
            file=sys.stderr,flush=True)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM): signal.signal(sig, lambda *_:stop.set())
    while not stop.is_set():
        connection = consumer = None
        try:
            connection = psycopg.connect(dsn, autocommit=True, connect_timeout=5)
            if not 160000 <= connection.info.server_version < 170000:
                raise RuntimeError('production_db1_requires_postgresql16')
            state = PostgresState(connection,settings.org_id,namespace=settings.namespace,
                allow_development_intern=allow_development_intern)
            state.check()
            state.check_delivery_tables()
            consumer = SharedConsumer(settings,args.service,args.name,state,
                                      ProductionDelivery(settings,state,registrations,service=args.service))
            next_report=0
            while not stop.is_set():
                consumer.step()
                if time.monotonic() >= next_report:
                    groups=consumer.client.xinfo_groups(settings.stream)
                    group=next(row for row in groups if row['name'].decode()==consumer.group)
                    print(json.dumps(dict(service=args.service,session_batches=consumer.batches,
                        session_handled_events=consumer.events,pending=group['pending'],lag=group.get('lag'),
                        stream_depth=consumer.client.xlen(settings.stream),
                        operational_metrics=consumer.metrics.snapshot())),flush=True)
                    next_report=time.monotonic()+5
        except AuthenticationError:
            print(json.dumps(dict(service=args.service,error_code='redis_authentication_failed',retry=False,
                message='Redis rejected authentication. Supply its username/password in WAYCON_REDIS_URL; PostgreSQL credentials are separate. Do not print the URL with credentials.')),
                file=sys.stderr,flush=True)
            return 2
        except NoPermissionError:
            print(json.dumps(dict(service=args.service,error_code='redis_acl_permission_denied',retry=False,
                message='The Redis account lacks a required command permission. Have its administrator verify the Waycon Redis ACL.')),
                file=sys.stderr,flush=True)
            return 2
        except SchemaSetupRequired as error:
            print(json.dumps(dict(service=args.service,error_code='database_schema_setup_required',retry=False,
                missing_tables=list(error.tables),
                message='Required tables are missing. Stop and have the database owner install the reviewed schemas; changing environment variables will not create them.')),
                file=sys.stderr,flush=True)
            return 2
        except psycopg.errors.UndefinedTable:
            print(json.dumps(dict(service=args.service,error_code='database_table_missing',retry=False,
                message='A required database table is missing. Have the database owner verify the runtime and delivery schemas.')),
                file=sys.stderr,flush=True)
            return 2
        except Exception as error:
            # SQL exception text, DSNs and event bodies can contain secrets.
            print(json.dumps(dict(service=args.service,error_type=type(error).__name__,retry=True,
                error_code=error.code if isinstance(error,RegistrationUnavailable) else None,
                error_locations=error_locations(error),
                last_event_id=consumer.last_event_id if consumer else None,
                last_entry_id=consumer.last_entry_id.decode() if consumer and consumer.last_entry_id else None)),
                file=sys.stderr,flush=True)
            stop.wait(1)
        finally:
            if consumer is not None: consumer.close()
            if connection is not None: connection.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
