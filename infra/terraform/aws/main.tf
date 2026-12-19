# Travel Planner on AWS: ECS Fargate behind an ALB, RDS PostgreSQL (LangGraph checkpoints + eval traces),
# Secrets Manager, OTel collector sidecar, GitHub OIDC deploy role (no stored AWS keys).
#
# Files:  main.tf (platform)  |  security.tf (KMS encryption, WAF)  |  observability.tf (X-Ray traces, Amazon Managed Prometheus,
#         CloudWatch dashboard, log-based metrics, alarms, optional Managed Grafana).
# STATUS: the platform in main.tf was applied once to a sandbox account (16 Dec 2026) and destroyed the same day. The
#         additions in this version (autoscaling, KMS, WAF, X-Ray/AMP/dashboard/alarms) are written and statically checked only.
#
# STATUS: template. Written and syntax-checked, NOT applied to a real AWS account. Run `terraform fmt -check`,
# `terraform validate` and `terraform plan` (CI does the first two: .github/workflows/infra.yml) before any apply.
#
# SANDBOX MODE (default: var.sandbox = true) is for a short rehearsal in a throwaway account:
#   - HTTP listener on :80 when no certificate_arn is given (no domain needed). Traffic is NOT encrypted: use no real data.
#   - no NAT gateway: tasks run in public subnets with a public IP (the task security group still only accepts the ALB)
#   - RDS: no deletion protection, no final snapshot, 1-day backups; ECR force-delete; secrets deleted immediately on destroy
#   - Container Insights off; the service starts with 0 tasks until you push an image and scale it up (see RUNBOOK in the PR notes)
# Set sandbox = false and a real certificate_arn for anything that outlives a rehearsal.
terraform {
  required_version = ">= 1.6"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 5.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
}
provider "aws" { region = var.region }

variable "region" { default = "us-east-1" }
variable "sandbox" {
  description = "true = cheap, easy-to-destroy rehearsal settings; false = production-style settings"
  type        = bool
  default     = true
}
variable "name" { default = "travel-planner" }
variable "github_repo" { description = "owner/repo allowed to deploy via OIDC, e.g. imranr979-lab/Agentic-travel-planner" }
variable "image" {
  description = "ECR image URI incl. tag (CI replaces the task definition image on each deploy)"
  default     = "placeholder:latest" # sandbox: the service starts with 0 tasks, so this is never pulled until you scale up
}
variable "certificate_arn" {
  description = "ACM certificate for the HTTPS listener. Leave empty for an HTTP-only sandbox (no domain needed)."
  default     = ""
}
variable "alarm_email" { description = "Email subscribed to the alarm SNS topic" }
variable "max_revisions" { default = "3" }

# --- scalability
variable "enable_autoscaling" {
  description = "Target-tracking autoscaling for the ECS service. null = on for production, off for the sandbox"
  type        = bool
  default     = null
}
variable "min_tasks" {
  description = "Autoscaling floor (production). Two keeps one task alive during a deploy or an AZ failure"
  default     = 2
}
variable "max_tasks" {
  description = "Autoscaling ceiling. Each task holds up to MAX_CONCURRENT_RUNS agent runs"
  default     = 6
}
variable "requests_per_target" {
  description = "ALB requests per minute per task that triggers scale-out. Plans take up to ~90 s, so keep this low"
  default     = 30
}
variable "rate_limit_per_min" {
  description = "App-level per-client rate limit per instance (RATE_LIMIT_PER_MIN)"
  default     = "30"
}
variable "max_concurrent_runs" {
  description = "Agent runs one task executes at once before it answers 503 (MAX_CONCURRENT_RUNS)"
  default     = "8"
}

# --- security
variable "auth_mode" {
  description = "off | apikey | oidc (see auth.py). apikey adds an API_KEYS secret (hashes) you must populate"
  default     = "off"
}
variable "oidc_issuer" { default = "" }
variable "oidc_audience" { default = "" }
variable "use_cmk" {
  description = "Encrypt secrets, RDS, ECR and logs with a customer-managed KMS key. null = on for production, off for the sandbox"
  type        = bool
  default     = null
}
variable "enable_waf" {
  description = "AWS WAF (managed rules + per-IP rate limit) in front of the ALB. null = on for production, off for the sandbox"
  type        = bool
  default     = null
}
variable "waf_rate_limit" {
  description = "Requests per 5 minutes per IP before WAF blocks"
  default     = 1000
}
variable "log_retention_days" { default = 30 }
variable "revision_limit_policy" { default = "escalate" }

