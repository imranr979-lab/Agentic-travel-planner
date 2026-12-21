# Deployment on Google Cloud (GKE Autopilot)

![Google Cloud platform view](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/platform_gcp.png)

> **Sandbox run (20 Dec 2026, destroyed the same day).** 46 Terraform resources, pods 2/2, Managed Prometheus, Cloud Trace, Cloud Logging, three alert policies, Model Armor and Cloud Armor all exercised. Details in the results section at the end. See [Cloud Comparison](Cloud-Comparison).

Files: `infra/terraform/gcp/`, `infra/k8s/base`, `infra/k8s/overlays/gke`.

| Area | Choice |
|---|---|
| Compute | GKE Autopilot (no node management), HPA 2 to 6 pods, PodDisruptionBudget, topology spread, default-deny NetworkPolicy |
| Data | Cloud SQL PostgreSQL 16, private IP |
| Identity | Workload Identity (pods call Cloud Trace/Monitoring without keys); GitHub Actions via Workload Identity Federation |
| Metrics | Google Managed Prometheus scrapes `/metrics` with a Bearer token (`PodMonitoring`); PromQL alert policies |
| Traces | OTel collector sidecar to Cloud Trace |
| Logs | JSON on stdout to Cloud Logging (severity, request_id, trace_id searchable) |
| Edge | Global HTTPS load balancer through Ingress, Managed Certificate, optional Cloud Armor (production) |

## 1. Provision (PowerShell)
```powershell
gcloud auth login
gcloud auth application-default login
gcloud config set project YOUR_SANDBOX_PROJECT
cd infra\terraform\gcp
# terraform.tfvars (git-ignored): project_id, alert_email, optional app_domain
terraform init
terraform plan -out tf.plan
terraform apply tf.plan
terraform output
```

## 2. Image
```powershell
$repo = terraform output -raw image_repo
gcloud auth configure-docker us-east4-docker.pkg.dev
docker build -t "${repo}:v1" ..\..\..
docker push "${repo}:v1"
```

## 3. Cluster, secrets, deploy
```powershell
gcloud container clusters get-credentials travel-planner --region us-east4
kubectl create namespace travel-planner
function Read-Plain($p){ $s = Read-Host $p -AsSecureString; [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)) }
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); $metrics = -join ($b | % { $_.ToString('x2') })
$dbpw    = terraform output -raw db_password
kubectl -n travel-planner create secret generic travel-planner-secrets `
  --from-literal=GROQ_API_KEY="$(Read-Plain 'GROQ_API_KEY')" `
  --from-literal=TAVILY_API_KEY="$(Read-Plain 'TAVILY_API_KEY')" `
  --from-literal=OPENWEATHER_API_KEY="$(Read-Plain 'OPENWEATHER_API_KEY')" `
  --from-literal=METRICS_TOKEN="$metrics" `
  --from-literal=DATABASE_URL="postgresql://travel:$dbpw@<private-ip>:5432/travel?sslmode=require"   # terraform output database_connection
