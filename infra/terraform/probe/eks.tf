resource "aws_eks_cluster" "probe" {
  name     = "p0-tf-eks"
  role_arn = aws_iam_role.probe.arn
  vpc_config {
    subnet_ids = [aws_subnet.a.id, aws_subnet.b.id]
  }
  depends_on = [aws_iam_role_policy_attachment.probe]
}
