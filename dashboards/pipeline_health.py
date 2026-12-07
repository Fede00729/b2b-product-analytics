# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "google-cloud-bigquery>=3.25",
#     "plotly>=6.0",
#     "pyyaml>=6.0",
# ]
# ///
"""
Pipeline health page for QuoteBridge: one static HTML file built from the
dbt monitoring models (BigQuery's job history and table sizes) and the qa
models (data quality checks).

It queries BigQuery once per run, so opening or refreshing the page costs
nothing. The prod workflow rebuilds it after every run, failed runs included. The one value that
must stay current, the hours since the last prod run, is computed by the
browser when the page opens.

Usage:
    GCP_PROJECT_ID=my-project uv run dashboards/pipeline_health.py
    uv run dashboards/pipeline_health.py --project my-project --dataset dev_monitoring --qa-dataset dev_qa

Credentials come from Application Default Credentials: the
GOOGLE_APPLICATION_CREDENTIALS file locally, the Workload Identity
Federation login in GitHub Actions.
"""

import argparse
import html
import json
import os
import random
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from string import Template

import plotly.graph_objects as go
import plotly.offline
import yaml
from google.cloud import bigquery

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = Path(__file__).with_name("pipeline_health.html")
# each block links to the SQL of the model it reads; the dbt docs v2 site builds its links from the
# domain root, so its model pages can't be linked under the /b2b-product-analytics/ path
MODELS_URL = "https://github.com/Fede00729/b2b-product-analytics/blob/main/dbt/models/monitoring"
QA_MODELS_URL = "https://github.com/Fede00729/b2b-product-analytics/blob/main/dbt/models/qa"

# BigQuery free tier (sandbox): past these, queries fail or storage stops
# https://cloud.google.com/bigquery/pricing
FREE_QUERY_GIB_PER_MONTH = 1024
FREE_STORAGE_GIB = 10
# the sandbox deletes tables and views this many days after they are created
SANDBOX_EXPIRATION_DAYS = 60
# GitHub disables scheduled workflows in a public repo after this many days without activity
# https://docs.github.com/actions/managing-workflow-runs/disabling-and-enabling-a-workflow
GITHUB_INACTIVE_DAYS = 60

# data quality checks: issue rate per month of the checked records, over this many months
QA_MONTHS = 12
# a month with fewer checked records than this gets a hollow point: one record moves its rate a lot
QA_MIN_RECORDS = 10

# month-end quota forecast: the rest of the month is resampled from the last FORECAST_WINDOW_DAYS complete days
FORECAST_WINDOW_DAYS = 28
FORECAST_SIMULATIONS = 2000

# chart colors work on both the light and the dark page theme
ACCENT = "#3b7ddd"
WARN = "#d98a1c"
BAD = "#d64545"
# every hover tooltip on the page (Plotly charts, sparklines, bars) shares these colors:
# neutral by default, amber for a slow build, red for a run with errors or skipped models
TIP_BG = "#18212d"
TIP_WARN = "#b45309"
TIP_BAD = "#b3261e"
WORKLOAD_COLORS = {
    "dbt_prod": "#1f63c9",
    "dbt_ci": "#5b8fe0",
    "dbt_dev": "#9dbcf0",
    "looker_studio": "#d98a1c",
    "ad_hoc": "#8a93a3",
    "bq_load": "#3f9b6b",
}

QUERIES = {
    "status": """
        select last_run_started_at, last_run_ended_at, last_run_duration_seconds
        from `{project}.{dataset}.pipeline_status`
    """,
    "runs": """
        select started_at, duration_seconds, models_built, tests_run, errored_jobs, is_incomplete
        from `{project}.{dataset}.fct_dbt_runs`
        where target_name = 'prod' and run_type = 'build'
        order by started_at
    """,
    "builds": """
        select started_at, model_name, slot_ms, median_previous_slot_ms, slot_ms_vs_median, is_slower_than_usual
        from `{project}.{dataset}.fct_dbt_model_builds`
        where target_name = 'prod' and materialization = 'table' and not has_error
        order by started_at
    """,
    "usage": """
        select usage_date, workload, gib_billed
        from `{project}.{dataset}.metric_bigquery_usage_daily`
        order by usage_date
    """,
    "storage": """
        select dataset_id, table_id, environment, row_count, size_bytes, checked_at
        from `{project}.{dataset}.fct_table_storage`
        where table_type = 'table'
        order by size_bytes desc
    """,
    "workflow_runs": """
        select started_at, event_name, job_url, failed_step, models_built, models_failed, models_skipped,
            tests_passed, tests_warned, tests_warned_new, tests_failed, tests_skipped, freshness_outcome, outcome
        from `{project}.{dataset}.fct_workflow_runs`
        where job_name = 'prod'
        order by started_at desc
        limit 20
    """,
    "not_passing": """
        select node_name, resource_type, outcome, failures, runs_not_passing_in_a_row, generated_at
        from `{project}.{dataset}.fct_dbt_node_results`
        where job_name = 'prod' and is_latest_run and outcome in ('warn', 'fail')
        order by outcome = 'fail' desc, runs_not_passing_in_a_row desc, node_name
    """,
    "next_expiration": """
        select dataset_id, table_id, expires_at
        from `{project}.{dataset}.fct_table_storage`
        where environment in ('prod', 'raw') and expires_at is not null
        order by expires_at
        limit 1
    """,
    "qa_checks": """
        select check_name, check_description, severity, entity_type, checked_records, issue_records, issue_rate, checked_at
        from `{project}.{qa_dataset}.qa_data_quality_summary`
    """,
    # by the month of the record the check is about (submit, sign-up or event date), not of the run
    "qa_monthly": """
        select check_name, date_trunc(record_date, month) as record_month,
            count(*) as checked_records, countif(has_issue) as issue_records
        from `{project}.{qa_dataset}.qa_check_results`
        where record_date >= date_trunc(date_sub(current_date(), interval %d month), month)
        group by check_name, record_month
    """ % (QA_MONTHS - 1),
    "qa_latest": """
        select check_name, record_date, account_id, details
        from `{project}.{qa_dataset}.qa_data_quality_issues`
        qualify row_number() over (partition by check_name order by record_date desc, entity_id desc) = 1
    """,
}


