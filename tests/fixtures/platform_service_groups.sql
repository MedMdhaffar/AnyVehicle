-- Empty isolated-database equivalent of platform migrations 0005 and 0006.
CREATE TABLE public.run_models(models_id smallint PRIMARY KEY,role text NOT NULL UNIQUE);
INSERT INTO public.run_models VALUES(1,'license plate recognition'),(2,'vehicle recognition (manufacturer, color, and type)');
ALTER TABLE public.dim_model ADD COLUMN models_id smallint NOT NULL REFERENCES public.run_models;
ALTER TABLE public.dim_model ADD CONSTRAINT dim_model_key_group_unique UNIQUE(model_key,models_id);
ALTER TABLE public.dim_run DROP CONSTRAINT dim_run_model_key_fkey;
ALTER TABLE public.dim_run ALTER COLUMN model_key TYPE smallint USING model_key::smallint;
ALTER TABLE public.dim_run ADD CONSTRAINT dim_run_model_group_fk FOREIGN KEY(model_key) REFERENCES public.run_models(models_id);
ALTER TABLE public.dim_run ADD CONSTRAINT dim_run_key_group_unique UNIQUE(run_key,model_key);
ALTER TABLE public.fact_vehicle ADD COLUMN models_id smallint NOT NULL REFERENCES public.run_models;
ALTER TABLE public.fact_vehicle ADD CONSTRAINT fact_vehicle_run_group_fk FOREIGN KEY(run_key,models_id) REFERENCES public.dim_run(run_key,model_key);
ALTER TABLE public.fact_vehicle ADD CONSTRAINT fact_vehicle_track_group_unique UNIQUE(run_key,track_id,org_id,camera_key,models_id);
DO $$ DECLARE t text; g smallint; BEGIN
 FOREACH t IN ARRAY ARRAY['fact_plate_read','fact_vehicle_colour','fact_vehicle_make'] LOOP
  g:=CASE WHEN t='fact_plate_read' THEN 1 ELSE 2 END;
  EXECUTE format('ALTER TABLE public.%I ADD COLUMN models_id smallint NOT NULL REFERENCES public.run_models',t);
  EXECUTE format('ALTER TABLE public.%I ADD CHECK(models_id=%s)',t,g);
  EXECUTE format('ALTER TABLE public.%I ADD CONSTRAINT %I FOREIGN KEY(model_key,models_id) REFERENCES public.dim_model(model_key,models_id)',t,t||'_model_group_fk');
  EXECUTE format('ALTER TABLE public.%I ADD CONSTRAINT %I FOREIGN KEY(run_key,track_id,org_id,camera_key,models_id) REFERENCES public.fact_vehicle(run_key,track_id,org_id,camera_key,models_id)',t,t||'_vehicle_group_fk');
 END LOOP;
END $$;
