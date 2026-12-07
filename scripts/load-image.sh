#!/usr/bin/env bash
# LOCAL-DEV ONLY: copy a locally built Docker image into the cluster's image store.
#
# Why: Docker Desktop's "kind" Kubernetes has its own containerd image store and
# can't see images built on the Mac. In real GKE you'd instead `docker push` to
# Artifact Registry and the cluster would pull from there.
#
# How: a short-lived privileged helper pod enters the node and runs
# `ctr images import`. The helper is deleted afterwards.
# Usage: ./scripts/load-image.sh silo-app:v1
set -euo pipefail
IMAGE="$1"
NS=platform
POD=image-loader

# Docker Desktop's default (kubeadm) mode runs containers through Docker Engine itself
# (runtime "docker://"), so images built locally are already visible: nothing to load.
# Only clusters with their own containerd store (kind mode, kind) need the import below.
RUNTIME=$(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.containerRuntimeVersion}')
if [[ "$RUNTIME" == docker://* ]]; then
  echo "  ✓ cluster uses Docker's image store ($RUNTIME): $IMAGE already available"
  exit 0
fi

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl delete pod -n "$NS" "$POD" --ignore-not-found --wait >/dev/null

kubectl apply -n "$NS" -f - >/dev/null <<EOF
apiVersion: v1
kind: Pod
metadata: { name: $POD }
spec:
  hostPID: true
  restartPolicy: Never
  containers:
    - name: loader
      image: busybox:1.36
      command: [sleep, "600"]
      securityContext: { privileged: true }
EOF
kubectl wait -n "$NS" --for=condition=Ready pod/"$POD" --timeout=120s >/dev/null

trap 'kubectl delete pod -n "$NS" "$POD" --wait=false >/dev/null 2>&1 || true' EXIT

# Idempotent: skip if the cluster already has this image.
if kubectl exec -n "$NS" "$POD" -- nsenter -t 1 -m -- ctr -n k8s.io images ls -q \
     | grep -q "docker.io/library/$IMAGE\$"; then
  echo "  ✓ image $IMAGE already in cluster (skipped)"
  exit 0
fi

docker save --platform "linux/$(uname -m | sed 's/x86_64/amd64/')" "$IMAGE" \
  | kubectl exec -i -n "$NS" "$POD" -- \
      nsenter -t 1 -m -- ctr -n k8s.io images import --local - >/dev/null

echo "  ✓ image $IMAGE loaded into cluster"
