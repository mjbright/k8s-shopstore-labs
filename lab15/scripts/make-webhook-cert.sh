#!/usr/bin/env bash
# =====================================================================================
# make-webhook-cert.sh - TLS for the Python admission webhook of Lab 15.3.
# The API server ONLY calls webhooks over HTTPS, and checks the server certificate against
# the caBundle of the ValidatingWebhookConfiguration. So we:
#   1. create a CA and a certificate for  promotion-webhook.shopstore-sec.svc
#   2. store certificate + key in the Secret shopstore-sec/promotion-webhook-tls (mounted by the webhook Pod)
#   3. write the CA (base64) into the webhook configuration -> validatingwebhook.yaml
# =====================================================================================
set -euo pipefail
HERE=$(cd "$(dirname "$0")/.." && pwd)
D=${WORK:-$PWD}/webhook-tls; mkdir -p "$D"; cd "$D"
SVC=promotion-webhook; NS=shopstore-sec
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -keyout ca.key -out ca.crt -subj "/CN=ShopStore webhook CA" 2>/dev/null
cat > san.cnf <<EOC
[req]
distinguished_name = dn
prompt = no
[dn]
CN = $SVC.$NS.svc
[ext]
subjectAltName = DNS:$SVC, DNS:$SVC.$NS, DNS:$SVC.$NS.svc, DNS:$SVC.$NS.svc.cluster.local
extendedKeyUsage = serverAuth
EOC
openssl req -newkey rsa:2048 -nodes -keyout tls.key -out tls.csr -config san.cnf 2>/dev/null
openssl x509 -req -in tls.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 365 -out tls.crt \
    -extfile san.cnf -extensions ext 2>/dev/null
kubectl get ns $NS >/dev/null 2>&1 || kubectl create ns $NS
kubectl -n $NS create secret tls promotion-webhook-tls --cert=tls.crt --key=tls.key --dry-run=client -o yaml | kubectl apply -f -
CA_BUNDLE=$(base64 -w0 < ca.crt)
sed "s|CA_BUNDLE_PLACEHOLDER|$CA_BUNDLE|" "$HERE/solution/15.3/validatingwebhook.yaml" > "$D/validatingwebhook.yaml"
echo "Secret $NS/promotion-webhook-tls created."
echo "Webhook configuration with the caBundle: $D/validatingwebhook.yaml"
