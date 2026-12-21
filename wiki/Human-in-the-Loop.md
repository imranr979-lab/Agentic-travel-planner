# Human-in-the-Loop

A plan is a recommendation about a customer's money and time, so a person decides before it becomes final.

## How it works
1. The itinerary agent produces a draft.
2. The graph pauses at `human_approval` using LangGraph `interrupt()`. State is saved to the PostgreSQL checkpoint store.
3. The API returns `requires_approval: true` with the draft. The UI shows **Approve** and **Request changes**.
4. **Approve** resumes the graph into `final_agent`, which writes the structured final plan.
5. **Request changes** increments `revision_count`; `revision_router` selects only the agents affected by the feedback (for example hotel, budget and itinerary); the itinerary is revised using the previous draft plus the feedback; approval is requested again.
6. After `MAX_REVISIONS` rounds (default 3), `REVISION_LIMIT_POLICY` decides:
   - `escalate` (default): the run ends with the latest draft marked **not approved** and `escalated: true`, ready for a human specialist.
   - `finalize`: the final agent applies the last feedback.

## Design properties
| Property | Result |
|---|---|
| Control holds for every client | The gate is in the graph, not the UI |
| Survives restarts and scaling | Pending approvals live in PostgreSQL; any replica can resume |
| No silent shipping | Unapproved plans are never presented as final |
| Measurable | `travel_revisions`, `travel_escalations_total`, approve versus change-request rate, abandoned drafts |
| Tested | Three evaluation cases: revise then approve, two revisions, no premature finish |

## Related
[Design Decisions](Design-Decisions) (D6, D7) · [Evaluation](Evaluation) · [Architecture](Architecture)
