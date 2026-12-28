# Every percentile and rate as its own always-visible line, nothing to configure per view: a
# percentile is a statistic CloudWatch applies to raw data points, so it cannot be a standalone
# metric, but a widget pre-configured with several stat lines is a standing artifact anyone can
# open. Body structure: a no-dimension metric entry is `[Namespace, MetricName]`, and a per-line
# override is a trailing object `{ "stat": "p95", "label": "p95" }`.
#
# Widget periods follow observability.tf's alarms (1h uploads and indexing / 15m search) rather
# than a flat 300s: a percentile over one or two samples is noise, and uploads are far rarer
# than searches.
#
# Every metric `observability.tf` publishes appears here, with or without an alarm: a filter with
# neither is one nobody will find without knowing it exists.

locals {
  ns = "RagDocuments/${var.env}"
}

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = "rag-documents-${var.env}"

  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric", x = 0, y = 0, width = 12, height = 6
        properties = {
          title  = "Ingest — upload accepted to searchable, by percentile; one run's part beside it"
          region = var.aws_region
          view   = "timeSeries"
          period = var.ingest_metric_period_seconds # rare event — needs a wide window per percentile point
          metrics = [
            [local.ns, "IngestDurationMs", { stat = "p50", label = "p50" }],
            [local.ns, "IngestDurationMs", { stat = "p90", label = "p90" }],
            [local.ns, "IngestDurationMs", { stat = "p95", label = "p95 (INGEST_P95_BUDGET alarm)" }],
            [local.ns, "IngestDurationMs", { stat = "p99", label = "p99" }],
            # The gap between the two p95s is the queue's wait and the retries' pauses.
            [local.ns, "IndexingDurationMs", { stat = "p95", label = "one run, p95" }],
          ]
          annotations = {
            horizontal = [{ value = var.ingest_p95_budget_ms, label = "INGEST_P95_BUDGET", color = "#d62728" }]
          }
        }
      },
      {
        type = "metric", x = 12, y = 0, width = 12, height = 6
        properties = {
          title  = "Accepting an upload (create+replace), by percentile"
          region = var.aws_region
          view   = "timeSeries"
          period = var.ingest_metric_period_seconds
          metrics = [
            [local.ns, "AcceptDurationMs", { stat = "p50", label = "p50" }],
            [local.ns, "AcceptDurationMs", { stat = "p90", label = "p90" }],
            [local.ns, "AcceptDurationMs", { stat = "p95", label = "p95 (ACCEPT_P95_BUDGET alarm)" }],
            [local.ns, "AcceptDurationMs", { stat = "p99", label = "p99" }],
          ]
          annotations = {
            horizontal = [{ value = var.accept_p95_budget_ms, label = "ACCEPT_P95_BUDGET", color = "#d62728" }]
          }
        }
      },
      {
        type = "metric", x = 0, y = 6, width = 12, height = 6
        properties = {
          title  = "Search duration, by percentile"
          region = var.aws_region
          view   = "timeSeries"
          period = var.search_metric_period_seconds
          metrics = [
            [local.ns, "SearchDurationMs", { stat = "p50", label = "p50" }],
            [local.ns, "SearchDurationMs", { stat = "p90", label = "p90" }],
            [local.ns, "SearchDurationMs", { stat = "p95", label = "p95 (SEARCH_P95_BUDGET alarm)" }],
            [local.ns, "SearchDurationMs", { stat = "p99", label = "p99" }],
          ]
          annotations = {
            horizontal = [{ value = var.search_p95_budget_ms, label = "SEARCH_P95_BUDGET", color = "#d62728" }]
          }
        }
      },
      {
        type = "metric", x = 12, y = 6, width = 12, height = 6
        properties = {
          title  = "Success rate (%) — ingest (accepted and indexed, a refused file aside), searches"
          region = var.aws_region
          view   = "timeSeries"
          # No single widget-level period: uploads and search need different windows (mixed in
          # one widget), so each metric below sets its own period explicitly.
          yAxis = { left = { min = 0, max = 100 } }
          metrics = [
            [local.ns, "IngestSuccessCount", { id = "is1", visible = false, stat = "Sum", period = var.ingest_metric_period_seconds }],
            [local.ns, "IngestFailureCount", { id = "if1", visible = false, stat = "Sum", period = var.ingest_metric_period_seconds }],
            [{ expression = "(is1/(is1+if1))*100", label = "SuccessIngestRate", id = "ir" }], # no period here — inherits from is1/if1's own periods, which is all "expression" entries document supporting
            [local.ns, "SearchCount", { id = "ss1", visible = false, stat = "Sum", period = var.search_metric_period_seconds }],
            [local.ns, "SearchFailureCount", { id = "sf1", visible = false, stat = "Sum", period = var.search_metric_period_seconds }],
            [{ expression = "(ss1/(ss1+sf1))*100", label = "SuccessSearchRate", id = "sr" }], # no period — same reasoning as "ir" above
          ]
          annotations = {
            horizontal = [{ value = var.success_rate_threshold_percent, label = "alarm threshold", color = "#d62728" }]
          }
        }
      },
      {
        type = "metric", x = 0, y = 12, width = 12, height = 6
        properties = {
          title  = "Volume — writes, searches and indexing runs"
          region = var.aws_region
          view   = "timeSeries"
          stat   = "Sum"
          period = 300
          metrics = [
            # All three writes: created-alone reads as growth that is not happening once a
            # caller starts replacing documents in place.
            [local.ns, "DocumentCreatedCount", { label = "Documents created" }],
            [local.ns, "DocumentReplacedCount", { label = "Documents replaced" }],
            [local.ns, "DocumentDeletedCount", { label = "Documents deleted" }],
            [local.ns, "SearchCount", { label = "Searches run" }],
            # Any outcome, `skipped` included: what says a worker is running at all.
            [local.ns, "TaskLineCount", { label = "Indexing runs (any outcome)" }],
          ]
        }
      },
      {
        type = "metric", x = 12, y = 12, width = 12, height = 6
        properties = {
          title  = "Uploads accepted and never finished (alarm: worker down, or tasks lost)"
          region = var.aws_region
          view   = "timeSeries"
          period = var.unfinished_window_seconds
          metrics = [
            [local.ns, "UploadAcceptedCount", { id = "ua", stat = "Sum", label = "Uploads accepted" }],
            [local.ns, "TaskLineCount", { id = "uf", stat = "Sum", label = "Indexing runs" }],
            [{ expression = "IF(ua > 0 AND uf == 0, 1, 0)", label = "Unfinished (alarm when 1)", id = "uu" }],
          ]
        }
      },
      {
        type = "metric", x = 0, y = 36, width = 12, height = 6
        properties = {
          title  = "Lost uploads — accepted and never settled, over the dashboard's range"
          region = var.aws_region
          # One number for the whole range: each accepted upload settles once, so what was
          # accepted and not settled is lost. Read over a range no upload was in flight across
          # at either end (observability.tf, "Lost uploads").
          view                 = "singleValue"
          setPeriodToTimeRange = true
          metrics = [
            [local.ns, "UploadAcceptedCount", { id = "la", stat = "Sum", label = "Accepted" }],
            [local.ns, "UploadSettledCount", { id = "ls", stat = "Sum", label = "Settled" }],
            [{ expression = "la - ls", label = "Lost", id = "lost" }],
          ]
        }
      },
      {
        type = "metric", x = 0, y = 18, width = 12, height = 6
        properties = {
          title  = "Failures — 5xx (requests and runs), dead-lettered tasks, rate limit, auth"
          region = var.aws_region
          view   = "timeSeries"
          stat   = "Sum"
          period = 300
          metrics = [
            [local.ns, "Http5xxCount", { label = "5xx / InternalError" }],
            [local.ns, "TaskDeadLetteredCount", { label = "Tasks dead-lettered (alarm)" }],
            [local.ns, "RateLimitFailureCount", { label = "Rate-limited" }],
            [local.ns, "AuthFailureCount", { label = "Auth failures" }],
          ]
        }
      },
      {
        type = "metric", x = 12, y = 18, width = 12, height = 6
        properties = {
          title  = "Indexing — chunk count (p95), reruns, time-limit hits"
          region = var.aws_region
          view   = "timeSeries"
          period = var.ingest_metric_period_seconds
          metrics = [
            [local.ns, "IndexingChunkCount", { stat = "p95", label = "Chunk count p95 (MAX_CHUNKS_PER_DOCUMENT proxy)" }],
            [local.ns, "IndexingRerunCount", { stat = "Sum", label = "Runs after a killed one (attempt > 1)", yAxis = "right" }],
            [local.ns, "IndexingTimedOutCount", { stat = "Sum", label = "Runs past INDEXING_TIME_LIMIT", yAxis = "right" }],
          ]
        }
      },
      {
        type = "metric", x = 0, y = 24, width = 12, height = 6
        properties = {
          title  = "Indexing stage breakdown (p95) — where the run's time goes"
          region = var.aws_region
          view   = "timeSeries"
          period = var.ingest_metric_period_seconds
          stat   = "p95"
          # Stacked: the four stages sum to the run's duration, so the reading is which band
          # grew.
          stacked = true
          metrics = [
            [local.ns, "IndexingStageMsParse", { label = "parse" }],
            [local.ns, "IndexingStageMsChunk", { label = "chunk" }],
            [local.ns, "IndexingStageMsEmbed", { label = "embed" }],
            [local.ns, "IndexingStageMsPersist", { label = "persist" }],
          ]
          annotations = {
            horizontal = [{ value = var.ingest_p95_budget_ms, label = "INGEST_P95_BUDGET", color = "#d62728" }]
          }
        }
      },
      {
        type = "metric", x = 12, y = 24, width = 12, height = 6
        properties = {
          title  = "Search quality — top_score and result rate"
          region = var.aws_region
          view   = "timeSeries"
          period = var.search_metric_period_seconds
          # Two units in one widget: a score distribution drifting down together with the
          # result rate is the calibration signal, and split across two widgets it is missed.
          yAxis = { left = { min = 0, max = 1 }, right = { min = 0, max = 100 } }
          metrics = [
            [local.ns, "SearchTopScore", { stat = "p50", label = "top_score p50" }],
            [local.ns, "SearchTopScore", { stat = "p90", label = "top_score p90" }],
            [local.ns, "SearchTopScore", { stat = "p10", label = "top_score p10" }],
            [local.ns, "SearchCount", { id = "sc", visible = false, stat = "Sum" }],
            [local.ns, "EmptySearchCount", { id = "es", visible = false, stat = "Sum" }],
            # No standing metric: a filter turns a line into a number and cannot divide one
            # metric by another, so the ratio exists only as math.
            [{ expression = "((sc-es)/sc)*100", label = "Result rate %", id = "rr", yAxis = "right" }],
          ]
          # No `SIMILARITY_THRESHOLD` reference line: it is an application constant, and a
          # Terraform copy would drift the first time the real one is calibrated. The p95
          # budgets are mirrored only because an alarm needs its threshold here.
        }
      },
      {
        type = "metric", x = 0, y = 30, width = 12, height = 6
        properties = {
          title  = "Refusals this service owns"
          region = var.aws_region
          view   = "timeSeries"
          stat   = "Sum"
          period = 300
          metrics = [
            # Separate from the platform's 5xx/rate-limit/auth widget: these say something
            # about the caller's integration, not about the service's health.
            [local.ns, "RefusedTooLargeCount", { label = "413 — body/file too large" }],
            [local.ns, "RefusedMediaTypeCount", { label = "415 — MIME outside the whitelist" }],
            [local.ns, "RefusedParseCount", { label = "failed — the worker could not parse the file" }],
            [local.ns, "MissingRequestIdCount", { label = "422 — no X-Request-ID (bypassing the gateway)" }],
          ]
        }
      },
      {
        type = "metric", x = 12, y = 30, width = 12, height = 6
        properties = {
          title  = "Process warm-up (startup_completed) — the application and the worker"
          region = var.aws_region
          view   = "timeSeries"
          # Maximum, not an average: a process starts once, and what matters is the worst
          # start in the window — the wait the deploy's smoke check has to outlast.
          stat   = "Maximum"
          period = 300
          metrics = [
            [local.ns, "StartupDurationMs", { label = "Model load + guards" }],
          ]
        }
      },
    ]
  })
}
