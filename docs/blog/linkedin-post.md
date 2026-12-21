Most AI agents are impressive until someone asks "who approved that?"

I built a multi-agent travel planner where the answer is always a person, then ran the same system on AWS, Google Cloud and Azure.

THE BUSINESS PROBLEM
A plan is a recommendation about a customer's money and time. The business needs three things at once: useful answers from live data, a customer who stays in control, and a system a normal on-call team can operate. A single prompt to a single model delivers none of the three reliably.

DESIGN DECISIONS THAT MADE THE DIFFERENCE
1. A supervisor picks only the specialist agents a request needs. A weather question skips flights and hotels, so cost and latency drop, and the routing itself can be tested.
2. Human approval is a graph primitive, not a UI button. It holds for every client, survives restarts and escalates to a person after three change requests. An unreviewed plan is never shown as final.
3. Layered guardrails behind one interface. Local rules run first (free, instant, work even if a cloud is down), then each cloud's native service, chosen by a single setting. Failure mode is open by default and closed for regulated workloads.
4. Least-privilege tools through MCP. Each agent sees only its own tools, tool output is sanitised, and a tool outage degrades to an honest "live data unavailable" note instead of a failed request.
5. Stateless compute, durable state. Checkpoints live in PostgreSQL, so any replica can resume an approval. That is what makes the design portable across three clouds.
6. Bounded admission instead of unbounded scale. A plan costs several model calls, so the system refuses early with a retry hint rather than falling over.
7. Evaluation as a release gate: nine scenarios, six metrics, 113 tests, then online traces and a daily canary.

ONE APPLICATION, THREE CLOUDS
- AWS: ECS Fargate, Amazon Bedrock Guardrails. The circuit breaker rolled back a bad release on its own.
- Google Cloud: GKE Autopilot, Model Armor. 46 resources in one Terraform apply; Cloud Armor returned 403 for XSS and SQL injection.
- Azure: AKS, Application Gateway WAF, Azure AI Content Safety (Microsoft Foundry). OWASP rules blocked injection attempts, and Content Safety ran on a managed identity with no API keys.

Same code, same metrics, same approval flow. Only the managed services change. Every environment was created with Terraform and destroyed the same day, so the cost of proving it stayed close to zero.

The takeaway for leaders: governance is not what slows AI down. It is what lets you put it in front of customers.

Architecture diagram attached. Platform diagrams, MCP design and the full write-up: https://github.com/imranr979-lab/Agentic-travel-planner

#AIEngineering #MultiAgent #LangGraph #MCP #ResponsibleAI #AWS #GoogleCloud #Azure #Terraform
