data "aws_ami" "ubuntu_2204" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

# Shared join token between RKE2 Control Plane and Worker ASG nodes
resource "random_password" "rke2_token" {
  length  = 40
  special = false
}

# Stable Elastic IP allocated before Control Plane so its public IP is baked into RKE2 tls-san
resource "aws_eip" "control_plane" {
  domain = "vpc"

  tags = {
    Name = "${var.cluster_name}-cp-eip"
  }
}

locals {
  # Deterministic private IP in public subnet 1 so Cilium k8sServiceHost has no circular dependency
  control_plane_private_ip = cidrhost(aws_subnet.public[0].cidr_block, 10)
}

# ── RKE2 Control Plane (1 node) ────────────────────────────────────────────────
resource "aws_instance" "control_plane" {
  ami                         = data.aws_ami.ubuntu_2204.id
  instance_type               = var.control_plane_instance_type
  subnet_id                   = aws_subnet.public[0].id
  private_ip                  = local.control_plane_private_ip
  vpc_security_group_ids      = [aws_security_group.rke2_nodes.id]
  iam_instance_profile        = aws_iam_instance_profile.rke2_node.name
  key_name                    = var.ssh_key_name
  associate_public_ip_address = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2
    http_put_response_hop_limit = 2
  }

  root_block_device {
    volume_size           = var.root_volume_size_gb
    volume_type           = "gp3"
    encrypted             = true
    delete_on_termination = true
  }

  user_data = templatefile("${path.module}/user_data/control-plane.sh.tftpl", {
    rke2_token               = random_password.rke2_token.result
    rke2_version             = var.rke2_version
    control_plane_private_ip = local.control_plane_private_ip
    control_plane_public_ip  = aws_eip.control_plane.public_ip
    ingress_nlb_dns          = aws_lb.ingress.dns_name
  })

  user_data_replace_on_change = false

  tags = {
    Name                                        = "${var.cluster_name}-control-plane"
    Role                                        = "control-plane"
    "kubernetes.io/cluster/${var.cluster_name}" = "owned"
  }
}

resource "aws_eip_association" "control_plane" {
  instance_id   = aws_instance.control_plane.id
  allocation_id = aws_eip.control_plane.id
}

# ── RKE2 Worker Launch Template + Auto Scaling Group (2..4 nodes) ──────────────
resource "aws_launch_template" "worker" {
  name_prefix   = "${var.cluster_name}-worker-"
  image_id      = data.aws_ami.ubuntu_2204.id
  instance_type = var.worker_instance_type
  key_name      = var.ssh_key_name

  iam_instance_profile {
    name = aws_iam_instance_profile.rke2_node.name
  }

  network_interfaces {
    associate_public_ip_address = true
    security_groups             = [aws_security_group.rke2_nodes.id]
    delete_on_termination       = true
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required" # IMDSv2
    http_put_response_hop_limit = 2
  }

  block_device_mappings {
    device_name = "/dev/sda1"

    ebs {
      volume_size           = var.root_volume_size_gb
      volume_type           = "gp3"
      encrypted             = true
      delete_on_termination = true
    }
  }

  user_data = base64encode(templatefile("${path.module}/user_data/worker.sh.tftpl", {
    rke2_token               = random_password.rke2_token.result
    rke2_version             = var.rke2_version
    control_plane_private_ip = local.control_plane_private_ip
  }))

  tag_specifications {
    resource_type = "instance"
    tags = {
      Name                                        = "${var.cluster_name}-worker"
      Role                                        = "worker"
      "kubernetes.io/cluster/${var.cluster_name}" = "owned"
    }
  }

  tag_specifications {
    resource_type = "volume"
    tags = {
      Name = "${var.cluster_name}-worker-vol"
    }
  }
}

resource "aws_autoscaling_group" "workers" {
  name                = "${var.cluster_name}-workers-asg"
  min_size            = var.worker_min_size
  desired_capacity    = var.worker_desired_capacity
  max_size            = var.worker_max_size
  vpc_zone_identifier = aws_subnet.public[*].id
  target_group_arns   = [aws_lb_target_group.http.arn, aws_lb_target_group.https.arn]

  health_check_type         = "EC2"
  health_check_grace_period = 300

  launch_template {
    id      = aws_launch_template.worker.id
    version = "$Latest"
  }

  # Required tags for Kubernetes Cluster Autoscaler auto-discovery
  tag {
    key                 = "k8s.io/cluster-autoscaler/enabled"
    value               = "true"
    propagate_at_launch = false
  }

  tag {
    key                 = "k8s.io/cluster-autoscaler/${var.cluster_name}"
    value               = "owned"
    propagate_at_launch = false
  }

  # Avoid fighting Cluster Autoscaler when it scales desired_capacity at runtime
  lifecycle {
    ignore_changes = [desired_capacity]
  }

  depends_on = [aws_eip_association.control_plane]
}
