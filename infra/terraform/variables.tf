variable "aws_region" {
  description = "AWS region to deploy the RKE2 cluster (ap-southeast-1 matches Supabase Singapore)"
  type        = string
  default     = "ap-southeast-1"
}

variable "environment" {
  description = "Deployment environment tag"
  type        = string
  default     = "prod"
}

variable "cluster_name" {
  description = "Name prefix for VPC, EC2, ASG, and Cluster Autoscaler discovery tags"
  type        = string
  default     = "tss-rke2"
}

variable "vpc_cidr" {
  description = "CIDR block for the VPC"
  type        = string
  default     = "10.0.0.0/16"
}

variable "admin_cidr" {
  description = "CIDR allowed to SSH (22) and access Kubernetes API (6443). Restrict to your IP (e.g. x.x.x.x/32)!"
  type        = string
  default     = "0.0.0.0/0"
}

variable "ssh_key_name" {
  description = "Existing AWS EC2 Key Pair name for SSH access (optional if using AWS SSM Session Manager)"
  type        = string
  default     = null
}

variable "control_plane_instance_type" {
  description = "EC2 instance type for RKE2 Control Plane (minimum 4 GiB RAM recommended for RKE2 + Cilium + ArgoCD + Prometheus)"
  type        = string
  default     = "t3.medium"
}

variable "worker_instance_type" {
  description = "EC2 instance type for RKE2 Worker nodes in Auto Scaling Group"
  type        = string
  default     = "t3.medium"
}

variable "worker_min_size" {
  description = "Minimum number of worker nodes in the ASG"
  type        = number
  default     = 2
}

variable "worker_desired_capacity" {
  description = "Initial desired number of worker nodes in the ASG"
  type        = number
  default     = 2
}

variable "worker_max_size" {
  description = "Maximum number of worker nodes in the ASG (Cluster Autoscaler upper bound)"
  type        = number
  default     = 4
}

variable "root_volume_size_gb" {
  description = "Root EBS volume size (GB) per EC2 node"
  type        = number
  default     = 30
}

variable "rke2_version" {
  description = "RKE2 release channel or pinned version (empty string installs latest stable)"
  type        = string
  default     = ""
}