def fetch(client, project, dataset, qa_dataset):
    """Run each query once and return its rows as lists of dicts."""
    data = {}
    for name, sql in QUERIES.items():
        rows = client.query(sql.format(project=project, dataset=dataset, qa_dataset=qa_dataset)).result()
        data[name] = [dict(row.items()) for row in rows]
    return data


def dbt_vars():
    """Thresholds come from dbt_project.yml, so dbt and the page agree."""
    return yaml.safe_load((ROOT / "dbt" / "dbt_project.yml").read_text())["vars"]


def figure_html(fig, height=240, top=12):
    # transparent backgrounds and neutral grays; the page script recolors text and grid for its theme
    fig.update_layout(
        height=height,
        margin=dict(l=48, r=12, t=top, b=36),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="IBM Plex Sans, system-ui, sans-serif", size=12, color="#5a6677"),
        legend=dict(orientation="h", y=-0.18, font=dict(size=11)),
        hoverlabel=dict(
            bgcolor=TIP_BG, bordercolor=TIP_BG, font=dict(family="IBM Plex Sans, system-ui, sans-serif", size=12, color="#ffffff")
        ),
    )
    # y axes start at 0 so small differences don't look like big swings
    fig.update_xaxes(gridcolor="#c3ccd8", linecolor="#c3ccd8", zeroline=False)
    fig.update_yaxes(gridcolor="#c3ccd8", linecolor="#c3ccd8", rangemode="tozero")
    return fig.to_html(full_html=False, include_plotlyjs=False, config={"displayModeBar": False, "responsive": True})


def sparkline(rows, ratio, slots=20, width=360, height=60):
    """Inline SVG of one model's recent builds: slot-ms line, dashed threshold, slow builds in amber.

    Builds sit on a fixed axis of `slots` positions, aligned right: a new model with few builds
    draws a short line at the end instead of being stretched to look like a long history.

    Colors come from CSS classes, so the sparkline follows the page theme.
    """
    values = [b["slot_ms"] for b in rows]
    thresholds = [ratio * b["median_previous_slot_ms"] if b["median_previous_slot_ms"] else None for b in rows]
    top = max(values + [t for t in thresholds if t is not None]) or 1
    pad = 3

    offset = slots - len(rows)

    def x(i):
        return pad + (offset + i) * (width - 2 * pad) / (slots - 1)

    def y(v):
        return height - pad - v / top * (height - 2 * pad)

    line = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(values))
    # the threshold only exists once a model has previous builds: draw the stretches that have it
    segments, current = [], []
    for i, t in enumerate(thresholds):
        if t is None:
            if current:
                segments.append(current)
            current = []
        else:
            current.append(f"{x(i):.1f},{y(t):.1f}")
    if current:
        segments.append(current)
    threshold = "".join(f'<polyline class="spark-threshold" points="{" ".join(seg)}"/>' for seg in segments if len(seg) > 1)
    # data-tip feeds the page's hover tooltip, which picks the point nearest to the mouse
    points = "".join(
        f'<circle class="{"spark-slow" if b["is_slower_than_usual"] else "spark-dot"}" '
        f'cx="{x(i):.1f}" cy="{y(b["slot_ms"]):.1f}" '
        f'r="{3.4 if b["is_slower_than_usual"] or i == len(rows) - 1 else 2}"'
        + tip_attr(
            f"{b['started_at']:%b %d %H:%M} UTC · {b['slot_ms']:,} slot-ms"
            + (" · slower than usual" if b["is_slower_than_usual"] else ""),
            "warn" if b["is_slower_than_usual"] else None,
        )
        + "/>"
        for i, b in enumerate(rows)
    )
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
        f'aria-label="slot-ms of the last {len(rows)} builds">{threshold}'
        f'<polyline class="spark-line" points="{line}"/>{points}</svg>'
    )


