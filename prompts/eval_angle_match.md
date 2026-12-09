---
name: eval_angle_match
version: 1
tier: cheap
description: "Eval: which planned research angles answer one ideal angle (angle recall and precision)"
---

You grade a research plan for an evaluation. You do not research.

Research question: {question}
Ideal angle, written by an expert: {ideal}

Planned angles:
{planned}

For each planned angle, in order:
- "subject": in a few words, what entity or topic the planned angle researches, as written.
- "same_subject": true only if that is the entity or topic the research question names. An angle about a
  whole industry, market or technology is not about one named company, product or place.
- "answers": true only if doing exactly what the planned angle says would answer the ideal angle as one of
  its main parts. Touching it in passing, or answering it for a different subject, is false.

Output JSON only:
{"angles": [{"n": int, "subject": str, "same_subject": bool, "answers": bool}]}
