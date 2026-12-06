# Style guide

The conventions this project follows. They build on the [dbt Labs style guide](https://docs.getdbt.com/best-practices/how-we-style/0-how-we-style-our-dbt-projects); where this guide is silent, follow that one.

## Layers

| Layer | Folder | Materialized | Purpose |
|---|---|---|---|
| Staging | `models/staging/` | view | One model per source table: rename, recast, clean. The only layer that uses `source()` |
| Intermediate | `models/intermediate/` | view | Reusable logic that changes the grain or joins sources (identity stitching, CRM matching, unified events) |
| Marts | `models/marts/` | table | Business entities and metrics, queried by the dashboard |
| QA | `models/qa/` | table | Data quality checks on intermediate and marts, for a QA dashboard |
| Monitoring | `models/monitoring/` | view | Pipeline health from BigQuery's job history (runs, build times, usage, storage) and from the results each prod run records (steps, tests). Views, so they stay current when the prod run fails |

- Materialization and schema are set per folder in `dbt_project.yml`. A `config()` block inside a model marks an exception and says why (for example, `stg_app__users` is a table so the salt never lives in a view definition).
- Every model selects from `ref()` or, in staging only, `source()`. No hard-coded `dataset.table`. The one exception is `fct_table_storage`, which reads every dataset's `__TABLES__` and table options through the `bigquery_union_by_dataset` macro because the list of datasets is only known at run time.
- Marts read from intermediate or other marts; reading staging directly is fine when the mart only needs the clean data (`dim_accounts` counting users).

## Naming

**Models**

| Pattern | Example |
|---|---|
| `stg_<source>__<entity>` | `stg_crm__accounts` |
| `int_<entity>__<what it does>` | `int_accounts__crm_matched` |
| `fct_<process>` (rows you aggregate) | `fct_quote_funnel` |
| `dim_<entity>` (rows you join to) | `dim_accounts` |
| `metric_<metric>_<grain>` (pre-aggregated metrics) | `metric_north_star_weekly` |
| `qa_<what it checks>` (data quality) | `qa_data_quality_issues` |
| `pipeline_status` (one-row live status, the only name outside these patterns) | `pipeline_status` |

**Files and tests**

- YAML per folder: `_<folder>__models.yml` and `_<folder>__sources.yml`.
- Singular tests: `tests/<layer>/assert_<what must hold>.sql`, only for rules a generic or `dbt_utils` test can't express.
- Custom generic tests: `tests/generic/<what must hold>.sql` (`no_data_quality_issues`).

**Columns**

| Pattern | Example |
|---|---|
| Keys: `<entity>_id`, same name in every table | `account_id`, `crm_account_id` |
| Timestamps: `<event>_at`; dates: `<event>_date` | `submitted_at`, `crm_created_date` |
| Booleans: `is_` / `has_`, never null | `is_bound`, `has_carrier_response` |
| Unit in the name | `premium_usd`, `days_to_bind` |
| Source prefix when two sources disagree | `crm_segment` vs `segment` |

## SQL

- Lowercase keywords and functions; four-space indents; one space before `as`, no manual alignment.
- Import CTEs first (`with quotes as (select * from {{ ref('fct_quote_funnel') }})`), then one CTE per logical step, then a final `select`.
- Qualify columns when a `select` reads from more than one relation.
- Functions go in the `select`, not in `on` clauses: compute the value in a CTE and join on the column.
- Comments: `--` for the query logic (it reaches the compiled SQL), `{# #}` for notes about dbt config and macros (dropped at compile time). Explain why, not what.
- Run `dbt lint` on changed models before opening a PR; don't add new warnings.

## Metric rules

- A rate uses one group of rows for numerator and denominator (for example, quotes submitted that week), never counts from different groups.
- Measure recency and maturity against the end of the data (the last submitted quote), not `current_date`.
- Grids (`generate_array` / `generate_date_array` plus a `left join`) so periods without activity show 0, and stop at the last complete period.
- Values that can still change carry a flag instead of being hidden (`is_bind_window_closed`, `is_bind_rate_mature`).

## Tests and docs

- Every model has a primary key tested with `unique` + `not_null`, or `dbt_utils.unique_combination_of_columns`.
- A generic test whose generated name is over 63 characters gets a `name:` (dbt builds it from the model, column and every argument, up to 128 characters): `unique_key_<model>`, `relationships_<model>_<column>`, `accepted_values_<model>_<column>`, `accepted_range_<model>_<column>`, and `assert_<model>_<rule>` for `expression_is_true`. Long names are cut in the BigQuery job labels and hard to read in logs and on the pipeline health page.
- Monitoring tests only warn (`data_tests` config in `dbt_project.yml`, plus `severity: warn` on the tests of the staging models monitoring reads: `stg_bigquery__jobs`, `stg_ci__*`): watching the pipeline must never fail the business build.
- Known data issues are checks in `models/qa/qa_check_results.sql`: one CTE per check with its rule (`has_issue`), the records it checks and its severity. A check with severity `warn` also gets a `no_data_quality_issues` test with `severity: warn` on `qa_check_results`, named `qa_check_<check_name>` (the generated name is too long for logs and the health page), so it stays visible in the build log without blocking it.
- Every model and column has a description; a column description says what a row means, its unit and any caveat.
- Metric definitions live in [`docs/metrics.md`](metrics.md).

## Variables and secrets

- Project settings are `vars` in `dbt_project.yml` with a comment (`bind_window_days`).
- Secrets never go in the repo: the real pseudonymization salt is passed with `--vars` from a GitHub secret. A var used in SQL ends up in the compiled SQL, so a secret can't feed a view or the public docs ([why](pseudonymization.md)).

## Git workflow

- One topic per branch (`feat/...`, `fix/...`, `docs/...`, `ci/...`), cut from an up-to-date `main`.
- Small [Conventional Commits](https://www.conventionalcommits.org/) with a lowercase subject: `feat: ...`, `fix: ...`, `docs: ...`, `ci: ...`, `refactor: ...`, `test: ...`.
- Every change reaches `main` through a pull request; the `ci` check (build and test in the `ci_*` datasets) must pass before merging. Squash and merge.
- `prod` is built only by GitHub Actions (push to `main`, daily schedule or manual run), never from a laptop.
