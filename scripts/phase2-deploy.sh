#!/usr/bin/env bash
# Phase 2: build the app image once, then deploy DB + migrations + app to every silo.
# Usage: ./scripts/phase2-deploy.sh [version]     (default v1)
# Idempotent: safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."
VERSION="${1:-v1}"

# Silo names come from the inventory (the source of truth).
SILOS=$(awk '/- name:/ {print $3}' inventory.yaml)

echo "▶ [build] silo-app:$VERSION (one artifact for all silos)"
docker build -q --build-arg APP_VERSION="$VERSION" -t "silo-app:$VERSION" app/ >/dev/null
./scripts/load-image.sh "silo-app:$VERSION"   # local stand-in for "push to Artifact Registry"

for SILO in $SILOS; do
  echo
  echo "════════ silo: $SILO ════════"

  # 1. Secret: create a random DB password ONCE. Never regenerate it,
  #    or the existing database would reject the new password.
  if kubectl get secret db-credentials -n "$SILO" >/dev/null 2>&1; then
    echo "  ✓ db secret exists (kept)"
  else
    kubectl create secret generic db-credentials -n "$SILO" \
      --from-literal=password="$(openssl rand -hex 16)" >/dev/null
    echo "  + db secret created"
  fi

  # 2. Database
  kubectl apply -n "$SILO" -f k8s/app/postgres.yaml >/dev/null
  kubectl rollout status -n "$SILO" deploy/postgres --timeout=180s >/dev/null
  echo "  ✓ postgres ready"

  # 3. Migrations: apply each SQL file once, record it in schema_migrations.
  PSQL="kubectl exec -i -n $SILO deploy/postgres -- psql -q -v ON_ERROR_STOP=1 -U app -d app"
  $PSQL -c "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now());"
  for f in migrations/*.sql; do
    name=$(basename "$f")
    if [ "$($PSQL -tAc "SELECT 1 FROM schema_migrations WHERE name='$name'")" = "1" ]; then
      echo "  ✓ migration $name already applied (skipped)"
    else
      { echo "BEGIN;"; cat "$f"; echo "INSERT INTO schema_migrations(name) VALUES ('$name'); COMMIT;"; } | $PSQL
      echo "  + migration $name applied"
    fi
  done

  # 4. App
  REGION=$(awk -v s="$SILO" '$2=="name:"{f=($3==s)} f&&$1=="region:"{print $2; exit}' inventory.yaml)
  sed -e "s/__VERSION__/$VERSION/" -e "s/__TENANT__/$SILO/" -e "s/__REGION__/$REGION/" k8s/app/app.yaml \
    | kubectl apply -n "$SILO" -f - >/dev/null
  kubectl rollout status -n "$SILO" deploy/app --timeout=120s >/dev/null
  echo "  ✓ app $VERSION ready (readiness probe passed)"
done

echo
echo "=== Pods per silo ==="
kubectl get pods -A -l 'app in (silo-app,postgres)' \
  -o custom-columns='SILO:.metadata.namespace,POD:.metadata.labels.app,READY:.status.containerStatuses[0].ready,IMAGE:.spec.containers[0].image'
