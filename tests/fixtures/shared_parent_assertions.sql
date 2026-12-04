-- Fake isolated SQL fixtures only. Seed legacy data BEFORE migration.
INSERT INTO public.dim_org VALUES('12345678-1234-4234-8234-123456789012','isolated');
INSERT INTO public.dim_camera(camera_id,org_id,timezone,valid_from)
 VALUES('camera','12345678-1234-4234-8234-123456789012','UTC','1970-01-01Z');
INSERT INTO public.dim_class(name,class_group) VALUES('unknown','vehicle'),('sedan','vehicle');
INSERT INTO public.dim_model(model_name,version,task,models_id) VALUES('detector',1,'detect',2),('plate',1,'ocr',1),('vlm',1,'vlm',2);
INSERT INTO public.dim_run(run_id,org_id,lane_key,camera_key,model_key,source_kind,started_at)
 SELECT 'legacy',org_id,(SELECT lane_key FROM public.dim_lane WHERE name='vehicle'),camera_key,1,'stream','2026-12-04Z' FROM public.dim_camera;
INSERT INTO public.fact_vehicle(org_id,run_key,camera_key,date_key,ts,uid,track_id,first_ts,last_ts,class_key,frames_observed,models_id)
 SELECT org_id,run_key,camera_key,20261204,'2026-12-04Z',md5('legacy')::uuid,1,'2026-12-04Z','2026-12-04Z',1,1,1 FROM public.dim_run;
