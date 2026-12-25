"""PostgreSQL capture runs in the business transaction, including bulk SQL."""
from sqlalchemy import text

INSTALL_SQL = r"""
CREATE OR REPLACE FUNCTION public.jc_audit_redact(value jsonb, field_name text DEFAULT '')
RETURNS jsonb LANGUAGE plpgsql AS $body$
DECLARE result jsonb; item record; cleaned text;
BEGIN
  IF field_name ~* '(password|passwd|secret|token|authorization|cookie|credential|cipher|private.?key|api.?key|aes.?key|signature|binding_id|kb_share_payload)' THEN
    RETURN to_jsonb('已隐藏'::text);
  END IF;
  IF jsonb_typeof(value) = 'object' THEN
    result := '{}'::jsonb;
    FOR item IN SELECT key,val FROM jsonb_each(value) AS e(key,val) LOOP
      result := result || jsonb_build_object(item.key, public.jc_audit_redact(item.val,item.key));
    END LOOP;
    RETURN result;
  ELSIF jsonb_typeof(value) = 'array' THEN
    RETURN COALESCE((SELECT jsonb_agg(public.jc_audit_redact(v)) FROM jsonb_array_elements(value) AS e(v)), '[]'::jsonb);
  ELSIF jsonb_typeof(value) = 'string' THEN
    cleaned := value #>> '{}';
    cleaned := regexp_replace(cleaned, '(?<![0-9])([0-9]{6})[0-9]{8}([0-9]{3}[0-9Xx])(?![0-9])', '\1********\2', 'g');
    cleaned := regexp_replace(cleaned, '(?<![0-9])(1[3-9][0-9])[0-9]{4}([0-9]{4})(?![0-9])', '\1****\2', 'g');
    cleaned := regexp_replace(cleaned, '((access_token|token|secret|signature|scode|password)=)[^&[:space:]]+', '\1***', 'gi');
    RETURN to_jsonb(cleaned);
  END IF;
  RETURN value;
END;
$body$;

CREATE OR REPLACE FUNCTION public.jc_audit_capture()
RETURNS trigger LANGUAGE plpgsql AS $body$
DECLARE
  prior jsonb; following jsonb; keys jsonb; ids jsonb := '{}'::jsonb;
  field text; trace text; actor text; name text; account_name text; origin text; area text; act text;
BEGIN
  prior := CASE WHEN TG_OP='INSERT' THEN NULL ELSE to_jsonb(OLD) END;
  following := CASE WHEN TG_OP='DELETE' THEN NULL ELSE to_jsonb(NEW) END;
  IF TG_OP='UPDATE' AND prior IS NOT DISTINCT FROM following THEN RETURN NEW; END IF;
  -- 工单兜底对账会轮询在途记录，只有审批内容变化时才保留前后快照。
  IF TG_OP='UPDATE' AND TG_TABLE_NAME='sync_wecom_approval' AND following #> '{detail,technical_order}' IS NOT NULL
    AND ((prior #- '{detail,technical_order,checked_at}') - 'updated_at')
        IS NOT DISTINCT FROM ((following #- '{detail,technical_order,checked_at}') - 'updated_at')
  THEN RETURN NEW; END IF;
  -- 巡检表保留每次异常事件。重复采集时间和接入端心跳不需要逐行复制到人工操作记录。
  IF TG_TABLE_NAME='tech_hikvision_feed' THEN
    prior := prior - 'records'; following := following - 'records';
    IF TG_OP='UPDATE' AND (prior - ARRAY['attempted_at','succeeded_at'])
        IS NOT DISTINCT FROM (following - ARRAY['attempted_at','succeeded_at']) THEN RETURN NEW; END IF;
  ELSIF TG_TABLE_NAME='tech_hikvision_incident' AND TG_OP='UPDATE' THEN
    IF (prior - ARRAY['last_offline_at','platform_at','updated_at'])
        IS NOT DISTINCT FROM (following - ARRAY['last_offline_at','platform_at','updated_at']) THEN RETURN NEW; END IF;
  ELSIF TG_TABLE_NAME='tech_hikvision_collector' AND TG_OP='UPDATE' THEN
    IF (prior - ARRAY['last_seen_at','last_captured_at','last_sequence'])
        IS NOT DISTINCT FROM (following - ARRAY['last_seen_at','last_captured_at','last_sequence']) THEN RETURN NEW; END IF;
  ELSIF TG_TABLE_NAME='tech_hikvision_school_scope' THEN
    prior := prior - 'identities'; following := following - 'identities';
  END IF;
  SELECT jsonb_agg(key ORDER BY key) INTO keys FROM (
    SELECT k AS key FROM jsonb_object_keys(COALESCE(following,prior)) AS x(k)
    WHERE TG_OP <> 'UPDATE' OR prior->k IS DISTINCT FROM following->k
  ) AS diff;
  IF keys IS NULL THEN RETURN COALESCE(NEW,OLD); END IF;
  FOR field IN SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=ANY(i.indkey)
              WHERE i.indrelid=TG_RELID AND i.indisprimary LOOP
    ids := ids || jsonb_build_object(field,COALESCE(following,prior)->field);
  END LOOP;
  trace := NULLIF(current_setting('jc.audit_event',true),'');
  actor := NULLIF(current_setting('jc.audit_actor',true),'');
  name := NULLIF(current_setting('jc.audit_name',true),'');
  account_name := NULLIF(current_setting('jc.audit_account',true),'');
  origin := COALESCE(NULLIF(current_setting('jc.audit_source',true),''),'database');
  area := COALESCE(NULLIF(current_setting('jc.audit_module',true),''),TG_TABLE_NAME);
  act := COALESCE(NULLIF(current_setting('jc.audit_action',true),''),'数据库变更');
  trace := COALESCE(trace,'db:'||txid_current()::text);
  INSERT INTO public.audit_event(event_key,actor_id,actor_name,account,source,module,action,outcome,created_at)
    VALUES(trace,CASE WHEN actor ~ '^[0-9]+$' THEN actor::bigint ELSE NULL END,
           COALESCE(name,CASE WHEN origin='database' THEN '数据库连接' ELSE '系统任务' END),
           COALESCE(account_name,CASE WHEN origin='database' THEN session_user ELSE NULL END),
           origin,area,act,CASE WHEN origin='database' THEN 'success' ELSE 'running' END,clock_timestamp())
    ON CONFLICT(event_key) DO NOTHING;
  IF TG_TABLE_NAME='sys_file' THEN
    IF prior->>'category' = 'kb' THEN
      prior := prior - 'filename' - 'storage_key' - 'sha256';
    END IF;
    IF following->>'category' = 'kb' THEN
      following := following - 'filename' - 'storage_key' - 'sha256';
    END IF;
  ELSIF TG_TABLE_NAME='kb_document' THEN
    prior := prior - ARRAY['title','content_text','summary','tags','review_note','sha256','url'];
    following := following - ARRAY['title','content_text','summary','tags','review_note','sha256','url'];
  ELSIF TG_TABLE_NAME='kb_chunk' THEN
    prior := prior - ARRAY['heading','chunk_text','terms'];
    following := following - ARRAY['heading','chunk_text','terms'];
  END IF;
  INSERT INTO public.audit_change(event_key,table_name,record_key,operation,before,after,fields,created_at)
    VALUES(trace,TG_TABLE_NAME,ids::text,lower(TG_OP),public.jc_audit_redact(prior),public.jc_audit_redact(following),keys,clock_timestamp());
  RETURN COALESCE(NEW,OLD);
END;
$body$;

CREATE OR REPLACE FUNCTION public.jc_audit_install()
RETURNS integer LANGUAGE plpgsql AS $body$
DECLARE item record; installed integer := 0;
BEGIN
  FOR item IN SELECT c.oid,c.relname,n.nspname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
    WHERE n.nspname='public' AND c.relkind='r'
      AND c.relname NOT LIKE 'audit_%' AND c.relname NOT LIKE 'log_%'
      AND c.relname NOT IN ('alembic_version','sync_job_log','sys_wecom_api_call','record_followup')
  LOOP
    IF NOT EXISTS(SELECT 1 FROM pg_trigger WHERE tgrelid=item.oid AND tgname='jc_operation_audit' AND NOT tgisinternal) THEN
      EXECUTE format('CREATE TRIGGER jc_operation_audit AFTER INSERT OR UPDATE OR DELETE ON %I.%I FOR EACH ROW EXECUTE FUNCTION public.jc_audit_capture()',item.nspname,item.relname);
      installed := installed+1;
    END IF;
  END LOOP;
  RETURN installed;
END;
$body$;
"""


def install(connection):
    if connection.dialect.name != "postgresql":
        raise RuntimeError("操作审计需要当前 PostgreSQL 数据库")
    connection.execute(text(INSTALL_SQL))
    connection.exec_driver_sql("SELECT public.jc_audit_install()")
