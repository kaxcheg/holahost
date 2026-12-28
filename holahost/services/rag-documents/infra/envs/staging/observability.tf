# This service's own metrics — everything that has to know a route or a domain field. The
# platform half (log group, alert topic, 5xx, auth failures, rate-limit refusals) comes from
# `module.platform`; these publish into its namespace and alarm through its topic.
#
# `route` has THREE FORMATS, and the filters below depend on the difference:
#   - success: a bare route TEMPLATE, no prefix — "POST /documents", "PUT /documents/{id}".
#   - failure: the RESOLVED path, with the /api/rag-documents prefix and a real id.
#   The prefix never appears on a success line, so its presence alone identifies a failure.
#   - a worker's run: "TASK index_document", whatever its outcome — it has no path to resolve,
#     so for tasks the outcome is read from `outcome`.
#
# An upload writes two lines that answer different questions: the request's says it was
# ACCEPTED (and how long that took), the task's says what BECAME of it. With every file
# failing in the worker every request still succeeds, so the upload metrics cannot stand in
# for the indexing ones.
#
# The upload-level metrics — time to searchable, the ingest success rate, settled uploads —
# count a run's lines with `redriven` false only. A task moved back from the dead-letter queue
# by hand belongs to an upload already counted when it was dead-lettered; its run after the
# move is told apart in its line (`redriven: true`) so as not to count it twice.
#
# A refusal's line carries `level`: ERROR for a 5xx, WARNING for a 4xx. The success rates count
# only the 5xx as failures — a 4xx is the caller's (a file too large, a document not ready, a
# rate limit), and says nothing of whether the service works.
#
# `outcome` mixes error identities (an exception class's own name) with bare numeric
# statuses. Specific values match cleanly; "all 4xx" does not, since the identities share no
# prefix — so the failure-rate metrics are built from the route format instead.
#
# The literals are this service's contract, copied: an error class renamed in the code and
# not here stops matching silently, and `treat_missing_data = "notBreaching"` then reads the
# dead metric as health.
#
# p50/p90/p95/p99 are not separate metrics: the duration metrics carry the raw data points,
# and a percentile is computed from them at alarm time.
#
# Percentile and ratio alarms use their own period (1h ingest / 15m search): a "p95" over one
# or two samples is noise, and ingest is structurally rarer than search.
# `datapoints_to_alarm` tolerates one sparse window rather than resetting on any gap.

# ---- Duration ---------------------------------------------------------------------------------
# Ingest is what the caller waits for: from the upload's acceptance to its document being
# searchable — the wait in the queue, every run and every retry's pause included. The run's line
# measures it (`since_accepted_ms`) from the stamp the publisher put in the message. Accepting
# and one run are its two parts, kept as metrics of their own: the first is what the request
# answers in, the second what the worker spends; the queue's wait is ingest minus the runs.

resource "aws_cloudwatch_log_metric_filter" "ingest_duration" {
  name           = "rag-documents-${var.env}-ingest-duration"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.route = \"TASK index_document\" && $.outcome = \"success\" && $.redriven IS FALSE }"

  metric_transformation {
    name      = "IngestDurationMs"
    namespace = module.platform.metric_namespace
    value     = "$.since_accepted_ms"
  }
}

resource "aws_cloudwatch_metric_alarm" "ingest_p95" {
  alarm_name          = "rag-documents-${var.env}-ingest-p95"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 3
  datapoints_to_alarm = 2 # 2 of 3 windows, not strictly consecutive — tolerant of one sparse/gap window
  metric_name         = aws_cloudwatch_log_metric_filter.ingest_duration.metric_transformation[0].name
  namespace           = aws_cloudwatch_log_metric_filter.ingest_duration.metric_transformation[0].namespace
  period              = var.ingest_metric_period_seconds
  extended_statistic  = "p95"
  threshold           = var.ingest_p95_budget_ms
  alarm_description   = "p95 of an upload's time from acceptance to searchable exceeds INGEST_P95_BUDGET — a backlog in the queue, slow runs, or a database the runs keep being retried for."
  alarm_actions       = [module.platform.alerts_topic_arn]
  treat_missing_data  = "notBreaching"
}

