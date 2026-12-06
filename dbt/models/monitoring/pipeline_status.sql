{# A view on purpose (like the rest of this folder): hours_since_last_run is computed when the
   dashboard queries it, so it keeps growing if prod stops running. #}
with prod_runs as (
    select * from {{ ref('fct_dbt_runs') }}
    where target_name = 'prod'
        and run_type = 'build'
),

last_run as (
    select * from prod_runs
    order by started_at desc
    limit 1
)

select
    invocation_id as last_run_invocation_id,
    started_at as last_run_started_at,
    ended_at as last_run_ended_at,
    duration_seconds as last_run_duration_seconds,
    models_built as last_run_models_built,
    -- only what BigQuery records: a failed query. Failed tests, stale sources and workflow steps
    -- outside dbt (the bq load) leave no error here (fct_workflow_runs has them); skipped models
    -- show in last_run_is_incomplete
    errored_jobs as last_run_errored_jobs,
    is_incomplete as last_run_is_incomplete,
    timestamp_diff(current_timestamp(), ended_at, minute) / 60 as hours_since_last_run,
    -- the prod workflow runs once a day: more than prod_run_max_hours means a run was missed
    timestamp_diff(current_timestamp(), ended_at, minute) / 60 > {{ var('prod_run_max_hours') }} as is_last_run_overdue
from last_run
