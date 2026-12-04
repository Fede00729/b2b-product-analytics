with dbt_jobs as (
    select * from {{ ref('stg_bigquery__jobs') }}
    where workload = 'dbt'
),

runs as (
    select
        dbt_invocation_id as invocation_id,
        -- every job of an invocation runs against the same target
        any_value(dbt_target_name) as target_name,
        -- dbt build creates models or runs tests; dbt source freshness only queries sources;
        -- anything else (dbt show, compile, a lone drop) is other
        case
            when countif((dbt_resource_type = 'model' and statement_type like 'CREATE_%') or dbt_resource_type = 'test') > 0
                then 'build'
            when countif(dbt_resource_type = 'source') > 0 then 'freshness'
            else 'other'
        end as run_type,
        min(started_at) as started_at,
        max(ended_at) as ended_at,
        timestamp_diff(max(ended_at), min(started_at), second) as duration_seconds,
        count(*) as jobs,
        -- one job per model build and per test (label names of long tests are truncated,
        -- so jobs are counted instead of distinct names)
        countif(dbt_resource_type = 'model' and statement_type like 'CREATE_%') as models_built,
        countif(dbt_resource_type = 'test') as tests_run,
        countif(has_error) as errored_jobs,
        sum(slot_ms) as slot_ms,
        sum(bytes_billed) as bytes_billed
    from dbt_jobs
    group by dbt_invocation_id
)

select
    invocation_id,
    target_name,
    run_type,
    started_at,
    ended_at,
    duration_seconds,
    jobs,
    models_built,
    tests_run,
    errored_jobs,
    slot_ms,
    bytes_billed,
    errored_jobs > 0 as has_error,
    -- dbt skips the models downstream of a failed model or error test: fewer models than the
    -- previous build of the same target is the trace those failures leave in the job history
    coalesce(
        run_type = 'build'
        and models_built < lag(models_built) over (partition by target_name, run_type order by started_at),
        false
    ) as is_incomplete
from runs
