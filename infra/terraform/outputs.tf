output "vpc_id" {
  description = "VPC ID hosting the RKE2 cluster"
  value       = aws_vpc.main.id
}

output "ingress_nlb_dns" {
  description = "Public DNS name of the AWS NLB (use for DNS CNAME, k8s/ingress.yaml, and ALLOWED_ORIGINS)"
  value       = aws_lb.ingress.dns_name
}

output "control_plane_public_ip" {
  description = "Elastic IP of the RKE2 Control Plane node"
  value       = aws_eip.control_plane.public_ip
}

output "control_plane_private_ip" {
  description = "Private IP of the RKE2 Control Plane node"
  value       = aws_instance.control_plane.private_ip
}

output "worker_asg_name" {
  description = "Auto Scaling Group name for Worker nodes (used by Cluster Autoscaler)"
  value       = aws_autoscaling_group.workers.name
}

output "ssh_control_plane_command" {
  description = "SSH command to connect to the Control Plane"
  value       = "ssh -i <path-to-key.pem> ubuntu@${aws_eip.control_plane.public_ip}"
}

output "fetch_kubeconfig_command" {
  description = "Command to copy kubeconfig locally and point it to Control Plane Elastic IP"
  value       = "scp -i <path-to-key.pem> ubuntu@${aws_eip.control_plane.public_ip}:/etc/rancher/rke2/rke2.yaml ./kubeconfig.yaml && sed -i 's/127.0.0.1/${aws_eip.control_plane.public_ip}/g' ./kubeconfig.yaml"
}
