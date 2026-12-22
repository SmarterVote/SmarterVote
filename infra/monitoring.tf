# ---------------------------------------------------------------------------
# Firestore Database
# ---------------------------------------------------------------------------

resource "google_project_service" "firestore" {
  project                    = var.project_id
  service                    = "firestore.googleapis.com"
  disable_dependent_services = false

  depends_on = [google_project_service.apis]
}

resource "google_firestore_database" "analytics" {
  count       = var.create_firestore_database ? 1 : 0
  project     = var.project_id
  name        = "(default)"
  location_id = var.region
  type        = "FIRESTORE_NATIVE"

  depends_on = [google_project_service.firestore]

  lifecycle {
    prevent_destroy = true
  }
}

# ---------------------------------------------------------------------------
# IAM — Firestore access for both services
# ---------------------------------------------------------------------------

resource "google_project_iam_member" "races_api_firestore" {
  project = var.project_id
  role    = "roles/datastore.user"
  member  = "serviceAccount:${google_service_account.races_api.email}"
}

# ---------------------------------------------------------------------------
# Cloud Monitoring — notification channel (email) + alert policies
# Only created when alert_email is provided
# ---------------------------------------------------------------------------

resource "google_monitoring_notification_channel" "email" {
  count        = var.alert_email != "" ? 1 : 0
  project      = var.project_id
  display_name = "SmarterVote Admin Email (${var.environment})"
  type         = "email"

  labels = {
    email_address = var.alert_email
  }
}

# Alert: races-api 5xx response rate sustained for 5 minutes
resource "google_monitoring_alert_policy" "races_api_errors" {
  count        = var.alert_email != "" ? 1 : 0
  project      = var.project_id
  display_name = "races-api High Error Rate (${var.environment})"
  combiner     = "OR"

  conditions {
    display_name = "5xx responses > 0.05/sec for 5 minutes"

    condition_threshold {
      filter          = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = \"races-api-${var.environment}\" AND metric.type = \"run.googleapis.com/request_count\" AND metric.labels.response_code_class = \"5xx\""
      duration        = "300s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0.05

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_RATE"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.labels.service_name"]
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]

  alert_strategy {
    auto_close = "604800s"
  }

  depends_on = [google_monitoring_notification_channel.email]
}

# Alert: races-api receives zero traffic for 10 minutes (possible service down)
resource "google_monitoring_alert_policy" "races_api_no_traffic" {
  count        = var.alert_email != "" ? 1 : 0
  project      = var.project_id
  display_name = "races-api No Traffic (${var.environment})"
  combiner     = "OR"

  conditions {
    display_name = "Request count = 0 for 10 minutes"

    condition_absent {
      filter   = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = \"races-api-${var.environment}\" AND metric.type = \"run.googleapis.com/request_count\""
      duration = "600s"

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_COUNT"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.labels.service_name"]
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]

  alert_strategy {
    auto_close = "604800s"
  }

  depends_on = [google_monitoring_notification_channel.email]
}

