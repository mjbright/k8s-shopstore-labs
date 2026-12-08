#!/usr/bin/env bash
# =====================================================================================
# catch-up.sh <lab-number> - bring the cluster to the STARTING POINT of a lab by applying
# the solutions of the previous labs. Idempotent: safe to run several times.
# Run it on the CONTROL-PLANE Node (some steps create directories there with sudo).
#
#   4  end of Lab 3 : monolith Deployment + hostPath (Namespace shopstore, NodePort 31000)
#   5  + Lab 4.3    : LimitRange + ResourceQuota (40 Pods)
#   6, 7            : same as 5
#   8  + Lab 7.5    : local-path provisioner + 3-tier ShopStore from plain manifests (NodePort 31075)
#   9  + Lab 8      : 3-tier ShopStore as Helm release "shopstore" (replaces the 7.5 manifests)
#   10 + Lab 9      : monolith on a local PV/PVC with ConfigMaps/Secret; storage quota in shopstore-db
#   11 + Lab 10     : payment gateway + ExternalName, canary frontend, per-track Services, staging (8.2)
#   12 + Lab 11     : Gateway API CRDs, Traefik + Gateway (+ routes if PUBLIC_IP is set), Linkerd if its CLI is installed
#   13, 14          : same as 12 (Lab 12 cleans up after itself; Lab 13's monitoring stack is not replayed)
#   15 + Lab 14     : Promotion CRD, sample Promotions, promotion controller
#
# Not replayed: etcd backups / Node upgrades (Lab 4), MetalLB (10.2), CoreDNS edits (10.3),
# kube-prometheus-stack (13.4). Environment: PUBLIC_IP (optional, for the nip.io routes).
# =====================================================================================
set -euo pipefail
LAB=${1:?usage: $0 <lab-number 4..15>}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
CHART=$ROOT/lab08/solution/8.1/shopstore-chart
LPP_VERSION=${LPP_VERSION:-v0.0.36}
GW_API_VERSION=${GW_API_VERSION:-v1.4.1}
say() { echo -e "\n=== $*"; }
need_helm() { command -v helm >/dev/null || { echo "helm is not installed: https://helm.sh/docs/intro/install/"; exit 1; }; }
CP=$(kubectl get nodes -l node-role.kubernetes.io/control-plane -o jsonpath='{.items[0].metadata.name}')

