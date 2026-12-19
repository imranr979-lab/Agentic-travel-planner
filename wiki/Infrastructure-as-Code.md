# Infrastructure as code

| Path | What it does | Status |
|---|---|---|
| `render.yaml` | Render Blueprint: web service, PostgreSQL, daily canary cron, secrets as `sync: false` | Written, not applied |
| `infra/terraform/aws/` | VPC, ECR (immutable tags), ECS Fargate + ALB, RDS PostgreSQL, Secrets Manager, OTel sidecar, CloudWatch alarms + SNS, GitHub OIDC deploy role (no stored AWS keys), `/metrics` blocked on the public listener | Syntax-checked only; CI runs `terraform validate` |
| `.github/workflows/infra.yml` | `terraform validate`, `promtool check rules`, collector config validation, compose config check | Runs on pull requests |
| `.github/workflows/deploy-aws.yml` | Manual: eval gate, then OIDC login, build once, push immutable tag, roll the ECS service (circuit breaker rolls back) behind a `production` environment approval | Written, not run |

Nothing in `infra/` has been applied to a real account. Run `terraform plan` and read it before any apply.


## AWS design decisions
- **ECS Fargate** (no servers to patch) behind an ALB with HTTPS; the deployment circuit breaker rolls back failed releases.
- **RDS PostgreSQL** holds LangGraph checkpoints and eval traces so Fargate tasks stay stateless.
- **Secrets Manager**: Terraform creates the secret containers; values are set out-of-band so keys never enter state files or git.
- **OIDC deploy role** limited to this repo's `main` branch, scoped to one ECR repo and one ECS service. Compare with a broad managed policy.
- `/metrics` and `/api/metrics` are blocked on the public ALB listener; scrape inside the VPC.
- Terraform owns infrastructure; CI owns image rollouts (`ignore_changes = [task_definition]`).

## Known limits
Not applied anywhere. A single NAT gateway and `db.t4g.micro` are cost-saving defaults, not production sizing. Prometheus/Grafana are provided as a compose stack and config; for AWS use Amazon Managed Prometheus/Grafana or self-host them.
