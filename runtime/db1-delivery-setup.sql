-- One-time service-owned delivery support schema. Review before platform deployment.
-- Generated for this checkout by prepare_delivery_schema.py; apply once after review.
-- Existing public tables, users, grants and rows are not changed.
BEGIN;
SET LOCAL lock_timeout='2s';
SET LOCAL statement_timeout='15s';
CREATE SCHEMA IF NOT EXISTS db1_delivery;
CREATE TABLE db1_delivery.compatibility (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    metadata bytea NOT NULL
);
CREATE TABLE db1_delivery.acceptance (
    org_id uuid NOT NULL REFERENCES public.dim_org,
    logical_identity bytea NOT NULL,
    payload bytea NOT NULL,
    digest text NOT NULL CHECK (length(digest)=64),
    PRIMARY KEY (org_id,logical_identity)
);
CREATE TABLE db1_delivery.row_receipt (
    org_id uuid NOT NULL,
    logical_identity bytea NOT NULL,
    row_kind text NOT NULL CHECK (row_kind IN ('fact_vehicle','fact_vehicle_colour','fact_plate_read','fact_vehicle_make')),
    uid uuid NOT NULL,
    delivery bytea NOT NULL,
    projection bytea NOT NULL,
    delivery_sha256 text NOT NULL CHECK (length(delivery_sha256)=64),
    projection_sha256 text NOT NULL CHECK (length(projection_sha256)=64),
    PRIMARY KEY (row_kind,uid),
    FOREIGN KEY (org_id,logical_identity) REFERENCES db1_delivery.acceptance
);
ALTER TABLE db1_delivery.acceptance ENABLE ROW LEVEL SECURITY;
ALTER TABLE db1_delivery.acceptance FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON db1_delivery.acceptance
    USING (org_id=NULLIF(current_setting('app.org_id',true),'')::uuid)
    WITH CHECK (org_id=NULLIF(current_setting('app.org_id',true),'')::uuid);
ALTER TABLE db1_delivery.row_receipt ENABLE ROW LEVEL SECURITY;
ALTER TABLE db1_delivery.row_receipt FORCE ROW LEVEL SECURITY;
CREATE POLICY org_isolation ON db1_delivery.row_receipt
    USING (org_id=NULLIF(current_setting('app.org_id',true),'')::uuid)
    WITH CHECK (org_id=NULLIF(current_setting('app.org_id',true),'')::uuid);
INSERT INTO db1_delivery.compatibility(singleton,metadata)
    VALUES (true,decode('7b22646961676e6f737469635f736368656d615f736861323536223a2230656237626166323533366561303663366238303365306439386564353532353037303663333764613761383435613436626563643834613966393265646262222c22657175616c697479223a2265786163742d63616e6f6e6963616c2d61636365707465642d656e76656c6f70652d7631222c22666f726d6174223a226462312d64656c69766572792d72656365697074732d7631222c22726f775f736368656d615f736861323536223a2238316361646430653435333938653361626466653936613963396165303363646135366335303237353961636639623663623834323430383261303630376164227d','hex'));
COMMIT;