locals {
  https       = var.certificate_arn != ""
  autoscale   = coalesce(var.enable_autoscaling, !var.sandbox)
  cmk         = coalesce(var.use_cmk, !var.sandbox)
  waf         = coalesce(var.enable_waf, !var.sandbox)
  min_tasks   = var.sandbox ? 1 : var.min_tasks
  cmk_arn     = local.cmk ? aws_kms_key.app[0].arn : null
  app_secrets = concat(["GROQ_API_KEY", "TAVILY_API_KEY", "OPENWEATHER_API_KEY", "METRICS_TOKEN"], var.auth_mode == "apikey" ? ["API_KEYS"] : [])
}

data "aws_availability_zones" "az" {}
data "aws_caller_identity" "me" {}

module "vpc" {
  source             = "terraform-aws-modules/vpc/aws"
  version            = "~> 5.0"
  name               = var.name
  cidr               = "10.30.0.0/16"
  azs                = slice(data.aws_availability_zones.az.names, 0, 2)
  private_subnets    = ["10.30.1.0/24", "10.30.2.0/24"]
  public_subnets     = ["10.30.101.0/24", "10.30.102.0/24"]
  enable_nat_gateway = !var.sandbox # sandbox: tasks use public subnets instead (saves the NAT gateway hourly cost)
  single_nat_gateway = true
}

resource "aws_ecr_repository" "app" {
  name                 = var.name
  image_tag_mutability = "IMMUTABLE"
  force_delete         = var.sandbox # lets `terraform destroy` remove the repo even if images were pushed
  image_scanning_configuration { scan_on_push = true }
  encryption_configuration {
    encryption_type = local.cmk ? "KMS" : "AES256"
    kms_key         = local.cmk_arn
  }
}
# Keep the registry small: old immutable tags are cheap to rebuild and expensive to store forever.
resource "aws_ecr_lifecycle_policy" "app" {
  repository = aws_ecr_repository.app.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "keep the newest 30 images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 30 }
      action       = { type = "expire" }
    }]
  })
}

# ---------------------------------------------------------------- secrets (values are set out-of-band, never in Terraform)
resource "aws_secretsmanager_secret" "api" {
  for_each                = toset(local.app_secrets)
  name                    = "${var.name}/${each.key}"
  kms_key_id              = local.cmk_arn
  recovery_window_in_days = var.sandbox ? 0 : 30 # 0 = delete immediately, so the names can be reused after destroy
}
# After apply:  aws secretsmanager put-secret-value --secret-id travel-planner/GROQ_API_KEY --secret-string '...'

resource "random_password" "db" {
  length  = 32
  special = false
}
resource "aws_security_group" "db" {
  name   = "${var.name}-db"
  vpc_id = module.vpc.vpc_id
  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.svc.id]
  }
}
resource "aws_db_subnet_group" "db" {
  name       = var.name
  subnet_ids = module.vpc.private_subnets
}
resource "aws_db_instance" "db" {
  identifier                = var.name
  engine                    = "postgres"
  engine_version            = "16"
  instance_class            = "db.t4g.micro"
  allocated_storage         = 20
  storage_encrypted         = true
  kms_key_id                = local.cmk_arn
  multi_az                  = !var.sandbox
  db_name                   = "travel"
  username                  = "travel"
  password                  = random_password.db.result
  db_subnet_group_name      = aws_db_subnet_group.db.name
  vpc_security_group_ids    = [aws_security_group.db.id]
  backup_retention_period   = var.sandbox ? 1 : 7
  deletion_protection       = !var.sandbox
  skip_final_snapshot       = var.sandbox
  final_snapshot_identifier = var.sandbox ? null : "${var.name}-final"
}
resource "aws_secretsmanager_secret" "database_url" {
  name                    = "${var.name}/DATABASE_URL"
  kms_key_id              = local.cmk_arn
  recovery_window_in_days = var.sandbox ? 0 : 30
}
resource "aws_secretsmanager_secret_version" "database_url" {
  secret_id     = aws_secretsmanager_secret.database_url.id
  secret_string = "postgresql://travel:${random_password.db.result}@${aws_db_instance.db.address}:5432/travel"
}

