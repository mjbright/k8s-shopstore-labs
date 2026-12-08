#!/usr/bin/env python3
"""
promotion-controller - a (very) simple Kubernetes controller for the Promotion custom resource
(shop.example.com/v1), written with the Python standard library only.

What it does, in a loop ("reconcile"):
  1. LIST all Promotions of WATCH_NAMESPACE
  2. for each one, compute its state from today's date: Scheduled | Active | Expired | Suspended
     and write it to the object's STATUS sub-resource (only when it changed)
  3. write the ACTIVE promotions as JSON into the ConfigMaps listed in TARGET_CONFIGMAPS
     (mounted by the ShopStore frontend - badges, banner - and backend - discounted cart prices)
It then WATCHES Promotions and reconciles again on every change, and at least every RESYNC_SECONDS
(dates change even when nobody touches the objects!).

Where is the API server?
  * in a Pod: https://kubernetes.default.svc with the ServiceAccount token (automatic)
  * outside : through `kubectl proxy` (default http://127.0.0.1:8001) or API_URL

Environment:
  WATCH_NAMESPACE    Namespace of the Promotions       (default shopstore-be)
  TARGET_CONFIGMAPS  <ns>/<name>,...                   (default shopstore-fe/shopstore-promotions,shopstore-be/shopstore-promotions)
  RESYNC_SECONDS     maximum time between reconciles   (default 60)
  API_URL            API server URL (outside a Pod)    (default http://127.0.0.1:8001)
  TODAY              override today's date YYYY-MM-DD  (for testing)
"""
import datetime
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request

GROUP, VERSION, PLURAL = "shop.example.com", "v1", "promotions"
NS = os.environ.get("WATCH_NAMESPACE", "shopstore-be")
TARGETS = [t.split("/", 1) for t in os.environ.get(
    "TARGET_CONFIGMAPS", "shopstore-fe/shopstore-promotions,shopstore-be/shopstore-promotions").split(",") if t]
RESYNC = int(os.environ.get("RESYNC_SECONDS", "60"))
SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"

if os.path.exists(f"{SA_DIR}/token"):                       # running in a Pod
    API = "https://kubernetes.default.svc"
    SSL_CTX = ssl.create_default_context(cafile=f"{SA_DIR}/ca.crt")
else:                                                       # running next to `kubectl proxy`
    API = os.environ.get("API_URL", "http://127.0.0.1:8001").rstrip("/")
    SSL_CTX = None

last_configmap_payload = None


def log(msg):
    print(f"{time.strftime('%H:%M:%S')} [promotion-controller] {msg}", flush=True)


def request(method, path, body=None, ctype="application/json", timeout=30, stream=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", ctype)
    if SSL_CTX:   # re-read the token every time: it is rotated by the kubelet
        req.add_header("Authorization", "Bearer " + open(f"{SA_DIR}/token").read().strip())
    resp = urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX)
    return resp if stream else json.loads(resp.read() or b"{}")


def today():
    return os.environ.get("TODAY") or datetime.date.today().isoformat()


def desired_state(spec):
    """Business logic: the state a Promotion should have today."""
    t = today()
    if spec.get("suspend"):
        return "Suspended", f"suspended by its owner"
    if t < spec["startDate"]:
        return "Scheduled", f"starts on {spec['startDate']}"
    if t > spec["endDate"]:
        return "Expired", f"ended on {spec['endDate']}"
    return "Active", f"{spec['discountPercent']}% off until {spec['endDate']}"


def reconcile():
    global last_configmap_payload
    lst = request("GET", f"/apis/{GROUP}/{VERSION}/namespaces/{NS}/{PLURAL}")
    active = []
    for p in lst.get("items", []):
        name, spec, status = p["metadata"]["name"], p.get("spec", {}), p.get("status", {})
        state, message = desired_state(spec)
        new_status = {"state": state, "active": state == "Active", "message": message,
                      "observedGeneration": p["metadata"].get("generation", 0)}
        if any(status.get(k) != v for k, v in new_status.items()):
            new_status["lastReconciled"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            request("PATCH", f"/apis/{GROUP}/{VERSION}/namespaces/{NS}/{PLURAL}/{name}/status",
                    {"status": new_status}, ctype="application/merge-patch+json")
            log(f"promotion {name}: {status.get('state', '-')} -> {state} ({message})")
        if state == "Active":
            active.append({"name": name, "title": spec.get("title", name),
                           "discountPercent": spec["discountPercent"], "gender": spec.get("gender", ""),
                           "category": spec.get("category", ""), "endDate": spec["endDate"]})
    active.sort(key=lambda a: -a["discountPercent"])
    payload = json.dumps({"promotions": active}, indent=1)
    if payload != last_configmap_payload:
        for ns, cm in TARGETS:
            write_configmap(ns, cm, payload)
        last_configmap_payload = payload
        log(f"{len(active)} active promotion(s) published to {', '.join(f'{n}/{c}' for n, c in TARGETS)}")
    return lst["metadata"]["resourceVersion"]


def write_configmap(ns, name, payload):
    body = {"apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": ns, "labels": {"app.kubernetes.io/managed-by": "promotion-controller"}},
            "data": {"promotions.json": payload}}
    try:
        request("PATCH", f"/api/v1/namespaces/{ns}/configmaps/{name}", {"data": body["data"]},
                ctype="application/merge-patch+json")
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        request("POST", f"/api/v1/namespaces/{ns}/configmaps", body)
        log(f"created ConfigMap {ns}/{name}")


def watch(resource_version):
    """Block until something changes (or RESYNC seconds elapse)."""
    path = (f"/apis/{GROUP}/{VERSION}/namespaces/{NS}/{PLURAL}?watch=true"
            f"&resourceVersion={resource_version}&timeoutSeconds={RESYNC}&allowWatchBookmarks=false")
    with request("GET", path, timeout=RESYNC + 10, stream=True) as resp:
        for line in resp:                       # one JSON event per line
            ev = json.loads(line)
            obj = ev.get("object", {})
            if ev.get("type") == "ERROR":
                log(f"watch error: {obj.get('message')}")   # e.g. 410 Gone: resourceVersion too old
                return
            log(f"event {ev.get('type')} promotion/{obj.get('metadata', {}).get('name')}")
            return                              # level-triggered: just reconcile everything again


def main():
    log(f"API={API} namespace={NS} targets={TARGETS} resync={RESYNC}s today={today()}")
    while True:
        try:
            rv = reconcile()
            watch(rv)
        except urllib.error.HTTPError as e:
            log(f"API error {e.code} {e.reason}: {e.read()[:300]!r}")
            time.sleep(5)
        except (urllib.error.URLError, OSError, ValueError) as e:
            log(f"error: {e} - retrying in 5s")
            time.sleep(5)
        except KeyboardInterrupt:
            sys.exit(0)


if __name__ == "__main__":
    main()