Remove-Variable metrics, dbpw
cd ..\..\k8s\overlays\gke
# edit kustomization.yaml: REGION/PROJECT_ID in the image and service account, host in ingress.yaml
kubectl apply -k .
kubectl -n travel-planner rollout status deploy/travel-planner
```
The `PodMonitoring` reads `METRICS_TOKEN` from `travel-planner-secrets`; `rbac.yaml` lets Google's collector read that one secret (on GKE the collector's service account is in `gke-gmp-system`; the sandbox scraped `/metrics` inside the cluster; see the notes below).

No cloud budget for Cloud SQL? Use the throw-away in-cluster database: `kubectl apply -k ..\sandbox-db` after creating `travel-planner-db` (see the file header) and point `DATABASE_URL` at `postgres.travel-planner.svc`.

## 4. Verify
```powershell
kubectl -n travel-planner get pods,hpa
kubectl -n travel-planner port-forward svc/travel-planner 8080:80
curl.exe -s http://localhost:8080/ready
```

## 5. Observability
```powershell
# Metrics (Managed Prometheus) - Cloud Console > Monitoring > Metrics explorer > PromQL:  sum(rate(travel_requests_total[5m]))
kubectl -n travel-planner get podmonitoring
# Logs
gcloud logging read 'resource.type="k8s_container" AND resource.labels.namespace_name="travel-planner" AND jsonPayload.kind="audit"' --limit 20 --format json
# Traces: Console > Trace > Trace explorer (service travel-planner)
# Alerts and dashboard were created by Terraform: Monitoring > Alerting / Dashboards > "Travel Planner"
```

## 6. Tear down
```powershell
kubectl delete -k infra\k8s\overlays\gke
cd infra\terraform\gcp; terraform destroy
gcloud container clusters list; gcloud sql instances list; gcloud compute addresses list
```

<!-- gcp-lessons-2026-12 -->
## Results and lessons from the sandbox run (2026-12-20)

Applied once in a throw-away project and destroyed the same day. Results:

- **Results:** 46 Terraform resources, pods 2/2, `/health` and `/ready`, Managed Prometheus ingestion, the dashboard, Cloud Trace spans, Cloud Logging, three alert policies, Model Armor blocking a malicious URL (`malicious_uris`), Cloud Armor returning 403 for XSS and SQLi.
- **Operating notes:** for token-authenticated scraping set `METRICS_TOKEN` and grant the collector read access to that one Secret; create the `travel_load_shed_total` and `travel_tool_denied_total` alert policies after those metrics have been emitted once (`-var enable_promql_alerts=true`); add a domain to switch on HTTPS with a Google-managed certificate.

Fixes this run produced (all in the repo now):

1. The overlay sets `namespace: travel-planner`. Without it the NetworkPolicies and PodMonitoring land in `default`.
2. `metadata-egress.yaml` allows the GKE metadata server (169.254.169.254:80 and 169.254.169.252:988) under default-deny. Symptom without it: the otel-collector sidecar crash-loops with `no project set`.
3. `.dockerignore` excludes `.env*`, `.venv*`, `.git`, Terraform state and tfvars. A `.env` baked into an image is read by `load_dotenv()` at start-up (symptom: `/metrics` returned 401 although the Secret had no token).
4. The managed collector runs in `gke-gmp-system` (not `gmp-system`).
5. Cloud Armor rule order: the first matching rule wins, so the WAF rule (500) comes before the catch-all throttle (1000). With the WAF at 2000, XSS and SQLi returned 200.
6. PromQL alert policies need the metric to exist: apply once with `-var enable_promql_alerts=false`, send traffic, then enable.

Operational notes:

- **Model Armor test:** set `GUARDRAIL_PROVIDER=local,modelarmor` and `MODEL_ARMOR_TEMPLATE=$(terraform output -raw model_armor_template)`, then ask for a plan that includes `http://testsafebrowsing.appspot.com/s/malware.html`.
- **Public test of Cloud Armor:** add a priority-100 rule `!inIpRange(origin.ip, 'YOUR_IP/32')` with action `deny-403`. Internet scanners found the load balancer within minutes.
- **Teardown order:** delete the Ingress and wait until `gcloud compute forwarding-rules list` and `gcloud compute backend-services list` are empty; then `kubectl delete -k infra/k8s/overlays/gke`; then `terraform destroy`.
- **Service-networking error** (`Producer services ... are still using this connection`) can persist for hours after Cloud SQL is deleted. Fix: `gcloud compute networks peerings delete servicenetworking-googleapis-com --network=travel-planner`, then `terraform state rm google_service_networking_connection.sql`, then rerun the destroy. Cloud SQL instance names cannot be reused for about a week.
- **PowerShell:** quote Terraform flags that contain a dot (`"-target=google_project_service.modelarmor"`); avoid inner double quotes in native-command arguments (use `kubectl --% ...`); pass `--build-arg WITH_CLOUD_GUARDRAILS=1` literally to `docker build`.
- **Generate `METRICS_TOKEN`:** `$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); $metrics = -join ($b | % { $_.ToString('x2') })`