# ---------------------------------------------------------------- GitHub OIDC deploy role
resource "aws_iam_openid_connect_provider" "github" {
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1"]
}
data "aws_iam_policy_document" "gha_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repo}:ref:refs/heads/main"]
    }
  }
}
resource "aws_iam_role" "gha_deploy" {
  name               = "${var.name}-gha-deploy"
  assume_role_policy = data.aws_iam_policy_document.gha_trust.json
}
data "aws_iam_policy_document" "gha_perms" {
  statement {
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    actions   = ["ecr:BatchCheckLayerAvailability", "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage", "ecr:BatchGetImage"]
    resources = [aws_ecr_repository.app.arn]
  }
  statement {
    actions   = ["ecs:DescribeServices", "ecs:UpdateService"]
    resources = [aws_ecs_service.app.id]
  }
  statement {
    actions   = ["ecs:RegisterTaskDefinition", "ecs:DescribeTaskDefinition"]
    resources = ["*"] # these two actions do not support resource-level permissions
  }
  statement {
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.task_exec.arn, aws_iam_role.task.arn]
  }
}
resource "aws_iam_role_policy" "gha" {
  role   = aws_iam_role.gha_deploy.id
  policy = data.aws_iam_policy_document.gha_perms.json
}

# ---------------------------------------------------------------- ECS
resource "aws_ecs_cluster" "this" {
  name = var.name
  setting {
    name  = "containerInsights"
    value = var.sandbox ? "disabled" : "enhanced"
  }
}
data "aws_iam_policy_document" "ecs_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}
resource "aws_iam_role" "task_exec" {
  name               = "${var.name}-task-exec"
  assume_role_policy = data.aws_iam_policy_document.ecs_trust.json
}
resource "aws_iam_role_policy_attachment" "task_exec" {
  role       = aws_iam_role.task_exec.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}
data "aws_iam_policy_document" "read_secrets" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = concat([for s in aws_secretsmanager_secret.api : s.arn], [aws_secretsmanager_secret.database_url.arn])
  }
  dynamic "statement" {
    for_each = local.cmk ? [1] : []
    content {
      actions   = ["kms:Decrypt"]
      resources = [local.cmk_arn]
    }
  }
}
resource "aws_iam_role_policy" "task_exec_secrets" {
  role   = aws_iam_role.task_exec.id
  policy = data.aws_iam_policy_document.read_secrets.json
}
resource "aws_iam_role" "task" { # the app's own identity: no AWS permissions needed today
  name               = "${var.name}-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_trust.json
}
resource "aws_cloudwatch_log_group" "app" {
  name              = "/ecs/${var.name}"
  retention_in_days = var.log_retention_days
  kms_key_id        = local.cmk_arn
}

locals {
  log_opts = { awslogs-group = aws_cloudwatch_log_group.app.name, awslogs-region = var.region }
}

resource "aws_ecs_task_definition" "app" {
  family                   = var.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 1024
  memory                   = 2048
  execution_role_arn       = aws_iam_role.task_exec.arn
  task_role_arn            = aws_iam_role.task.arn
  container_definitions = jsonencode([
    {
      name         = "app"
      image        = var.image
      essential    = true
      portMappings = [{ containerPort = 8000 }]
      stopTimeout  = 35 # uvicorn --timeout-graceful-shutdown 30: let in-flight plans finish before SIGKILL
      environment = concat([
        { name = "APP_ENV", value = "production" }, # hides /docs and /openapi.json
        { name = "LOG_FORMAT", value = "json" },    # one JSON object per line with request_id and trace_id
        { name = "MAX_REVISIONS", value = var.max_revisions },
        { name = "REVISION_LIMIT_POLICY", value = var.revision_limit_policy },
        { name = "EVAL_STORE", value = "postgres" },
        { name = "OTEL_EXPORTER_OTLP_ENDPOINT", value = "http://localhost:4318" },
        { name = "OTEL_SERVICE_NAME", value = var.name },
        { name = "RATE_LIMIT_PER_MIN", value = var.rate_limit_per_min },
        { name = "MAX_CONCURRENT_RUNS", value = var.max_concurrent_runs },
        { name = "TRUSTED_PROXY_HOPS", value = "1" }, # one trusted proxy: the ALB
        { name = "TOOL_POLICY", value = "enforce" },
        { name = "AUTH_MODE", value = var.auth_mode },
        { name = "OIDC_ISSUER", value = var.oidc_issuer },
        { name = "OIDC_AUDIENCE", value = var.oidc_audience },
      ], local.guardrail_env)
      secrets = concat(
        [for k, s in aws_secretsmanager_secret.api : { name = k, valueFrom = s.arn }],
        [{ name = "DATABASE_URL", valueFrom = aws_secretsmanager_secret.database_url.arn }]
      )
      healthCheck      = { command = ["CMD-SHELL", "python -c \"import urllib.request as u; u.urlopen('http://127.0.0.1:8000/health')\""], interval = 20, retries = 3, startPeriod = 40 }
      logConfiguration = { logDriver = "awslogs", options = merge(local.log_opts, { awslogs-stream-prefix = "app" }) }
    },
    {
      name             = "otel-collector"
      image            = "otel/opentelemetry-collector-contrib:0.116.1"
      essential        = false
      command          = ["--config=env:OTEL_CONFIG"]
      environment      = [{ name = "OTEL_CONFIG", value = local.otel_config }, { name = "AWS_REGION", value = var.region }]
      secrets          = [{ name = "METRICS_TOKEN", valueFrom = aws_secretsmanager_secret.api["METRICS_TOKEN"].arn }] # lets the collector scrape /metrics
      logConfiguration = { logDriver = "awslogs", options = merge(local.log_opts, { awslogs-stream-prefix = "otel" }) }
    }
  ])
}

