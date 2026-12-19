# Observability for the Travel Planner on AWS.
#
#   traces   app -> OTLP (localhost:4318) -> OTel collector sidecar -> AWS X-Ray
#   metrics  collector scrapes the app's /metrics (Bearer METRICS_TOKEN, inside the task) -> Amazon Managed Prometheus (AMP)
#            alert rules = infra/observability/alert-rules.yaml (same file as everywhere else) -> AMP rule group -> SNS email
#   logs     JSON lines (LOG_FORMAT=json) -> CloudWatch Logs -> log-based metrics + alarms (errors, 429s, 503s, denials, injection)
#   cloud    ALB / ECS / RDS metrics and alarms, one CloudWatch dashboard
#   view     CloudWatch dashboard (always) | Amazon Managed Grafana (optional) | X-Ray console for traces
#
# STATUS: written and statically checked; not applied. See wiki/Deployment-on-AWS.md for the commands.

variable "enable_xray" {
  description = "Send traces to AWS X-Ray through the collector sidecar"
  default     = true
}
variable "enable_amp" {
  description = "Amazon Managed Prometheus: the collector remote-writes the app's /metrics and the alert rules run there"
  default     = true
}
variable "enable_grafana" {
  description = "Amazon Managed Grafana workspace (needs IAM Identity Center; billed per active user)"
  default     = false
}

# ---------------------------------------------------------------- collector configuration (rendered into the sidecar)
locals {
  otel_config = <<-YAML
    extensions:
      health_check: {}
    %{if var.enable_amp}
      sigv4auth:
        region: ${var.region}
        service: aps
    %{endif}
    receivers:
      otlp:
        protocols:
          http:
            endpoint: "0.0.0.0:4318"
    %{if var.enable_amp}
      prometheus:
        config:
          scrape_configs:
            - job_name: ${var.name}
              scrape_interval: 15s
              metrics_path: /metrics
              authorization:
                type: Bearer
                credentials: "$${env:METRICS_TOKEN}"
              static_configs:
                - targets: ["127.0.0.1:8000"]
    %{endif}
    processors:
      memory_limiter:
        check_interval: 5s
        limit_mib: 200
      batch: {}
      resourcedetection:
        detectors: [env, ecs]
        override: false
      attributes/redact:
        actions:
          - {key: travel.query, action: delete}
          - {key: http.request.body, action: delete}
          - {key: llm.prompt, action: delete}
          - {key: llm.completion, action: delete}
    exporters:
      debug:
        verbosity: basic
    %{if var.enable_xray}
      awsxray:
        region: ${var.region}
    %{endif}
    %{if var.enable_amp}
      prometheusremotewrite:
        endpoint: "${aws_prometheus_workspace.this[0].prometheus_endpoint}api/v1/remote_write"
        auth:
          authenticator: sigv4auth
        resource_to_telemetry_conversion:
          enabled: true
    %{endif}
    service:
      extensions: [health_check%{if var.enable_amp}, sigv4auth%{endif}]
      pipelines:
        traces:
          receivers: [otlp]
          processors: [memory_limiter, attributes/redact, resourcedetection, batch]
          exporters: [debug%{if var.enable_xray}, awsxray%{endif}]
    %{if var.enable_amp}
        metrics:
          receivers: [prometheus]
          processors: [memory_limiter, resourcedetection, batch]
          exporters: [prometheusremotewrite]
    %{endif}
  YAML
}

# ---------------------------------------------------------------- task role: what the collector may call
data "aws_iam_policy_document" "task_observability" {
  dynamic "statement" {
    for_each = var.enable_xray ? [1] : []
    content {
      sid       = "XRayWrite"
      actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets", "xray:GetSamplingStatisticSummaries"]
      resources = ["*"] # X-Ray write actions do not support resource-level permissions
    }
  }
  dynamic "statement" {
    for_each = var.enable_amp ? [1] : []
    content {
      sid       = "AmpRemoteWrite"
      actions   = ["aps:RemoteWrite"]
      resources = [aws_prometheus_workspace.this[0].arn]
    }
  }
}
resource "aws_iam_role_policy" "task_observability" {
  count  = var.enable_xray || var.enable_amp ? 1 : 0
  name   = "observability"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task_observability.json
}

