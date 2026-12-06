with source as (
    select * from {{ source('ci', 'workflow_steps') }}
)

select
    run_id,
    run_attempt,
    job_name,
    event_name,
    git_sha,
    job_url,
    step_number,
    step_name,
    conclusion,
    started_at,
    completed_at
from source
