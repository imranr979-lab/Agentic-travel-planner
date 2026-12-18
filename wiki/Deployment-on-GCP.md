# Deployment on Google Cloud (GKE Autopilot)

> **Status: written and statically checked only, never applied.** Formatting, Kubernetes schemas (kubeconform) and Terraform references were checked offline. Expect to fix small things on first `terraform validate` / `apply`. Use a **sandbox project** and destroy the same day.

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
$metrics = -join ((48..57)+(97..102) | Get-Random -Count 64 | ForEach-Object {[char]$_})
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
The `PodMonitoring` reads `METRICS_TOKEN` from `travel-planner-secrets`; `rbac.yaml` lets Google's collector read that one secret (verify the `gmp-system` service account name on your cluster).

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