# ---------------------------------------------------------------- Amazon Managed Prometheus
resource "aws_prometheus_workspace" "this" {
  count = var.enable_amp ? 1 : 0
  alias = var.name
}
resource "aws_prometheus_rule_group_namespace" "slo" {
  count        = var.enable_amp ? 1 : 0
  name         = "travel-planner"
  workspace_id = aws_prometheus_workspace.this[0].id
  data         = file("${path.module}/../../observability/alert-rules.yaml") # one rules file for every platform
}
resource "aws_prometheus_alert_manager_definition" "sns" {
  count        = var.enable_amp ? 1 : 0
  workspace_id = aws_prometheus_workspace.this[0].id
  definition   = <<-YAML
    alertmanager_config: |
      route:
        receiver: sns
        group_by: [alertname]
        group_wait: 30s
        repeat_interval: 4h
      receivers:
        - name: sns
          sns_configs:
            - topic_arn: ${aws_sns_topic.alarms.arn}
              sigv4:
                region: ${var.region}
              attributes:
                severity: '{{ .CommonLabels.severity }}'
  YAML
}
data "aws_iam_policy_document" "sns_publish" {
  statement {
    sid       = "CloudWatchAlarms"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alarms.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudwatch.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.me.account_id]
    }
  }
  dynamic "statement" {
    for_each = var.enable_amp ? [1] : []
    content {
      sid       = "ManagedPrometheusAlerts"
      actions   = ["sns:Publish", "sns:GetTopicAttributes"]
      resources = [aws_sns_topic.alarms.arn]
      principals {
        type        = "Service"
        identifiers = ["aps.amazonaws.com"]
      }
      condition {
        test     = "ArnEquals"
        variable = "aws:SourceArn"
        values   = [aws_prometheus_workspace.this[0].arn]
      }
    }
  }
}
resource "aws_sns_topic_policy" "alarms" {
  arn    = aws_sns_topic.alarms.arn
  policy = data.aws_iam_policy_document.sns_publish.json
}

# ---------------------------------------------------------------- Amazon Managed Grafana (optional)
resource "aws_grafana_workspace" "this" {
  count                    = var.enable_grafana ? 1 : 0
  name                     = var.name
  account_access_type      = "CURRENT_ACCOUNT"
  authentication_providers = ["AWS_SSO"]
  permission_type          = "SERVICE_MANAGED"
  data_sources             = ["CLOUDWATCH", "PROMETHEUS", "XRAY"]
}

# ---------------------------------------------------------------- log-based metrics (the app writes JSON lines; see security.audit)
locals {
  log_metrics = {
    app-errors      = { pattern = "{ $.level = \"ERROR\" }", label = "Application errors" }
    rate-limited    = { pattern = "{ $.event = \"rate_limited\" }", label = "Rate limited (429)" }
    load-shed       = { pattern = "{ $.event = \"load_shed\" }", label = "Load shed (503)" }
    input-blocked   = { pattern = "{ $.event = \"guardrail.input_blocked\" }", label = "Prompt-injection blocked" }
    tool-denied     = { pattern = "{ $.event = \"tool.denied\" }", label = "Tool call denied" }
    auth-denied     = { pattern = "{ $.event = \"auth.denied\" }", label = "Authentication denied" }
    output-redacted = { pattern = "{ $.event = \"guardrail.response_redacted\" }", label = "Secret redacted from a response" }
  }
}
resource "aws_cloudwatch_log_metric_filter" "app" {
  for_each       = local.log_metrics
  name           = "${var.name}-${each.key}"
  log_group_name = aws_cloudwatch_log_group.app.name
  pattern        = each.value.pattern
  metric_transformation {
    name          = each.key
    namespace     = "TravelPlanner"
    value         = "1"
    default_value = "0"
  }
}

# ---------------------------------------------------------------- alarms (complement the Prometheus rules; these work even if AMP is off)
locals {
  log_alarms = {
    tool-denied     = { threshold = 1, periods = 1, desc = "An agent tried a tool outside its allow-list (possible prompt injection)" }
    output-redacted = { threshold = 1, periods = 1, desc = "A secret-shaped string was redacted from a response: treat as an incident" }
    app-errors      = { threshold = 10, periods = 2, desc = "More than 10 application errors in 5 minutes, twice in a row" }
    load-shed       = { threshold = 5, periods = 2, desc = "Requests are being refused with 503: scale out or raise MAX_CONCURRENT_RUNS" }
    input-blocked   = { threshold = 20, periods = 1, desc = "More than 20 prompt-injection attempts in 5 minutes" }
  }
}
resource "aws_cloudwatch_metric_alarm" "log" {
  for_each            = local.log_alarms
  alarm_name          = "${var.name}-${each.key}"
  alarm_description   = each.value.desc
  namespace           = "TravelPlanner"
  metric_name         = each.key
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = each.value.periods
  threshold           = each.value.threshold
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  depends_on          = [aws_cloudwatch_log_metric_filter.app]
}
resource "aws_cloudwatch_metric_alarm" "alb_latency" {
  alarm_name          = "${var.name}-alb-p95-latency"
  alarm_description   = "p95 response time above 90 s for 15 minutes (plans are LLM-bound; the ALB idle timeout is 180 s)"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "TargetResponseTime"
  dimensions          = { LoadBalancer = aws_lb.this.arn_suffix }
  extended_statistic  = "p95"
  period              = 300
  evaluation_periods  = 3
  threshold           = 90
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}
resource "aws_cloudwatch_metric_alarm" "memory" {
  alarm_name          = "${var.name}-memory-high"
  namespace           = "AWS/ECS"
  metric_name         = "MemoryUtilization"
  dimensions          = { ClusterName = aws_ecs_cluster.this.name, ServiceName = aws_ecs_service.app.name }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 85
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}
resource "aws_cloudwatch_metric_alarm" "rds_cpu" {
  alarm_name          = "${var.name}-rds-cpu-high"
  namespace           = "AWS/RDS"
  metric_name         = "CPUUtilization"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.db.identifier }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}
