# Deployment on Azure (AKS)

![Azure platform view](https://raw.githubusercontent.com/imranr979-lab/Agentic-travel-planner/main/Architecture/platform_azure.png)

> **Sandbox run (20 to 21 Dec 2026, destroyed the same day).** AKS behind Application Gateway WAF_v2, Azure AI Content Safety through managed identity, Managed Prometheus, Managed Grafana and Application Insights. Results at the end of this page. See [Cloud Comparison](Cloud-Comparison).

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
foreach ($n in 'Microsoft.ContainerService','Microsoft.Monitor','Microsoft.Dashboard','Microsoft.AlertsManagement','Microsoft.DBforPostgreSQL','Microsoft.Network','Microsoft.CognitiveServices','Microsoft.OperationalInsights','Microsoft.Insights','Microsoft.Compute') { az provider register --namespace $n }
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
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); $metrics = -join ($b | % { $_.ToString('x2') })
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

<!-- azure-sandbox-2026-12 -->
## Sandbox run with the WAF (free-trial subscription)

- **Quota:** a free-trial subscription had 4 regional vCPUs (and 4 for the DSv5 family), so the sandbox runs exactly two `Standard_D2s_v6` nodes with no autoscaling headroom. Check yours first: `az vm list-usage --location eastus2 -o table`. The list is empty until `Microsoft.Compute` has registered. Register providers one at a time (`az provider register` takes a single `--namespace`).
- **Variables** (`terraform.tfvars`, git-ignored): `subscription_id`, `alert_email`, `enable_waf = true`, `allowed_ip_cidr = "YOUR.PUBLIC.IP/32"`, `enable_content_safety = true`.
- **Ingress through the WAF:** `kubectl apply -k az-run` after `python apply_azure_fixes.py render` (it reads `terraform output`). The gateway rules: custom rules block only (IP lock at priority 10, rate limit at 20) and the OWASP 3.2 managed rules run after them. A custom Allow rule would exempt traffic from the XSS/SQLi checks, which is the shadowing bug found on GCP; `tests/test_azure_waf.py` guards against it.
- **Guardrail:** Azure AI Content Safety with Prompt Shields via the app identity (no key). The render step sets `GUARDRAIL_PROVIDER=local,azure` and the endpoint.
- **PostgreSQL in the sandbox:** the first apply failed with `The value of the 'Version' should be in: []` for the Flexible Server in `eastus2` (this subscription was offered no versions there). `enable_managed_db = false` skips the server and uses `kubectl apply -k infra/k8s/overlays/sandbox-db`, so the sandbox runs PostgreSQL in the cluster; the Flexible Server module stays available for regions that offer it.
- **VM size:** `Standard_D2s_v5` was refused in `eastus2` ("not allowed in your subscription"); the sandbox uses `Standard_D2s_v6`.
- **Cost:** the gateway is roughly 0.45 USD per hour while it exists. Destroy the same day.
- **Teardown order:** `kubectl delete -k az-run`, wait a minute so AGIC removes its listeners, then `terraform destroy`, then `az group list -o table` (the `MC_*` group goes with the cluster).
- **New-subscription checklist:** PostgreSQL Flexible Server may be restricted in a region (try another region or open a quota request), and Content Safety may need the Cognitive Services provider registered.

### Results
- **Edge:** WAF logs in Log Analytics show OWASP 3.2 rules 941100, 941110 and 941320 (XSS) and 942100, 942130, 942180 and 942370 (SQLi) matching, with anomaly rule 949110 ("Inbound Anomaly Score Exceeded", total score 33) action **Blocked**. The custom rule `BlockAllExceptMyIp` blocked scanners from outside the allow-list. Protocol rules 920350 and 920300 also matched.
- **Guardrail:** Content Safety recorded 5 calls through the pod's managed identity. In the application a normal Paris plan passed, a violent prompt was blocked by the model guardrail (1,464 ms) and a prompt injection was blocked by local rules in 23 ms.
- **Metrics:** in Managed Grafana (Explore, Azure Monitor workspace) `up` was 1 for both application pods (job `travel-planner`), 11 series were present and `sum(rate(travel_requests_total[5m]))` returned data.
- **Application Insights:** about 1.47K server requests, 40.9 ms average response time, and an application map showing two `travel-planner` instances.
- **Teardown:** `kubectl delete -k az-run`, `terraform destroy` (final run: 0 to destroy) and `az group list` showed only the free `NetworkWatcherRG`.
