# Metric definitions

| Metric | Definition | Grain |
|---|---|---|
| **North Star: policies bound** | Count of `policy_bound` events | Week |
| Weekly active accounts | Accounts with at least one `quote_request_submitted` in the week | Week |
| Quote submit rate | Quotes submitted / quote forms started | Week, segment |
| Carrier response rate | Carrier quotes returned / carriers requested | Week, line of business |
| Bind rate | Quotes bound / quotes with at least one carrier response | Week, segment |
| Account retention (month N) | % of a monthly cohort of accounts that submitted a quote in month N after their first one | Cohort month |
| Client tracking loss | 1 - client `quote_submit_clicked` / server `quote_request_submitted` | Week |

**Bind rate maturity.** A policy can be bound up to 10 days after the quote is submitted (`bind_window_days` in `dbt_project.yml`), so the bind rate of recent quotes is understated until that window ends. `fct_quote_funnel.is_bind_window_closed` marks quotes whose outcome is final and `metric_north_star_weekly.is_bind_rate_mature` marks weeks whose bind rate is final; both are measured against the end of the data, not today's date.
