#!/usr/bin/env bash
# =====================================================================================
# catch-up.sh <lab-number> - bring the cluster to the STARTING POINT of a lab by applying
# the solutions of the previous labs. Idempotent: safe to run several times.
#
#   ./scripts/catch-up.sh 4     # end of Lab 3: shopstore Deployment + hostPath, NodePort 31000
#   ./scripts/catch-up.sh 5     # + Lab 4.3: LimitRange + ResourceQuota (40 Pods)
#   ./scripts/catch-up.sh 6     # same as 5 (Lab 5 creates nothing permanent)
#   ./scripts/catch-up.sh 7     # same as 6 (Lab 6 Jobs/CronJobs are cleaned up at the end)
#   ./scripts/catch-up.sh 8     # + Lab 7.5: local-path provisioner + 3-tier ShopStore (NodePort 31075)
#   ./scripts/catch-up.sh 9     # + Lab 8: 3-tier ShopStore as Helm release "shopstore" (instead of 7.5 manifests)
#
# Etcd backups and Node upgrades (Lab 4.1/4.2) are NOT replayed.
# =====================================================================================
set -euo pipefail
LAB=${1:?usage: $0 <lab-number 4..9>}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
LPP_VERSION=${LPP_VERSION:-v0.0.36}
say() { echo -e "\n=== $*"; }

lab3() {
    say "Lab 3 end state"
    CP=$(kubectl get nodes -l node-role.kubernetes.io/control-plane -o jsonpath='{.items[0].metadata.name}')
    kubectl label node "$CP" shopstore-data=true --overwrite
    kubectl apply -f "$ROOT/lab03/solution/3.2/namespace.yaml"
    kubectl apply -f "$ROOT/lab03/solution/3.2/configmap-shopstore-app.yaml"
    kubectl -n shopstore delete pod shopstore --ignore-not-found
    kubectl apply -f "$ROOT/lab03/solution/3.4/"
}
lab4() {
    say "Lab 4 end state"
    kubectl apply -f "$ROOT/lab04/solution/4.3/limitrange.yaml"
    kubectl apply -f "$ROOT/lab04/solution/4.3/resourcequota-pods-40.yaml"
    kubectl -n shopstore rollout restart deploy shopstore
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
    command -v helm >/dev/null || { echo "helm is not installed: https://helm.sh/docs/intro/install/"; exit 1; }
    kubectl apply -f "https://raw.githubusercontent.com/rancher/local-path-provisioner/$LPP_VERSION/deploy/local-path-storage.yaml"
    if ! helm status shopstore -n shopstore-fe >/dev/null 2>&1; then
        # objects created by hand in Lab 7.5 cannot be adopted by Helm
        for ns in shopstore-fe shopstore-be shopstore-db; do
            if kubectl get ns $ns >/dev/null 2>&1; then
                echo "Namespace $ns exists but is not managed by Helm: deleting it"; kubectl delete ns $ns
            fi
        done
    fi
    helm upgrade --install shopstore "$ROOT/lab08/solution/8.1/shopstore-chart" -n shopstore-fe --create-namespace --timeout 10m
}

[ "$LAB" -ge 4 ] && lab3
[ "$LAB" -ge 5 ] && lab4
if [ "$LAB" -eq 8 ]; then lab7; fi
if [ "$LAB" -ge 9 ]; then lab8; fi
say "Done - cluster is at the starting point of Lab $LAB"
