{# Static analysis off: dbt can't download the column types of an INFORMATION_SCHEMA view
   (BigQuery rejects that call), so it would turn it off anyway, with a warning on every run. #}
{{ config(static_analysis='off') }}

with source as (
    select * from {{ source('bigquery', 'jobs') }}
),

jobs as (
    select
        job_id,
        job_type,
        statement_type,
        creation_time as created_at,
        start_time as started_at,
        end_time as ended_at,
        total_slot_ms as slot_ms,
        total_bytes_processed as bytes_processed,
        total_bytes_billed as bytes_billed,
        error_result.reason as error_reason,
        error_result.message as error_message,
        destination_table.dataset_id as destination_dataset_id,
        destination_table.table_id as destination_table_id,
        error_result is not null as has_error,
        timestamp_diff(end_time, start_time, millisecond) as duration_ms,
        coalesce(cache_hit, false) as is_cache_hit,
        -- the email itself stays out: it is a person's address for anything but the dbt service account
        ends_with(user_email, '.iam.gserviceaccount.com') as is_service_account,
        (select value from unnest(labels) where key = 'dbt_invocation_id') as dbt_invocation_id,
        exists(select 1 from unnest(labels) where key = 'looker_studio_datasource_id') as is_looker_studio,
        -- the prod job's last step loads its run results (.github/scripts/record_run.py) with a load and a query
        exists(select 1 from unnest(labels) where key = 'quotebridge_step') as is_pipeline_step,
        -- query-comment job-label (dbt_project.yml): node_id like model_quotebridge_analytics_fct_quote_funnel,
        -- with dots turned into underscores and cut at 63 characters (long test names get truncated)
        (select value from unnest(labels) where key = 'node_id') as node_id_label,
        (select value from unnest(labels) where key = 'target_name') as target_name_label,
        -- jobs from before job-label (2026-12-04) only have the query comment; drop this
        -- fallback once they are older than monitoring_history_days (after March 2027)
        regexp_extract(query, r'^/\*\s*(\{.*?\})\s*\*/') as dbt_query_comment
    from source
    -- the history is partitioned by creation_time: this filter is what keeps the scan small
    where creation_time >= timestamp_sub(current_timestamp(), interval {{ var('monitoring_history_days') }} day)
        -- running jobs have no end time or final cost yet
        and state = 'DONE'
        -- a script's parent job repeats its child jobs' bytes and slots
        and coalesce(statement_type, '') != 'SCRIPT'
)

select
    job_id,
    job_type,
    statement_type,
    created_at,
    started_at,
    ended_at,
    duration_ms,
    slot_ms,
    bytes_processed,
    bytes_billed,
    is_cache_hit,
    error_reason,
    error_message,
    has_error,
    destination_dataset_id,
    destination_table_id,
    is_service_account,
    dbt_invocation_id,
    coalesce(
        split(node_id_label, '_')[safe_offset(0)],
        split(json_value(dbt_query_comment, '$.node_id'), '.')[safe_offset(0)]
    ) as dbt_resource_type,
    coalesce(
        regexp_replace(node_id_label, r'^[a-z]+_{{ project_name }}_', ''),
        split(json_value(dbt_query_comment, '$.node_id'), '.')[safe_offset(2)]
    ) as dbt_node_name,
    coalesce(target_name_label, json_value(dbt_query_comment, '$.target_name')) as dbt_target_name,
    case
        when dbt_invocation_id is not null then 'dbt'
        when is_looker_studio then 'looker_studio'
        when job_type = 'LOAD' or is_pipeline_step then 'bq_load'
        else 'ad_hoc'
    end as workload
from jobs