resource "aws_cloudwatch_log_metric_filter" "accept_duration" {
  name           = "rag-documents-${var.env}-accept-duration"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && ($.route = \"POST /documents\" || $.route = \"PUT /documents/{id}\") }"

  metric_transformation {
    name      = "AcceptDurationMs"
    namespace = module.platform.metric_namespace
    value     = "$.duration_ms"
  }
}

resource "aws_cloudwatch_metric_alarm" "accept_p95" {
  alarm_name          = "rag-documents-${var.env}-accept-p95"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 3
  datapoints_to_alarm = 2 # same sparse-data tolerance as ingest_p95 — same period, same reasoning
  metric_name         = aws_cloudwatch_log_metric_filter.accept_duration.metric_transformation[0].name
  namespace           = aws_cloudwatch_log_metric_filter.accept_duration.metric_transformation[0].namespace
  period              = var.ingest_metric_period_seconds
  extended_statistic  = "p95"
  threshold           = var.accept_p95_budget_ms
  alarm_description   = "p95 of accepting an upload (create/replace) exceeds ACCEPT_P95_BUDGET — a slow broker or a slow write of the file."
  alarm_actions       = [module.platform.alerts_topic_arn]
  treat_missing_data  = "notBreaching"
}

# No alarm: a slow run shows in ingest, which it is part of. Read against IngestDurationMs, it
# says whether the time goes to the runs or to the queue.
resource "aws_cloudwatch_log_metric_filter" "indexing_duration" {
  name           = "rag-documents-${var.env}-indexing-duration"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.route = \"TASK index_document\" && $.outcome = \"success\" }"

  metric_transformation {
    name      = "IndexingDurationMs"
    namespace = module.platform.metric_namespace
    value     = "$.duration_ms"
  }
}

resource "aws_cloudwatch_log_metric_filter" "search_duration" {
  name           = "rag-documents-${var.env}-search-duration"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && $.route = \"POST /documents/{id}/search\" }"

  metric_transformation {
    name      = "SearchDurationMs"
    namespace = module.platform.metric_namespace
    value     = "$.duration_ms"
  }
}

resource "aws_cloudwatch_metric_alarm" "search_p95" {
  alarm_name          = "rag-documents-${var.env}-search-p95"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 4
  datapoints_to_alarm = 3 # 3 of 4 windows, not strictly consecutive — tolerant of one sparse/gap window
  metric_name         = aws_cloudwatch_log_metric_filter.search_duration.metric_transformation[0].name
  namespace           = aws_cloudwatch_log_metric_filter.search_duration.metric_transformation[0].namespace
  period              = var.search_metric_period_seconds
  extended_statistic  = "p95"
  threshold           = var.search_p95_budget_ms
  alarm_description   = "p95 search duration exceeds SEARCH_P95_BUDGET."
  alarm_actions       = [module.platform.alerts_topic_arn]
  treat_missing_data  = "notBreaching"
}

# ---- Indexing stage breakdown (stage_ms) -------------------------------------------------------
# One metric per stage rather than one filter with four transformations: a metric filter's value
# is a single JSON selector, so the stages are four series by construction. Nested selectors
# (`$.stage_ms.parse`) are what the task's line carries — the task's stage timer writes the four
# keys as one object, `persist` booked as the remainder, so the four series can be read against
# IndexingDurationMs directly.
#
# On the task's successful line only: a request accepting an upload runs no stage.

resource "aws_cloudwatch_log_metric_filter" "indexing_stage_ms" {
  for_each = toset(["parse", "chunk", "embed", "persist"])

  name           = "rag-documents-${var.env}-indexing-stage-${each.key}"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.route = \"TASK index_document\" && $.outcome = \"success\" }"

  metric_transformation {
    name      = "IndexingStageMs${title(each.key)}"
    namespace = module.platform.metric_namespace
    value     = "$.stage_ms.${each.key}"
  }
}

# ---- top_score distribution --------------------------------------------------------------------
# Gated on `$.hits > 0`, not on the presence of `top_score`: `_log_success` sets
# `top_score=result.hits[0].score if result.hits else None`, so the two conditions are the same
# condition — and `hits` is an ordinary number the filter syntax handles without relying on how a
# JSON null interacts with an existence match.

resource "aws_cloudwatch_log_metric_filter" "search_top_score" {
  name           = "rag-documents-${var.env}-search-top-score"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && $.route = \"POST /documents/{id}/search\" && $.hits > 0 }"

  metric_transformation {
    name      = "SearchTopScore"
    namespace = module.platform.metric_namespace
    value     = "$.top_score"
  }
}

# ---- Volume / adoption (business-facing — legible to a non-developer) --------------------------

resource "aws_cloudwatch_log_metric_filter" "document_created" {
  name           = "rag-documents-${var.env}-document-created"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && $.route = \"POST /documents\" }"

  metric_transformation {
    name      = "DocumentCreatedCount"
    namespace = module.platform.metric_namespace
    value     = "1"
  }
}

resource "aws_cloudwatch_log_metric_filter" "search_count" {
  name           = "rag-documents-${var.env}-search-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && $.route = \"POST /documents/{id}/search\" }"

  metric_transformation {
    name          = "SearchCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

# ---- Empty-search ratio (proxy for SIMILARITY_THRESHOLD miscalibration) ------------------------

resource "aws_cloudwatch_log_metric_filter" "empty_search" {
  name           = "rag-documents-${var.env}-empty-search"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && $.route = \"POST /documents/{id}/search\" && $.hits = 0 }"

  metric_transformation {
    name      = "EmptySearchCount"
    namespace = module.platform.metric_namespace
    value     = "1"
  }
}

# ---- Chunk-count distribution ------------------------------------------------------------------
# From the task's line: an accepted upload has no chunks yet.

resource "aws_cloudwatch_log_metric_filter" "indexing_chunk_count" {
  name           = "rag-documents-${var.env}-indexing-chunk-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.route = \"TASK index_document\" && $.outcome = \"success\" }"

  metric_transformation {
    name      = "IndexingChunkCount"
    namespace = module.platform.metric_namespace
    value     = "$.chunk_count"
  }
}

# ---- Success-rate alarms (metric math: success / (success + failure) * 100) -------------------
# A request's failure is told by ROUTE FORMAT (the resolved-path /api/rag-documents/... shape,
# which only a refusal's line carries) together with `level = "ERROR"` — a 5xx.
#
# search's failure route has the document_id embedded IN THE MIDDLE ("POST /api/rag-documents/
# documents/<uuid>/search") — CloudWatch's plain `*` wildcard is only documented with prefix/
# suffix examples (e.g. "123.123.*"), not confirmed for a middle-of-string position, so this uses
# regex (%...%, confirmed unambiguous for substring matching per AWS's own example
# `{ $.eventType = %Trail% }`) instead of risking an unverified `*` placement.
#
# default_value, on every filter feeding a success-rate alarm: a metric filter publishes a
# datapoint only when its pattern MATCHES, so without this a series with no matches in a period
# is not "0", it is absent — and `(success/(success+failure))*100` over an absent operand yields
# no value at all, leaving the alarm in INSUFFICIENT_DATA which `treat_missing_data =
# "notBreaching"` then reads as healthy. That silences the alarm in BOTH the states it exists to
# distinguish: a total outage (no `success` datapoints) and, in reverse, ordinary healthy traffic
# (no `failure` datapoints). `default_value = 0` emits an explicit 0 for every non-matching log
# event, so both operands always have datapoints whenever the app logs anything at all.

# ---- Ingest success rate -----------------------------------------------------------------------
# One rate over accepting and indexing together: of the uploads the service could have made
# searchable, the share it did. Success is a run that indexed. Failure is the service's at
# either end — a request answered 5xx (a broker that refused the task, a defect), a run that hit
# its time limit or its attempt cap or a defect, a task dead-lettered.
#
# On neither side: a refusal of the file (it does not parse, holds no text, is too long — the
# caller's file, not the service's failure), a 4xx of the request, `skipped` (a superseded or
# repeated task is no outcome of its upload), and `StorageUnavailableError` /
# `ConcurrentUpdateError` (the database was away for that run; Celery runs its task again).

resource "aws_cloudwatch_log_metric_filter" "ingest_success_count" {
  name           = "rag-documents-${var.env}-ingest-success-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.route = \"TASK index_document\" && $.outcome = \"success\" && $.redriven IS FALSE }"

  metric_transformation {
    name          = "IngestSuccessCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_log_metric_filter" "ingest_failure_count" {
  name           = "rag-documents-${var.env}-ingest-failure-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ ($.event = \"op_completed\" && $.level = \"ERROR\" && ($.route = \"POST /api/rag-documents/documents\" || $.route = \"PUT /api/rag-documents/documents/*\")) || ($.event = \"op_completed\" && $.route = \"TASK index_document\" && $.redriven IS FALSE && ($.outcome = \"IndexingTimedOutError\" || $.outcome = \"IndexingAttemptsExhaustedError\" || $.outcome = \"InternalError\")) || ($.event = \"task_dead_lettered\" && $.redriven IS FALSE) }"

  metric_transformation {
    name          = "IngestFailureCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_metric_alarm" "success_ingest_rate" {
  alarm_name          = "rag-documents-${var.env}-success-ingest-rate"
  comparison_operator = "LessThanThreshold"
  evaluation_periods  = 3
  datapoints_to_alarm = 2 # same sparse-data tolerance as ingest_p95 — same period, same reasoning
  threshold           = var.success_rate_threshold_percent
  alarm_description   = "The share of uploads the service made searchable — accepting and indexing together, a refused file aside — dropped below the threshold."
  alarm_actions       = [module.platform.alerts_topic_arn]
  treat_missing_data  = "notBreaching"

  metric_query {
    id          = "rate"
    expression  = "(success/(success+failure))*100"
    label       = "SuccessIngestRate"
    return_data = "true"
  }
  metric_query {
    id = "success"
    metric {
      metric_name = aws_cloudwatch_log_metric_filter.ingest_success_count.metric_transformation[0].name
      namespace   = aws_cloudwatch_log_metric_filter.ingest_success_count.metric_transformation[0].namespace
      period      = var.ingest_metric_period_seconds
      stat        = "Sum"
    }
  }
  metric_query {
    id = "failure"
    metric {
      metric_name = aws_cloudwatch_log_metric_filter.ingest_failure_count.metric_transformation[0].name
      namespace   = aws_cloudwatch_log_metric_filter.ingest_failure_count.metric_transformation[0].namespace
      period      = var.ingest_metric_period_seconds
      stat        = "Sum"
    }
  }
}

# ---- Uploads accepted and never finished -------------------------------------------------------
# The only thing that notices a worker that is not running, or a queue that lost its tasks:
# neither writes a line, the health route stays green, and callers see only `pending`. Upload
# lines were written in the window and no task line was — of any outcome, `skipped` included,
# since any line says a worker is running. The window outlasts a run, so a healthy worker
# always writes its line inside it; an upload accepted at a window's very end whose line lands
# in the next one, with nothing else running, is the one false alarm this can give.

resource "aws_cloudwatch_log_metric_filter" "upload_accepted_count" {
  name           = "rag-documents-${var.env}-upload-accepted-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && ($.route = \"POST /documents\" || $.route = \"PUT /documents/{id}\") }"

  metric_transformation {
    name          = "UploadAcceptedCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_log_metric_filter" "task_line_count" {
  name           = "rag-documents-${var.env}-task-line-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.route = \"TASK index_document\" }"

  metric_transformation {
    name          = "TaskLineCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_metric_alarm" "uploads_unfinished" {
  alarm_name          = "rag-documents-${var.env}-uploads-unfinished"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 1
  threshold           = 1
  alarm_description   = "Uploads were accepted and no indexing run wrote a line: the worker is down, or the queue lost its tasks. See the runbook, \"A document stays pending\"."
  alarm_actions       = [module.platform.alerts_topic_arn]
  treat_missing_data  = "notBreaching"

  metric_query {
    id          = "unfinished"
    expression  = "IF(accepted > 0 AND finished == 0, 1, 0)"
    label       = "UploadsUnfinished"
    return_data = "true"
  }
  metric_query {
    id = "accepted"
    metric {
      metric_name = aws_cloudwatch_log_metric_filter.upload_accepted_count.metric_transformation[0].name
      namespace   = aws_cloudwatch_log_metric_filter.upload_accepted_count.metric_transformation[0].namespace
      period      = var.unfinished_window_seconds
      stat        = "Sum"
    }
  }
  metric_query {
    id = "finished"
    metric {
      metric_name = aws_cloudwatch_log_metric_filter.task_line_count.metric_transformation[0].name
      namespace   = aws_cloudwatch_log_metric_filter.task_line_count.metric_transformation[0].namespace
      period      = var.unfinished_window_seconds
      stat        = "Sum"
    }
  }
}

# ---- Lost uploads ------------------------------------------------------------------------------
# An upload is lost when it was accepted and nothing ever settled it: no run of its task ended,
# and its task was not dead-lettered either — the message is gone (the broker's data lost, a
# queue purged or deleted by hand). A task retried while the database is away is not lost: it
# settles when it runs again. Nor is a dead-lettered one: the dead-lettering raises its alarm,
# and an operator moves the task back by hand (`docs/runbook.md`); it counts as settled then,
# and its run after the move — `redriven` — does not count again.
#
# Each accepted upload settles exactly once, so the lost ones over a range are the accepted
# minus the settled (`UploadAcceptedCount - UploadSettledCount`, the dashboard's "Lost uploads").
# Read over a range whose two ends no upload was in flight across; an upload accepted before the
# end and settled after it reads as lost until the range takes its settling in. Three rare cases
# settle what was not accepted, and so can hide a loss: a task whose request failed after its
# message reached the broker — the commit failed after the publish, or the confirmation did not
# come back in time and the request answered 503 while the broker took the message in after all;
# a task published twice — its first attempt
# reached the broker and the confirmation did not come back in time, so the publisher's one more
# attempt sent it again (the second run is `skipped`); and a run redelivered after its line was
# written and before its acknowledgement.
#
# No alarm: a period's difference counts the uploads still in flight at its end. A worker that is
# down, or a queue that lost everything, is `uploads_unfinished`'s.

resource "aws_cloudwatch_log_metric_filter" "upload_settled_count" {
  name           = "rag-documents-${var.env}-upload-settled-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ ($.event = \"op_completed\" && $.route = \"TASK index_document\" && $.redriven IS FALSE && $.outcome != \"StorageUnavailableError\" && $.outcome != \"ConcurrentUpdateError\") || ($.event = \"task_dead_lettered\" && $.redriven IS FALSE) }"

  metric_transformation {
    name          = "UploadSettledCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

# ---- What a run's lines say beyond success -----------------------------------------------------
# No alarm on either: each is ordinary at some rate, and what matters is a change in it.

# Runs that follow one that was killed: a steady non-zero value means the worker is being killed
# under a kind of document, or rollouts keep cutting long runs.
resource "aws_cloudwatch_log_metric_filter" "indexing_rerun" {
  name           = "rag-documents-${var.env}-indexing-rerun"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.route = \"TASK index_document\" && $.attempt > 1 }"

  metric_transformation {
    name          = "IndexingRerunCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

# Documents the limits let in and the worker cannot finish — MAX_CHUNKS_PER_DOCUMENT and the
# time limit disagree.
resource "aws_cloudwatch_log_metric_filter" "indexing_timed_out" {
  name           = "rag-documents-${var.env}-indexing-timed-out"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"IndexingTimedOutError\" }"

  metric_transformation {
    name          = "IndexingTimedOutCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

# A 5xx only: a search for a document not indexed yet (409), not there (404), with no query
# (422) or over the rate limit (429) is answered as the contract says.
resource "aws_cloudwatch_log_metric_filter" "search_failure_count" {
  name           = "rag-documents-${var.env}-search-failure-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.level = \"ERROR\" && $.route = %^POST /api/rag-documents/documents/[^/]+/search$% }"

  metric_transformation {
    name          = "SearchFailureCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_metric_alarm" "success_search_rate" {
  alarm_name          = "rag-documents-${var.env}-success-search-rate"
  comparison_operator = "LessThanThreshold"
  evaluation_periods  = 4
  datapoints_to_alarm = 3 # same sparse-data tolerance as search_p95 — same period, same reasoning
  threshold           = var.success_rate_threshold_percent
  alarm_description   = "Search success rate dropped below the threshold."
  alarm_actions       = [module.platform.alerts_topic_arn]
  treat_missing_data  = "notBreaching"

  metric_query {
    id          = "rate"
    expression  = "(success/(success+failure))*100"
    label       = "SuccessSearchRate"
    return_data = "true"
  }
  metric_query {
    id = "success"
    metric {
      metric_name = aws_cloudwatch_log_metric_filter.search_count.metric_transformation[0].name
      namespace   = aws_cloudwatch_log_metric_filter.search_count.metric_transformation[0].namespace
      period      = var.search_metric_period_seconds
      stat        = "Sum"
    }
  }
  metric_query {
    id = "failure"
    metric {
      metric_name = aws_cloudwatch_log_metric_filter.search_failure_count.metric_transformation[0].name
      namespace   = aws_cloudwatch_log_metric_filter.search_failure_count.metric_transformation[0].namespace
      period      = var.search_metric_period_seconds
      stat        = "Sum"
    }
  }
}

# ---- Refusals this service owns --------------------------------------------------------------
# Identities from this service's own contract, plus the error its edge answers a missing
# X-Request-ID with. No alarm on any: each is ordinary at some rate, and what matters is a change
# in it. `UploadTooLargeError` and `PayloadTooLargeError` share one metric — both answer 413, and
# the question is how often a caller sends too much. `DocumentParseError` arrives on the task's
# lines now — the worker parses — and the filter reads `outcome`, so it counts them there.

resource "aws_cloudwatch_log_metric_filter" "refused_too_large" {
  name           = "rag-documents-${var.env}-refused-too-large"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && ($.outcome = \"UploadTooLargeError\" || $.outcome = \"PayloadTooLargeError\") }"

  metric_transformation {
    name          = "RefusedTooLargeCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_log_metric_filter" "refused_media_type" {
  name           = "rag-documents-${var.env}-refused-media-type"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"UnsupportedMediaTypeError\" }"

  metric_transformation {
    name          = "RefusedMediaTypeCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_log_metric_filter" "refused_parse" {
  name           = "rag-documents-${var.env}-refused-parse"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"DocumentParseError\" }"

  metric_transformation {
    name          = "RefusedParseCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

# Non-zero means a caller is reaching the service without passing through the gateway: every
# intended entry path attaches X-Request-ID unconditionally.
resource "aws_cloudwatch_log_metric_filter" "missing_request_id" {
  name           = "rag-documents-${var.env}-missing-request-id"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"MalformedRequestError\" }"

  metric_transformation {
    name          = "MissingRequestIdCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

# ---- Process warm-up -------------------------------------------------------------------------
# `startup_completed`, not `op_completed`: the model load happens before the process serves
# anything, and it is what the deploy's smoke check waits out. The worker's pool child writes
# one too when it is ready to take tasks.

resource "aws_cloudwatch_log_metric_filter" "startup_duration" {
  name           = "rag-documents-${var.env}-startup-duration"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"startup_completed\" }"

  metric_transformation {
    name      = "StartupDurationMs"
    namespace = module.platform.metric_namespace
    value     = "$.duration_ms"
    unit      = "Milliseconds"
  }
}

# ---- Volume, the two writes the adoption view was missing -------------------------------------

resource "aws_cloudwatch_log_metric_filter" "document_replaced" {
  name           = "rag-documents-${var.env}-document-replaced"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && $.route = \"PUT /documents/{id}\" }"

  metric_transformation {
    name          = "DocumentReplacedCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_log_metric_filter" "document_deleted" {
  name           = "rag-documents-${var.env}-document-deleted"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"op_completed\" && $.outcome = \"success\" && $.route = \"DELETE /documents/{id}\" }"

  metric_transformation {
    name          = "DocumentDeletedCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

# ---- Tasks kept in the dead-letter queue -------------------------------------------------------
# A task the worker could not run — an unknown name, arguments it does not take, a body it cannot
# read, an exception outside its guard — is a release's defect, and RabbitMQ keeps it in
# `indexing.dead` instead of dropping it. One is worth a look: nothing replays it by itself.

resource "aws_cloudwatch_log_metric_filter" "task_dead_lettered_count" {
  name           = "rag-documents-${var.env}-task-dead-lettered-count"
  log_group_name = module.platform.log_group_name
  pattern        = "{ $.event = \"task_dead_lettered\" }"

  metric_transformation {
    name          = "TaskDeadLetteredCount"
    namespace     = module.platform.metric_namespace
    value         = "1"
    default_value = 0
  }
}

resource "aws_cloudwatch_metric_alarm" "task_dead_lettered" {
  alarm_name          = "rag-documents-${var.env}-task-dead-lettered"
  comparison_operator = "GreaterThanOrEqualToThreshold"
  evaluation_periods  = 1
  metric_name         = aws_cloudwatch_log_metric_filter.task_dead_lettered_count.metric_transformation[0].name
  namespace           = aws_cloudwatch_log_metric_filter.task_dead_lettered_count.metric_transformation[0].namespace
  period              = 300
  statistic           = "Sum"
  threshold           = 1
  alarm_description   = "A task the worker could not run was moved to the dead-letter queue. See the runbook, \"A task in the dead-letter queue\"."
  alarm_actions       = [module.platform.alerts_topic_arn]
  treat_missing_data  = "notBreaching"
}
