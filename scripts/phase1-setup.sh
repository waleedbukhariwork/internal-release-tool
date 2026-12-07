#!/usr/bin/env bash
# Phase 1: create the local cluster and the 3 customer silos.
# Idempotent: safe to run again; it skips what already exists.
set -euo pipefail
cd "$(dirname "$0")/.."

if command -v kind >/dev/null 2>&1; then
  if kind get clusters | grep -qx silos; then
    echo "✅ cluster 'silos' already exists (skipping)"
  else
    echo "▶ creating kind cluster 'silos'..."
    kind create cluster --config k8s/kind-cluster.yaml
  fi
  kubectl config use-context kind-silos >/dev/null
elif kubectl config get-contexts -o name | grep -qx docker-desktop; then
  echo "ℹ kind not found, using Docker Desktop's built-in Kubernetes"
  kubectl config use-context docker-desktop >/dev/null
else
  echo "❌ No cluster available. Install kind, or enable Kubernetes in Docker Desktop." >&2
  exit 1
fi

echo "▶ waiting for cluster to be ready..."
kubectl wait --for=condition=Ready nodes --all --timeout=120s

echo "▶ creating silos (namespaces + resource budgets)..."
kubectl apply -f k8s/silos.yaml   # 'apply' is idempotent

echo
echo "=== Customer silos ==="
kubectl get namespaces -l platform/silo=true -L platform/tenant,platform/wave
