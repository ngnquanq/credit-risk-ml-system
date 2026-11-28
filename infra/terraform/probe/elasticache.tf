resource "aws_elasticache_subnet_group" "probe" {
  name       = "p0-tf-cache-subnets"
  subnet_ids = [aws_subnet.a.id, aws_subnet.b.id]
}

resource "aws_elasticache_replication_group" "probe" {
  replication_group_id       = "p0-tf-redis"
  description                = "p0 probe, non-cluster mode"
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = "cache.t3.micro"
  num_cache_clusters         = 1
  automatic_failover_enabled = false
  subnet_group_name          = aws_elasticache_subnet_group.probe.name
  security_group_ids         = [aws_security_group.probe.id]

  lifecycle {
    # The emulator picks the endpoint port, so the provider reads it back as drift.
    ignore_changes = [port]
  }
}