resource "aws_security_group" "alb" {
  name   = "${var.name}-alb"
  vpc_id = module.vpc.vpc_id
  dynamic "ingress" {
    for_each = local.https ? [80, 443] : [80] # HTTPS with a certificate (80 only redirects to 443), plain HTTP for the sandbox
    content {
      from_port   = ingress.value
      to_port     = ingress.value
      protocol    = "tcp"
      cidr_blocks = ["0.0.0.0/0"]
    }
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}
resource "aws_security_group" "svc" {
  name   = "${var.name}-svc"
  vpc_id = module.vpc.vpc_id
  ingress {
    from_port       = 8000
    to_port         = 8000
    protocol        = "tcp"
    security_groups = [aws_security_group.alb.id]
  }
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}
resource "aws_lb" "this" {
  name                       = var.name
  load_balancer_type         = "application"
  subnets                    = module.vpc.public_subnets
  security_groups            = [aws_security_group.alb.id]
  idle_timeout               = 180 # plans take up to ~90 s in one HTTP call; the 60 s default would answer 504
  drop_invalid_header_fields = true
  enable_deletion_protection = !var.sandbox
}
resource "aws_lb_target_group" "app" {
  name                 = var.name
  port                 = 8000
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = module.vpc.vpc_id
  deregistration_delay = 120 # let in-flight plans finish when a task is replaced or scaled in
  health_check {
    path                = "/health" # liveness only: never depends on the database, so a DB blip cannot restart healthy tasks
    interval            = 15
    timeout             = 5
    healthy_threshold   = 2
    unhealthy_threshold = 3
    matcher             = "200"
  }
}
resource "aws_lb_listener" "main" {
  load_balancer_arn = aws_lb.this.arn
  port              = local.https ? 443 : 80
  protocol          = local.https ? "HTTPS" : "HTTP"
  certificate_arn   = local.https ? var.certificate_arn : null
  ssl_policy        = local.https ? "ELBSecurityPolicy-TLS13-1-2-2021-06" : null
  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.app.arn
  }
}
resource "aws_lb_listener" "redirect" { # HTTP -> HTTPS when there is a certificate
  count             = local.https ? 1 : 0
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type = "redirect"
    redirect {
      port        = "443"
      protocol    = "HTTPS"
      status_code = "HTTP_301"
    }
  }
}
# Operational endpoints are not public: scrape them from inside the VPC.
resource "aws_lb_listener_rule" "block_metrics" {
  listener_arn = aws_lb_listener.main.arn
  priority     = 1
  condition {
    path_pattern { values = ["/metrics", "/api/metrics"] }
  }
  action {
    type = "fixed-response"
    fixed_response {
      content_type = "text/plain"
      message_body = "forbidden"
      status_code  = "403"
    }
  }
}

