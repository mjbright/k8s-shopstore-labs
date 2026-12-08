#!/usr/bin/env bash
# =====================================================================================
# create-user.sh <user> [group] - a new Kubernetes USER with a client certificate signed
# by the cluster CA through the CertificateSigningRequest API, and a kubeconfig for it.
#
#   ./create-user.sh shop-dev shop-developers      -> ./shop-dev.kubeconfig
#
# Kubernetes has no "User" objects: a user is whoever presents a certificate signed by the
# cluster CA. CN = user name, O = group(s).
# =====================================================================================
set -euo pipefail
USER_NAME=${1:?usage: $0 <user> [group]}
GROUP=${2:-}
DAYS=${DAYS:-7}
WORK=${WORK:-$PWD}
cd "$WORK"

echo "==> 1. private key + certificate signing request (CN=$USER_NAME${GROUP:+, O=$GROUP})"
openssl genrsa -out "$USER_NAME.key" 2048 2>/dev/null
openssl req -new -key "$USER_NAME.key" -out "$USER_NAME.csr" -subj "/CN=$USER_NAME${GROUP:+/O=$GROUP}"
openssl req -in "$USER_NAME.csr" -noout -subject

echo "==> 2. submit it to the API server as a CertificateSigningRequest"
kubectl delete csr "$USER_NAME" --ignore-not-found >/dev/null
cat <<EOC | kubectl apply -f -
apiVersion: certificates.k8s.io/v1
kind: CertificateSigningRequest
metadata:
  name: $USER_NAME
spec:
  request: $(base64 -w0 < "$USER_NAME.csr")
  signerName: kubernetes.io/kube-apiserver-client
  expirationSeconds: $((DAYS * 86400))
  usages: ["client auth"]
EOC
kubectl get csr "$USER_NAME"                         # CONDITION Pending

echo "==> 3. approve it (an administrator's decision) and fetch the certificate"
kubectl certificate approve "$USER_NAME"
for i in $(seq 10); do
    CERT=$(kubectl get csr "$USER_NAME" -o jsonpath='{.status.certificate}')
    [ -n "$CERT" ] && break; sleep 1
done
echo "$CERT" | base64 -d > "$USER_NAME.crt"
openssl x509 -in "$USER_NAME.crt" -noout -subject -issuer -enddate

echo "==> 4. build $USER_NAME.kubeconfig (same cluster, new user + context)"
CLUSTER=$(kubectl config view --minify -o jsonpath='{.clusters[0].name}')
SERVER=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}')
kubectl config view --raw --minify -o jsonpath='{.clusters[0].cluster.certificate-authority-data}' | base64 -d > ca.crt
KC="$USER_NAME.kubeconfig"
rm -f "$KC"
kubectl --kubeconfig "$KC" config set-cluster "$CLUSTER" --server="$SERVER" --certificate-authority=ca.crt --embed-certs=true >/dev/null
kubectl --kubeconfig "$KC" config set-credentials "$USER_NAME" --client-certificate="$USER_NAME.crt" --client-key="$USER_NAME.key" --embed-certs=true >/dev/null
kubectl --kubeconfig "$KC" config set-context "$USER_NAME@$CLUSTER" --cluster="$CLUSTER" --user="$USER_NAME" --namespace=shopstore-fe >/dev/null
kubectl --kubeconfig "$KC" config use-context "$USER_NAME@$CLUSTER" >/dev/null
chmod 600 "$KC" "$USER_NAME.key"
echo
echo "Done:  kubectl --kubeconfig $WORK/$KC auth whoami"
echo "       (or merge it into ~/.kube/config: KUBECONFIG=~/.kube/config:$WORK/$KC kubectl config view --flatten)"
