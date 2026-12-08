#!/bin/bash
# nodechecks.sh v2 - adds: a summary line every minute, memory info, emoji markers.
# (v1 description) runs in every DaemonSet Pod and reports on ITS Node:
#   * disk space of the Node's root filesystem (mounted read-only at /host)
#   * Node conditions that indicate a problem (NotReady, DiskPressure, MemoryPressure, PIDPressure...)
#   * changes of: labels, annotations, taints, schedulability (cordon), Pods running on the Node
# Everything goes to stdout -> kubectl logs -f -l app=nodechecks-ds -c checker --prefix
VERSION="v2"
INTERVAL=${INTERVAL:-10}
DISK_WARN_PCT=${DISK_WARN_PCT:-80}
NODE=${NODE_NAME:?NODE_NAME must be set (downward API)}
HOST_ROOT=${HOST_ROOT:-/host}            # the Node's / is mounted here (hostPath, read-only)

API=https://kubernetes.default.svc
SA=/var/run/secrets/kubernetes.io/serviceaccount
STATE=/tmp/nodechecks; mkdir -p $STATE

log()  {
    local icon="🔎"
    case "$*" in *WARN*|*PROBLEM*|*ERROR*) icon="🚨";; *"+]"*) icon="➕";; *"-]"*) icon="➖";; esac
    echo "$(date +%H:%M:%S) [$VERSION][$NODE] $icon $*"
}
api()  { curl -sS --fail --cacert $SA/ca.crt -H "Authorization: Bearer $(cat $SA/token)" "$API$1"; }

# Compare a sorted list with the previous one, report additions (+) and removals (-)
diff_report() {   # $1 = kind, $2 = new content
    local kind=$1 new=$STATE/$1.new old=$STATE/$1.old
    printf '%s\n' "$2" | sed '/^$/d' | sort > "$new"
    if [ -f "$old" ]; then
        comm -13 "$old" "$new" | while read -r l; do log "[$kind +] $l"; done
        comm -23 "$old" "$new" | while read -r l; do log "[$kind -] $l"; done
    fi
    mv "$new" "$old"
}

disk_report() {
    df -P "$HOST_ROOT" | awk -v w="$DISK_WARN_PCT" 'NR==2 { gsub("%","",$5);
        printf "%s %d %d %d\n", ($5 >= w ? "WARN" : "OK"), $5, $4/1024, $2/1024 }'
}

# ----------------------------------------------------------------------------------------
log "nodechecks $VERSION starting (interval ${INTERVAL}s, disk warning at ${DISK_WARN_PCT}%)"
read -r st pct free_mb total_mb < <(disk_report)
log "DISK: / is ${pct}% used, ${free_mb} MiB free of ${total_mb} MiB"
LAST_DISK=$st
log "MEM: $(awk '/MemTotal/{t=$2} /MemAvailable/{a=$2} END{printf "%d MiB available of %d MiB", a/1024, t/1024}' /proc/meminfo)"
LOOPS=0

while true; do
    if ! NODEJSON=$(api /api/v1/nodes/$NODE); then
        log "ERROR: cannot read Node $NODE from the API (RBAC? network?)"; sleep "$INTERVAL"; continue
    fi
    PODS=$(api "/api/v1/pods?fieldSelector=spec.nodeName%3D$NODE" \
           | jq -r '.items[] | "\(.metadata.namespace)/\(.metadata.name)"')

    diff_report LABEL      "$(jq -r '.metadata.labels // {} | to_entries[] | "\(.key)=\(.value)"' <<<"$NODEJSON")"
    diff_report ANNOTATION "$(jq -r '.metadata.annotations // {} | to_entries[] | "\(.key)=\(.value)"' <<<"$NODEJSON" | cut -c1-120)"
    diff_report TAINT      "$(jq -r '.spec.taints // [] | .[] | "\(.key)=\(.value // ""):\(.effect)"' <<<"$NODEJSON")"
    diff_report SCHEDULING "$(jq -r 'if .spec.unschedulable then "cordoned (SchedulingDisabled)" else "schedulable" end' <<<"$NODEJSON")"
    diff_report CONDITION  "$(jq -r '.status.conditions[] | select((.type=="Ready" and .status!="True") or (.type!="Ready" and .status=="True")) | "PROBLEM \(.type)=\(.status) (\(.reason))"' <<<"$NODEJSON")"
    diff_report POD        "$PODS"
    if [ -z "$BASELINE_DONE" ]; then
        log "BASELINE: $(wc -l < $STATE/POD.old) Pods, $(wc -l < $STATE/LABEL.old) labels, $(wc -l < $STATE/ANNOTATION.old) annotations, taints: [$(paste -sd, $STATE/TAINT.old)], $(cat $STATE/SCHEDULING.old)"
        BASELINE_DONE=1
    fi

    read -r st pct free_mb total_mb < <(disk_report)
    if [ "$st" != "$LAST_DISK" ] || [ "$st" = WARN ]; then
        log "DISK $st: / is ${pct}% used, ${free_mb} MiB free"
    fi
    LAST_DISK=$st
    LOOPS=$((LOOPS + 1))
    if [ $((LOOPS * INTERVAL % 60)) -lt "$INTERVAL" ]; then
        log "SUMMARY: $(wc -l < $STATE/POD.old) Pods, $(wc -l < $STATE/LABEL.old) labels, $(sed '/^$/d' $STATE/TAINT.old | wc -l) taints, disk ${pct}% used, $(cat $STATE/SCHEDULING.old)"
    fi
    sleep "$INTERVAL"
done
