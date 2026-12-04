{# Union of one metadata relation (__TABLES__, INFORMATION_SCHEMA.TABLE_OPTIONS) across every dataset
   of the project. BigQuery has no project-wide __TABLES__, and the project-wide TABLE_STORAGE and
   TABLE_OPTIONS views are not available here (not enabled / access denied), so the dataset list is
   read at run time from INFORMATION_SCHEMA.SCHEMATA. #}
{% macro bigquery_union_by_dataset(relation, columns='*', where='true') %}
    {%- set datasets_query -%}
        select schema_name from {{ source('bigquery', 'schemata') }} order by schema_name
    {%- endset -%}
    {%- set datasets = run_query(datasets_query).columns[0].values() if execute else [] -%}
    {%- for dataset in datasets %}
    select {{ columns }} from `{{ target.database }}`.`{{ dataset }}`.{{ relation }} where {{ where }}
    {% if not loop.last %}union all{% endif %}
    {%- endfor %}
{% endmacro %}
