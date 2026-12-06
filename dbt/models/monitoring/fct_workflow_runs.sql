{# Built from what the prod job recorded about itself (.github/scripts/record_run.py), not from the
   BigQuery job history: it sees failed tests, stale sources and steps that fail before dbt runs. #}
with steps as (
    select * from {{ ref('stg_ci__workflow_steps') }}
),

node_results as (
    select * from {{ ref('fct_dbt_node_results') }}
),

runs as (
    select
        run_id,
        run_attempt,
        job_name,
        any_value(event_name) as event_name,
        any_value(git_sha) as git_sha,
        any_value(job_url) as job_url,
        min(started_at) as started_at,
        max(completed_at) as ended_at,
        countif(conclusion = 'failure') as steps_failed,
        -- the first step that failed: the steps after it are skipped
        array_agg(if(conclusion = 'failure', step_name, null) ignore nulls order by step_number limit 1)[safe_offset(0)]
            as failed_step
    from steps
    group by run_id, run_attempt, job_name
),

dbt as (
    select
        run_id,
        run_attempt,
        job_name,
        max(if(command = 'build', invocation_id, null)) as build_invocation_id,
        countif(command = 'build' and resource_type = 'model' and outcome = 'pass') as models_built,
        countif(command = 'build' and resource_type = 'model' and outcome = 'fail') as models_failed,
        countif(command = 'build' and resource_type = 'model' and outcome = 'skipped') as models_skipped,
        countif(command = 'build' and resource_type = 'test' and outcome = 'pass') as tests_passed,
        countif(command = 'build' and resource_type = 'test' and outcome = 'warn') as tests_warned,
        -- warnings that are new in this run: the test passed (or didn't exist) in the run before
        countif(command = 'build' and resource_type = 'test' and outcome = 'warn' and runs_not_passing_in_a_row = 1)
            as tests_warned_new,
        countif(command = 'build' and resource_type = 'test' and outcome = 'fail') as tests_failed,
        countif(command = 'build' and resource_type = 'test' and outcome = 'skipped') as tests_skipped,
        -- the worst source freshness result of the run
        case
            when countif(command = 'freshness' and outcome = 'fail') > 0 then 'fail'
            when countif(command = 'freshness' and outcome = 'warn') > 0 then 'warn'
            when countif(command = 'freshness') > 0 then 'pass'
        end as freshness_outcome
    from node_results
    group by run_id, run_attempt, job_name
)

select
    runs.run_id,
    runs.run_attempt,
    runs.job_name,
    runs.event_name,
    runs.git_sha,
    runs.job_url,
    runs.started_at,
    runs.ended_at,
    runs.steps_failed,
    runs.failed_step,
    dbt.build_invocation_id,
    dbt.models_built,
    dbt.models_failed,
    dbt.models_skipped,
    dbt.tests_passed,
    dbt.tests_warned,
    dbt.tests_warned_new,
    dbt.tests_failed,
    dbt.tests_skipped,
    dbt.freshness_outcome,
    timestamp_diff(runs.ended_at, runs.started_at, second) as duration_seconds,
    -- fail: a step failed (dbt fails its step on a model error, an error test or an error freshness);
    -- warn: everything ran, with a new warning test or a late source. A test that keeps warning run
    -- after run (a known data issue) doesn't turn every run into a warning: it stays in tests_warned
    case
        when runs.steps_failed > 0 or dbt.models_failed > 0 or dbt.tests_failed > 0 or dbt.freshness_outcome = 'fail'
            then 'fail'
        when dbt.tests_warned_new > 0 or dbt.freshness_outcome = 'warn' then 'warn'
        else 'pass'
    end as outcome
from runs
left join dbt
    on runs.run_id = dbt.run_id
    and runs.run_attempt = dbt.run_attempt
    and runs.job_name = dbt.job_name
