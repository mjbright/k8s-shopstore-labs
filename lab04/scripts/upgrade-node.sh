#!/usr/bin/env bash
# =====================================================================================
# upgrade-node.sh - upgrade THIS Node to a new PATCH release of the SAME minor release
#
#   sudo ./upgrade-node.sh 1.34.3         # explicit target
#   sudo ./upgrade-node.sh                # target = result of check-patch-release.sh
#
# Run it on the control-plane Node FIRST, then on each worker Node.
#
# Steps (from the official kubeadm upgrade procedure):
#   1. upgrade the kubeadm package
#   2. control plane: kubeadm upgrade plan + kubeadm upgrade apply vX.Y.Z
#      worker       : kubeadm upgrade node
#   3. drain the Node            (needs kubectl + admin credentials, see below)
#   4. upgrade kubelet + kubectl packages, restart kubelet
#   5. uncordon the Node
#
# Drain/uncordon need a kubeconfig. On the control plane we use /etc/kubernetes/admin.conf.
# On a worker, if no working kubeconfig is found, the script PAUSES and asks you to run
# the drain/uncordon commands from the control-plane Node.
# =====================================================================================
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)

[ "$(id -u)" -eq 0 ] || { echo "Please run with sudo"; exit 1; }

NODE_NAME=${NODE_NAME:-$(hostname | tr '[:upper:]' '[:lower:]')}
if [ -f /etc/kubernetes/manifests/kube-apiserver.yaml ]; then ROLE=control-plane; else ROLE=worker; fi

# --- kubectl access for drain/uncordon -------------------------------------------------
KUBECTL=""
for kc in /etc/kubernetes/admin.conf "${SUDO_USER:+/home/$SUDO_USER/.kube/config}"; do
    if [ -n "$kc" ] && [ -f "$kc" ] && kubectl --kubeconfig "$kc" get node "$NODE_NAME" >/dev/null 2>&1; then
        KUBECTL="kubectl --kubeconfig $kc"; break
    fi
done

# --- target version --------------------------------------------------------------------
TARGET=${1:-}
if [ -z "$TARGET" ]; then
    if [ -n "$KUBECTL" ]; then
        eval "$(KUBECONFIG=${KUBECTL##* } "$HERE/check-patch-release.sh" | tail -1)" || true
        TARGET=${UPGRADE_TO:-}
    fi
    [ -z "$TARGET" ] && { echo "Nothing to do (or pass the version explicitly: $0 1.34.3)"; exit 0; }
fi
TARGET=${TARGET#v}
CURRENT=$(kubelet --version | awk '{print $2}' | sed 's/^v//')
CUR_MINOR=$(echo "$CURRENT" | cut -d. -f1,2); TGT_MINOR=$(echo "$TARGET" | cut -d. -f1,2)

echo "Node $NODE_NAME ($ROLE): kubelet $CURRENT -> $TARGET"
if [ "$CUR_MINOR" != "$TGT_MINOR" ]; then
    echo "REFUSED: $CURRENT -> $TARGET changes the MINOR release. This lab only allows PATCH upgrades."
    exit 1
fi

apt-get update -qq
PKG=$(apt-cache madison kubeadm | awk '{print $3}' | grep "^${TARGET}-" | sort -V | tail -1)
[ -z "$PKG" ] && { echo "ERROR: kubeadm $TARGET not found in the apt repository"; exit 1; }
echo "Package version: $PKG"

pause_for() {   # $1 = command to run on the control plane
    echo
    echo "  >>> No admin kubeconfig on this Node. On the CONTROL-PLANE Node, run:"
    echo "  >>>     $1"
    read -r -p "  >>> Press ENTER when done... " _
}

# 1. kubeadm --------------------------------------------------------------------------
echo "==> [1/5] Upgrading kubeadm"
apt-mark unhold kubeadm
apt-get install -y kubeadm="$PKG"
apt-mark hold kubeadm
kubeadm version -o short

# 2. kubeadm upgrade -------------------------------------------------------------------
if [ "$ROLE" = control-plane ]; then
    echo "==> [2/5] kubeadm upgrade plan / apply"
    kubeadm upgrade plan "v$TARGET" || true
    kubeadm upgrade apply "v$TARGET" --yes
else
    echo "==> [2/5] kubeadm upgrade node"
    kubeadm upgrade node
fi

# 3. drain -----------------------------------------------------------------------------
DRAIN="kubectl drain $NODE_NAME --ignore-daemonsets --delete-emptydir-data"
echo "==> [3/5] Draining $NODE_NAME"
if [ -n "$KUBECTL" ]; then ${KUBECTL} drain "$NODE_NAME" --ignore-daemonsets --delete-emptydir-data
else pause_for "$DRAIN"; fi

# 4. kubelet + kubectl -----------------------------------------------------------------
echo "==> [4/5] Upgrading kubelet and kubectl"
apt-mark unhold kubelet kubectl
apt-get install -y kubelet="$PKG" kubectl="$PKG"
apt-mark hold kubelet kubectl
systemctl daemon-reload
systemctl restart kubelet
sleep 10

# 5. uncordon --------------------------------------------------------------------------
echo "==> [5/5] Uncordoning $NODE_NAME"
if [ -n "$KUBECTL" ]; then
    ${KUBECTL} uncordon "$NODE_NAME"
    ${KUBECTL} get nodes -o wide
else pause_for "kubectl uncordon $NODE_NAME"; fi

echo "Done: $(kubelet --version)"
