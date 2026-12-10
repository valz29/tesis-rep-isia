-- Records the model answer for an evaluation. Only the trusted backend may call it:
-- authenticated users never write results, model versions or the analysis status.
CREATE FUNCTION public.record_analysis(
    actor_id_input uuid,
    evaluation_id_input uuid,
    model_name_input text,
    model_version_input text,
    artifact_sha256_input text,
    grade_input smallint,
    confidence_input double precision,
    not_gradable_reason_input text
)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path='' AS $$
DECLARE patient_owner uuid; record public.evaluations%ROWTYPE; model_id uuid;
BEGIN
    PERFORM p.id FROM public.profiles p JOIN auth.users u ON u.id=p.id
        WHERE p.id=actor_id_input AND p.role='professional' AND p.is_active
            AND u.email_confirmed_at IS NOT NULL FOR SHARE OF p;
    IF NOT FOUND THEN RAISE EXCEPTION 'Active verified account required' USING ERRCODE='42501'; END IF;
    SELECT * INTO record FROM public.evaluations WHERE id=evaluation_id_input FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Evaluation not available' USING ERRCODE='42501'; END IF;
    SELECT owner_id INTO patient_owner FROM public.patients WHERE id=record.patient_id AND is_active FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Active patient required' USING ERRCODE='23514'; END IF;
    IF patient_owner<>actor_id_input THEN
        RAISE EXCEPTION 'Evaluation not available' USING ERRCODE='42501';
    END IF;
    -- Retries keep the first answer.
    IF record.status IN ('completed','not_gradable') THEN RETURN; END IF;
    IF record.status<>'pending_analysis' THEN
        RAISE EXCEPTION 'Images must be stored before analysis' USING ERRCODE='23514';
    END IF;

    IF grade_input IS NULL THEN
        UPDATE public.evaluations SET status='not_gradable',
            not_gradable_reason=not_gradable_reason_input WHERE id=evaluation_id_input;
        RETURN;
    END IF;

    INSERT INTO public.model_versions(model_name,version,artifact_sha256)
        VALUES(model_name_input,model_version_input,artifact_sha256_input)
        ON CONFLICT (model_name,version) DO NOTHING;
    SELECT id INTO model_id FROM public.model_versions
        WHERE model_name=model_name_input AND version=model_version_input
            AND artifact_sha256 IS NOT DISTINCT FROM artifact_sha256_input;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Model version already registered with another artifact' USING ERRCODE='23514';
    END IF;
    INSERT INTO public.results(evaluation_id,model_version_id,icdr_grade,confidence)
        VALUES(evaluation_id_input,model_id,grade_input,confidence_input);
    UPDATE public.evaluations SET status='completed' WHERE id=evaluation_id_input;
END;
$$;
REVOKE ALL ON FUNCTION public.record_analysis(uuid,uuid,text,text,text,smallint,double precision,text)
    FROM PUBLIC,anon,authenticated;
GRANT EXECUTE ON FUNCTION public.record_analysis(uuid,uuid,text,text,text,smallint,double precision,text)
    TO service_role;