resource "aws_cloudwatch_metric_alarm" "rds_storage" {
  alarm_name          = "${var.name}-rds-free-storage-low"
  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.db.identifier }
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 2147483648 # 2 GiB
  comparison_operator = "LessThanThreshold"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}
resource "aws_cloudwatch_metric_alarm" "rds_connections" {
  alarm_name          = "${var.name}-rds-connections-high"
  namespace           = "AWS/RDS"
  metric_name         = "DatabaseConnections"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.db.identifier }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 60
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}

# ---------------------------------------------------------------- CloudWatch dashboard
locals {
  alb = aws_lb.this.arn_suffix
  tg  = aws_lb_target_group.app.arn_suffix
  dash_widgets = [
    {
      type = "metric", x = 0, y = 0, width = 8, height = 6
      properties = {
        title   = "Requests and 5xx (ALB)", region = var.region, stat = "Sum", period = 60
        metrics = [["AWS/ApplicationELB", "RequestCount", "LoadBalancer", local.alb], [".", "HTTPCode_Target_5XX_Count", ".", "."], [".", "HTTPCode_ELB_5XX_Count", ".", "."]]
      }
    },
    {
      type = "metric", x = 8, y = 0, width = 8, height = 6
      properties = {
        title   = "Response time (p50 / p95 / p99, seconds)", region = var.region, period = 60
        metrics = [["AWS/ApplicationELB", "TargetResponseTime", "LoadBalancer", local.alb, { stat = "p50" }], ["...", { stat = "p95" }], ["...", { stat = "p99" }]]
      }
    },
    {
      type = "metric", x = 16, y = 0, width = 8, height = 6
      properties = {
        title   = "Target health", region = var.region, period = 60, stat = "Maximum"
        metrics = [["AWS/ApplicationELB", "HealthyHostCount", "TargetGroup", local.tg, "LoadBalancer", local.alb], [".", "UnHealthyHostCount", ".", ".", ".", "."]]
      }
    },
    {
      type = "metric", x = 0, y = 6, width = 8, height = 6
      properties = {
        title   = "ECS CPU / memory (%)", region = var.region, period = 60, stat = "Average"
        metrics = [["AWS/ECS", "CPUUtilization", "ClusterName", aws_ecs_cluster.this.name, "ServiceName", aws_ecs_service.app.name], [".", "MemoryUtilization", ".", ".", ".", "."]]
      }
    },
    {
      type = "metric", x = 8, y = 6, width = 8, height = 6
      properties = {
        title   = "Database", region = var.region, period = 60, stat = "Average"
        metrics = [["AWS/RDS", "CPUUtilization", "DBInstanceIdentifier", aws_db_instance.db.identifier], [".", "DatabaseConnections", ".", "."]]
      }
    },
    {
      type = "metric", x = 16, y = 6, width = 8, height = 6
      properties = {
        title   = "Guardrails and refusals (from JSON logs)", region = var.region, period = 300, stat = "Sum"
        metrics = [for k, v in local.log_metrics : ["TravelPlanner", k, { label = v.label }]]
      }
    },
    {
      type = "log", x = 0, y = 12, width = 24, height = 6
      properties = {
        title = "Security and audit events (last hour)", region = var.region, view = "table"
        query = "SOURCE '${aws_cloudwatch_log_group.app.name}' | fields @timestamp, event, agent, tool, route, status, client, request_id | filter kind = 'audit' | sort @timestamp desc | limit 50"
      }
    },
    {
      type = "log", x = 0, y = 18, width = 24, height = 6
      properties = {
        title = "Errors with trace ids (click the trace id in X-Ray)", region = var.region, view = "table"
        query = "SOURCE '${aws_cloudwatch_log_group.app.name}' | fields @timestamp, level, logger, message, request_id, trace_id | filter level = 'ERROR' or level = 'WARNING' | sort @timestamp desc | limit 50"
      }
    },
  ]
}
resource "aws_cloudwatch_dashboard" "app" {
  dashboard_name = var.name
  dashboard_body = jsonencode({ widgets = local.dash_widgets })
}

output "dashboard_url" { value = "https://${var.region}.console.aws.amazon.com/cloudwatch/home?region=${var.region}#dashboards:name=${var.name}" }
output "xray_traces_url" { value = "https://${var.region}.console.aws.amazon.com/xray/home?region=${var.region}#/traces" }
output "amp_workspace_id" { value = var.enable_amp ? aws_prometheus_workspace.this[0].id : null }
output "amp_query_endpoint" { value = var.enable_amp ? aws_prometheus_workspace.this[0].prometheus_endpoint : null }
output "grafana_endpoint" { value = var.enable_grafana ? aws_grafana_workspace.this[0].endpoint : null }