def compute_table(builds, ratio, last_n=20, shown=5):
    """Small multiples by exception: models whose last build was slow, then the heaviest, the rest folded.

    The list stays the same size as the project grows: a small model only shows up when it gets slow.
    """
    rows = []
    for model in sorted({b["model_name"] for b in builds}):
        recent = [b for b in builds if b["model_name"] == model][-last_n:]
        rows.append({"model": model, "recent": recent, "last": recent[-1]})

    slow = sorted((r for r in rows if r["last"]["is_slower_than_usual"]), key=lambda r: -r["last"]["slot_ms_vs_median"])
    # heaviest by usual compute (median of previous builds), where a jump costs the most
    rest = sorted(
        (r for r in rows if not r["last"]["is_slower_than_usual"]),
        key=lambda r: -(r["last"]["median_previous_slot_ms"] or r["last"]["slot_ms"]),
    )
    visible = slow + rest[: max(shown - len(slow), 0)]
    folded = rest[max(shown - len(slow), 0):]

    def table(group):
        body = []
        for r in group:
            last, median = r["last"], r["last"]["median_previous_slot_ms"]
            if median:
                level = "warn" if last["is_slower_than_usual"] else "ok"
                pill = f'<span class="pill {level}">{last["slot_ms_vs_median"]:.1f} ×</span>'
            else:
                pill = '<span class="hint">new</span>'
            body.append(
                f'<tr><td><span class="mono">{html.escape(r["model"])}</span></td>'
                f'<td class="trend">{sparkline(r["recent"], ratio, last_n)}</td>'
                f'<td class="num" data-label="Last">{last["slot_ms"]:,}</td>'
                f'<td class="num" data-label="Median">{f"{median:,.0f}" if median else "–"}</td>'
                f'<td class="num" data-label="Ratio">{pill}</td></tr>'
            )
        head = (
            "<tr><th>Model</th><th>Last 20 builds</th>"
            "<th class='num'>Last</th><th class='num'>Median</th><th class='num'>Ratio</th></tr>"
        )
        # fixed column widths, so the folded table lines up with the visible one
        cols = "".join(f'<col style="width:{w}">' for w in ("26%", "44%", "10%", "10%", "10%"))
        return f"<table class='compute'><colgroup>{cols}</colgroup><thead>{head}</thead><tbody>{''.join(body)}</tbody></table>"

    html_out = table(visible)
    if folded:
        html_out += (
            f"<details class='more'><summary>Show the other {len(folded)} model{'s' if len(folded) != 1 else ''}"
            f" (within their usual compute)</summary>{table(folded)}</details>"
        )
    return html_out


def runs_chart(runs):
    """Duration of every prod run; runs with errors or fewer models stand out in red."""
    flagged = [r for r in runs if r["errored_jobs"] or r["is_incomplete"]]

    def problem(i, r):
        reasons = []
        if r["errored_jobs"]:
            reasons.append(f"{r['errored_jobs']} BigQuery errors")
        if r["is_incomplete"] and i > 0:
            reasons.append(f"fewer models than the run before ({runs[i - 1]['models_built']} → {r['models_built']})")
        return "<br>" + " · ".join(reasons) if reasons else ""

    fig = go.Figure()
    # lines, not bars: on a time axis a bar is a few milliseconds wide
    fig.add_scatter(
        x=[r["started_at"] for r in runs],
        y=[r["duration_seconds"] for r in runs],
        mode="lines+markers",
        name="duration (s)",
        line=dict(color=ACCENT, width=2),
        marker=dict(size=6, color=ACCENT),
        customdata=[[r["models_built"], r["tests_run"], problem(i, r)] for i, r in enumerate(runs)],
        hovertemplate="%{x|%b %d %H:%M} UTC<br>%{y} s · %{customdata[0]} models · %{customdata[1]} tests"
        "%{customdata[2]}<extra></extra>",
        hoverlabel=dict(bgcolor=[TIP_BAD if r in flagged else TIP_BG for r in runs]),
    )
    fig.add_scatter(
        x=[r["started_at"] for r in flagged],
        y=[r["duration_seconds"] for r in flagged],
        mode="markers",
        name="errors or fewer models than the run before",
        marker=dict(color=BAD, size=11, symbol="x"),
        hoverinfo="skip",
    )
    return figure_html(fig)


def usage_chart(usage):
    """GiB billed per day, stacked by workload."""
    fig = go.Figure()
    for workload, color in WORKLOAD_COLORS.items():
        rows = [u for u in usage if u["workload"] == workload]
        if not rows:
            continue
        fig.add_bar(
            x=[u["usage_date"] for u in rows],
            y=[u["gib_billed"] for u in rows],
            name=workload,
            marker_color=color,
            hovertemplate=workload + "<br>%{x|%b %d}: %{y:.2f} GiB<extra></extra>",
        )
    fig.update_layout(barmode="stack")
    return figure_html(fig)


EVENT_LABELS = {"push": "merge to main", "schedule": "daily schedule", "workflow_dispatch": "manual run"}
# outcome of a run or node -> pill class, glyph (status never relies on color alone) and label
OUTCOMES = {
    "pass": ("ok", "✓", "Passed"),
    "warn": ("warn", "!", "New warning"),
    "fail": ("bad", "✕", "Failed"),
}


