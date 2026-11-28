variable "db_password" {
  type      = string
  sensitive = true
}

resource "aws_db_subnet_group" "probe" {
  name       = "p0-tf-subnets"
  subnet_ids = [aws_subnet.a.id, aws_subnet.b.id]
}

resource "aws_db_parameter_group" "probe" {
  name   = "p0-tf-pg15"
  family = "postgres15"
  parameter {
    name         = "rds.logical_replication"
    value        = "1"
    apply_method = "pending-reboot"
  }
}

resource "aws_db_instance" "probe" {
  identifier             = "p0-tf-rds"
  engine                 = "postgres"
  engine_version         = "15"
  instance_class         = "db.t3.micro"
  allocated_storage      = 20
  db_name                = "loan"
  username               = "probe_admin"
  password               = var.db_password
  db_subnet_group_name   = aws_db_subnet_group.probe.name
  parameter_group_name   = aws_db_parameter_group.probe.name
  vpc_security_group_ids = [aws_security_group.probe.id]
  skip_final_snapshot    = true
}
