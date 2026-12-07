# B2B product analytics: QuoteBridge

[![CI](https://github.com/Fede00729/b2b-product-analytics/actions/workflows/dbt.yml/badge.svg)](https://github.com/Fede00729/b2b-product-analytics/actions/workflows/dbt.yml)
[![dbt](https://img.shields.io/badge/dbt-v2.0.12-FF694B?logo=dbt&logoColor=white)](https://www.getdbt.com/)
[![BigQuery](https://img.shields.io/badge/BigQuery-sandbox-4285F4?logo=googlebigquery&logoColor=white)](https://cloud.google.com/bigquery)
[![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![uv](https://img.shields.io/badge/uv-0.12-DE5FE9?logo=uv&logoColor=white)](https://docs.astral.sh/uv/)

End-to-end product analytics for a fictional B2B workflow product, built with **Python, BigQuery and dbt**.

QuoteBridge lets insurance agencies request quotes from several carriers, compare them and bind a policy. This project answers the questions a product team asks: how many policies the platform drives (North Star), where users drop off in the quote funnel, which accounts keep coming back, and how much data client-side tracking loses compared to server-side.

## What it covers

- **Event tracking design:** a [tracking plan](docs/tracking_plan.md) with client-side and server-side events.
- **Identity resolution:** stitching `anonymous_id` → `user_id`, and matching product accounts to CRM accounts that use a different id and messy domains.
- **Pseudonymization:** emails are hashed with a secret-keyed SHA-256 in staging; no raw personal data reaches the marts ([why and how](docs/pseudonymization.md)).
- **Modeling in dbt:** staging → intermediate → marts, with tests and documentation, following a written [style guide](docs/style_guide.md).
- **Product metrics:** North Star, funnel, cohort retention ([definitions](docs/metrics.md)).
- **CI/CD:** GitHub Actions tests every pull request in its own datasets, rebuilds prod on every merge and every day, and publishes the docs; it signs in to Google Cloud without keys ([how it runs](#how-it-runs)).
- **Pipeline monitoring:** run durations, build times per model, usage against the free tier and storage, from BigQuery's own job history; the result of every test and workflow step, recorded by each prod run.
- **Dashboards:** an [executive summary](#executive-summary) in Looker Studio on top of the marts, and a [pipeline health page](#pipeline-health) on GitHub Pages on top of the monitoring and qa models.

## Architecture

```mermaid
flowchart LR
    gen["Python generator<br/>synthetic events"] --> csv["CSV files"]
    csv -->|bq load| raw[("BigQuery<br/>raw")]

    subgraph dbt["dbt v2"]
        direction LR
        stg["staging<br/>clean · pseudonymize"] --> int["intermediate<br/>identity · CRM match"]
        int --> marts["marts<br/>funnel · retention · North Star"]
        int --> qa["qa<br/>data quality checks"]
        marts --> qa
        mon["monitoring<br/>runs · build times · usage · storage"]
    end

    raw --> stg
    jobs[("BigQuery<br/>job history")] --> mon
    results[("Run results<br/>steps · tests")] --> mon
    dbt -.->|every prod run records| results
    dbt -.->|every query| jobs
    marts --> looker["Looker Studio"]
    mon --> health["Pipeline health page<br/>GitHub Pages"]
    qa --> health
```

## Models

| Model | Layer | Type | What it is |
|---|:---:|:---:|---|
| `stg_app__accounts` | staging | view | Product accounts (agencies), normalized domain |
| `stg_app__users` | staging | table | Users, email replaced by a salted hash (a table so the salt is not stored in a view) |
| `stg_app__frontend_events` | staging | view | Client-side events |
| `stg_app__server_events` | staging | view | Server-side events, source of truth for quotes |
| `stg_crm__accounts` | staging | view | CRM accounts, normalized domain |
| `stg_bigquery__jobs` | staging | view | BigQuery job history of the last 90 days, each dbt job tied to its model, target and run |
| `stg_ci__dbt_results` | staging | view | Result of every model, test and freshness check in each prod run, as dbt reported it |
| `stg_ci__workflow_steps` | staging | view | Result of every step of the prod job in each run, from the GitHub API |
| `int_identity__anonymous_to_user` | intermediate | view | First user seen on each `anonymous_id` |
| `int_accounts__crm_matched` | intermediate | view | Product accounts matched to the CRM by domain |
| `int_events__unified` | intermediate | view | Client + server events in one stream, pre-login events stitched to their user |
| `fct_quote_funnel` | marts | table | One row per quote, funnel steps and tracking loss |
| `fct_account_retention` | marts | table | Monthly cohort retention, one row per cohort and month |
| `metric_north_star_weekly` | marts | table | Policies bound per week (North Star) and supporting metrics |
| `dim_accounts` | marts | table | One row per account: product and CRM attributes plus lifetime activity |
| `qa_check_results` | qa | view | One row per record checked by each data quality check: rule, denominator and severity in one place |
| `qa_data_quality_issues` | qa | table | One row per record that fails a check, for a QA dashboard |
| `qa_data_quality_summary` | qa | table | One row per check: records checked, issues and issue rate (checks with no issues show 0) |
| `fct_dbt_runs` | monitoring | view | One row per dbt run: target, duration, models built, errors, bytes billed |
| `fct_dbt_model_builds` | monitoring | view | One row per model build, flagged when it uses much more compute than its previous builds |
| `metric_bigquery_usage_daily` | monitoring | view | GiB billed per day by workload (dbt per target, Looker Studio, ad hoc) and its list-price equivalent |
| `pipeline_status` | monitoring | view | Last prod run and hours since it ended, computed when queried, so a missed run shows |
| `fct_workflow_runs` | monitoring | view | One row per prod run: pass, warn or fail, the step that failed, and how many models and tests passed, warned, failed or were skipped |
| `fct_dbt_node_results` | monitoring | view | One row per model, test and freshness check per prod run, with how many runs in a row it hasn't passed |
| `fct_table_storage` | monitoring | table | Rows, size and expiration date of every table in the project, as of the last build |

All models have descriptions and tests: generic ones (`unique`, `not_null`, `relationships`), row rules with [dbt_utils](https://hub.getdbt.com/dbt-labs/dbt_utils/latest/) (`unique_combination_of_columns`, `accepted_range`, `expression_is_true`), and singular tests for business rules (CRM match rate ≥ 85%, funnel steps in order). Known data issues live in the `qa` models as data quality checks; the ones with severity `warn` are also dbt tests that warn without blocking the build. Monitoring tests only warn too: a problem in the job history must not stop the business models from building.

Datasets are split by environment: `dev` builds into `dev_staging`, `dev_intermediate`, `dev_marts`, `dev_qa` and `dev_monitoring`; pull requests build into the same datasets with a `ci_` prefix; `prod` builds into `staging`, `intermediate`, `marts`, `qa` and `monitoring`. The monitoring models read the whole project's job history, so every environment sees all runs.

Full docs (models, columns, tests and column-level lineage): https://fede00729.github.io/b2b-product-analytics/

## Dashboards

Two dashboards for two audiences: business results for leadership and product, pipeline health for the data team.

### Executive summary

[Executive summary](https://datastudio.google.com/reporting/37242ab6-7959-4043-a49d-698709718ea6) in Looker Studio (now Data Studio), built on the prod marts and open to anyone with the link.

<a href="https://datastudio.google.com/reporting/37242ab6-7959-4043-a49d-698709718ea6"><img src="docs/images/executive-dashboard.png" alt="QuoteBridge executive dashboard" width="600"></a>

- **KPIs:** North Star (policies bound), weekly active accounts, quotes submitted and bind rate for the last 4 complete weeks, compared with the previous 4. The bind rate only counts quotes submitted 10+ days earlier, since binds can take up to 10 days, and its change is shown in percentage points.
- **North Star trend** next to weekly active accounts: since late September both fall together while conversion rates stay flat, so the drop comes from accounts going inactive, not from the funnel.
- **Quote funnel** for the quotes started in the period, and **monthly cohort retention** (cohorts with 5+ accounts).

### Pipeline health

[Pipeline health](https://fede00729.github.io/b2b-product-analytics/health/): a static page that [`dashboards/pipeline_health.py`](dashboards/pipeline_health.py) builds from the `monitoring` and `qa` models after every prod run and publishes next to the dbt docs.

- **Status:** how long ago the last prod build ended (computed when the page opens, so a missed run shows), the last run's test results, quota used this month and storage.
- **Prod runs:** the last 20 runs as passed, failed or with a new warning (a test that keeps warning doesn't count, it's listed apart), with the step that failed and a link to each log, and the tests and sources that didn't pass in the last run, with how many runs in a row.
- **Data quality checks:** each check's records with an issue and issue rate, its rate by month of the checked records, and the latest record with an issue. Warn checks (also dbt tests) come first; info checks are expected at some level and only watched. The section flags results that the last prod run didn't rebuild.
- **Compute per model:** the last 20 builds of each model as a sparkline, with the builds that used much more compute than usual. It shows the models whose last build was slow, then the heaviest, so the table keeps its size as models are added.
- **Free tier limits** the project could run into: queries this month with a month-end projection (1 TiB), storage (10 GiB), the sandbox's 60-day table expiration, and GitHub turning off scheduled runs after 60 days without commits. Next to them, which workloads (prod, CI, development, ad hoc queries) use this month's queries.
- **Prod run duration** and **GiB billed per day**, the latest slow builds and the largest tables.

It is a static page on purpose: BigQuery is queried once per prod run, and opening or refreshing the page costs nothing.

## How it runs

One GitHub Actions workflow ([`dbt.yml`](.github/workflows/dbt.yml)):

| When | What runs | Where it builds |
|---|---|---|
| Pull request | Freshness check, `dbt build` and the pipeline health page, without publishing anything. Merging needs this check to pass. | `ci_*` datasets |
| Merge to `main`, every day at 06:17 UTC | Generates the data up to yesterday, loads it, then freshness check and `dbt build`. Its last step records the result of every step and dbt node, also when an earlier step failed | prod datasets |
| After every prod run, failed ones too | Builds the dbt docs and the pipeline health page, so the page shows a failure as soon as it happens | GitHub Pages |

GitHub Actions signs in to Google Cloud with Workload Identity Federation, so there are no service account keys stored anywhere. The pseudonymization salt is a GitHub secret that only the prod build receives.

## Run it

```bash
# 1. Install dbt and generate synthetic data (standard library only)
uv sync
uv run python generator/generate_events.py --start 2026-01-01 --seed 42   # up to yesterday

# 2. Load to BigQuery (sandbox / free tier is enough)
bq mk --location=US --dataset YOUR_GCP_PROJECT:raw
for t in app_accounts app_users crm_accounts frontend_events server_events; do
  bq load --replace --autodetect --source_format=CSV raw.$t data/raw/$t.csv
done

# 3. Build and test the models
cd dbt
uv run dbt deps                   # install dbt packages (dbt_utils)
uv run dbt debug
uv run dbt build                  # dev (prod is built by GitHub Actions, see How it runs)

# 4. Build the pipeline health page (needs the monitoring and qa models)
cd ..
GCP_PROJECT_ID=YOUR_GCP_PROJECT uv run dashboards/pipeline_health.py --dataset dev_monitoring --qa-dataset dev_qa   # writes dashboards/build/index.html
```

dbt looks for a profile called `quotebridge_analytics` in `~/.dbt/profiles.yml`. Copy the block from [`dbt/profiles.example.yml`](dbt/profiles.example.yml) and set your GCP project. It signs in with your Google account and impersonates a service account, so there is no key file to keep safe (CI does the same through Workload Identity Federation).

The generated CSVs are not in the repo (they're in `.gitignore`). The history grows every day: data runs from `--start` to yesterday, and each account and user has its own seed, so a new run only adds days and never changes the past. Quotes submitted in the last days may still be waiting for carrier prices or a bind, as in a real product. The data also has a planted story to find: from late September a competitor takes customers, so existing accounts churn (enterprise the most) and fewer new ones sign up, while conversion rates stay the same.

## Roadmap

- [x] Synthetic data generator with realistic tracking problems
- [x] Tracking plan and metric definitions
- [x] Staging models with pseudonymization and tests
- [x] Identity stitching (`int_identity__anonymous_to_user`)
- [x] Product ↔ CRM account matching with a match-rate test
- [x] Quote funnel and client vs server tracking loss
- [x] Cohort retention (monthly; it was weekly until there were too few new accounts per week)
- [x] North Star weekly metric
- [x] Production build (`dbt build --target prod` → `staging`, `intermediate`, `marts`)
- [x] dbt docs site on GitHub Pages (models, tests and column-level lineage)
- [x] Executive dashboard in Looker Studio (one page: KPIs, North Star trend, funnel, retention)
- [x] CI with GitHub Actions: build and test on every pull request, daily rebuild with the new day of data (which also keeps the sandbox tables from expiring)
- [x] Data quality tables for a QA dashboard (one row per issue, plus a summary per check)
- [x] Pipeline monitoring from BigQuery's job history: runs, model build times, usage against the free tier, storage
- [x] Pipeline health page: static HTML on GitHub Pages, rebuilt by every prod run (no queries when it's opened)
- [x] Run results history: every prod run records the result of each dbt node and workflow step (pass / warn / fail per test, failures outside dbt), shown on the pipeline health page
- [x] Data quality section on the pipeline health page, from the `qa` models

## Future work

- **Incremental models:** a daily append plus a monthly restatement that corrects past values. They need DML (`INSERT`, `MERGE`), which the BigQuery sandbox doesn't allow, so they wait for a billing account.
