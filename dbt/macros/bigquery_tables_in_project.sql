{# Union of the __TABLES__ metadata of every dataset in the project.
   BigQuery has no project-wide __TABLES__, and INFORMATION_SCHEMA.TABLE_STORAGE is not enabled
   for this project, so the dataset list is read at run time from INFORMATION_SCHEMA.SCHEMATA. #}
{% macro bigquery_tables_in_project() %}
    {%- set datasets_query -%}
        select schema_name from {{ source('bigquery', 'schemata') }} order by schema_name
    {%- endset -%}
    {%- set datasets = run_query(datasets_query).columns[0].values() if execute else [] -%}
    {%- for dataset in datasets %}
    select * from `{{ target.database }}`.`{{ dataset }}`.__TABLES__
    {% if not loop.last %}union all{% endif %}
    {%- endfor %}
{% endmacro %}
