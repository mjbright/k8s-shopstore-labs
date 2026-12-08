#!/usr/bin/env bash
# Stretch 13.2-S1: debugging without a shell in the image.
# The frontend runs python:slim (no curl, no ps, no netstat). Attach an EPHEMERAL container
# that shares its process namespace and network:
POD=$(kubectl -n shopstore-fe get pod -l tier=frontend,track=stable -o jsonpath='{.items[0].metadata.name}')
kubectl -n shopstore-fe debug -it "$POD" --image=nicolaka/netshoot --target=frontend --profile=general -- bash
# inside:  ps aux ; ss -tlnp ; curl -s localhost:8080/info ; curl -s $BACKEND_URL... (env of the target is not shared)
# afterwards: kubectl -n shopstore-fe get pod $POD -o jsonpath='{.spec.ephemeralContainers}'
# Other forms:
#   kubectl debug node/<node> -it --image=busybox      # a Pod on the Node with the host filesystem in /host
#   kubectl -n shopstore-fe debug $POD -it --copy-to=frontend-debug --container=frontend -- sh   # a modified copy
