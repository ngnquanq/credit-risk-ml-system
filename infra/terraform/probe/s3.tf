resource "aws_s3_bucket" "probe" {
  bucket = "p0-tf-bucket"
}

resource "aws_s3_bucket_versioning" "probe" {
  bucket = aws_s3_bucket.probe.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "probe" {
  bucket = aws_s3_bucket.probe.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}
