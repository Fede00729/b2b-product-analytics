with check_results as (
    select * from {{ ref('qa_check_results') }}
)

select
    check_name,
    severity,
    entity_type,
    entity_id,
    account_id,
    record_date,
    details,
    -- when this table was built: if an upstream test fails, dbt skips this model and the
    -- table keeps the previous run, so the dashboard shows how old the check is
    current_timestamp() as checked_at
from check_results
where has_issue