-- MIGRATE HERE
DO $$
DECLARE scenario text; r bigint; v bigint; total int;
BEGIN
 IF (SELECT models_id FROM public.fact_vehicle WHERE uid=md5('legacy')::uuid)<>1
    OR (SELECT model_key FROM public.dim_run WHERE run_id='legacy')<>1 THEN
  RAISE EXCEPTION 'legacy data changed';
 END IF;
 FOREACH scenario IN ARRAY ARRAY['plate-first','attributes-first'] LOOP
  INSERT INTO public.dim_run(run_id,org_id,lane_key,camera_key,source_kind,started_at,detector_model_key)
   SELECT scenario,org_id,(SELECT lane_key FROM public.dim_lane WHERE name='vehicle'),camera_key,'stream','2026-12-04Z',1 FROM public.dim_camera
   RETURNING run_key INTO r;
  INSERT INTO public.fact_vehicle(org_id,run_key,camera_key,date_key,ts,uid,track_id,first_ts,last_ts,class_key,frames_observed,models_id)
   SELECT org_id,r,camera_key,20261204,'2026-12-04Z',md5(scenario)::uuid,1,'2026-12-04Z','2026-12-04Z',1,1,NULL FROM public.dim_camera
   RETURNING vehicle_id INTO v;
  -- Repeated parent creation resolves to the same natural key.
  INSERT INTO public.fact_vehicle(org_id,run_key,camera_key,date_key,ts,uid,track_id,first_ts,last_ts,class_key,frames_observed,models_id)
   SELECT org_id,r,camera_key,20261204,'2026-12-04Z',md5(scenario)::uuid,1,'2026-12-04Z','2026-12-04Z',1,1,NULL FROM public.dim_camera
   ON CONFLICT(run_key,track_id) DO NOTHING;
  IF scenario='attributes-first' THEN
   UPDATE public.fact_vehicle SET class_key=2 WHERE vehicle_id=v;
   INSERT INTO public.fact_vehicle_colour(org_id,run_key,camera_key,date_key,ts,uid,track_id,model_key,state,samples,models_id)
    SELECT org_id,r,camera_key,20261204,'2026-12-04Z',md5(scenario||'colour')::uuid,1,3,'undecided',1,2 FROM public.dim_camera;
  END IF;
  INSERT INTO public.fact_plate_read(org_id,run_key,camera_key,date_key,ts,uid,track_id,model_key,outcome,attempts,models_id)
   SELECT org_id,r,camera_key,20261204,'2026-12-04Z',md5(scenario||'plate')::uuid,1,2,'unreadable',1,1 FROM public.dim_camera;
  IF scenario='plate-first' THEN
   UPDATE public.fact_vehicle SET class_key=2 WHERE vehicle_id=v;
   INSERT INTO public.fact_vehicle_colour(org_id,run_key,camera_key,date_key,ts,uid,track_id,model_key,state,samples,models_id)
    SELECT org_id,r,camera_key,20261204,'2026-12-04Z',md5(scenario||'colour')::uuid,1,3,'undecided',1,2 FROM public.dim_camera;
  END IF;
  INSERT INTO public.fact_vehicle_make(org_id,run_key,camera_key,date_key,ts,uid,track_id,model_key,observations,models_id)
   SELECT org_id,r,camera_key,20261204,'2026-12-04Z',md5(scenario||'make')::uuid,1,3,1,2 FROM public.dim_camera;
  SELECT count(*) INTO total FROM public.fact_vehicle WHERE run_key=r;
  IF total<>1 THEN RAISE EXCEPTION 'duplicate shared parent'; END IF;
  SELECT count(*) INTO total FROM public.fact_vehicle x
    JOIN public.fact_plate_read p USING(run_key,track_id,org_id,camera_key)
    JOIN public.fact_vehicle_colour c USING(run_key,track_id,org_id,camera_key)
    JOIN public.fact_vehicle_make m USING(run_key,track_id,org_id,camera_key) WHERE x.vehicle_id=v;
  IF total<>1 THEN RAISE EXCEPTION 'results do not share a parent'; END IF;
  BEGIN
   UPDATE public.fact_plate_read SET model_key=3 WHERE run_key=r;
   RAISE EXCEPTION 'wrong model group was accepted';
  EXCEPTION WHEN foreign_key_violation THEN NULL; END;
  BEGIN
   UPDATE public.fact_plate_read SET models_id=2 WHERE run_key=r;
   RAISE EXCEPTION 'wrong result group was accepted';
  EXCEPTION WHEN check_violation THEN NULL; END;
 END LOOP;
 -- Distinct tracks in the same run retain distinct parents.
 INSERT INTO public.fact_vehicle(org_id,run_key,camera_key,date_key,ts,uid,track_id,first_ts,last_ts,class_key,frames_observed,models_id)
  SELECT org_id,run_key,camera_key,20261204,'2026-12-04Z',md5('track-two')::uuid,2,'2026-12-04Z','2026-12-04Z',1,1,NULL
  FROM public.dim_run WHERE run_id='plate-first';
 IF (SELECT count(*) FROM public.fact_vehicle WHERE run_key=(SELECT run_key FROM public.dim_run WHERE run_id='plate-first'))<>2 THEN
  RAISE EXCEPTION 'track scope collision';
 END IF;
 INSERT INTO public.dim_org VALUES('22345678-1234-4234-8234-123456789012','other isolated org');
 INSERT INTO public.dim_camera(camera_id,org_id,timezone,valid_from)
  VALUES('camera-two','22345678-1234-4234-8234-123456789012','UTC','1970-01-01Z');
 INSERT INTO public.dim_run(run_id,org_id,lane_key,camera_key,source_kind,started_at,detector_model_key)
  SELECT 'other-org',org_id,(SELECT lane_key FROM public.dim_lane WHERE name='vehicle'),camera_key,'stream','2026-12-04Z',1
  FROM public.dim_camera WHERE camera_id='camera-two';
 INSERT INTO public.fact_vehicle(org_id,run_key,camera_key,date_key,ts,uid,track_id,first_ts,last_ts,class_key,frames_observed,models_id)
  SELECT org_id,run_key,camera_key,20261204,'2026-12-04Z',md5('other-org')::uuid,1,'2026-12-04Z','2026-12-04Z',1,1,NULL
  FROM public.dim_run WHERE run_id='other-org';
 BEGIN
  UPDATE public.fact_plate_read SET org_id='22345678-1234-4234-8234-123456789012' WHERE run_key=r;
  RAISE EXCEPTION 'cross-tenant result accepted';
 EXCEPTION WHEN check_violation OR foreign_key_violation THEN NULL; END;
 BEGIN
  INSERT INTO public.fact_vehicle_colour(org_id,run_key,camera_key,date_key,ts,uid,track_id,model_key,state,samples,models_id)
   SELECT org_id,run_key,camera_key,20261204,'2026-12-04Z',md5('wrong-legacy-group')::uuid,1,3,'undecided',1,2
   FROM public.dim_run WHERE run_id='legacy';
  RAISE EXCEPTION 'legacy group check was weakened';
 EXCEPTION WHEN check_violation THEN NULL; END;
END $$;
SELECT 'SHARED_PARENT_SCHEMA_OK '||json_agg(json_build_object('run_id',r.run_id,'vehicle_id',v.vehicle_id,
 'plate_group',p.models_id,'attribute_group',c.models_id) ORDER BY r.run_id)::text
 FROM public.dim_run r JOIN public.fact_vehicle v USING(run_key,org_id,camera_key)
 JOIN public.fact_plate_read p USING(run_key,track_id,org_id,camera_key)
 JOIN public.fact_vehicle_colour c USING(run_key,track_id,org_id,camera_key)
 JOIN public.fact_vehicle_make m USING(run_key,track_id,org_id,camera_key)
 WHERE r.run_id IN ('plate-first','attributes-first');
