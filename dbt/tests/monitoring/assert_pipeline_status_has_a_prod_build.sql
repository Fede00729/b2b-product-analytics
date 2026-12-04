-- Fails when pipeline_status has no row: no prod build in the job history window, or dbt jobs
-- no longer carry the labels and comment stg_bigquery__jobs reads (a dbt upgrade, a query-comment
-- change). Either way the monitoring would look empty instead of red, so this warns.
select count(*) as prod_builds_found
from {{ ref('pipeline_status') }}
having count(*) = 0
