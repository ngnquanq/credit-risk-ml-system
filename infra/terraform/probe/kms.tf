resource "aws_kms_key" "probe" {
  description         = "p0 probe key"
  enable_key_rotation = true
}

resource "aws_kms_alias" "probe" {
  name          = "alias/p0-tf"
  target_key_id = aws_kms_key.probe.key_id
}