lab3() {
    say "Lab 3 end state"
    kubectl label node "$CP" shopstore-data=true --overwrite
    kubectl apply -f "$ROOT/lab03/solution/3.2/namespace.yaml"
    kubectl apply -f "$ROOT/lab03/solution/3.2/configmap-shopstore-app.yaml"
    kubectl -n shopstore delete pod shopstore --ignore-not-found
    if ! kubectl -n shopstore get pvc shopstore-data >/dev/null 2>&1; then   # don't undo Lab 9
        kubectl apply -f "$ROOT/lab03/solution/3.4/"
    fi
}
lab4() {
    say "Lab 4 end state"
    kubectl apply -f "$ROOT/lab04/solution/4.3/limitrange.yaml"
    kubectl apply -f "$ROOT/lab04/solution/4.3/resourcequota-pods-40.yaml"
}
lab7() {
    say "Lab 7.5 end state"
    kubectl apply -f "https://raw.githubusercontent.com/rancher/local-path-provisioner/$LPP_VERSION/deploy/local-path-storage.yaml"
    kubectl apply -f "$ROOT/lab07/solution/7.5/00-namespaces.yaml"
    kubectl apply -f "$ROOT/lab07/solution/7.5/db/"
    kubectl apply -f "$ROOT/lab07/solution/7.5/be/" -f "$ROOT/lab07/solution/7.5/fe/"
    say "waiting for MongoDB (can take a few minutes on first image pull)"
    kubectl -n shopstore-db rollout status sts mongo --timeout=10m
    kubectl -n shopstore-db wait --for=condition=complete job/mongo-rs-init --timeout=5m || true
}
lab8() {
    say "Lab 8 end state (Helm release)"
    need_helm
    kubectl apply -f "https://raw.githubusercontent.com/rancher/local-path-provisioner/$LPP_VERSION/deploy/local-path-storage.yaml"
    if ! helm status shopstore -n shopstore-fe >/dev/null 2>&1; then
        for ns in shopstore-fe shopstore-be shopstore-db; do       # objects of Lab 7.5 can't be adopted by Helm
            if kubectl get ns $ns >/dev/null 2>&1; then
                echo "Namespace $ns exists but is not managed by Helm: deleting it"; kubectl delete ns $ns
            fi
        done
        helm install shopstore "$CHART" -n shopstore-fe --create-namespace --timeout 10m
    else
        helm upgrade shopstore "$CHART" -n shopstore-fe --reset-then-reuse-values --timeout 10m
    fi
}
lab9() {
    say "Lab 9 end state"
    sudo mkdir -p /opt/shopstore/pv/shopstore-data
    if [ -z "$(sudo ls -A /opt/shopstore/pv/shopstore-data)" ] && sudo test -d /opt/shopstore/data; then
        kubectl -n shopstore scale deploy shopstore --replicas=0 2>/dev/null || true
        sudo cp -a /opt/shopstore/data/. /opt/shopstore/pv/shopstore-data/
    fi
    kubectl apply -f "$ROOT/lab09/solution/9.1/configmap-shopstore-config.yaml" \
                  -f "$ROOT/lab09/solution/9.1/configmap-announcement.yaml" -f "$ROOT/lab09/solution/9.1/secret-admin.yaml"
    kubectl apply -f "$ROOT/lab09/solution/9.2/"
    kubectl apply -f "$ROOT/lab09/solution/9.3/pvc.yaml"
    kubectl apply -f "$ROOT/lab09/solution/9.3/deployment.yaml"
    kubectl apply -f "$ROOT/lab09/solution/9.4/"
}
lab10() {
    say "Lab 10 end state"
    need_helm
    local d="$ROOT/lab10/solution/10.1"
    kubectl apply -f "$d/namespace.yaml"
    kubectl apply -f "$d/configmap-payment.yaml" -f "$d/deployment-payment.yaml" \
                  -f "$d/service-payment.yaml" -f "$d/service-externalname.yaml"
    helm upgrade shopstore "$CHART" -n shopstore-fe --reset-then-reuse-values -f "$ROOT/lab10/solution/10.1/values-payment.yaml"
    kubectl apply -f "$ROOT/lab10/solution/10.4/"
    kubectl apply -k "$ROOT/lab08/solution/8.2/overlays/staging"
}
lab11() {
    say "Lab 11 end state"
    need_helm
    kubectl apply --server-side -f "https://github.com/kubernetes-sigs/gateway-api/releases/download/$GW_API_VERSION/standard-install.yaml"
    helm repo add traefik https://traefik.github.io/charts >/dev/null 2>&1 || true
    helm repo update traefik >/dev/null
    helm upgrade --install traefik traefik/traefik -n traefik --create-namespace -f "$ROOT/lab11/solution/11.2/values-traefik.yaml"
    kubectl apply -f "$ROOT/lab11/solution/11.2/gateway.yaml"
    kubectl label ns shopstore-fe shopstore-fe-staging shopstore-be shopstore-gateway=allowed --overwrite
    kubectl apply -f "$ROOT/lab11/solution/11.2/referencegrant-staging.yaml"
    if [ -n "${PUBLIC_IP:-}" ]; then
        for f in httproute-shop httproute-staging httproute-api; do
            sed "s/SHOP_DOMAIN/$PUBLIC_IP.nip.io/g" "$ROOT/lab11/solution/11.2/$f.yaml" | kubectl apply -f -
        done
    else
        echo "PUBLIC_IP not set: HTTPRoutes not created (see Lab 11.2)"
    fi
    if command -v linkerd >/dev/null; then
        linkerd check --pre >/dev/null 2>&1 && { linkerd install --crds | kubectl apply -f -; linkerd install | kubectl apply -f -; }
        linkerd check || true
    else
        echo "linkerd CLI not found: Linkerd not installed (see Lab 11.1)"
    fi
}
lab14() {
    say "Lab 14 end state"
    kubectl apply -f "$ROOT/lab14/solution/14.1/crd-promotion.yaml"
    kubectl wait --for=condition=Established crd/promotions.shop.example.com --timeout=60s
    kubectl apply -f "$ROOT/lab14/solution/14.1/promotions.yaml"
    kubectl apply -f "$ROOT/lab14/solution/14.2/"
}

[ "$LAB" -ge 4 ] && lab3
[ "$LAB" -ge 5 ] && lab4
if [ "$LAB" -eq 8 ]; then lab7; fi
if [ "$LAB" -ge 9 ]; then lab8; fi
if [ "$LAB" -ge 10 ]; then lab9; fi
if [ "$LAB" -ge 11 ]; then lab10; fi
if [ "$LAB" -ge 12 ]; then lab11; fi
if [ "$LAB" -ge 15 ]; then lab14; fi
say "Done - cluster is at the starting point of Lab $LAB"
