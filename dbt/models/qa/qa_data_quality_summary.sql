with check_results as (
    select * from {{ ref('qa_check_results') }}
)

-- grouping the checked records (not the issues) keeps checks with 0 issues as a row with 0
select
    check_name,
    any_value(check_description) as check_description,
    any_value(severity) as severity,
    any_value(entity_type) as entity_type,
    count(*) as checked_records,
    countif(has_issue) as issue_records,
    countif(has_issue) / count(*) as issue_rate,
    -- see qa_data_quality_issues.checked_at
    current_timestamp() as checked_at
from check_results
group by check_name
