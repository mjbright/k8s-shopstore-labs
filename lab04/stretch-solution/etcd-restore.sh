#!/usr/bin/env bash
# =====================================================================================
# etcd-restore.sh - STRETCH GOAL - restore a snapshot taken by etcd-backup.sh
#
#   ⚠️  This REWINDS THE WHOLE CLUSTER to the moment of the snapshot:
#       everything created afterwards (Pods, Deployments, Secrets...) disappears from the API.
#
#   ./etcd-restore.sh /var/backups/etcd/etcd-snapshot-20261206-101500.db
#
# Run on the control-plane Node (single etcd member, kubeadm "stacked" etcd).
#
# Procedure (the classic kubeadm/CKA approach):
#   1. copy the snapshot into /var/lib/etcd on the Node, so the running etcd Pod sees it
#   2. `etcdutl snapshot restore` it INSIDE the etcd Pod into a NEW data directory
#   3. move that directory to /var/lib/etcd-restored-<date> on the Node
#   4. edit the etcd static Pod manifest so its "etcd-data" hostPath points to the new dir
#      -> the kubelet notices the change and restarts etcd on the restored data
# =====================================================================================
set -euo pipefail
SNAP=${1:?usage: $0 <snapshot-file>}
sudo test -f "$SNAP" || { echo "ERROR: $SNAP not found"; exit 1; }

STAMP=$(date +%Y%m%d-%H%M%S)
MANIFEST=/etc/kubernetes/manifests/etcd.yaml
ETCD_POD=$(kubectl -n kube-system get pods -l component=etcd -o jsonpath='{.items[0].metadata.name}')
HOST_DIR=$(kubectl -n kube-system get pod "$ETCD_POD" -o jsonpath='{.spec.volumes[?(@.name=="etcd-data")].hostPath.path}')
NEW_DIR=/var/lib/etcd-restored-$STAMP

echo "Snapshot      : $SNAP"
echo "etcd Pod      : $ETCD_POD   current data dir on Node: $HOST_DIR"
echo "New data dir  : $NEW_DIR"
read -r -p "This will rewind the whole cluster. Type 'restore' to continue: " ans
[ "$ans" = restore ] || { echo aborted; exit 1; }

# 1. make the snapshot visible inside the Pod
sudo cp "$SNAP" "$HOST_DIR/restore-$STAMP.db"

# 2. restore into a new directory (inside the Pod's /var/lib/etcd = $HOST_DIR on the Node)
kubectl -n kube-system exec "$ETCD_POD" -- etcdutl snapshot restore \
    "/var/lib/etcd/restore-$STAMP.db" --data-dir "/var/lib/etcd/restored-$STAMP"

# 3. move it next to the original directory
sudo mv "$HOST_DIR/restored-$STAMP" "$NEW_DIR"
sudo rm -f "$HOST_DIR/restore-$STAMP.db"

# 4. point the static Pod at the new directory (keep a backup OUTSIDE the manifests dir!)
sudo cp "$MANIFEST" "/root/etcd.yaml.bak-$STAMP"
sudo sed -i "s#^\(\s*\)path: ${HOST_DIR}\$#\1path: ${NEW_DIR}#" "$MANIFEST"
echo "Manifest diff:"; sudo diff "/root/etcd.yaml.bak-$STAMP" "$MANIFEST" || true

echo "Waiting for etcd and the API server to come back (can take 1-2 minutes)..."
for i in $(seq 60); do
    if kubectl get --raw /readyz >/dev/null 2>&1; then break; fi
    sleep 5
done
kubectl -n kube-system get pods
echo "Restore done. Objects created after the snapshot are gone; check e.g.: kubectl get ns"
echo "Note: Pods that kept running on the Nodes but are no longer in etcd will be cleaned up by the kubelet."
