#!/usr/bin/env bash
# =====================================================================================
# make-shop-cert.sh <public-ip> - a small private CA and a TLS certificate for the shop's
# host names  shop.<ip>.nip.io, staging.<ip>.nip.io, api.<ip>.nip.io, linkerd.<ip>.nip.io
# (no real DNS name / FQDN needed: nip.io resolves <anything>.<ip>.nip.io to <ip>)
# then stores it in the Secret "shop-tls" (type kubernetes.io/tls) in Namespace shopstore-gw.
# =====================================================================================
set -euo pipefail
IP=${1:?usage: $0 <public-ip>}
D=${WORK:-$PWD}/shop-tls; mkdir -p "$D"; cd "$D"
DOMAIN="$IP.nip.io"

if [ ! -f shopstore-ca.key ]; then
    echo "==> creating the ShopStore CA (valid 1 year)"
    openssl req -x509 -newkey rsa:2048 -nodes -days 365 -keyout shopstore-ca.key -out shopstore-ca.crt \
        -subj "/CN=ShopStore Training CA/O=ShopStore" 2>/dev/null
fi

echo "==> server certificate for *.$DOMAIN"
cat > san.cnf <<EOC
[req]
distinguished_name = dn
prompt = no
[dn]
CN = shop.$DOMAIN
O = ShopStore
[ext]
subjectAltName = DNS:shop.$DOMAIN, DNS:staging.$DOMAIN, DNS:api.$DOMAIN, DNS:linkerd.$DOMAIN, DNS:*.$DOMAIN
keyUsage = digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
EOC
openssl req -newkey rsa:2048 -nodes -keyout shop.key -out shop.csr -config san.cnf 2>/dev/null
openssl x509 -req -in shop.csr -CA shopstore-ca.crt -CAkey shopstore-ca.key -CAcreateserial \
    -days 90 -out shop.crt -extfile san.cnf -extensions ext 2>/dev/null
openssl x509 -in shop.crt -noout -subject -issuer -dates -ext subjectAltName

echo "==> Secret shopstore-gw/shop-tls"
kubectl -n shopstore-gw create secret tls shop-tls --cert=shop.crt --key=shop.key --dry-run=client -o yaml | kubectl apply -f -
echo "CA certificate (import it in your browser / use with curl --cacert): $D/shopstore-ca.crt"
