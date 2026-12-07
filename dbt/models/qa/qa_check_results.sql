{# A view: it has a row per event, and only the two QA tables read it.
   Each check below defines its rule (has_issue), the records it checks (its denominator),
   its severity and a one-line description in one place; add a new check as one more CTE in the union. #}
{{ config(materialized='view') }}

with quotes as (
    select * from {{ ref('fct_quote_funnel') }}
),

accounts as (
    select * from {{ ref('int_accounts__crm_matched') }}
),

events as (
    select * from {{ ref('int_events__unified') }}
),

bound_before_first_carrier_return as (
    select
        'bound_before_first_carrier_return' as check_name,
        'Bound quotes whose bind lands before any carrier quote came back' as check_description,
        'warn' as severity,
        'quote' as entity_type,
        quote_id as entity_id,
        account_id,
        -- a bind without any carrier response fails assert_quote_funnel_steps_in_order instead
        coalesce(bound_at < first_carrier_return_at, false) as has_issue,
        format(
            'bound %d min before the first carrier return',
            timestamp_diff(first_carrier_return_at, bound_at, minute)
        ) as details,
        date(submitted_at) as record_date
    from quotes
    where is_bound
),

client_submit_lost as (
    select
        'client_submit_lost' as check_name,
        'Submitted quotes whose client-side submit click never arrived (tracking loss)' as check_description,
        'info' as severity,
        'quote' as entity_type,
        quote_id as entity_id,
        account_id,
        is_client_submit_lost as has_issue,
        'server submit with no client submit click' as details,
        date(submitted_at) as record_date
    from quotes
    where is_submitted
),

account_without_crm_match as (
    select
        'account_without_crm_match' as check_name,
        'Product accounts with no CRM record for their domain' as check_description,
        'info' as severity,
        'account' as entity_type,
        account_id as entity_id,
        account_id,
        not is_crm_matched as has_issue,
        format('no CRM account with domain %s', domain) as details,
        date(created_at) as record_date
    from accounts
),

event_without_user as (
    select
        'event_without_user' as check_name,
        'Events with no user, from devices that never logged in' as check_description,
        'warn' as severity,
        'event' as entity_type,
        event_id as entity_id,
        account_id,
        user_id is null as has_issue,
        format('%s event %s', event_source, event_name) as details,
        date(event_at) as record_date
    from events
),

check_results as (
    select * from bound_before_first_carrier_return
    union all
    select * from client_submit_lost
    union all
    select * from account_without_crm_match
    union all
    select * from event_without_user
)

select
    check_name,
    check_description,
    severity,
    entity_type,
    entity_id,
    account_id,
    record_date,
    has_issue,
    -- details only describe records with an issue
    if(has_issue, details, null) as details
from check_results
