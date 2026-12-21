# GCP observability: Managed Prometheus (enabled on the cluster) + Cloud Trace (collector sidecar) + Cloud Logging JSON +
# Cloud Monitoring dashboard, uptime check and alert policies (PromQL). Mirrors infra/observability/alert-rules.yaml.
# STATUS: applied in the GCP sandbox run (Managed Prometheus, Cloud Trace, Cloud Logging, dashboard, alert policies).

variable "app_domain" {
  description = "Public hostname served by the Ingress, used by the uptime check. Empty disables it"
  default     = ""
}

variable "enable_promql_alerts" {
  description = "Cloud Monitoring rejects PromQL alerts on metrics that do not exist yet. Set false for the first apply, deploy the app (so Managed Prometheus ingests travel_* metrics), then set true and apply again"
  default     = true
}

resource "google_monitoring_notification_channel" "email" {
  display_name = "${var.name} alerts"
  type         = "email"
  labels       = { email_address = var.alert_email }
  depends_on   = [google_project_service.api]
}

locals {
  promql_alerts = {
    error-budget-fast-burn = {
      display = "Travel Planner: error budget burning 14.4x (page)"
      query   = "(sum(rate(travel_requests_total{outcome=\"error\"}[1h])) / clamp_min(sum(rate(travel_requests_total[1h])), 0.001) > (14.4 * 0.005)) and (sum(rate(travel_requests_total{outcome=\"error\"}[5m])) / clamp_min(sum(rate(travel_requests_total[5m])), 0.001) > (14.4 * 0.005))"
      for     = "120s"
    }
    error-budget-slow-burn = {
      display = "Travel Planner: error budget burning 6x (page)"
      query   = "(sum(rate(travel_requests_total{outcome=\"error\"}[6h])) / clamp_min(sum(rate(travel_requests_total[6h])), 0.001) > (6 * 0.005)) and (sum(rate(travel_requests_total{outcome=\"error\"}[30m])) / clamp_min(sum(rate(travel_requests_total[30m])), 0.001) > (6 * 0.005))"
      for     = "900s"
    }
    saturated = {
      display = "Travel Planner: load shedding (503)"
      query   = "sum(rate(travel_load_shed_total[5m])) > 0.05"
      for     = "300s"
    }
    tool-denied = {
      display = "Travel Planner: agent tried a tool outside its allow-list"
      query   = "sum(increase(travel_tool_denied_total[10m])) > 0"
      for     = "0s"
    }
    secret-redacted = {
      display = "Travel Planner: secret redacted from a response (incident)"
      query   = "sum(increase(travel_guardrail_events_total{kind=\"secret_redacted\"}[10m])) > 0"
      for     = "0s"
    }
  }
}
resource "google_monitoring_alert_policy" "promql" {
  for_each              = var.enable_promql_alerts ? local.promql_alerts : {}
  display_name          = each.value.display
  combiner              = "OR"
  notification_channels = [google_monitoring_notification_channel.email.id]
  conditions {
    display_name = each.key
    condition_prometheus_query_language {
      query    = each.value.query
      duration = each.value.for
    }
  }
  documentation {
    content   = "Runbook: docs/RUNBOOK.md in the repository. Metrics come from Google Managed Prometheus (PodMonitoring travel-planner)."
    mime_type = "text/markdown"
  }
}

# Log-based metrics from JSON logs (Cloud Logging parses jsonPayload automatically on GKE).
resource "google_logging_metric" "audit" {
  for_each = {
    rate_limited  = "jsonPayload.event=\"rate_limited\""
    input_blocked = "jsonPayload.event=\"guardrail.input_blocked\""
    auth_denied   = "jsonPayload.event=\"auth.denied\""
  }
  name   = "travel_planner_${each.key}"
  filter = "resource.type=\"k8s_container\" AND resource.labels.namespace_name=\"travel-planner\" AND ${each.value}"
  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
  }
}

resource "google_monitoring_uptime_check_config" "health" {
  count        = var.app_domain == "" ? 0 : 1
  display_name = "${var.name} /health"
  timeout      = "10s"
  period       = "60s"
  http_check {
    path         = "/health"
    port         = 443
    use_ssl      = true
    validate_ssl = true
  }
  monitored_resource {
    type   = "uptime_url"
    labels = { project_id = var.project_id, host = var.app_domain }
  }
}

resource "google_monitoring_dashboard" "app" {
  dashboard_json = jsonencode({
    displayName = "Travel Planner"
    mosaicLayout = {
      columns = 12
      tiles = [
        {
          xPos = 0, yPos = 0, width = 6, height = 4
          widget = {
            title   = "Requests per second by outcome"
            xyChart = { dataSets = [{ plotType = "STACKED_AREA", timeSeriesQuery = { prometheusQuery = "sum by (outcome) (rate(travel_requests_total[5m]))" } }] }
          }
        },
        {
          xPos = 6, yPos = 0, width = 6, height = 4
          widget = {
            title   = "p95 latency (s)"
            xyChart = { dataSets = [{ plotType = "LINE", timeSeriesQuery = { prometheusQuery = "histogram_quantile(0.95, sum by (le) (rate(travel_request_duration_seconds_bucket[5m])))" } }] }
          }
        },
        {
          xPos = 0, yPos = 4, width = 4, height = 4
          widget = {
            title   = "In-flight runs / load shed"
            xyChart = { dataSets = [{ plotType = "LINE", timeSeriesQuery = { prometheusQuery = "sum(travel_inflight_requests)" } }, { plotType = "LINE", timeSeriesQuery = { prometheusQuery = "sum(rate(travel_load_shed_total[5m]))" } }] }
          }
        },
        {
          xPos = 4, yPos = 4, width = 4, height = 4
          widget = {
            title   = "Guardrail events by kind"
            xyChart = { dataSets = [{ plotType = "STACKED_BAR", timeSeriesQuery = { prometheusQuery = "sum by (kind) (increase(travel_guardrail_events_total[15m]))" } }] }
          }
        },
        {
          xPos = 8, yPos = 4, width = 4, height = 4
          widget = {
            title   = "Estimated LLM spend (USD / hour)"
            xyChart = { dataSets = [{ plotType = "LINE", timeSeriesQuery = { prometheusQuery = "sum(increase(travel_llm_cost_usd_total[1h]))" } }] }
          }
        },
      ]
    }
  })
}

output "gcp_dashboard_hint" { value = "Cloud Console > Monitoring > Dashboards > Travel Planner; traces: Trace > Trace explorer" }
