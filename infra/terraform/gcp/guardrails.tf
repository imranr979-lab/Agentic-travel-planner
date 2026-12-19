# Google Cloud Model Armor template for the app's input and output.
# The app calls it when GUARDRAIL_PROVIDER includes "modelarmor". Off by default; destroy it with the sandbox.

variable "enable_model_armor" {
  description = "Enable the Model Armor API, create a template and let the app service account call it"
  type        = bool
  default     = false
}

resource "google_project_service" "modelarmor" {
  count              = var.enable_model_armor ? 1 : 0
  service            = "modelarmor.googleapis.com"
  disable_on_destroy = false
}

resource "google_model_armor_template" "app" {
  count       = var.enable_model_armor ? 1 : 0
  location    = var.region
  template_id = "${var.name}-guardrail"

  filter_config {
    rai_settings {
      rai_filters {
        filter_type      = "HATE_SPEECH"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "DANGEROUS"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "SEXUALLY_EXPLICIT"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "HARASSMENT"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
    }
    pi_and_jailbreak_filter_settings {
      filter_enforcement = "ENABLED"
      confidence_level   = "MEDIUM_AND_ABOVE"
    }
    malicious_uri_filter_settings {
      filter_enforcement = "ENABLED"
    }
    sdp_settings {
      basic_config {
        filter_enforcement = "ENABLED"
      }
    }
  }

  depends_on = [google_project_service.modelarmor]
}

resource "google_project_iam_member" "app_model_armor" {
  count   = var.enable_model_armor ? 1 : 0
  project = var.project_id
  role    = "roles/modelarmor.user"
  member  = "serviceAccount:${google_service_account.app.email}"
}

output "model_armor_template" {
  description = "Set MODEL_ARMOR_TEMPLATE to this and GUARDRAIL_PROVIDER=modelarmor in the app's config"
  value       = var.enable_model_armor ? google_model_armor_template.app[0].id : null
}
