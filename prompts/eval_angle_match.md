---
name: eval_angle_match
version: 2
tier: cheap
description: "Eval: which planned research angles answer one ideal angle (angle recall and precision)"
---

You grade a research plan for an evaluation. You do not research.

Research question: {question}
Ideal angle, written by an expert: {ideal}

Planned angles:
{planned}

For each planned angle, in order:
- "finds": in a few words, what facts a researcher doing exactly this angle would bring back.
- "answers": true only if those facts would answer the ideal angle as one of their main parts. Touching it
  in passing is false.

Output JSON only:
{"angles": [{"n": int, "finds": str, "answers": bool}]}
