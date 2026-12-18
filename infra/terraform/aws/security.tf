# Security controls for the Travel Planner on AWS: customer-managed KMS key (encryption at rest) and AWS WAF in front of the ALB.
# Both are on for production (sandbox = false) and off for the sandbox rehearsal unless you set use_cmk / enable_waf = true.

# ---------------------------------------------------------------- KMS: one key for secrets, RDS, ECR and logs
data "aws_iam_policy_document" "kms" {
  statement {
    sid       = "AccountAdministration" # standard root statement: IAM policies in this account can grant use of the key
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.me.account_id}:root"]
    }
  }
  statement {
    sid       = "CloudWatchLogsEncryption"
    actions   = ["kms:Encrypt*", "kms:Decrypt*", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*"]
    resources = ["*"]
    principals {
      type        = "Service"
      identifiers = ["logs.${var.region}.amazonaws.com"]
    }
    condition {
      test     = "ArnLike"
      variable = "kms:EncryptionContext:aws:logs:arn"
      values   = ["arn:aws:logs:${var.region}:${data.aws_caller_identity.me.account_id}:log-group:*"]
    }
  }
}
resource "aws_kms_key" "app" {
  count                   = local.cmk ? 1 : 0
  description             = "${var.name}: secrets, database, registry and logs"
  enable_key_rotation     = true
  deletion_window_in_days = var.sandbox ? 7 : 30
  policy                  = data.aws_iam_policy_document.kms.json
}
resource "aws_kms_alias" "app" {
  count         = local.cmk ? 1 : 0
  name          = "alias/${var.name}"
  target_key_id = aws_kms_key.app[0].key_id
}

# ---------------------------------------------------------------- WAF: managed rules + per-IP rate limit
resource "aws_wafv2_web_acl" "alb" {
  count       = local.waf ? 1 : 0
  name        = "${var.name}-alb"
  description = "Managed rule groups and a per-IP rate limit in front of the Travel Planner ALB"
  scope       = "REGIONAL"

  default_action {
    allow {}
  }

  rule {
    name     = "rate-limit-per-ip"
    priority = 1
    action {
      block {}
    }
    statement {
      rate_based_statement {
        limit              = var.waf_rate_limit
        aggregate_key_type = "IP"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name}-rate-limit"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "aws-common-rules"
    priority = 2
    override_action {
      none {}
    }
    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesCommonRuleSet"
        vendor_name = "AWS"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name}-common"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "aws-known-bad-inputs"
    priority = 3
    override_action {
      none {}
    }
    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesKnownBadInputsRuleSet"
        vendor_name = "AWS"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name}-bad-inputs"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "${var.name}-alb"
    sampled_requests_enabled   = true
  }
}
resource "aws_wafv2_web_acl_association" "alb" {
  count        = local.waf ? 1 : 0
  resource_arn = aws_lb.this.arn
  web_acl_arn  = aws_wafv2_web_acl.alb[0].arn
}