def run_summary(run):
    """Test, model and freshness counts of one recorded run, one line each; empty when dbt didn't run."""
    if run["models_built"] is None:
        return []
    known = run["tests_warned"] - run["tests_warned_new"]
    lines = [
        f"Tests: {run['tests_passed']} passed · {run['tests_warned']} warn"
        + (f" ({known} known)" if known else "")
        + f" · {run['tests_failed']} failed"
        + (f" · {run['tests_skipped']} skipped" if run["tests_skipped"] else ""),
        f"Models: {run['models_built']} built · {run['models_failed']} failed · {run['models_skipped']} skipped",
    ]
    if run["freshness_outcome"]:
        lines.append(f"Source freshness: {run['freshness_outcome']}")
    return lines


def runs_strip(runs, slots=20):
    """The last prod runs as squares, oldest left, on a fixed axis aligned right like the sparklines.

    Each square links to the job's log on GitHub; its tooltip says what failed or warned.
    """
    squares = ['<i class="run empty"></i>'] * (slots - len(runs))
    for run in runs:
        level, glyph, label = OUTCOMES[run["outcome"]]
        lines = [f"{run['started_at']:%b %d %H:%M} UTC · {EVENT_LABELS.get(run['event_name'], run['event_name'])}", label]
        if run["failed_step"]:
            lines.append(f"Failed step: {run['failed_step']}")
        lines += run_summary(run) or ["dbt didn't run"]
        squares.append(
            f'<a class="run {level}" href="{html.escape(run["job_url"])}"'
            f'{tip_attr(chr(10).join(lines), None if level == "ok" else level)}>{glyph}</a>'
        )
    return "".join(squares)


def runs_takeaway(runs):
    if not runs:
        return "No prod run recorded yet."
    counts = {o: sum(r["outcome"] == o for r in runs) for o in OUTCOMES}
    text = f"{counts['pass']} of the last {len(runs)} runs passed"
    extra = [f"{counts[o]} {word}" for o, word in (("warn", "with a new warning"), ("fail", "failed")) if counts[o]]
    return text + (", " + " and ".join(extra) if extra else "") + "."


def not_passing_html(not_passing, runs):
    """Nodes that warned or failed in the latest run with dbt results, longest streak first."""
    with_dbt = [r for r in runs if r["models_built"] is not None]
    if not with_dbt:
        return "<p class='hint'>No dbt results recorded yet.</p>"
    last = with_dbt[-1]
    when = f"{last['started_at']:%b %d}"
    if not not_passing:
        total = last["tests_passed"] + last["tests_warned"] + last["tests_failed"] + last["tests_skipped"]
        return f"<p class='takeaway'>All {total} tests passed in the run of {when}.</p>"
    body = []
    for n in not_passing:
        level, glyph, _ = OUTCOMES[n["outcome"]]
        kind = {"source": "freshness"}.get(n["resource_type"], n["resource_type"])
        streak = n["runs_not_passing_in_a_row"]
        tip = tip_attr(f"{kind}: {n['node_name']}")
        body.append(
            f'<tr><td class="name"><span class="mono"{tip}>{html.escape(n["node_name"])}</span></td>'
            f'<td class="num"><span class="pill {level}">{glyph} {n["outcome"]}</span></td>'
            f'<td class="num" data-label="Rows">{n["failures"] if n["failures"] is not None else "–"}</td>'
            f'<td class="num" data-label="In a row">{streak} run{"s" if streak != 1 else ""}</td></tr>'
        )
    cols = "".join(f'<col style="width:{w}">' for w in ("58%", "14%", "12%", "16%"))
    return (
        f"<p class='hint'>Run of {when}.</p>"
        f"<table class='compute'><colgroup>{cols}</colgroup><thead><tr><th>Test or source</th><th class='num'>Result</th>"
        f"<th class='num'>Rows</th><th class='num'>In a row</th></tr></thead><tbody>{''.join(body)}</tbody></table>"
    )


def rate_sparkline(months, width=240, height=40):
    """Inline SVG of one check's issue rate per month, on a fixed axis of QA_MONTHS months.

    A month with no checked records has no point and breaks the line; one with fewer than
    QA_MIN_RECORDS gets a hollow point. The scale goes from 0 to the check's own highest rate:
    compare the shape across checks, the numbers sit in the tooltips. A faint line marks 0, so a
    month without issues reads as 0 and not as a low rate.
    """
    pad = 3
    top = max((m["issue_records"] / m["checked_records"] for m in months if m), default=0) or 1

    def x(i):
        return pad + i * (width - 2 * pad) / (len(months) - 1)

    def y(rate):
        return height - pad - rate / top * (height - 2 * pad)

    segments, current, points = [], [], []
    for i, m in enumerate(months):
        if not m:
            if current:
                segments.append(current)
            current = []
            continue
        rate = m["issue_records"] / m["checked_records"]
        current.append(f"{x(i):.1f},{y(rate):.1f}")
        so_far = " (so far)" if i == len(months) - 1 else ""
        few = m["checked_records"] < QA_MIN_RECORDS
        points.append(
            f'<circle class="{"spark-hollow" if few else "spark-dot"}" cx="{x(i):.1f}" cy="{y(rate):.1f}" '
            f'r="{3.4 if so_far else 2.6 if few else 2}"'
            + tip_attr(
                f"{m['record_month']:%b %Y}{so_far}: {m['issue_records']:,} of {m['checked_records']:,} ({rate:.1%})"
                + ("\nFew records: one of them moves the rate a lot" if few else "")
            )
            + "/>"
        )
    if current:
        segments.append(current)
    lines = "".join(f'<polyline class="spark-line" points="{" ".join(seg)}"/>' for seg in segments if len(seg) > 1)
    zero = f'<line class="spark-zero" x1="{pad}" y1="{y(0):.1f}" x2="{width - pad}" y2="{y(0):.1f}"/>'
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" '
        f'aria-label="issue rate of the last {len(months)} months">{zero}{lines}{"".join(points)}</svg>'
    )


