{#
    Table, not view: a view would freeze the list of datasets at build time and break
    when one of them is deleted. As a table it is a snapshot taken on every build.
    Reads every dataset's __TABLES__ and table options through a macro instead of a source():
    see macros/bigquery_union_by_dataset.sql.
#}
{# Static analysis off for the same reason as stg_bigquery__jobs (it reads INFORMATION_SCHEMA.SCHEMATA). #}
{{ config(materialized='table', static_analysis='off') }}

{# prod datasets are the custom schemas of this project's models (staging, marts, ...), so a new
   layer is recognized without editing this list #}
{%- set prod_datasets = graph.nodes.values()
    | selectattr('resource_type', 'equalto', 'model')
    | map(attribute='config.schema')
    | reject('none')
    | unique
    | sort
    | list if execute else [] -%}

with tables as (
    {{ bigquery_union_by_dataset('__TABLES__') }}
),

-- the sandbox sets every new table and view to expire 60 days after it is created;
-- dbt renews it on each build, since create or replace makes a new object
expirations as (
    {{ bigquery_union_by_dataset(
        'INFORMATION_SCHEMA.TABLE_OPTIONS',
        columns='table_schema, table_name, option_value',
        where="option_name = 'expiration_timestamp'"
    ) }}
)

select
    tables.dataset_id,
    tables.table_id,
    tables.row_count,
    tables.size_bytes,
    -- dataset prefixes come from macros/generate_schema_name.sql
    case
        when tables.dataset_id = 'raw' then 'raw'
        when starts_with(tables.dataset_id, 'dev_') then 'dev'
        when starts_with(tables.dataset_id, 'ci_') then 'ci'
        when tables.dataset_id in ('{{ prod_datasets | join("', '") }}') then 'prod'
        else 'other'
    end as environment,
    case tables.type
        when 1 then 'table'
        when 2 then 'view'
        when 3 then 'external'
        else 'other'
    end as table_type,
    timestamp_millis(tables.creation_time) as created_at,
    timestamp_millis(tables.last_modified_time) as last_modified_at,
    -- option_value looks like TIMESTAMP "2027-02-02T01:20:19.747Z"
    timestamp(regexp_extract(expirations.option_value, r'"(.*)"')) as expires_at,
    -- when this snapshot was taken: an old checked_at means the last builds failed
    current_timestamp() as checked_at
from tables
left join expirations
    on tables.dataset_id = expirations.table_schema
    and tables.table_id = expirations.table_name
