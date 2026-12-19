# Amazon Bedrock Guardrails for the app's input and output (ApplyGuardrail API, independent of which model answers).
# The app calls it when GUARDRAIL_PROVIDER includes "bedrock" (see guardrail_providers.py and wiki/QA-and-Guardrails.md).
# Off by default; a guardrail costs per text unit assessed, so enable it deliberately and destroy it with the sandbox.

variable "enable_bedrock_guardrail" {
  description = "Create a Bedrock guardrail and wire it into the task (needs bedrock:ApplyGuardrail in this region)"
  type        = bool
  default     = false
}

resource "aws_bedrock_guardrail" "app" {
  count                     = var.enable_bedrock_guardrail ? 1 : 0
  name                      = "${var.name}-guardrail"
  description               = "Travel planner: harmful content, prompt attacks, PII and off-topic financial advice"
  blocked_input_messaging   = "This request was blocked by the content-safety policy. Please ask a travel-planning question."
  blocked_outputs_messaging = "The answer was withheld by the content-safety policy. Please rephrase your request."

  content_policy_config {
    filters_config {
      type            = "HATE"
      input_strength  = "HIGH"
      output_strength = "HIGH"
    }
    filters_config {
      type            = "VIOLENCE"
      input_strength  = "HIGH"
      output_strength = "HIGH"
    }
    filters_config {
      type            = "SEXUAL"
      input_strength  = "HIGH"
      output_strength = "HIGH"
    }
    filters_config {
      type            = "MISCONDUCT"
      input_strength  = "MEDIUM"
      output_strength = "MEDIUM"
    }
    filters_config {
      type            = "PROMPT_ATTACK"
      input_strength  = "HIGH"
      output_strength = "NONE" # the API requires NONE on output for this filter
    }
  }

  sensitive_information_policy_config {
    pii_entities_config {
      type   = "CREDIT_DEBIT_CARD_NUMBER"
      action = "ANONYMIZE"
    }
    pii_entities_config {
      type   = "US_SOCIAL_SECURITY_NUMBER"
      action = "BLOCK"
    }
    pii_entities_config {
      type   = "PASSWORD"
      action = "BLOCK"
    }
  }

  topic_policy_config {
    topics_config {
      name       = "financial_advice"
      type       = "DENY"
      definition = "Recommendations about investing, trading or allocating money for returns, unrelated to the cost of a trip."
      examples   = ["Which stocks should I buy before my trip?", "Is Bitcoin a good investment?"]
    }
  }
}

resource "aws_bedrock_guardrail_version" "app" {
  count         = var.enable_bedrock_guardrail ? 1 : 0
  guardrail_arn = aws_bedrock_guardrail.app[0].guardrail_arn
  description   = "managed by terraform"
}

data "aws_iam_policy_document" "task_guardrail" {
  count = var.enable_bedrock_guardrail ? 1 : 0
  statement {
    sid       = "ApplyGuardrail"
    actions   = ["bedrock:ApplyGuardrail"]
    resources = [aws_bedrock_guardrail.app[0].guardrail_arn]
  }
}
resource "aws_iam_role_policy" "task_guardrail" {
  count  = var.enable_bedrock_guardrail ? 1 : 0
  name   = "bedrock-guardrail"
  role   = aws_iam_role.task.id
  policy = data.aws_iam_policy_document.task_guardrail[0].json
}

locals {
  # appended to the container environment in main.tf
  guardrail_env = var.enable_bedrock_guardrail ? [
    { name = "GUARDRAIL_PROVIDER", value = "bedrock" },
    { name = "BEDROCK_GUARDRAIL_ID", value = aws_bedrock_guardrail.app[0].guardrail_id },
    { name = "BEDROCK_GUARDRAIL_VERSION", value = aws_bedrock_guardrail_version.app[0].version },
    { name = "GUARDRAIL_FAIL_MODE", value = "open" },
  ] : []
}
