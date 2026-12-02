-- Fails with one row per record that has an issue in the given check of qa_check_results.
-- Also fails when the check has no records at all, so a misspelled check_name
-- (or a check whose population is empty) can't pass silently.
{% test no_data_quality_issues(model, check_name) %}

with check_results as (
    select * from {{ model }}
    where check_name = '{{ check_name }}'
)

select
    entity_id,
    details
from check_results
where has_issue

union all

select
    cast(null as string) as entity_id,
    'no records checked: unknown check_name or empty population' as details
from (select 1)
where not exists (select 1 from check_results)

{% endtest %}
