-- Apply explicitly as the platform schema owner, never from the engine/service.
-- Grant the dedicated service role USAGE on this schema and SELECT/INSERT/UPDATE
-- on these tables. Do not grant DELETE or schema ownership to runtime processes.
BEGIN;
CREATE SCHEMA IF NOT EXISTS waycon_runtime;
CREATE TABLE waycon_runtime.compatibility (
    singleton boolean PRIMARY KEY CHECK (singleton), version text NOT NULL
);
INSERT INTO waycon_runtime.compatibility VALUES (true, 'waycon-inference-v4');
CREATE TABLE waycon_runtime.inbox (
    org_id uuid NOT NULL, service text NOT NULL CHECK (service IN ('plate','attributes')),
    event_id uuid NOT NULL, digest text NOT NULL CHECK (length(digest)=64),
    run_id text NOT NULL, camera_id text NOT NULL, track_id bigint NOT NULL,
    PRIMARY KEY(org_id,service,event_id)
);
CREATE TABLE waycon_runtime.track_state (
    org_id uuid NOT NULL, service text NOT NULL CHECK (service IN ('plate','attributes')),
    run_id text NOT NULL, camera_id text NOT NULL, track_id bigint NOT NULL,
    state jsonb NOT NULL,
    PRIMARY KEY(org_id,service,run_id,camera_id,track_id)
);
CREATE TABLE waycon_runtime.results (
    org_id uuid NOT NULL, service text NOT NULL CHECK (service IN ('plate','attributes')),
    run_id text NOT NULL, camera_id text NOT NULL, track_id bigint NOT NULL,
    source_digest text NOT NULL, evidence jsonb NOT NULL, result jsonb NOT NULL,
    PRIMARY KEY(org_id,service,run_id,camera_id,track_id)
);
CREATE TABLE waycon_runtime.accepted (
    org_id uuid NOT NULL, run_id text NOT NULL, camera_id text NOT NULL, track_id bigint NOT NULL,
    payload bytea NOT NULL, digest text NOT NULL CHECK (length(digest)=64),
    PRIMARY KEY(org_id,run_id,camera_id,track_id)
);
ALTER TABLE waycon_runtime.inbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE waycon_runtime.inbox FORCE ROW LEVEL SECURITY;
ALTER TABLE waycon_runtime.track_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE waycon_runtime.track_state FORCE ROW LEVEL SECURITY;
ALTER TABLE waycon_runtime.results ENABLE ROW LEVEL SECURITY;
ALTER TABLE waycon_runtime.results FORCE ROW LEVEL SECURITY;
ALTER TABLE waycon_runtime.accepted ENABLE ROW LEVEL SECURITY;
ALTER TABLE waycon_runtime.accepted FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant ON waycon_runtime.inbox USING (org_id=current_setting('app.org_id')::uuid);
CREATE POLICY tenant ON waycon_runtime.track_state USING (org_id=current_setting('app.org_id')::uuid);
CREATE POLICY tenant ON waycon_runtime.results USING (org_id=current_setting('app.org_id')::uuid);
CREATE POLICY tenant ON waycon_runtime.accepted USING (org_id=current_setting('app.org_id')::uuid);
COMMIT;
