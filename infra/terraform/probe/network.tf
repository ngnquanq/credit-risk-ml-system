resource "aws_vpc" "probe" {
  cidr_block           = "10.50.0.0/16"
  enable_dns_support   = true
  enable_dns_hostnames = true
}

resource "aws_subnet" "a" {
  vpc_id            = aws_vpc.probe.id
  cidr_block        = "10.50.1.0/24"
  availability_zone = "us-east-1a"
}

resource "aws_subnet" "b" {
  vpc_id            = aws_vpc.probe.id
  cidr_block        = "10.50.2.0/24"
  availability_zone = "us-east-1b"
}

resource "aws_security_group" "probe" {
  name   = "p0-tf-sg"
  vpc_id = aws_vpc.probe.id
}

# The emulator admits data-plane connections only if the security group allows them.
resource "aws_vpc_security_group_ingress_rule" "probe_all" {
  security_group_id = aws_security_group.probe.id
  ip_protocol       = "tcp"
  from_port         = 0
  to_port           = 65535
  cidr_ipv4         = "0.0.0.0/0"
}
