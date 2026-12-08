#!/usr/bin/env bash
# pod-log-files.sh <namespace> <pod> - where are the log files of this Pod on its Node?
# Run it anywhere kubectl works; it prints the paths and the commands to run ON the Node.
set -euo pipefail
NS=${1:?usage: $0 <namespace> <pod>}; POD=${2:?usage: $0 <namespace> <pod>}
UID_=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.metadata.uid}')
NODE=$(kubectl -n "$NS" get pod "$POD" -o jsonpath='{.spec.nodeName}')
echo "Pod $NS/$POD  uid=$UID_  runs on Node: $NODE"
echo
echo "Containers (with restart counts):"
kubectl -n "$NS" get pod "$POD" -o jsonpath='{range .status.initContainerStatuses[*]}  init  {.name}  restarts={.restartCount}{"\n"}{end}{range .status.containerStatuses[*]}  main  {.name}  restarts={.restartCount}  id={.containerID}{"\n"}{end}'
echo
echo "On $NODE, the kubelet/container runtime writes the logs to:"
echo "  /var/log/pods/${NS}_${POD}_${UID_}/<container>/<restart-count>.log     (real files, rotated)"
echo "  /var/log/containers/${POD}_${NS}_<container>-<container-id>.log   (symlinks, used by log shippers)"
echo
echo "Commands to run on $NODE:"
echo "  sudo ls -lR /var/log/pods/${NS}_${POD}_${UID_}/"
echo "  sudo ls -l /var/log/containers/ | grep ${POD}"
echo "  sudo tail -5 /var/log/pods/${NS}_${POD}_${UID_}/*/0.log"
echo "  sudo crictl ps --pod \$(sudo crictl pods --name ${POD} -q)"
echo "  sudo crictl logs --tail 5 <container-id>"
echo "  sudo journalctl -u kubelet --since '10 min ago' | grep ${POD}"
