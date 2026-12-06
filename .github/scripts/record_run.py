# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "google-cloud-bigquery>=3.25",
# ]
# ///
"""
Records what a workflow run did: the result of each dbt node (models, tests,
source freshness) and of each step of the job. The prod job runs it as its last
step, even when an earlier step failed, so a failure is recorded too.

BigQuery's job history can't tell this apart: a failing test is a query that
ran fine, and a step that fails before dbt (the bq load) runs no query at all.

Rows are appended to two tables in the raw dataset, read by the dbt monitoring
models through the `ci` source. The BigQuery sandbox deletes a table 60 days
after it is created and appending doesn't renew it, so each run recreates the
tables with the old rows plus the new ones (CREATE OR REPLACE, allowed in the
sandbox, unlike DML). Rerunning a run attempt replaces its rows.

Usage (GitHub Actions sets the GITHUB_* variables; GH_TOKEN reads the job's steps):
    GCP_PROJECT_ID=my-project uv run .github/scripts/record_run.py
    uv run .github/scripts/record_run.py --dry-run    # count the rows, load nothing
"""

import argparse
import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from google.cloud import bigquery

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "dbt" / "target"
# some messages quote values from the failing query: keep enough to debug, not whole payloads
MESSAGE_MAX_CHARS = 500
# every job this script runs carries this label, so the monitoring models can tell it from ad hoc queries
JOB_LABELS = {"quotebridge_step": "record_run"}

RUN_KEY = [
    bigquery.SchemaField("run_id", "INT64"),
    bigquery.SchemaField("run_attempt", "INT64"),
    bigquery.SchemaField("job_name", "STRING"),
]
TABLES = {
    "ci_dbt_results": RUN_KEY + [
        bigquery.SchemaField("command", "STRING"),
        bigquery.SchemaField("invocation_id", "STRING"),
        bigquery.SchemaField("generated_at", "TIMESTAMP"),
        bigquery.SchemaField("unique_id", "STRING"),
        bigquery.SchemaField("status", "STRING"),
        bigquery.SchemaField("failures", "INT64"),
        bigquery.SchemaField("execution_seconds", "FLOAT64"),
        bigquery.SchemaField("message", "STRING"),
        bigquery.SchemaField("recorded_at", "TIMESTAMP"),
    ],
    "ci_workflow_steps": RUN_KEY + [
        bigquery.SchemaField("event_name", "STRING"),
        bigquery.SchemaField("git_sha", "STRING"),
        bigquery.SchemaField("job_url", "STRING"),
        bigquery.SchemaField("step_number", "INT64"),
        bigquery.SchemaField("step_name", "STRING"),
        bigquery.SchemaField("conclusion", "STRING"),
        bigquery.SchemaField("started_at", "TIMESTAMP"),
        bigquery.SchemaField("completed_at", "TIMESTAMP"),
        bigquery.SchemaField("recorded_at", "TIMESTAMP"),
    ],
}


def run_key():
    env = os.environ
    return {"run_id": int(env["GITHUB_RUN_ID"]), "run_attempt": int(env["GITHUB_RUN_ATTEMPT"]), "job_name": env["GITHUB_JOB"]}


def dbt_results(key, recorded_at):
    """One row per node from the dbt artifacts this job left: sources.json (freshness), run_results.json (build).

    A step that never ran leaves no file, so a run that failed before dbt has no rows here.
    """
    rows = []
    for name in ("sources.json", "run_results.json"):
        path = TARGET / name
        if not path.exists():
            continue
        artifact = json.loads(path.read_text())
        command = "freshness" if name == "sources.json" else artifact["args"]["which"]
        for result in artifact["results"]:
            message = result.get("message") or result.get("error") or ""
            rows.append(
                key
                | {
                    "command": command,
                    "invocation_id": artifact["metadata"]["invocation_id"],
                    "generated_at": artifact["metadata"]["generated_at"],
                    "unique_id": result["unique_id"],
                    "status": result["status"].lower(),
                    "failures": result.get("failures"),
                    "execution_seconds": result.get("execution_time"),
                    "message": message[:MESSAGE_MAX_CHARS],
                    "recorded_at": recorded_at,
                }
            )
    return rows


