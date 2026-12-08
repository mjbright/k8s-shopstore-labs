#!/usr/bin/env bash
# Stretch 8.2-S3: a Helm POST-RENDERER. Helm pipes the rendered manifests to this program's
# stdin and installs whatever it prints on stdout. Here: run them through the staging overlay.
#   helm install shopstore-staging ../solution/8.1/shopstore-chart -n default \
#        --set namespaces.frontend=shopstore-fe --post-renderer ./helm-post-renderer.sh
# This executable-script form works with Helm 3. Helm 4 changed how post-renderers are
# provided (plugins) - check `helm install --help` for your version.
set -euo pipefail
DIR=$(mktemp -d); trap 'rm -rf "$DIR"' EXIT
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$DIR/base" "$DIR/overlay"
cat > "$DIR/base/shopstore.yaml"
printf 'resources:\n- shopstore.yaml\n' > "$DIR/base/kustomization.yaml"
cp "$HERE"/../solution/8.2/overlays/staging/* "$DIR/overlay/"
sed -i 's#\.\./\.\./base#../base#' "$DIR/overlay/kustomization.yaml"
kubectl kustomize "$DIR/overlay"
