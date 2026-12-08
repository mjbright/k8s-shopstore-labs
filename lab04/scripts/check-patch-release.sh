#!/usr/bin/env bash
# =====================================================================================
# check-patch-release.sh - is there a newer PATCH release of the Kubernetes MINOR release
#                          we are running?  (e.g. running v1.34.1 -> is v1.34.3 out?)
#
# It NEVER proposes a new MINOR release (v1.34 -> v1.35): later labs depend on the
# current minor, and minor upgrades need much more care (one minor at a time, read the
# changelog, deprecated APIs...).
#
# Output: the last line is machine readable:
#     UPGRADE_TO=1.34.3          (an upgrade is available)
#     UPGRADE_TO=                (already up to date)
# Exit code: 0 = upgrade available, 1 = up to date, 2 = error
#
# Usage:   ./check-patch-release.sh
#          eval "$(./check-patch-release.sh | tail -1)"; echo $UPGRADE_TO
# =====================================================================================
set -uo pipefail

ver() { printf '%s\n' "$@" | sed 's/^v//'; }

# --- what are we running? -------------------------------------------------------------
SERVER=$(kubectl version -o yaml 2>/dev/null | awk '/serverVersion:/{f=1} f && /gitVersion:/{print $2; exit}')
KUBEADM=$(kubeadm version -o short 2>/dev/null || true)
echo "API server version : ${SERVER:-unknown}"
echo "kubeadm version    : ${KUBEADM:-not installed on this Node}"
echo "Node versions      :"
kubectl get nodes -o custom-columns='NODE:.metadata.name,KUBELET:.status.nodeInfo.kubeletVersion' 2>/dev/null | sed 's/^/    /'

CURRENT=$(ver "${SERVER:-$KUBEADM}")
[ -z "$CURRENT" ] && { echo "ERROR: cannot determine the current version"; echo "UPGRADE_TO="; exit 2; }
MINOR=$(echo "$CURRENT" | cut -d. -f1,2)                    # e.g. 1.34
echo "Current minor      : $MINOR (current patch: $CURRENT)"

# --- latest patch for this minor, according to the Kubernetes release infrastructure --
LATEST_UPSTREAM=$(curl -fsSL "https://dl.k8s.io/release/stable-${MINOR}.txt" 2>/dev/null | sed 's/^v//')
echo "Latest upstream    : ${LATEST_UPSTREAM:-unknown} (https://dl.k8s.io/release/stable-${MINOR}.txt)"

# --- latest patch available in the apt repository (pkgs.k8s.io is one repo per minor) -
LATEST_PKG=""
if command -v apt-cache >/dev/null; then
    sudo apt-get update -qq >/dev/null 2>&1 || true
    LATEST_PKG=$(apt-cache madison kubeadm 2>/dev/null | awk '{print $3}' | grep "^${MINOR}\." \
                 | sort -V | tail -1)                       # e.g. 1.34.3-1.1
    echo "Latest apt package : ${LATEST_PKG:-none found} (apt-cache madison kubeadm)"
fi
LATEST_PKG_VER=${LATEST_PKG%%-*}

# We can only install what the package repository offers
TARGET=${LATEST_PKG_VER:-$LATEST_UPSTREAM}
if [ -z "$TARGET" ]; then
    echo "ERROR: could not determine the latest patch release"; echo "UPGRADE_TO="; exit 2
fi
if [ "$(echo "$TARGET" | cut -d. -f1,2)" != "$MINOR" ]; then
    echo "ERROR: refusing to change MINOR release ($MINOR -> $TARGET)"; echo "UPGRADE_TO="; exit 2
fi

if [ "$(printf '%s\n%s\n' "$CURRENT" "$TARGET" | sort -V | tail -1)" = "$CURRENT" ]; then
    echo ">>> Up to date: $CURRENT is the latest $MINOR patch release."
    echo "UPGRADE_TO="
    exit 1
fi
echo ">>> A new patch release is available: $CURRENT -> $TARGET"
echo ">>> Upgrade the control-plane Node first:  sudo ./upgrade-node.sh $TARGET"
echo ">>> then each worker Node:                 sudo ./upgrade-node.sh $TARGET"
echo "UPGRADE_TO=$TARGET"
exit 0
