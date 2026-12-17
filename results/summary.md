# Code-Mode MCP Benchmark Summary

Generated deterministically from `results/raw.jsonl` (`uv run python -m bench.report`). Do not edit numbers by hand.

- **Models:** `gemini-2.5-flash`
- **Tasks covered:** 20 of 20 (40 total runs)
- **gemini-2.5-flash:** 40 runs (Code Mode, Conventional)

## Overall Summary

| Metric | Conventional | Code Mode | Delta % (Code vs Conv) |
| :--- | ---: | ---: | ---: |
| Task Pass Rate | 12/20 (60.0%) | 19/20 (95.0%) | +58.3% |
| Median Input Tokens | 30,344 | 8,604 | -71.6% |
| Total Input Tokens | 858,608 | 370,590 | -56.8% |
| Median Output Tokens | 411 | 1,094 | +166.3% |
| Total Output Tokens | 13,452 | 27,360 | +103.4% |
| Total Estimated Cost ($) | 0.2912 | 0.1796 | -38.3% |
| Avg LLM Round-Trips | 3.70 | 7.75 | +109.5% |
| Max LLM Round-Trips | 13 | 25 | +92.3% |
| Avg MCP Tool Calls | 9.80 | 13.25 | +35.2% |
| Median End-to-End Latency (s) | 7.86 | 11.64 | +48.1% |

## Breakdown by Task Tier

| Tier | Tasks | Conv Pass | Code Pass | Conv Median Total Tokens | Code Median Total Tokens | Token Delta % | Conv Median Latency (s) | Code Median Latency (s) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| filter_agg | 5 | 1/5 | 5/5 | 24,384 | 9,314 | -61.8% | 4.49 | 12.96 |
| chained_crud | 5 | 5/5 | 5/5 | 27,976 | 4,806 | -82.8% | 5.84 | 6.59 |
| batch_fanout | 5 | 4/5 | 5/5 | 53,396 | 13,911 | -73.9% | 8.41 | 11.32 |
| cross_domain_error | 5 | 2/5 | 4/5 | 40,621 | 35,152 | -13.5% | 9.09 | 20.33 |

## Failure Taxonomy

| Failure Category | Conventional | Code Mode | Total |
| :--- | ---: | ---: | ---: |
| max_turns | 0 | 1 | 1 |
| wrong_answer | 8 | 0 | 8 |
| sandbox_error | 0 | 0 | 0 |
| schema_error | 0 | 0 | 0 |
| **Total Failed** | **8** | **1** | **9** |

## Failed Runs

| Task | Tier | Mode | Failure Reason | Verification Detail |
| :--- | :--- | :--- | :--- | :--- |
| T01_stale_deal_filter | filter_agg | Conventional | wrong_answer | Mismatch for count: expected 31, got 13 |
| T02_owner_revenue_ranking | filter_agg | Conventional | wrong_answer | Expected top-3 ranking [{'owner': 'Priya Shah', 'revenue_usd': 260000}, {'owner': 'Marcus Reed', 'revenue_usd': 211000}, {'owner': 'Aisha Khan', 'revenue_usd': 191000}], got [{'owner': 'Priya Shah', 'revenue_usd': 323000}, {'owner': 'Ais... |
| T04_overdue_invoice_totals | filter_agg | Conventional | wrong_answer | Mismatch for total_overdue_usd: expected 163000, got 164000 |
| T05_issue_label_distribution | filter_agg | Conventional | wrong_answer | Expected label_counts {'auth': 13, 'backend': 7, 'billing': 10, 'bug': 16, 'customer-reported': 8, 'data': 9, 'enhancement': 9, 'frontend': 11, 'performance': 9, 'security': 12, 'ui': 13}, got {'auth': 14, 'backend': 10, 'billing': 11, '... |
| T11_overage_workspace_fanout | batch_fanout | Conventional | wrong_answer | Expected exactly 1 overage_warning audit log for WS-011 with exact details, found 0 |
| T16_enterprise_overdue_risk_join | cross_domain_error | Conventional | wrong_answer | Expected [{'workspace_id': 'WS-001', 'name': 'Acme Robotics', 'overdue_usd': 18000, 'qualified_leads': 1, 'high_priority_open_issues': 2}, {'workspace_id': 'WS-003', 'name': 'Globex Finance', 'overdue_usd': 25000, 'qualified_leads': 4, '... |
| T17_escalation_join_fanout | cross_domain_error | Conventional | wrong_answer | Expected pairs/count [['LD-001', 'ISS-001'], ['LD-001', 'ISS-054'], ['LD-002', 'ISS-002'], ['LD-002', 'ISS-013'], ['LD-003', 'ISS-003'], ['LD-007', 'ISS-008'], ['LD-009', 'ISS-006'], ['LD-009', 'ISS-014'], ['LD-015', 'ISS-018'], ['LD-028... |
| T17_escalation_join_fanout | cross_domain_error | Code Mode | max_turns | final_answer is empty |
| T18_executive_workspace_summary | cross_domain_error | Conventional | wrong_answer | Expected [{'workspace_id': 'WS-003', 'name': 'Globex Finance', 'open_deal_value_usd': 674500, 'overdue_invoice_usd': 25000, 'open_issue_count': 7}, {'workspace_id': 'WS-008', 'name': 'Pied Piper', 'open_deal_value_usd': 474500, 'overdue_... |

## Visual Comparison

Median end-to-end latency (seconds) by mode:

```mermaid
xychart-beta
    title "Median End-to-End Latency (s)"
    x-axis ["Conventional", "Code Mode"]
    y-axis "Seconds" 0 --> 12.80
    bar [7.86, 11.64]
```

Median total tokens by mode:

```mermaid
xychart-beta
    title "Median Total Tokens"
    x-axis ["Conventional", "Code Mode"]
    y-axis "Tokens" 0 --> 33960.30
    bar [30873.00, 9561.00]
```
