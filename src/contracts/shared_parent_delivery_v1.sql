-- REVIEW REQUIRED: apply to a private test database first. No data is rewritten.
-- Requires the platform's 0005/0006 schema and shared_runtime_v4.sql.
BEGIN;
SET LOCAL lock_timeout='5s';
ALTER TABLE public.dim_run ADD COLUMN detector_model_key bigint REFERENCES public.dim_model(model_key);
ALTER TABLE public.dim_run ADD CONSTRAINT shared_run_detector CHECK (detector_model_key IS NULL OR model_key IS NULL);
ALTER TABLE public.fact_vehicle ALTER COLUMN models_id DROP NOT NULL;
ALTER TABLE public.fact_plate_read DROP CONSTRAINT fact_plate_read_vehicle_group_fk;
ALTER TABLE public.fact_vehicle_colour DROP CONSTRAINT fact_vehicle_colour_vehicle_group_fk;
ALTER TABLE public.fact_vehicle_make DROP CONSTRAINT fact_vehicle_make_vehicle_group_fk;
-- Existing ungrouped parent FKs, UNIQUE(run_key,track_id), tenant/camera FKs,
-- result fixed-group checks and result-to-model group FKs remain in force.
CREATE FUNCTION waycon_runtime.check_parent_group() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE parent_group smallint; detector bigint; run_group smallint;
BEGIN
  IF TG_TABLE_NAME='fact_vehicle' THEN
    SELECT model_key,detector_model_key INTO run_group,detector FROM public.dim_run
      WHERE run_key=NEW.run_key AND org_id=NEW.org_id AND camera_key=NEW.camera_key;
    IF NOT FOUND OR (detector IS NOT NULL AND NEW.models_id IS NOT NULL)
       OR (detector IS NULL AND (NEW.models_id IS NULL OR NEW.models_id IS DISTINCT FROM run_group)) THEN
      RAISE EXCEPTION 'vehicle run group mismatch' USING ERRCODE='23514';
    END IF;
    IF TG_OP='UPDATE' AND NEW.models_id IS DISTINCT FROM OLD.models_id THEN
      RAISE EXCEPTION 'vehicle parent group is immutable' USING ERRCODE='23514';
    END IF;
  ELSE
    SELECT models_id INTO parent_group FROM public.fact_vehicle
      WHERE run_key=NEW.run_key AND track_id=NEW.track_id AND org_id=NEW.org_id AND camera_key=NEW.camera_key;
    IF NOT FOUND OR (parent_group IS NOT NULL AND parent_group<>NEW.models_id) THEN
      RAISE EXCEPTION 'result vehicle group mismatch' USING ERRCODE='23514';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER shared_parent_group BEFORE INSERT OR UPDATE ON public.fact_vehicle
  FOR EACH ROW EXECUTE FUNCTION waycon_runtime.check_parent_group();
CREATE TRIGGER shared_parent_group BEFORE INSERT OR UPDATE ON public.fact_plate_read
  FOR EACH ROW EXECUTE FUNCTION waycon_runtime.check_parent_group();
CREATE TRIGGER shared_parent_group BEFORE INSERT OR UPDATE ON public.fact_vehicle_colour
  FOR EACH ROW EXECUTE FUNCTION waycon_runtime.check_parent_group();
CREATE TRIGGER shared_parent_group BEFORE INSERT OR UPDATE ON public.fact_vehicle_make
  FOR EACH ROW EXECUTE FUNCTION waycon_runtime.check_parent_group();
CREATE TABLE waycon_runtime.service_acceptance (
  org_id uuid NOT NULL, service text NOT NULL CHECK(service IN ('plate','attributes')),
  identity bytea NOT NULL, payload bytea NOT NULL, digest text NOT NULL,
  PRIMARY KEY(org_id,service,identity)
);
ALTER TABLE waycon_runtime.service_acceptance ENABLE ROW LEVEL SECURITY;
ALTER TABLE waycon_runtime.service_acceptance FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant ON waycon_runtime.service_acceptance USING(org_id=current_setting('app.org_id')::uuid);
CREATE TABLE waycon_runtime.delivery_compatibility (
  singleton boolean PRIMARY KEY CHECK(singleton), version text NOT NULL
);
INSERT INTO waycon_runtime.delivery_compatibility VALUES(true,'shared-parent-delivery-v1');
-- Explicit platform-owner grants to the actual application role are separate.
COMMIT;
