# Planner worked example (reference, not a prompt)


**Input**
```json
{
  "request": "Research Apex Logistics, we want to pitch them",
  "context": {
    "team": "hytGenX sales",
    "offer": "AI services: automation, computer vision, chatbots",
    "memory": [{"topic": "Apex Logistics company profile", "age_days": 150}],
    "entity_matches": ["apexlogistics.pk (Lahore)", "apex-log.ae (Dubai)", "apexlogistics.com (US)"]
  },
  "depth": "standard",
  "today": "2026-12-07"
}
```

**Output (abridged)**
```json
{
  "brief": {
    "goal": "Prepare a first sales pitch of hytGenX AI services to Apex Logistics",
    "subject": "Apex Logistics (apexlogistics.pk), Lahore, Pakistan",
    "scope": {"time_range": "2025-12 to 2026-12", "regions": ["Pakistan"], "audience": "hytGenX sales"},
    "required_findings": [
      "What Apex does and at what scale",
      "Recent events that give a timely reason to reach out",
      "Where they are investing or growing",
      "Their current systems and level of digitisation",
      "Who makes technology or operations decisions"
    ]
  },
  "subagents": [
    {
      "id": "recent_events",
      "title": "Recent news and expansion",
      "objective": "Find events involving Apex Logistics (apexlogistics.pk) reported between 2025-12 and 2026-12: expansions, contracts, partnerships, leadership changes, problems.",
      "serves": ["Recent events that give a timely reason to reach out", "Where they are investing or growing"],
      "key_questions": [
        "What new facilities, routes or regions has Apex Logistics announced since 2025-12?",
        "Which client contracts or partnerships have been reported?",
        "Have there been leadership changes or reported operational problems?"
      ],
      "done_when": "Two or more dated events from independent credible sources, or confirmation that none were reported in the period.",
      "search_hints": {
        "queries": ["\"Apex Logistics\" Pakistan warehouse", "\"Apex Logistics\" contract 2026", "apexlogistics.pk news"],
        "preferred_sources": ["company site and press releases", "Dawn, Business Recorder, The Express Tribune", "trade publications"]
      },
      "constraints": ["Only the Lahore-based company", "Events dated 2025-12 or later"],
      "freshness_days": 7,
      "budget_share": 0.25,
      "reuse_memory": false
    }
  ],
  "synthesis_questions": [
    "Which operational problems is Apex most likely facing that hytGenX could solve?",
    "Which offer should the pitch lead with, and what is the opening hook?"
  ],
  "questions_for_user": [
    {"question": "Which Apex Logistics?", "why": "Three companies share the name",
     "options": ["apexlogistics.pk (Lahore)", "apex-log.ae (Dubai)", "apexlogistics.com (US)"],
     "default": "apexlogistics.pk (Lahore)"}
  ],
  "assumptions": [
    "Assumed the Lahore-based Apex Logistics (apexlogistics.pk)",
    "Assumed a first-contact pitch for general AI services, not a specific product",
    "Company profile from memory is 150 days old and reused"
  ],
  "planning_notes": "Company profile reused from memory (within 180-day window). Pain points moved to synthesis questions because they are judgements, not findings. Funding merged into recent_events: private company, little public data expected."
}
```

---

