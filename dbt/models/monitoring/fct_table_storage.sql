{#
    Table, not view: a view would freeze the list of datasets at build time and break
    when one of them is deleted. As a table it is a snapshot taken on every build.
    Reads every dataset's __TABLES__ through a macro instead of a source(): see
    macros/bigquery_tables_in_project.sql.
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
    {{ bigquery_tables_in_project() }}
)

select
    dataset_id,
    table_id,
    row_count,
    size_bytes,
    -- dataset prefixes come from macros/generate_schema_name.sql
    case
        when dataset_id = 'raw' then 'raw'
        when starts_with(dataset_id, 'dev_') then 'dev'
        when starts_with(dataset_id, 'ci_') then 'ci'
        when dataset_id in ('{{ prod_datasets | join("', '") }}') then 'prod'
        else 'other'
    end as environment,
    case type
        when 1 then 'table'
        when 2 then 'view'
        when 3 then 'external'
        else 'other'
    end as table_type,
    timestamp_millis(last_modified_time) as last_modified_at,
    -- when this snapshot was taken: an old checked_at means the last builds failed
    current_timestamp() as checked_at
from tables
