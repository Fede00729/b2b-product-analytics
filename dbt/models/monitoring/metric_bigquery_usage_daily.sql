with jobs as (
    select * from {{ ref('stg_bigquery__jobs') }}
),

daily_usage as (
    select
        date(created_at) as usage_date,
        -- dbt jobs split by target, so prod, ci and dev show apart
        if(workload = 'dbt', concat('dbt_', coalesce(dbt_target_name, 'unknown')), workload) as workload,
        count(*) as jobs,
        sum(bytes_billed) as bytes_billed,
        sum(slot_ms) as slot_ms
    from jobs
    group by 1, 2
),

-- grid of days x workloads so days without jobs show 0; it stops yesterday,
-- the last complete day (monitoring measures against today, not the end of the business data)
days as (
    select usage_date
    from unnest(generate_date_array(
        (select min(usage_date) from daily_usage),
        date_sub(current_date(), interval 1 day)
    )) as usage_date
),

workloads as (
    select distinct workload from daily_usage
),

grid as (
    select
        days.usage_date,
        workloads.workload
    from days
    cross join workloads
)

select
    grid.usage_date,
    grid.workload,
    coalesce(daily_usage.jobs, 0) as jobs,
    coalesce(daily_usage.bytes_billed, 0) / pow(1024, 3) as gib_billed,
    coalesce(daily_usage.slot_ms, 0) / 3600000 as slot_hours,
    -- the sandbox costs $0: this is what the same usage would cost at the on-demand list price
    coalesce(daily_usage.bytes_billed, 0) / pow(1024, 4) * {{ var('bigquery_usd_per_tib') }} as cost_usd_equivalent
from grid
left join daily_usage
    on grid.usage_date = daily_usage.usage_date
    and grid.workload = daily_usage.workload