# Alert: races-api p95 latency > 2 seconds sustained for 5 minutes
resource "google_monitoring_alert_policy" "races_api_latency" {
  count        = var.alert_email != "" ? 1 : 0
  project      = var.project_id
  display_name = "races-api High Latency (${var.environment})"
  combiner     = "OR"

  conditions {
    display_name = "p95 latency > 2s for 5 minutes"

    condition_threshold {
      filter          = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = \"races-api-${var.environment}\" AND metric.type = \"run.googleapis.com/request_latencies\""
      duration        = "300s"
      comparison      = "COMPARISON_GT"
      threshold_value = 2000

      aggregations {
        alignment_period     = "60s"
        per_series_aligner   = "ALIGN_PERCENTILE_95"
        cross_series_reducer = "REDUCE_MAX"
        group_by_fields      = ["resource.labels.service_name"]
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]

  alert_strategy {
    auto_close = "604800s"
  }

  depends_on = [google_monitoring_notification_channel.email]
}

# ---------------------------------------------------------------------------
# Cloud Monitoring — pipeline Cloud Run Job (runner="cloud_run")
# Covers only the one-shot Cloud Run Job path. It does NOT cover
# runner="local" (the permanent Docker worker) — see the `local_worker_stale`
# alert further below for that runner instead.
# ---------------------------------------------------------------------------

# max_retries = 0 (infra/pipeline-job.tf), so one failed attempt is one failed race run.
resource "google_monitoring_alert_policy" "pipeline_job_failures" {
  count        = var.alert_email != "" ? 1 : 0
  project      = var.project_id
  display_name = "pipeline-job Execution Failures (${var.environment})"
  combiner     = "OR"

  conditions {
    display_name = "Failed task attempts > 0 in 15 minutes"

    condition_threshold {
      filter          = "resource.type = \"cloud_run_job\" AND resource.labels.job_name = \"pipeline-job-${var.environment}\" AND metric.type = \"run.googleapis.com/job/completed_task_attempt_count\" AND metric.labels.result = \"failed\""
      duration        = "0s"
      comparison      = "COMPARISON_GT"
      threshold_value = 0

      aggregations {
        alignment_period     = "900s"
        per_series_aligner   = "ALIGN_COUNT"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.labels.job_name"]
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]

  alert_strategy {
    auto_close = "604800s"
  }

  depends_on = [google_monitoring_notification_channel.email]
}

# ---------------------------------------------------------------------------
# Cloud Monitoring — Firestore `pipeline_queue` backlog depth
#
# The metric parses the exact `pipeline_queue_depth pending=N running=N` line that
# get_queue() logs in services/races-api/routers/queue.py; changing it breaks the
# alert. The scheduler job below keeps the line flowing when no dashboard is open.
# ---------------------------------------------------------------------------

resource "google_logging_metric" "pipeline_queue_pending_depth" {
  count       = var.alert_email != "" ? 1 : 0
  name        = "pipeline_queue_pending_depth-${var.environment}"
  project     = var.project_id
  description = "Extracted 'pending' count from races-api's pipeline_queue_depth log line (services/races-api/routers/queue.py get_queue())."
  filter      = "resource.type = \"cloud_run_revision\" AND resource.labels.service_name = \"races-api-${var.environment}\" AND textPayload =~ \"pipeline_queue_depth pending=[0-9]+\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "DISTRIBUTION"
    unit        = "1"
  }

  value_extractor = "REGEXP_EXTRACT(textPayload, \"pipeline_queue_depth pending=(\\\\d+)\")"

  bucket_options {
    linear_buckets {
      num_finite_buckets = 64
      width              = 5
      offset             = 0
    }
  }
}

# Polls GET /api/queue, the only route that accepts this OIDC token
# (services/races-api/auth.py verify_token_or_scheduler). The audience is computed
# because races-api needs it as an env var, and reading its own .uri would be a cycle.
locals {
  races_api_oidc_audience = "https://races-api-${var.environment}-${data.google_project.project.number}.${var.region}.run.app"
}

resource "google_service_account" "queue_backlog_scheduler" {
  project      = var.project_id
  account_id   = "queue-backlog-sched-${var.environment}"
  display_name = "SmarterVote queue backlog scheduler (${var.environment})"
  description  = "Identity Cloud Scheduler signs OIDC tokens as when polling races-api GET /api/queue. Holds no IAM roles; races-api trusts it for that one read-only route."
}

resource "google_cloud_scheduler_job" "queue_backlog_check" {
  count       = var.alert_email != "" ? 1 : 0
  project     = var.project_id
  region      = var.region
  name        = "queue-backlog-check-${var.environment}"
  description = "Periodically hits races-api /api/queue so the pipeline_queue_depth log line (and the backlog alert built on it) keeps flowing even when no admin has the dashboard open."
  schedule    = "*/5 * * * *"
  time_zone   = "Etc/UTC"

  http_target {
    uri         = "${google_cloud_run_v2_service.races_api.uri}/api/queue?active_only=true"
    http_method = "GET"

    oidc_token {
      service_account_email = google_service_account.queue_backlog_scheduler.email
      audience              = local.races_api_oidc_audience
    }
  }

  retry_config {
    retry_count = 1
  }

  depends_on = [google_project_service.apis, google_cloud_run_v2_service.races_api]
}

# The threshold of 15 is an estimate, not derived from measured backlogs.
resource "google_monitoring_alert_policy" "queue_backlog_elevated" {
  count        = var.alert_email != "" ? 1 : 0
  project      = var.project_id
  display_name = "pipeline_queue Backlog Elevated (${var.environment})"
  combiner     = "OR"

  conditions {
    display_name = "Pending queue depth > 15 sustained for 30 minutes"

    condition_threshold {
      filter          = "resource.type = \"cloud_run_revision\" AND metric.type = \"logging.googleapis.com/user/${google_logging_metric.pipeline_queue_pending_depth[0].name}\""
      duration        = "1800s"
      comparison      = "COMPARISON_GT"
      threshold_value = 15

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_MEAN"
        cross_series_reducer = "REDUCE_MAX"
        group_by_fields      = ["resource.labels.service_name"]
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]

  alert_strategy {
    auto_close = "604800s"
  }

  depends_on = [google_monitoring_notification_channel.email, google_logging_metric.pipeline_queue_pending_depth]
}

# ---------------------------------------------------------------------------
# Cloud Monitoring — stale local Docker worker (runner="local")
#
# Backed by the heartbeat pipeline_client/worker.py writes to Cloud Logging. It shows
# the process is polling, not that it runs current code. The workstation's ADC identity
# needs roles/logging.logWriter, not granted here; without it a live worker looks dead.
# ---------------------------------------------------------------------------

resource "google_logging_metric" "pipeline_worker_heartbeat" {
  count       = var.alert_email != "" ? 1 : 0
  name        = "pipeline_worker_heartbeat-${var.environment}"
  project     = var.project_id
  description = "Counts pipeline_worker_heartbeat log entries emitted by the long-lived local Docker worker (pipeline_client/worker.py)."
  filter      = "logName = \"projects/${var.project_id}/logs/pipeline-worker-heartbeat\" AND jsonPayload.event = \"pipeline_worker_heartbeat\""

  metric_descriptor {
    metric_kind = "DELTA"
    value_type  = "INT64"
    unit        = "1"
  }
}

# The heartbeat interval defaults to 5 minutes (WORKER_HEARTBEAT_SECONDS).
resource "google_monitoring_alert_policy" "local_worker_stale" {
  count        = var.alert_email != "" ? 1 : 0
  project      = var.project_id
  display_name = "Local Pipeline Worker Stale (${var.environment})"
  combiner     = "OR"

  conditions {
    display_name = "No pipeline_worker_heartbeat log entries for 1 hour"

    condition_absent {
      filter   = "metric.type = \"logging.googleapis.com/user/${google_logging_metric.pipeline_worker_heartbeat[0].name}\""
      duration = "3600s"

      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_COUNT"
        cross_series_reducer = "REDUCE_SUM"
      }
    }
  }

  notification_channels = [google_monitoring_notification_channel.email[0].id]

  alert_strategy {
    auto_close = "604800s"
  }

  depends_on = [google_monitoring_notification_channel.email, google_logging_metric.pipeline_worker_heartbeat]
}
