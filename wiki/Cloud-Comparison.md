# Cloud Comparison: AWS, Google Cloud and Azure

The same application, the same Terraform discipline and the same guardrail interface were deployed to three clouds. This page puts the designs side by side using facts from the sandbox runs. Each design is a sound fit; the right choice depends on where your organisation already operates.

![Cloud comparison](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/cloud_comparison.png)

## Platform design
| | AWS | Google Cloud | Microsoft Azure |
|---|---|---|---|
| Compute | Amazon ECS on Fargate | GKE Autopilot | Azure Kubernetes Service (2 x Standard_D2s_v6) |
| Operating model | Serverless containers, no cluster | Managed Kubernetes, no node management | Managed Kubernetes with Azure CNI |
| Ingress and WAF | ALB with AWS WAF | Global HTTPS load balancer with Cloud Armor | Application Gateway WAF_v2 with AGIC |
| Database | Amazon RDS PostgreSQL 16 | Cloud SQL PostgreSQL 16, private IP | PostgreSQL 16 checkpoint store in the cluster |
| AI guardrail | Amazon Bedrock Guardrails | Google Cloud Model Armor | Azure AI Content Safety (Microsoft Foundry) |
| Workload identity | ECS task role | Workload Identity | Microsoft Entra workload identity |
| CI identity | GitHub OIDC role | Workload Identity Federation | GitHub OIDC federated identity |
| Secrets | Secrets Manager with KMS | Kubernetes Secrets | Kubernetes Secrets |
| Metrics | Amazon Managed Prometheus, CloudWatch | Managed Prometheus, Cloud Monitoring | Azure Monitor managed Prometheus, Managed Grafana 12 |
| Traces | AWS X-Ray | Cloud Trace | Application Insights |
| Logs | CloudWatch Logs | Cloud Logging | Log Analytics |
| Release | ECS rolling deploy, circuit breaker | Kustomize overlay | Kustomize overlay |

## What was observed in each sandbox run
| | AWS | Google Cloud | Microsoft Azure |
|---|---|---|---|
| Health | Service healthy behind the ALB; `/health` 200 | Pods 2/2; `/health` and `/ready` | App pods scraped by Managed Prometheus (2 of 2 up) |
| Metrics endpoint | `/metrics` returned 403 at the ALB | Scraped by Managed Prometheus inside the cluster | Scraped by Managed Prometheus inside the cluster |
| Edge security | Public listener serves the app and blocks `/metrics` | 403 for XSS and SQLi at Cloud Armor | OWASP rules 941xxx (XSS) and 942xxx (SQLi) and anomaly rule 949110 logged as Blocked; IP allow-list rejected outside scanners |
| Guardrail | Bedrock Guardrails applied to live requests | Model Armor flagged a malicious URL | Content Safety called through managed identity; violent prompt blocked, normal plan passed |
| Release safety | Circuit breaker rolled back a crashing release automatically | n/a | n/a |
| Telemetry | CloudWatch logs and target-group health | Prometheus ingestion, dashboard, Cloud Trace, Cloud Logging, 3 alert policies | Grafana Explore on the Azure Monitor workspace; Application Insights about 1.47K requests at 40.9 ms average |
| Infrastructure applied | VPC, ECR, ECS, ALB, RDS, IAM, alarms | 46 Terraform resources | AKS, gateway, WAF, Content Safety, monitoring |
| Cost of the run | Destroyed the same day | Project deleted after the run | Destroyed the same day |
| Teardown | Verified in the console | Project deleted | Only the free NetworkWatcherRG remained |

## How to choose
| If your organisation... | Consider |
|---|---|
| wants no cluster to operate | AWS ECS on Fargate |
| standardises on Kubernetes and Google's managed observability | Google Cloud GKE Autopilot with Model Armor |
| runs on Microsoft Entra, Azure Monitor and Grafana | Azure AKS with Content Safety and Application Gateway WAF |
| needs customer-managed encryption keys for data stores and secrets | AWS design (KMS on secrets, RDS, ECR and logs) |
| wants the policy for AI safety expressed as a cloud resource | AWS Bedrock Guardrail or Model Armor template |

## What stays identical
Application code, the guardrail provider interface, the metrics contract (`/health`, `/ready`, `/metrics`), the alert rules, the offline evaluation gate and the approval flow.

Platform pages: [AWS](Deployment-on-AWS) · [Google Cloud](Deployment-on-GCP) · [Azure](Deployment-on-Azure) · [Guardrails](Guardrails)
