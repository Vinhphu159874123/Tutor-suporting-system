resource "aws_security_group" "rke2_nodes" {
  name        = "${var.cluster_name}-nodes-sg"
  description = "Security group for RKE2 Control Plane and Worker nodes (Cilium + Traefik + NLB)"
  vpc_id      = aws_vpc.main.id

  # Allow all intra-cluster traffic between RKE2 nodes:
  # - 9345/TCP  RKE2 supervisor API
  # - 6443/TCP  Kubernetes API
  # - 10250/TCP Kubelet
  # - 8472/UDP  Cilium VXLAN overlay
  # - 4240/TCP  Cilium health checks
  # - 4244/TCP  Hubble server
  # - 2379-2380 etcd
  ingress {
    description = "All internal traffic between RKE2 cluster nodes"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    self        = true
  }

  # HTTP/HTTPS ingress from Internet & AWS NLB (NLB preserves client source IP)
  ingress {
    description = "HTTP traffic to Traefik Ingress"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "HTTPS traffic to Traefik Ingress"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  # Admin SSH access (restrict var.admin_cidr to your IP/32 in terraform.tfvars)
  ingress {
    description = "SSH access for cluster admin"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.admin_cidr]
  }

  # Kubernetes API access for remote kubectl
  ingress {
    description = "Kubernetes API access for kubectl"
    from_port   = 6443
    to_port     = 6443
    protocol    = "tcp"
    cidr_blocks = [var.admin_cidr]
  }

  # Allow all outbound traffic (Docker Hub, GitHub, Supabase, RKE2 installer)
  egress {
    description = "All outbound internet and VPC traffic"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "${var.cluster_name}-nodes-sg"
  }
}