def qa_section(checks, monthly, latest, status):
    """The data quality checks: one row per check, warn checks with issues first.

    A warn check is also a dbt warn test; an info check is expected at some level and only watched here.
    """
    if not checks:
        return {"qa_takeaway": "No data quality checks found.", "qa_checked": "", "qa_table": ""}
    today = datetime.now(timezone.utc).date().replace(day=1)
    month_starts = []
    for _ in range(QA_MONTHS):
        month_starts.insert(0, today)
        today = (today - timedelta(days=1)).replace(day=1)
    by_month = {(m["check_name"], m["record_month"]): m for m in monthly}
    latest = {row["check_name"]: row for row in latest}

    checks = sorted(checks, key=lambda c: (c["severity"] != "warn" or not c["issue_records"], -c["issue_rate"], c["check_name"]))
    body = []
    for c in checks:
        has_issues = c["issue_records"] > 0
        if c["severity"] == "warn":
            level = "warn" if has_issues else "ok"
            rate = f'<span class="pill {level}">{"! " if has_issues else "✓ "}{c["issue_rate"]:.1%}</span>'
            severity = "warn · dbt test"
        else:
            rate = f"{c['issue_rate']:.1%}"
            severity = "info · watched"
        last = latest.get(c["check_name"])
        tip = (
            tip_attr(f"Latest: {last['record_date']:%b %d} · {last['account_id'] or 'no account'}\n{last['details']}")
            if last else ""
        )
        months = [by_month.get((c["check_name"], start)) for start in month_starts]
        # a flat line at 0 says less than a sentence does
        trend = (
            rate_sparkline(months)
            if any(m and m["issue_records"] for m in months)
            else f'<span class="hint">No issues in any of the last {QA_MONTHS} months</span>'
        )
        body.append(
            f'<tr><td class="name"><span class="mono">{html.escape(c["check_name"])}</span>'
            f'<div class="hint">{html.escape(c["check_description"])}</div></td>'
            f'<td class="hint">{severity}</td>'
            f'<td class="num"><span{tip}>{c["issue_records"]:,}</span> <span class="hint">of {c["checked_records"]:,} {c["entity_type"]}s</span></td>'
            f'<td class="num" data-label="Rate">{rate}</td>'
            f'<td class="trend">{trend}</td></tr>'
        )
    cols = "".join(f'<col style="width:{w}">' for w in ("34%", "13%", "17%", "10%", "26%"))
    table = (
        f"<table class='compute'><colgroup>{cols}</colgroup><thead><tr><th>Check</th><th>Severity</th>"
        f"<th class='num'>With an issue</th><th class='num'>Rate</th><th>Rate by month · last {QA_MONTHS}</th></tr></thead>"
        f"<tbody>{''.join(body)}</tbody></table>"
    )

    with_issues = [c for c in checks if c["issue_records"]]
    warn_issues = [c for c in with_issues if c["severity"] == "warn"]
    if not with_issues:
        takeaway = f"All {len(checks)} checks passed: no record with an issue."
    else:
        takeaway = f"{len(with_issues)} of {len(checks)} checks found issues" + (
            f", {len(warn_issues)} of them {'a warn check' if len(warn_issues) == 1 else 'warn checks'}."
            if warn_issues else ", all of them info checks."
        )

    # dbt skips the qa tables when a test upstream fails, and they keep the previous run's results
    checked_at = min(c["checked_at"] for c in checks)
    stale = status is not None and checked_at < status["last_run_started_at"]
    checked = f"Checked {checked_at:%b %d, %H:%M} UTC" + (
        ' <span class="pill bad">✕ Stale: the last prod run didn\'t rebuild them</span>' if stale else ""
    )
    return {"qa_takeaway": takeaway, "qa_checked": checked, "qa_table": table}


