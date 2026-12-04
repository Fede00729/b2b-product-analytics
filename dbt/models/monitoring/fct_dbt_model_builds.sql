with model_jobs as (
    select * from {{ ref('stg_bigquery__jobs') }}
    where dbt_resource_type = 'model'
        and statement_type in ('CREATE_TABLE_AS_SELECT', 'CREATE_VIEW')
),

builds as (
    select
        job_id,
        dbt_invocation_id as invocation_id,
        dbt_target_name as target_name,
        dbt_node_name as model_name,
        started_at,
        duration_ms,
        slot_ms,
        bytes_processed,
        bytes_billed,
        has_error,
        if(statement_type = 'CREATE_VIEW', 'view', 'table') as materialization,
        -- baseline: the same model's previous 7 builds in the same target
        array_agg(slot_ms) over (
            partition by dbt_target_name, dbt_node_name
            order by started_at
            rows between 7 preceding and 1 preceding
        ) as previous_slot_ms
    from model_jobs
),

baselines as (
    select
        *,
        (select count(slot_ms) from unnest(previous_slot_ms) as slot_ms) as previous_builds,
        -- percentile_cont skips nulls (views can report no slot time)
        (select percentile_cont(slot_ms, 0.5) over () from unnest(previous_slot_ms) as slot_ms limit 1)
            as median_previous_slot_ms
    from builds
)

select
    job_id,
    invocation_id,
    target_name,
    model_name,
    materialization,
    started_at,
    duration_ms,
    slot_ms,
    bytes_processed,
    bytes_billed,
    has_error,
    previous_builds,
    median_previous_slot_ms,
    safe_divide(slot_ms, median_previous_slot_ms) as slot_ms_vs_median,
    -- wall-clock time is mostly BigQuery overhead at this size, so compute (slot_ms) is compared;
    -- the absolute floor keeps tiny models from flagging on noise
    coalesce(
        previous_builds >= 3
        and slot_ms > {{ var('slowdown_ratio') }} * median_previous_slot_ms
        and slot_ms - median_previous_slot_ms > {{ var('slowdown_min_slot_ms') }},
        false
    ) as is_slower_than_usual
from baselines
