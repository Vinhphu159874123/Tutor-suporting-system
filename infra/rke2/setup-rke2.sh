#!/usr/bin/env bash
# Cai RKE2 (1 node) + Cilium trong WSL2 (distro rke2-lab).
# Chay voi quyen root:  bash setup-rke2.sh
#
# ===== PHAN WINDOWS (chay trong PowerShell, 1 lan, truoc khi chay script nay) =====
#   1. Tao C:\Users\<ban>\.wslconfig:
#        [wsl2]
#        memory=8GB
#        processors=4
#        swap=0
#   2. wsl --update ; wsl --shutdown
#   3. mkdir D:\wsl
#      wsl --export Ubuntu D:\wsl\ubuntu-base.tar
#      wsl --import rke2-lab D:\wsl\rke2-lab D:\wsl\ubuntu-base.tar
#   4. wsl -d rke2-lab, roi:
#        printf '[boot]\nsystemd=true\n' > /etc/wsl.conf
#      thoat ra, wsl --terminate rke2-lab, vao lai wsl -d rke2-lab
#   5. Chay script nay.
#
# Xoa lam lai tu dau:  wsl --unregister rke2-lab
# ================================================================================
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "Hay chay bang root (sudo bash $0)"; exit 1; }

echo "== B. Kiem tra dieu kien =="
state=$(systemctl is-system-running || true)
case "$state" in
  running|degraded) echo "systemd: $state" ;;
  *) echo "systemd chua bat (state=$state). Kiem tra /etc/wsl.conf"; exit 1 ;;
esac

if [ "$(free | awk '/^Swap:/ {print $2}')" != "0" ]; then
  echo "Swap dang bat. Dat swap=0 trong .wslconfig roi wsl --shutdown"; exit 1
fi

if ! mount | grep -q 'type bpf'; then
  mount -t bpf bpf /sys/fs/bpf
fi
grep -q '/sys/fs/bpf' /etc/fstab || echo 'bpf /sys/fs/bpf bpf defaults 0 0' >> /etc/fstab
mount | grep bpf

echo "== C1. Config RKE2 =="
mkdir -p /etc/rancher/rke2
cat > /etc/rancher/rke2/config.yaml <<'EOF'
cni: cilium
disable-kube-proxy: true
write-kubeconfig-mode: "0644"
EOF

echo "== C2. Config Cilium =="
mkdir -p /var/lib/rancher/rke2/server/manifests
cat > /var/lib/rancher/rke2/server/manifests/rke2-cilium-config.yaml <<'EOF'
apiVersion: helm.cattle.io/v1
kind: HelmChartConfig
metadata:
  name: rke2-cilium
  namespace: kube-system
spec:
  valuesContent: |-
    kubeProxyReplacement: true
    k8sServiceHost: "127.0.0.1"
    k8sServicePort: 6443
    hubble:
      enabled: true
      relay:
        enabled: true
      ui:
        enabled: true
EOF

echo "== C3. Cai RKE2 =="
curl -sfL https://get.rke2.io | sh -

echo "== C4. Chay RKE2 =="
systemctl enable --now rke2-server

echo "== D. Cau hinh kubectl =="
ln -sf /var/lib/rancher/rke2/bin/kubectl /usr/local/bin/kubectl
mkdir -p ~/.kube
cp /etc/rancher/rke2/rke2.yaml ~/.kube/config 2>/dev/null || \
  echo "(rke2.yaml chua co, doi RKE2 khoi dong xong roi copy lai)"

cat <<'EOF'

Xong. RKE2 can 3-5 phut de khoi dong. Theo doi:
  journalctl -u rke2-server -f
Kiem tra:
  kubectl get nodes
  kubectl -n kube-system get pods
EOF
