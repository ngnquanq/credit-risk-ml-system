resource "aws_secretsmanager_secret" "probe" {
  name                    = "p0/tf-secret"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "probe" {
  secret_id     = aws_secretsmanager_secret.probe.id
  secret_string = "not-a-secret-probe-value"
}
