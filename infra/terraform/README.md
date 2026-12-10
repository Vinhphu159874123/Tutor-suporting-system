# Terraform IaC — AWS RKE2 Cluster (Cilium + Traefik + NLB + Worker ASG)

Provisions the AWS infrastructure for **Tutor Supporting System (TSS)**:
- **VPC** (2 public subnets across 2 AZs, each routed through the Internet Gateway)
- **Security Group** (internal RKE2/Cilium traffic, HTTP/HTTPS ingress, restricted SSH & K8s API)
- **IAM Role & Instance Profile** (AWS SSM Session Manager + Cluster Autoscaler permissions for Worker ASG)
- **AWS Network Load Balancer (NLB)** forwarding TCP `80`/`443` directly to Traefik on Worker ASG
- **1 × EC2 Control Plane** (Elastic IP, auto-installs RKE2 Server + Cilium + Hubble + Traefik)
- **Worker Auto Scaling Group** (uses both public subnets and assigns workers public IPv4 addresses, `min=2`, `max=4`, auto-joins Control Plane via RKE2 Agent, tagged for Cluster Autoscaler)

---

## Deploy from PowerShell

From the repository root, run the deployment script with PowerShell 7.4 or newer. It requires Terraform, Git, kubectl, and the OpenSSH client. Complete the AWS and Terraform setup below once, then publish `k8s/kustomization.yaml` to the `AWS_Hosting` branch so Argo CD can read it.

```powershell
$env:AWS_PROFILE = "tss-sydney"
.\infra\deploy.ps1 -KeyPath "$env:USERPROFILE\Downloads\tss-rke2-key.pem" -SecretsFile .\backend\.env
```

Use the AWS profile and EC2 key for the deployment. The local env file must contain `DATABASE_URL`, `SUPABASE_ANON_KEY`, and `SUPABASE_SERVICE_ROLE_KEY`. Keep it out of Git. The script uses your current public IPv4 for the Terraform run so the SSH and Kubernetes API rules work from your current network.

Review the plan and confirm in Terraform. The script then fetches kubeconfig, waits for three Ready nodes, creates any missing Secrets, installs Argo CD, and registers the Tutor Application. It sets the current NLB hostname in the Application so Argo CD uses it for both the Ingress and CORS configuration. When the app is healthy and reachable through the NLB, the script prints its URL. Use `-ExpectedNodes` if you set a different initial worker count.

If the script stops after creating resources, resolve the reported error and run it again against the same Terraform state. It reuses existing Secrets. To deploy a new application version to an existing cluster, push the manifest changes to `AWS_Hosting` for Argo CD to sync.

The manual steps follow below.

---

## 1. Prerequisites (Windows PowerShell)

```powershell
# Install Terraform & AWS CLI (if not already installed)
winget install Hashicorp.Terraform
winget install Amazon.AWSCLI

# Configure AWS credentials (Access Key, Secret Key, region: ap-southeast-1)
aws configure
```

Create an EC2 Key Pair in AWS Console (`EC2 -> Key Pairs`, e.g. `tss-rke2-key`) in `ap-southeast-1`, download `.pem`, and keep it outside the repo (or rely on `*.pem` in `.gitignore`).

---

## 2. Configure & Apply Terraform

```powershell
cd infra\terraform
Copy-Item terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars: set `admin_cidr = "<your-ip>/32"` and `ssh_key_name`

terraform init
terraform plan
terraform apply
```

Wait **~4–6 minutes** after `terraform apply` for RKE2 Server + Cilium + Traefik to boot and Worker nodes to join.

---

## 3. Connect `kubectl` & Verify Cluster

```powershell
# Fetch kubeconfig (replace paths/IP using `terraform output`)
$CP_IP = terraform output -raw control_plane_public_ip
scp -i C:\path\to\tss-rke2-key.pem "ubuntu@${CP_IP}:/etc/rancher/rke2/rke2.yaml" .\kubeconfig.yaml
(Get-Content .\kubeconfig.yaml) -replace '127\.0\.0\.1', $CP_IP | Set-Content .\kubeconfig.yaml

$env:KUBECONFIG = (Resolve-Path .\kubeconfig.yaml).Path
kubectl get nodes -o wide
kubectl -n kube-system get pods
```

---

## 4. Install ArgoCD, Secrets & Deploy TSS

```powershell
# 1. Install ArgoCD
kubectl create namespace argocd
kubectl apply -n argocd -f https://raw.githubusercontent.com/argoproj/argo-cd/stable/manifests/install.yaml

# 2. Create namespace & out-of-band secrets (NEVER commit real secrets to Git)
kubectl create namespace tutor

kubectl create secret generic redis-secret -n tutor `
  --from-literal=REDIS_PASSWORD="CHANGE_TO_STRONG_PASSWORD"

kubectl create secret generic backend-secret -n tutor `
  --from-literal=DATABASE_URL="postgresql+asyncpg://..." `
  --from-literal=SUPABASE_ANON_KEY="..." `
  --from-literal=SUPABASE_SERVICE_ROLE_KEY="..." `
  --from-literal=JWT_SECRET_KEY="..." `
  --from-literal=REDIS_URL="redis://:CHANGE_TO_STRONG_PASSWORD@redis:6379/0"

# 3. Update k8s/ingress.yaml (host) & k8s/configmap.yaml (ALLOWED_ORIGINS)
#    with `terraform output -raw ingress_nlb_dns` (or your custom domain CNAME -> NLB DNS),
#    commit & push to AWS_Hosting, then apply ArgoCD Application:
kubectl apply -f ..\..\argocd\tutor-app.yaml
```

---

## 5. Optional Add-ons (Cluster Autoscaler + Prometheus/Grafana)

```bash
# Cluster Autoscaler (auto-discovers the Terraform Worker ASG via tags)
helm repo add autoscaler https://kubernetes.github.io/autoscaler
helm upgrade --install cluster-autoscaler autoscaler/cluster-autoscaler \
  -n kube-system \
  --set autoDiscovery.clusterName=tss-rke2 \
  --set awsRegion=ap-southeast-1

# Prometheus + Grafana
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm upgrade --install monitoring prometheus-community/kube-prometheus-stack \
  -n monitoring --create-namespace
```

---

## 6. Clean Up (Stop AWS Billing When Done)

```powershell
cd infra\terraform
terraform destroy
```