def last_results_tile(runs):
    """Values of the "last prod run results" tile, from the latest recorded run."""
    if not runs:
        return {"results_value": "–", "results_hint": "Recorded by the prod job's last step.", "results_class": "",
                "results_label": "No run recorded yet"}
    run = runs[-1]
    level, glyph, label = OUTCOMES[run["outcome"]]
    if run["models_built"] is None:
        value = 'Failed <small>before dbt ran</small>'
    else:
        tests = run["tests_passed"] + run["tests_warned"] + run["tests_failed"] + run["tests_skipped"]
        new, known = run["tests_warned_new"], run["tests_warned"] - run["tests_warned_new"]
        worst = (
            f"{run['tests_failed']} failed" if run["tests_failed"]
            else f"{new} new warning{'s' if new != 1 else ''}" if new
            else "All passed" if not known
            else "No new issues"
        )
        value = f"{worst} <small>of {tests} tests" + (f" · {known} known warning{'s' if known != 1 else ''}" if known else "") + "</small>"
    hint = " · ".join(
        part for part in (
            f"{run['started_at']:%b %d, %H:%M} UTC",
            f"{run['models_built']} models built, {run['models_skipped']} skipped" if run["models_built"] is not None else "",
            f"freshness {run['freshness_outcome']}" if run["freshness_outcome"] else "",
            f"failed step: {run['failed_step']}" if run["failed_step"] else "",
        ) if part
    )
    return {
        "results_value": value,
        "results_hint": html.escape(hint),
        "results_class": level,
        "results_label": f"{glyph} {label}",
    }


