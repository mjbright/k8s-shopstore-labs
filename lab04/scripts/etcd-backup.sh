#!/usr/bin/env bash
# =====================================================================================
# etcd-backup.sh - take a dated snapshot of the etcd database of a kubeadm cluster
#
# Run on the CONTROL-PLANE Node, as a user with a working kubectl (sudo is used where needed):
#     ./etcd-backup.sh                      # -> /var/backups/etcd/etcd-snapshot-<date>.db
#     BACKUP_DIR=/root/backups KEEP=10 ./etcd-backup.sh
#
# How it works
#   * etcd runs as a static Pod "etcd-<node-name>" in kube-system, and its image contains
#     the `etcdctl` / `etcdutl` binaries -> no need to install etcdctl on the Node.
#   * The etcd image has NO shell, so we call etcdctl directly (no `sh -c "..."`).
#   * The Pod mounts the Node directory /var/lib/etcd (hostPath) at the same path, so a
#     snapshot written to /var/lib/etcd inside the Pod appears on the Node's disk.
#     We then move it to BACKUP_DIR.
#   * Certificates are the kubeadm defaults, mounted in the Pod at /etc/kubernetes/pki/etcd.
# =====================================================================================
set -euo pipefail

BACKUP_DIR=${BACKUP_DIR:-/var/backups/etcd}
KEEP=${KEEP:-7}                                     # number of snapshots to keep
STAMP=$(date +%Y%m%d-%H%M%S)
SNAP_NAME=etcd-snapshot-${STAMP}.db
ETCD_DATA_DIR=/var/lib/etcd                         # etcd's data dir INSIDE the Pod
PKI=/etc/kubernetes/pki/etcd

# --- find the etcd Pod ------------------------------------------------------------------
ETCD_POD=$(kubectl -n kube-system get pods -l component=etcd -o jsonpath='{.items[0].metadata.name}')
[ -z "$ETCD_POD" ] && { echo "ERROR: no etcd Pod found in kube-system"; exit 1; }
ETCD_NODE=$(kubectl -n kube-system get pod "$ETCD_POD" -o jsonpath='{.spec.nodeName}')
# The Node directory mounted at /var/lib/etcd in the Pod (normally also /var/lib/etcd, but it
# differs after a restore - see stretch-solution/etcd-restore.sh)
HOST_DATA_DIR=$(kubectl -n kube-system get pod "$ETCD_POD" \
    -o jsonpath='{.spec.volumes[?(@.name=="etcd-data")].hostPath.path}')
HOST_DATA_DIR=${HOST_DATA_DIR:-/var/lib/etcd}
echo "==> etcd Pod: $ETCD_POD (on Node $ETCD_NODE), data dir on the Node: $HOST_DATA_DIR"

if ! sudo test -d "$HOST_DATA_DIR"; then
    echo "ERROR: $HOST_DATA_DIR not found: run this script ON the control-plane Node ($ETCD_NODE)"
    exit 1
fi

ETCDCTL=(kubectl -n kube-system exec "$ETCD_POD" -- etcdctl
         --endpoints=https://127.0.0.1:2379
         --cacert=$PKI/ca.crt --cert=$PKI/server.crt --key=$PKI/server.key)

# --- sanity checks ----------------------------------------------------------------------
echo "==> etcd health / members"
"${ETCDCTL[@]}" endpoint health
"${ETCDCTL[@]}" member list -w table
"${ETCDCTL[@]}" endpoint status -w table

# --- snapshot ---------------------------------------------------------------------------
echo "==> Saving snapshot to $ETCD_DATA_DIR/$SNAP_NAME (inside the Pod = on the Node)"
"${ETCDCTL[@]}" snapshot save "$ETCD_DATA_DIR/$SNAP_NAME"

echo "==> Verifying snapshot"
# `etcdctl snapshot status` is deprecated in etcd >= 3.5 in favour of `etcdutl snapshot status`
kubectl -n kube-system exec "$ETCD_POD" -- etcdutl snapshot status "$ETCD_DATA_DIR/$SNAP_NAME" -w table \
  || "${ETCDCTL[@]}" snapshot status "$ETCD_DATA_DIR/$SNAP_NAME" -w table

# --- move it out of the etcd data directory ---------------------------------------------
sudo mkdir -p "$BACKUP_DIR"
sudo mv "$HOST_DATA_DIR/$SNAP_NAME" "$BACKUP_DIR/$SNAP_NAME"
sudo chmod 600 "$BACKUP_DIR/$SNAP_NAME"            # the snapshot contains ALL Secrets!
echo "==> Snapshot stored as $BACKUP_DIR/$SNAP_NAME"

# --- retention --------------------------------------------------------------------------
OLD=$(sudo ls -1t "$BACKUP_DIR"/etcd-snapshot-*.db 2>/dev/null | tail -n +$((KEEP + 1)) || true)
if [ -n "$OLD" ]; then
    echo "==> Removing old snapshots (keeping $KEEP):"; echo "$OLD"
    echo "$OLD" | xargs -r sudo rm -f
fi
sudo ls -lh "$BACKUP_DIR"

echo
echo "REMINDER: a full control-plane backup also needs /etc/kubernetes/pki (CA keys!)"
echo "          e.g.  sudo tar czf $BACKUP_DIR/pki-$STAMP.tgz -C /etc/kubernetes pki"
