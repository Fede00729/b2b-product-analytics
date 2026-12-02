with quotes as (
    select * from {{ ref('fct_quote_funnel') }}
),

account_months as (
    -- an account is active in a month when it submitted at least one quote
    select distinct
        account_id,
        date_trunc(date(submitted_at), month) as activity_month
    from quotes
    where is_submitted
),

cohorts as (
    select
        account_id,
        min(activity_month) as cohort_month
    from account_months
    group by account_id
),

data_end as (
    -- the last month of data is usually partial: measure up to the last complete month
    select
        date_sub(
            date_trunc(date_add(max(date(submitted_at)), interval 1 day), month),
            interval 1 month
        ) as last_complete_month
    from quotes
),

cohort_sizes as (
    select
        cohort_month,
        count(*) as cohort_size
    from cohorts
    group by cohort_month
),

cohort_grid as (
    -- one row per cohort and month, so months without activity show 0 instead of missing
    select
        cohort_sizes.cohort_month,
        cohort_sizes.cohort_size,
        months_since_first
    from cohort_sizes
    cross join data_end
    cross join unnest(
        generate_array(0, date_diff(data_end.last_complete_month, cohort_sizes.cohort_month, month))
    ) as months_since_first
),

cohort_activity as (
    select
        cohorts.cohort_month,
        date_diff(account_months.activity_month, cohorts.cohort_month, month) as months_since_first,
        count(*) as active_accounts
    from account_months
    inner join cohorts
        on account_months.account_id = cohorts.account_id
    group by cohorts.cohort_month, months_since_first
)

select
    cohort_grid.cohort_month,
    cohort_grid.months_since_first,
    date_add(cohort_grid.cohort_month, interval cohort_grid.months_since_first month) as activity_month,
    cohort_grid.cohort_size,
    coalesce(cohort_activity.active_accounts, 0) as active_accounts,
    coalesce(cohort_activity.active_accounts, 0) / cohort_grid.cohort_size as retention_rate
from cohort_grid
left join cohort_activity
    on cohort_grid.cohort_month = cohort_activity.cohort_month
    and cohort_grid.months_since_first = cohort_activity.months_since_first