def quota_forecast(usage, today):
    """Where this month's GiB billed may end: median and busy (90th percentile) month.

    Usage comes in spikes (a day with several PRs bills ten times a quiet one), so a
    straight line from the month so far misleads. Instead each remaining day takes the
    total of a random day among the last FORECAST_WINDOW_DAYS complete ones, many
    times over (a bootstrap), and the month-end totals are summarized.
    """
    daily = {}
    for u in usage:
        daily[u["usage_date"]] = daily.get(u["usage_date"], 0) + u["gib_billed"]
    history = [daily[d] for d in sorted(daily)[-FORECAST_WINDOW_DAYS:]] or [0.0]

    month_start = today.replace(day=1)
    month_end = (month_start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    so_far = sum(g for d, g in daily.items() if d >= month_start)
    # the usage model stops yesterday, so today is the first day still to come
    days_left = (month_end - today).days + 1

    rng = random.Random(42)  # fixed seed: the same data always draws the same page
    totals = sorted(so_far + sum(rng.choice(history) for _ in range(days_left)) for _ in range(FORECAST_SIMULATIONS))
    return {
        "so_far": so_far,
        "p50": totals[len(totals) // 2],
        "p90": totals[int(len(totals) * 0.9)],
        "month_end": month_end,
        "history_days": len(history),
    }


def days_since_last_commit():
    """Days since the last commit of the checked-out branch, or None outside a git checkout."""
    try:
        last = subprocess.run(
            ["git", "log", "-1", "--format=%cI"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return (datetime.now(timezone.utc) - datetime.fromisoformat(last)).days


def tip_attr(text, level=None):
    """data-tip attribute for the page tooltip; new lines become line breaks."""
    level_attr = f' data-level="{level}"' if level else ""
    return f' data-tip="{html.escape(text).replace(chr(10), "&#10;")}"{level_attr}'


def limit_row(name, used_share, value, status_share, status_text, tip, projected_share=None, busy_share=None):
    """One free-tier limit: a bar with the share used, an optional projected range, and a status pill."""
    def pct(share):
        return f"{min(max(share, 0), 1) * 100:.1f}%"

    level = "ok" if status_share < 0.7 else "warn" if status_share < 0.9 else "bad"
    projection = ""
    if projected_share is not None:
        projection = (
            f'<i class="range" style="left:{pct(used_share)};width:calc({pct(busy_share)} - {pct(used_share)})"></i>'
            f'<i class="mark" style="left:{pct(projected_share)}"></i>'
        )
    return (
        f'<div class="limit"><div class="limit-name">{name}</div>'
        f'<div class="bullet"{tip_attr(tip, None if level == "ok" else level)}>'
        f'<i class="used" style="width:{pct(used_share)}"></i>{projection}</div>'
        f'<span class="pill {level}">{status_text}</span><div class="limit-value">{value}</div></div>'
    )


def limits_html(forecast, storage_gib, next_expiration, inactive_days):
    """The free-tier limits this project could run into, one row each."""
    rows = [
        limit_row(
            "Queries this month",
            forecast["so_far"] / FREE_QUERY_GIB_PER_MONTH,
            f"{forecast['so_far']:,.1f} GiB so far, ~{forecast['p50']:,.0f} by {forecast['month_end']:%b %d} "
            f"(busy month {forecast['p90']:,.0f}) of 1 TiB free",
            forecast["p90"] / FREE_QUERY_GIB_PER_MONTH,
            f"{forecast['p50'] / FREE_QUERY_GIB_PER_MONTH:.0%} projected",
            f"So far: {forecast['so_far']:,.1f} GiB ({forecast['so_far'] / FREE_QUERY_GIB_PER_MONTH:.1%})\n"
            f"Median month: {forecast['p50']:,.0f} GiB ({forecast['p50'] / FREE_QUERY_GIB_PER_MONTH:.0%})\n"
            f"Busy month: {forecast['p90']:,.0f} GiB ({forecast['p90'] / FREE_QUERY_GIB_PER_MONTH:.0%})\n"
            f"Free tier: {FREE_QUERY_GIB_PER_MONTH:,} GiB by {forecast['month_end']:%b %d}",
            forecast["p50"] / FREE_QUERY_GIB_PER_MONTH,
            forecast["p90"] / FREE_QUERY_GIB_PER_MONTH,
        ),
        limit_row(
            "Storage",
            storage_gib / FREE_STORAGE_GIB,
            f"{storage_gib * 1024:,.1f} MiB of 10 GiB free",
            storage_gib / FREE_STORAGE_GIB,
            f"{storage_gib / FREE_STORAGE_GIB:.2%}",
            f"{storage_gib * 1024:,.1f} MiB stored in tables ({storage_gib / FREE_STORAGE_GIB:.2%} of {FREE_STORAGE_GIB} GiB)",
        ),
    ]
    if next_expiration:
        days_left = (next_expiration["expires_at"] - datetime.now(timezone.utc)).days
        used = (SANDBOX_EXPIRATION_DAYS - days_left) / SANDBOX_EXPIRATION_DAYS
        rows.append(
            limit_row(
                "Table expiration",
                used,
                f"prod and raw are deleted {SANDBOX_EXPIRATION_DAYS} days after their last build; next: "
                f'<span class="mono">{html.escape(next_expiration["dataset_id"])}.'
                f'{html.escape(next_expiration["table_id"])}</span> on {next_expiration["expires_at"]:%b %d}',
                used,
                f"{days_left} days left",
                f"{next_expiration['dataset_id']}.{next_expiration['table_id']} is deleted "
                f"{next_expiration['expires_at']:%b %d, %H:%M} UTC\nunless a build recreates it first",
            )
        )
    if inactive_days is not None:
        used = inactive_days / GITHUB_INACTIVE_DAYS
        rows.append(
            limit_row(
                "Scheduled runs",
                used,
                f"GitHub turns them off after {GITHUB_INACTIVE_DAYS} days without commits (the daily run doesn't count); "
                f"last commit {inactive_days} day{'s' if inactive_days != 1 else ''} ago",
                used,
                f"{GITHUB_INACTIVE_DAYS - inactive_days} days left",
                f"Last commit {inactive_days} day{'s' if inactive_days != 1 else ''} ago\n"
                f"Scheduled runs stop after {GITHUB_INACTIVE_DAYS} days without commits",
            )
        )
    return "".join(rows)


WORKLOAD_LABELS = {
    "dbt_prod": "dbt · prod",
    "dbt_ci": "dbt · ci",
    "dbt_dev": "dbt · dev",
    "looker_studio": "Looker Studio",
    "ad_hoc": "ad hoc queries",
    "bq_load": "loads",
}


def month_split(month_usage):
    """How this month's GiB billed split across workloads: one stacked bar, a legend and the takeaway."""
    totals = {w: 0.0 for w in WORKLOAD_COLORS}
    for u in month_usage:
        totals[u["workload"]] = totals.get(u["workload"], 0) + u["gib_billed"]
    total = sum(totals.values())
    shares = [(w, g, g / total) for w, g in totals.items() if g > 0] if total else []

    stack = "".join(
        f'<i style="width:{share:.2%};background:{WORKLOAD_COLORS[w]}"'
        f'{tip_attr(f"{WORKLOAD_LABELS[w]}: {g:,.1f} GiB · {share:.0%} of the month")}></i>'
        for w, g, share in shares
    )
    legend = "".join(
        f'<div class="split-row"><span class="swatch" style="background:{WORKLOAD_COLORS[w]}"></span>'
        f'<span>{WORKLOAD_LABELS[w]}</span><span class="num">{g:,.1f} GiB</span><span class="num">{share:.0%}</span></div>'
        for w, g, share in sorted(shares, key=lambda item: -item[1])
    )
    development = (totals["dbt_ci"] + totals["dbt_dev"]) / total if total else 0
    return {
        "split_stack": stack,
        "split_legend": legend,
        "development_share": f"{development:.0%}",
    }


def table_html(headers, rows, numeric=(), blocks=False):
    """A plain table; columns listed in numeric align right.

    With blocks, narrow screens show each row as a block: the first column on top, the rest on one
    line with their header as a label.
    """
    def cell(tag, i, value):
        cls = ' class="num"' if i in numeric else ""
        label = f' data-label="{html.escape(headers[i])}"' if blocks and tag == "td" and i > 0 else ""
        return f"<{tag}{cls}{label}>{value}</{tag}>"

    head = "".join(cell("th", i, html.escape(h)) for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(cell("td", i, c) for i, c in enumerate(row)) + "</tr>" for row in rows)
    cls = ' class="blocks"' if blocks else ""
    return f"<table{cls}><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def render(data, settings):
    status = data["status"][0] if data["status"] else None
    today = datetime.now(timezone.utc).date()

    # month to date through yesterday, the last complete day in the usage model
    month_usage = [u for u in data["usage"] if u["usage_date"].replace(day=1) == today.replace(day=1)]
    month_gib = sum(u["gib_billed"] for u in month_usage)
    forecast = quota_forecast(data["usage"], today)
    storage_gib = sum(t["size_bytes"] for t in data["storage"]) / 1024**3
    # dev and ci hold copies of the prod tables: list prod and raw, total the copies apart
    copies_mib = sum(t["size_bytes"] for t in data["storage"] if t["environment"] in ("dev", "ci")) / 1024**2

    slow_rows = [
        (
            f"{b['started_at']:%b %d %H:%M}",
            f'<span class="mono">{html.escape(b["model_name"])}</span>',
            f"{b['slot_ms'] / 1000:,.1f}",
            f"{b['median_previous_slot_ms'] / 1000:,.1f}",
            f'<span class="pill warn">{b["slot_ms_vs_median"]:.1f} ×</span>',
        )
        for b in reversed(data["builds"])
        if b["is_slower_than_usual"]
    ][:5]
    storage_rows = [
        (
            f'<span class="mono">{html.escape(t["dataset_id"])}.{html.escape(t["table_id"])}</span>',
            f"{t['row_count']:,}",
            f"{t['size_bytes'] / 1024**2:,.2f}",
        )
        for t in data["storage"]
        if t["environment"] in ("prod", "raw")
    ][:5]

    runs = list(reversed(data["workflow_runs"]))
    values = {
        "generated_at": f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC",
        "models_url": MODELS_URL,
        "qa_models_url": QA_MODELS_URL,
        "qa_min_records": QA_MIN_RECORDS,
        "plotly_version": plotly.offline.get_plotlyjs_version(),
        "last_run_json": json.dumps(
            {
                "endedAt": status["last_run_ended_at"].isoformat() if status else None,
                "maxHours": settings["prod_run_max_hours"],
            }
        ),
        "last_run_started": f"{status['last_run_started_at']:%b %d, %H:%M} UTC" if status else "no prod run found",
        "last_run_duration": status["last_run_duration_seconds"] if status else "–",
        **last_results_tile(runs),
        "runs_strip": runs_strip(runs),
        "runs_takeaway": runs_takeaway(runs),
        "not_passing": not_passing_html(data["not_passing"], runs),
        **qa_section(data["qa_checks"], data["qa_monthly"], data["qa_latest"], status),
        "month_gib": f"{month_gib:,.1f}",
        "month_pct": f"{month_gib / FREE_QUERY_GIB_PER_MONTH:.1%}",
        "month_bar": f"{min(month_gib / FREE_QUERY_GIB_PER_MONTH, 1) * 100:.1f}",
        "storage_mib": f"{storage_gib * 1024:,.1f}",
        "quota_tip": tip_attr(
            f"{month_gib:,.1f} GiB of {FREE_QUERY_GIB_PER_MONTH:,} GiB billed so far\n"
            f"Projected {forecast['p50']:,.0f} GiB by {forecast['month_end']:%b %d} (busy month {forecast['p90']:,.0f})"
        ),
        "storage_tip": tip_attr(f"{storage_gib * 1024:,.1f} MiB of {FREE_STORAGE_GIB} GiB"),
        "storage_bar": f"{max(min(storage_gib / FREE_STORAGE_GIB, 1) * 100, 0.5):.2f}",
        "storage_checked": f"{data['storage'][0]['checked_at']:%b %d, %H:%M} UTC" if data["storage"] else "–",
        "copies_mib": f"{copies_mib:,.1f}",
        "slowdown_ratio": settings["slowdown_ratio"],
        "compute_table": compute_table(data["builds"], settings["slowdown_ratio"]),
        **month_split(month_usage),
        "runs_chart": runs_chart(data["runs"]),
        "usage_chart": usage_chart(data["usage"]),
        "limits": limits_html(
            forecast,
            storage_gib,
            data["next_expiration"][0] if data["next_expiration"] else None,
            days_since_last_commit(),
        ),
        "forecast_p50": f"{forecast['p50'] / FREE_QUERY_GIB_PER_MONTH:.0%}",
        "forecast_p90": f"{forecast['p90'] / FREE_QUERY_GIB_PER_MONTH:.0%}",
        "forecast_month_end": f"{forecast['month_end']:%b %d}",
        "forecast_window": forecast["history_days"],
        "slow_table": table_html(["UTC", "Model", "Slot-s", "Median", "Ratio"], slow_rows, numeric=(2, 3, 4), blocks=True)
        if slow_rows
        else "<p class='hint'>No prod build used much more compute than usual.</p>",
        "storage_table": table_html(["Table", "Rows", "MiB"], storage_rows, numeric=(1, 2)),
    }
    return Template(TEMPLATE.read_text()).substitute(values)


def main():
    parser = argparse.ArgumentParser(description="Build the pipeline health page.")
    # like the dbt profiles, the project comes from GCP_PROJECT_ID: the repo never hard-codes it
    parser.add_argument("--project", default=os.environ.get("GCP_PROJECT_ID"), help="GCP project (default: $GCP_PROJECT_ID)")
    parser.add_argument("--dataset", default="monitoring", help="dataset with the monitoring models")
    parser.add_argument("--qa-dataset", default="qa", help="dataset with the qa models")
    parser.add_argument("--output", default=str(ROOT / "dashboards" / "build" / "index.html"))
    args = parser.parse_args()
    if not args.project:
        parser.error("set GCP_PROJECT_ID or pass --project")

    client = bigquery.Client(project=args.project)
    page = render(fetch(client, args.project, args.dataset, args.qa_dataset), dbt_vars())

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page)
    print(f"Wrote {output} ({len(page) / 1024:,.0f} KiB)")


if __name__ == "__main__":
    main()
