# The lake: S3 for data, query results and audit records, the Glue catalog, and the
# Athena workgroup every query runs in.
#
# The Glue tables are built from the semantic layer files, so the catalog the engine
# sees and the catalog the model is told about are the same list of columns.

locals {
  suffix = var.bucket_suffix == "" ? "" : "-${var.bucket_suffix}"

  semantic_files = [for f in fileset(var.semantic_dir, "*.yaml") : yamldecode(file("${var.semantic_dir}/${f}"))]
  tables         = { for t in flatten([for doc in local.semantic_files : doc.tables]) : t.name => t }

  buckets = {
    lake    = "${var.name_prefix}-lake${local.suffix}"
    results = "${var.name_prefix}-athena-results${local.suffix}"
    audit   = "${var.name_prefix}-audit${local.suffix}"
  }

  sse_algorithm = var.kms_key_arn == null ? "AES256" : "aws:kms"
}

# --- buckets ----------------------------------------------------------------------

resource "aws_s3_bucket" "this" {
  for_each = local.buckets

  bucket        = each.value
  force_destroy = var.force_destroy

  # Object Lock can only be switched on when a bucket is created.
  object_lock_enabled = each.key == "audit" && var.audit_retention_days != null

  tags = var.tags
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each = aws_s3_bucket.this

  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "this" {
  for_each = aws_s3_bucket.this

  bucket = each.value.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = aws_s3_bucket.this

  bucket = each.value.id

  rule {
    bucket_key_enabled = var.kms_key_arn != null

    apply_server_side_encryption_by_default {
      sse_algorithm     = local.sse_algorithm
      kms_master_key_id = var.kms_key_arn
    }
  }
}

# Query results are copies of governed data. They do not need to outlive the answer.
resource "aws_s3_bucket_lifecycle_configuration" "results" {
  bucket = aws_s3_bucket.this["results"].id

  rule {
    id     = "expire-query-results"
    status = "Enabled"

    filter {}

    expiration {
      days = var.result_retention_days
    }

    noncurrent_version_expiration {
      noncurrent_days = 1
    }
  }

  depends_on = [aws_s3_bucket_versioning.this]
}

# Audit records cannot be changed or deleted for the retention period, by anyone.
resource "aws_s3_bucket_object_lock_configuration" "audit" {
  count = var.audit_retention_days == null ? 0 : 1

  bucket = aws_s3_bucket.this["audit"].id

  rule {
    default_retention {
      mode = "COMPLIANCE"
      days = var.audit_retention_days
    }
  }

  depends_on = [aws_s3_bucket_versioning.this]
}

# --- catalog ----------------------------------------------------------------------

resource "aws_glue_catalog_database" "lake" {
  name        = var.database_name
  catalog_id  = var.account_id
  description = "Governed lending data. Queried only through the ask-the-lake workgroup."
  tags        = var.tags
}

resource "aws_glue_catalog_table" "this" {
  for_each = local.tables

  name          = each.key
  database_name = aws_glue_catalog_database.lake.name
  catalog_id    = var.account_id
  description   = each.value.description
  table_type    = "EXTERNAL_TABLE"

  parameters = {
    classification = "parquet"
    EXTERNAL       = "TRUE"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.this["lake"].bucket}/lake/${each.key}/"
    input_format  = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat"
    output_format = "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat"

    ser_de_info {
      serialization_library = "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"
    }

    dynamic "columns" {
      for_each = each.value.columns

      content {
        name    = columns.value.name
        type    = columns.value.type
        comment = columns.value.description
      }
    }
  }
}

# --- workgroup --------------------------------------------------------------------

resource "aws_athena_workgroup" "lake" {
  name          = var.name_prefix
  description   = "Every governed query runs here: fixed result location, bytes-scanned cutoff."
  force_destroy = var.force_destroy

  configuration {
    # Clients cannot choose their own result location or lift the cutoff.
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = var.bytes_scanned_cutoff_per_query

    result_configuration {
      output_location = "s3://${aws_s3_bucket.this["results"].bucket}/results/"

      encryption_configuration {
        encryption_option = var.kms_key_arn == null ? "SSE_S3" : "SSE_KMS"
        kms_key_arn       = var.kms_key_arn
      }
    }
  }

  tags = var.tags
}
