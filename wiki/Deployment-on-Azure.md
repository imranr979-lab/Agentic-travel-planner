# Deployment on Azure (AKS)

> **Status: written and statically checked only, never applied.** Provider argument names were checked against the provider documentation, not by `terraform validate`. Use a **sandbox subscription** and destroy the same day.

Files: `infra/terraform/azure/`, `infra/k8s/base`, `infra/k8s/overlays/aks`.

| Area | Choice |
|---|---|
| Compute | AKS (azure CNI + network policy), cluster autoscaler, HPA, PDB, application routing add-on for ingress |
| Data | PostgreSQL Flexible Server 16 in a delegated subnet, no public access |
| Identity | Workload identity (federated credential for the pod service account); GitHub OIDC identity with AcrPush |
| Metrics | Azure Monitor managed Prometheus (DCE + DCR + association), `PodMonitor` with Bearer token, alert rule group from the shared rules file |
| Traces | Collector sidecar to Application Insights |
| Logs | Container Insights to Log Analytics (`ContainerLogV2`), KQL alert on security events |
| Dashboards | Azure Managed Grafana wired to the Azure Monitor workspace |

## 1. Provision (PowerShell)
```powershell
az login
az account set --subscription YOUR_SANDBOX_SUBSCRIPTION_ID
az provider register --namespace Microsoft.ContainerService, Microsoft.Monitor, Microsoft.Dashboard, Microsoft.AlertsManagement, Microsoft.DBforPostgreSQL
cd infra\terraform\azure
# terraform.tfvars (git-ignored): subscription_id, alert_email
terraform init
terraform plan -out tf.plan
terraform apply tf.plan
terraform output
```

## 2. Image
```powershell
$acr = terraform output -raw acr_name; $login = terraform output -raw acr_login_server
az acr login --name $acr
docker build -t "$login/travel-planner:v1" ..\..\..
docker push "$login/travel-planner:v1"
```

## 3. Cluster, secrets, deploy
```powershell
az aks get-credentials -g (terraform output -raw resource_group) -n (terraform output -raw cluster_name) --overwrite-existing
kubectl create namespace travel-planner
function Read-Plain($p){ $s = Read-Host $p -AsSecureString; [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)) }
$metrics = -join ((48..57)+(97..102) | Get-Random -Count 64 | ForEach-Object {[char]$_})
$dbpw = terraform output -raw db_password; $dbhost = terraform output -raw database_host
kubectl -n travel-planner create secret generic travel-planner-secrets `
  --from-literal=GROQ_API_KEY="$(Read-Plain 'GROQ_API_KEY')" `
  --from-literal=TAVILY_API_KEY="$(Read-Plain 'TAVILY_API_KEY')" `
  --from-literal=OPENWEATHER_API_KEY="$(Read-Plain 'OPENWEATHER_API_KEY')" `
  --from-literal=METRICS_TOKEN="$metrics" `
  --from-literal=APPLICATIONINSIGHTS_CONNECTION_STRING="$(terraform output -raw app_insights_connection_string)" `
  --from-literal=DATABASE_URL="postgresql://travel:$dbpw@${dbhost}:5432/travel?sslmode=require"
Remove-Variable metrics, dbpw
cd ..\..\k8s\overlays\aks
# edit kustomization.yaml: ACR_NAME, APP_IDENTITY_CLIENT_ID (terraform output app_identity_client_id); host in ingress.yaml
kubectl apply -k .
kubectl -n travel-planner rollout status deploy/travel-planner
```
The collector sidecar loads the whole `travel-planner-secrets` secret, so it receives `APPLICATIONINSIGHTS_CONNECTION_STRING` and `METRICS_TOKEN` as environment variables.

## 4. Verify and observe
```powershell
kubectl -n travel-planner get pods,hpa
kubectl -n travel-planner port-forward svc/travel-planner 8080:80   # then: curl.exe -s http://localhost:8080/ready
terraform output grafana_endpoint     # open it; Explore > Azure Monitor Workspace (Prometheus): sum(rate(travel_requests_total[5m]))
# Logs (Log Analytics > Logs):
#   ContainerLogV2 | where PodNamespace == "travel-planner" | where LogMessage has "tool.denied" | take 50
# Traces: Application Insights > Transaction search / Application map
az monitor metrics alert list -g (terraform output -raw resource_group) -o table
```
Check the `PodMonitor` bearer-token support on your AKS version (`kubectl -n travel-planner describe podmonitor travel-planner`); if the add-on ignores `authorization`, scrape through the collector sidecar instead.

## 5. Tear down
```powershell
kubectl delete -k infra\k8s\overlays\aks
cd infra\terraform\azure; terraform destroy
az group list -o table     # the node resource group MC_* disappears with the cluster
```