def workflow_steps(key, recorded_at):
    """One row per finished step of this job, from the GitHub API. This step and the post steps are still running."""
    env = os.environ
    url = (
        f"{env['GITHUB_API_URL']}/repos/{env['GITHUB_REPOSITORY']}/actions/runs/{key['run_id']}"
        f"/attempts/{key['run_attempt']}/jobs?per_page=100"
    )
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {env['GH_TOKEN']}", "Accept": "application/vnd.github+json"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        jobs = json.load(response)["jobs"]
    job = next(j for j in jobs if j["name"] == key["job_name"])
    return [
        key
        | {
            "event_name": env["GITHUB_EVENT_NAME"],
            "git_sha": env["GITHUB_SHA"],
            "job_url": job["html_url"],
            "step_number": step["number"],
            "step_name": step["name"],
            "conclusion": step["conclusion"],
            "started_at": step["started_at"],
            "completed_at": step["completed_at"],
            "recorded_at": recorded_at,
        }
        for step in job["steps"]
        if step["conclusion"]
    ]


def append(client, table_id, schema, rows, key):
    """Recreate the table as its old rows (minus this run attempt's) plus the new ones."""
    client.create_table(bigquery.Table(table_id, schema=schema), exists_ok=True)
    new = f"{table_id}__new"
    if rows:
        load = bigquery.LoadJobConfig(schema=schema, write_disposition="WRITE_TRUNCATE", labels=JOB_LABELS)
        client.load_table_from_json(rows, new, job_config=load).result()
    added = f"union all select * from `{new}`" if rows else ""
    query = bigquery.QueryJobConfig(
        labels=JOB_LABELS,
        query_parameters=[
            bigquery.ScalarQueryParameter("run_id", "INT64", key["run_id"]),
            bigquery.ScalarQueryParameter("run_attempt", "INT64", key["run_attempt"]),
            bigquery.ScalarQueryParameter("job_name", "STRING", key["job_name"]),
        ],
    )
    client.query(
        f"""
        create or replace table `{table_id}` as
        select * from `{table_id}`
        where not (run_id = @run_id and run_attempt = @run_attempt and job_name = @job_name)
        {added}
        """,
        job_config=query,
    ).result()
    client.delete_table(new, not_found_ok=True)


def main():
    parser = argparse.ArgumentParser(description="Record the dbt and step results of this workflow run.")
    # like the dbt profiles, the project comes from GCP_PROJECT_ID: the repo never hard-codes it
    parser.add_argument("--project", default=os.environ.get("GCP_PROJECT_ID"), help="GCP project (default: $GCP_PROJECT_ID)")
    parser.add_argument("--dataset", default="raw", help="dataset the tables live in")
    parser.add_argument("--dry-run", action="store_true", help="count the rows instead of loading them")
    args = parser.parse_args()

    key = run_key()
    recorded_at = datetime.now(timezone.utc).isoformat()
    rows = {"ci_dbt_results": dbt_results(key, recorded_at), "ci_workflow_steps": workflow_steps(key, recorded_at)}

    if args.dry_run:
        for table, table_rows in rows.items():
            print(f"{table}: {len(table_rows)} rows")
            if table_rows:
                print(f"  first: {json.dumps(table_rows[0])}")
        return
    if not args.project:
        parser.error("set GCP_PROJECT_ID or pass --project")

    client = bigquery.Client(project=args.project)
    for table, schema in TABLES.items():
        append(client, f"{args.project}.{args.dataset}.{table}", schema, rows[table], key)
        print(f"{args.dataset}.{table}: {len(rows[table])} rows recorded")


if __name__ == "__main__":
    main()
