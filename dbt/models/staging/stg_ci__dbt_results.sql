with source as (
    select * from {{ source('ci', 'dbt_results') }}
),

results as (
    select
        run_id,
        run_attempt,
        job_name,
        command,
        invocation_id,
        generated_at,
        unique_id,
        status,
        failures,
        execution_seconds,
        message,
        split(unique_id, '.')[safe_offset(0)] as resource_type,
        -- model.project.name and test.project.name.hash, but source.project.source_name.table_name
        if(
            starts_with(unique_id, 'source.'),
            regexp_replace(unique_id, r'^source\.[^.]+\.', ''),
            split(unique_id, '.')[safe_offset(2)]
        ) as node_name
    from source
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
    failures,
    execution_seconds,
    message,
    -- one scale for every node: models report success/error/skipped, tests pass/warn/fail/error,
    -- freshness pass/warn/error/runtime error
    case
        when status in ('success', 'pass') then 'pass'
        when status = 'warn' then 'warn'
        when status = 'skipped' then 'skipped'
        else 'fail'
    end as outcome
from results
