# Evaluation harness

`uv run aol eval --tag baseline` runs every query in `queries.yaml` with `human_in_loop=false`, then scores:

| Metric | Source |
| --- | --- |
| Angle recall | planner sub-agents vs `ideal_angles` (LLM-matched) |
| Citation validity | every facts-section sentence cites ≥ 1 existing fact |
| Removal rate | `report_sentences.verdict = 'removed'` share |
| Brief check pass | `reports.brief_check.goal_served` |
| Fetch success, unique domains | `page_snapshots` per job |
| Cost, duration | `job_usage` view, job timestamps |

Results go to `evals/results/<tag>.json` and print as a diff against the previous tag.
TODO(day 7): runner.py and scorers.py.
