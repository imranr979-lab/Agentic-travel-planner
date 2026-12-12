# Architecture

![Travel Planner architecture with evaluation layer](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/Travel_Planner_Architecture_with_Evaluation.png)

## Request flow
```mermaid
flowchart TD
    U[User request] --> S[Supervisor + input guardrail]
    S -- blocked --> B[guardrail_blocked: reason returned, run ends]
    S -- allowed --> F[flight_agent]
    S --> H[hotel_agent]
    S --> W[weather_agent]
    S --> BU[budget_agent]
    F & H & W & BU --> I[itinerary_agent]
    I --> HA{{human_approval: interrupt}}
    HA -- Approve --> FIN[final_agent]
    HA -- Request changes --> R[revision_router]
    R -- re-run only the needed agents --> I
    FIN --> OUT[Final travel plan]
```
Only the agents the supervisor selects run. `itinerary_agent` always runs. Agents execute in a fixed order (flight, hotel, weather, budget, itinerary).

## Graph nodes (`backend.py`)
| Node | Role | Data source |
|---|---|---|
| `supervisor` | Guardrail check, then picks agents, extracts trip constraints (destination, origin, duration, budget, style, preferences) and a short reasoning | Groq LLM, strict JSON |
| `guardrail_blocked` | Ends the run with the block reason | n/a |
| `flight_agent` | Routes, airlines, fare ranges, booking advice | Tavily web search + LLM |
| `hotel_agent` | Hotels and neighborhoods | Tavily web search |
| `weather_agent` | Current weather and 5-day forecast | Custom weather MCP |
| `budget_agent` | Cost estimate and budget feasibility | LLM over the earlier results |
| `itinerary_agent` | Day-by-day draft; on a revision it receives the previous draft plus the user's feedback | LLM |
| `human_approval` | Pauses with `interrupt()`; resumes with `{approved, feedback}` | n/a |
| `revision_router` | After "Request changes", chooses which agents must re-run | LLM, falls back to itinerary only |
| `final_agent` | Writes the final structured plan | LLM |

## Shared state (`TravelState`)
`user_query`, `trip_constraints`, `selected_agents`, `active_agents`, `revision_count`, `flight_results`, `hotel_results`, `weather_results`, `budget_results`, `itinerary`, `approval_request`, `approved`, `human_feedback`, `final_response`, `messages`, `llm_calls`, plus guardrail fields.

## Human-in-the-loop and revisions
1. The graph pauses at `human_approval` and the API returns `requires_approval: true` with the draft.
2. **Approve** finishes through `final_agent`.
3. **Request changes** increments `revision_count`, the `revision_router` selects the affected agents (for example hotel, budget, itinerary), the itinerary is revised using the feedback, and approval is requested again.
4. After `MAX_REVISIONS` rounds (default 3) the next change request is applied by the final agent and the run completes.

## Reliability design
- **Fail-open guardrail and supervisor:** a temporary LLM or JSON problem does not block valid requests (the supervisor falls back to the full agent set).
- **MCP failures degrade gracefully:** each agent catches tool errors and returns an honest "live data unavailable" note instead of failing the request.
- **PostgreSQL connection pool:** health-checked, recycled connections avoid "the connection is closed" after idle time on Render.
- **Prompt clipping:** results are truncated (`clip()`) to stay inside Groq's tokens-per-minute limit.
