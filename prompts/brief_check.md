---
name: brief_check
version: 1
tier: cheap
description: "Check that the finished report serves the confirmed goal"
---

You check whether a finished report does the job it was written for.

Answer:
1. goal_served: could the reader act on their goal using this report alone? (true/false)
2. findings_covered: for each required finding in the brief, is it addressed (covered / partly / missing)?
3. problems: up to 3 specific problems, most important first (e.g. "lead does not answer the goal",
   "recommendations not tied to any finding").

Do not judge style. Do not re-verify facts; that was done.

Brief: {brief_json}
Report:
{report_markdown}

Output JSON only:
{"goal_served": bool, "findings": [{"finding": str, "status": "covered|partly|missing"}], "problems": [str]}
