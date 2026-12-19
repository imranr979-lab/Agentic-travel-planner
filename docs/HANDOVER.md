# Customer handover checklist (for a forward-deployed engagement)

**Discovery and scoping** - users and decisions the agent supports; data classes and where they live; success metric agreed up front (for example plan acceptance rate, minutes saved); what the agent must never do; compliance regime; owners on the customer side.
**Security review pack** - architecture diagram, data-flow diagram, `docs/THREAT_MODEL.md`, list of sub-processors (LLM, search, weather APIs), secrets inventory and rotation, retention (checkpoints, eval traces), SBOM and latest scan results, pen-test status (none yet), compliance mapping (this project is not SOC 2/HIPAA/FedRAMP certified; it holds no PHI or card data).
**Acceptance** - offline eval gate green, online canary green for 7 days, load test within SLO, alerts tested by firing one, restore test of the database.
**Run** - `docs/RUNBOOK.md`, `docs/SLO.md`, dashboards and alert routes, on-call owner, escalation, deploy and rollback commands, cost dashboard and budget alert.
**Handover** - 60-minute walkthrough, recorded; a "break glass" procedure; a 30-day support window with named contact; a backlog of known gaps.
