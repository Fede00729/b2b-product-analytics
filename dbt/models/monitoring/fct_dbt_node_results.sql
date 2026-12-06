with results as (
    select * from {{ ref('stg_ci__dbt_results') }}
),

streaks as (
    select
        *,
        -- every pass starts a new group: the rows after it, until the next pass, are runs in a row not passing
        countif(outcome = 'pass') over (
            partition by job_name, unique_id
            order by generated_at
            rows between unbounded preceding and current row
        ) as pass_group
    from results
)

select
    run_id,
    run_attempt,
    job_name,
    command,
    invocation_id,
    generated_at,
    unique_id,
    resource_type,
    node_name,
    status,
    outcome,
    failures,
    execution_seconds,
    generated_at = max(generated_at) over (partition by job_name, command) as is_latest_run,
    countif(outcome != 'pass') over (
        partition by job_name, unique_id, pass_group
        order by generated_at
        rows between unbounded preceding and current row
    ) as runs_not_passing_in_a_row
from streaks
