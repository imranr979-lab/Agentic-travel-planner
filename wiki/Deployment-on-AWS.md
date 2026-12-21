# Deployment on AWS (ECS Fargate)

![AWS platform view](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/platform_aws.png)

> **Sandbox run (December 2026, destroyed the same day).** The platform (VPC, ECR, RDS, Secrets Manager, KMS, ECS Fargate, ALB, OIDC role, alarms) was applied to a sandbox account and shown healthy; the ECS circuit breaker rolled back a crashing image automatically; Amazon Bedrock Guardrails evaluated live requests; the console confirmed nothing was left running. See [Cloud Comparison](Cloud-Comparison).

Files: `infra/terraform/aws/{main,security,observability}.tf`. Use a **sandbox account**, run `terraform destroy` the same day.

## What you get
| Area | Resources |
|---|---|
| Run | ECS Fargate service (app + OTel collector sidecar), ALB (idle timeout 180 s, TLS 1.3 policy, HTTP to HTTPS redirect when a certificate is set), RDS PostgreSQL 16 (Multi-AZ in production) |
| Scale | Target tracking on CPU and `ALBRequestCountPerTarget`, min 2 / max 6 tasks (production), graceful shutdown (`stopTimeout` 35 s, deregistration delay 120 s) |
| Secure | KMS customer-managed key for secrets, RDS, ECR and logs; WAF (managed rules + per-IP rate limit); Secrets Manager injection; `/metrics` blocked at the ALB; GitHub OIDC deploy role (no stored keys) |
| Observe | X-Ray traces, Amazon Managed Prometheus with the same alert rules file, CloudWatch dashboard, log-based metrics and alarms, RDS/ECS/ALB alarms, SNS email, optional Managed Grafana |

`sandbox = true` (default) keeps cost low: no NAT, no WAF, no KMS key, no autoscaling, one hand-scaled task. `sandbox = false` turns the production settings on.

## 1. Prerequisites (PowerShell)
```powershell
aws sts get-caller-identity          # confirm you are in the SANDBOX account
terraform -version                   # >= 1.6
docker version
```

## 2. Provision
```powershell
cd infra\terraform\aws
Copy-Item terraform.tfvars.example terraform.tfvars   # then edit: region, github_repo, alarm_email (file is git-ignored)
terraform init
terraform plan -out tf.plan          # tf.plan and terraform.tfstate must stay out of git
terraform apply tf.plan
terraform output
```
Confirm the SNS subscription email AWS sends you.

## 3. Secrets (never paste keys into chat or commit them)
```powershell
function Set-AwsSecret($name) {
  $s = Read-Host "Value for $name" -AsSecureString
  $p = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s))
  aws secretsmanager put-secret-value --secret-id "travel-planner/$name" --secret-string $p | Out-Null
}
"GROQ_API_KEY","TAVILY_API_KEY","OPENWEATHER_API_KEY" | ForEach-Object { Set-AwsSecret $_ }
# METRICS_TOKEN: generate a random 64-character value
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); $t = -join ($b | % { $_.ToString('x2') })
aws secretsmanager put-secret-value --secret-id travel-planner/METRICS_TOKEN --secret-string $t | Out-Null; Remove-Variable t
```
DATABASE_URL is written by Terraform. Secrets shorter than the app expects (placeholder values) make provider calls fail with 401.

## 4. Build, push, deploy
```powershell
$region = "us-east-2"; $repo = terraform output -raw ecr_url
aws ecr get-login-password --region $region | docker login --username AWS --password-stdin $repo.Split("/")[0]
$tag = "v1"                                  # tags are immutable: use a new tag for every build
docker build -t "${repo}:$tag" ..\..\..
docker push "${repo}:$tag"
# point Terraform at the image, then scale the service up (sandbox keeps desired_count = 0 until you do this)
terraform apply -var "image=${repo}:$tag" -auto-approve
aws ecs update-service --cluster travel-planner --service travel-planner --desired-count 1 --region $region
aws ecs wait services-stable --cluster travel-planner --services travel-planner --region $region
```
If Terraform shows `task_definition` as ignored, register a new revision with the image instead (the GitHub workflow `deploy-aws.yml` does this).

## 5. Verify
```powershell
$url = terraform output -raw app_url
curl.exe -s "$url/health"            # liveness
curl.exe -s "$url/ready"             # config + database; names-only problems
curl.exe -s -o NUL -w "%{http_code}`n" "$url/metrics"   # expect 403 at the ALB
```

## 6. Observability
```powershell
terraform output dashboard_url       # CloudWatch dashboard: ALB, ECS, RDS, guardrail counters, audit log table
terraform output xray_traces_url     # traces from the collector sidecar
# metrics in Amazon Managed Prometheus (SigV4-signed query)
pip install awscurl
$q = terraform output -raw amp_query_endpoint
awscurl --service aps --region $region "${q}api/v1/query?query=sum(travel_requests_total)"
# logs: JSON lines with request_id and trace_id
aws logs tail /ecs/travel-planner --follow --region $region
aws logs start-live-tail --log-group-identifiers (aws logs describe-log-groups --log-group-name-prefix /ecs/travel-planner --query "logGroups[0].arn" --output text) --region $region
# fire a test alarm without breaking anything
aws cloudwatch set-alarm-state --alarm-name travel-planner-tool-denied --state-value ALARM --state-reason "test" --region $region
```
Optional Managed Grafana: `terraform apply -var enable_grafana=true` (needs IAM Identity Center; billed per user).

## 7. Production switches
`sandbox=false`, `certificate_arn=<ACM arn>` (enables HTTPS and the redirect), `auth_mode=apikey|oidc`, review `min_tasks`, `max_tasks`, `requests_per_target`, `waf_rate_limit`.

## 8. Tear down (same day)
```powershell
terraform destroy
# verify nothing is left (each should print nothing)
aws ecs list-clusters --region $region; aws rds describe-db-instances --region $region --query "DBInstances[].DBInstanceIdentifier"
aws elbv2 describe-load-balancers --region $region --query "LoadBalancers[].LoadBalancerName"
aws secretsmanager list-secrets --region $region --query "SecretList[].Name"; aws ec2 describe-nat-gateways --region $region --filter Name=state,Values=available
aws kms list-aliases --region $region --query "Aliases[?starts_with(AliasName,'alias/travel')]"   # KMS keys are scheduled for deletion (7 days in sandbox)
```