resource "aws_ecs_service" "app" {
  name            = var.name
  cluster         = aws_ecs_cluster.this.id
  task_definition = aws_ecs_task_definition.app.arn
  desired_count   = var.sandbox ? 0 : 2 # sandbox: scale up yourself after pushing an image
  launch_type     = "FARGATE"

  health_check_grace_period_seconds  = 60
  deployment_minimum_healthy_percent = 100 # never drop below desired capacity during a rollout
  deployment_maximum_percent         = 200
  propagate_tags                     = "SERVICE"
  deployment_circuit_breaker {
    enable   = true
    rollback = true # failing health checks roll the deploy back automatically
  }
  network_configuration {
    subnets          = var.sandbox ? module.vpc.public_subnets : module.vpc.private_subnets
    security_groups  = [aws_security_group.svc.id]
    assign_public_ip = var.sandbox
  }
  load_balancer {
    target_group_arn = aws_lb_target_group.app.arn
    container_name   = "app"
    container_port   = 8000
  }
  lifecycle { ignore_changes = [task_definition, desired_count] } # CI owns image rollouts, Terraform owns infrastructure
}

# ---------------------------------------------------------------- autoscaling (production; sandbox keeps one hand-scaled task)
resource "aws_appautoscaling_target" "app" {
  count              = local.autoscale ? 1 : 0
  service_namespace  = "ecs"
  scalable_dimension = "ecs:service:DesiredCount"
  resource_id        = "service/${aws_ecs_cluster.this.name}/${aws_ecs_service.app.name}"
  min_capacity       = local.min_tasks
  max_capacity       = var.max_tasks
}
resource "aws_appautoscaling_policy" "cpu" {
  count              = local.autoscale ? 1 : 0
  name               = "${var.name}-cpu"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.app[0].service_namespace
  scalable_dimension = aws_appautoscaling_target.app[0].scalable_dimension
  resource_id        = aws_appautoscaling_target.app[0].resource_id
  target_tracking_scaling_policy_configuration {
    target_value       = 60
    scale_out_cooldown = 60
    scale_in_cooldown  = 300 # scale in slowly: a plan in flight can run for minutes
    predefined_metric_specification { predefined_metric_type = "ECSServiceAverageCPUUtilization" }
  }
}
resource "aws_appautoscaling_policy" "requests" {
  count              = local.autoscale ? 1 : 0
  name               = "${var.name}-requests-per-target"
  policy_type        = "TargetTrackingScaling"
  service_namespace  = aws_appautoscaling_target.app[0].service_namespace
  scalable_dimension = aws_appautoscaling_target.app[0].scalable_dimension
  resource_id        = aws_appautoscaling_target.app[0].resource_id
  target_tracking_scaling_policy_configuration {
    target_value       = var.requests_per_target
    scale_out_cooldown = 60
    scale_in_cooldown  = 300
    predefined_metric_specification {
      predefined_metric_type = "ALBRequestCountPerTarget"
      resource_label         = "${aws_lb.this.arn_suffix}/${aws_lb_target_group.app.arn_suffix}"
    }
  }
}

# ---------------------------------------------------------------- alarms (CloudWatch complements the Prometheus rules)
resource "aws_sns_topic" "alarms" { name = "${var.name}-alarms" }
resource "aws_sns_topic_subscription" "email" {
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}
resource "aws_cloudwatch_metric_alarm" "alb_5xx" {
  alarm_name          = "${var.name}-alb-5xx"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "HTTPCode_Target_5XX_Count"
  dimensions          = { LoadBalancer = aws_lb.this.arn_suffix }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 2
  threshold           = 10
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}
resource "aws_cloudwatch_metric_alarm" "unhealthy_hosts" {
  alarm_name          = "${var.name}-unhealthy-hosts"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "UnHealthyHostCount"
  dimensions          = { LoadBalancer = aws_lb.this.arn_suffix, TargetGroup = aws_lb_target_group.app.arn_suffix }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}
resource "aws_cloudwatch_metric_alarm" "cpu" {
  alarm_name          = "${var.name}-cpu-high"
  namespace           = "AWS/ECS"
  metric_name         = "CPUUtilization"
  dimensions          = { ClusterName = aws_ecs_cluster.this.name, ServiceName = aws_ecs_service.app.name }
  statistic           = "Average"
  period              = 300
  evaluation_periods  = 3
  threshold           = 80
  comparison_operator = "GreaterThanThreshold"
  alarm_actions       = [aws_sns_topic.alarms.arn]
}

output "gha_role_arn" { value = aws_iam_role.gha_deploy.arn }
output "ecr_url" { value = aws_ecr_repository.app.repository_url }
output "alb_dns" { value = aws_lb.this.dns_name }
output "app_url" { value = "${local.https ? "https" : "http"}://${aws_lb.this.dns_name}" }
