#!/usr/bin/env bash
# GitHub runner only. Reuse the isolated upgrade-test volume and the exact candidate image.
set -euo pipefail
[[ "$GITHUB_ACTIONS" == true && "$COMPOSE_PROJECT_NAME" == "guotrace-ci-$GITHUB_RUN_ID" ]]
temp=$(mktemp -d)
mkdir "$temp/cert"
primary=https://parcel.example.test:18445
alternate=https://mirror.example.test:18445
export WEB_TLS_HOST_DIR="$temp/cert" WEB_ORIGIN="$primary,$alternate"
export COMPOSE_FILE=compose.yaml:compose.https.example.yaml
issue() {
  openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -x509 -days 1 \
    -subj /CN=parcel.example.test -addext subjectAltName=DNS:parcel.example.test,DNS:mirror.example.test \
    -keyout "$temp/cert/privkey.pem" -out "$temp/cert/fullchain.pem"
  # Only these temporary test files under a runner-private directory go into the read-only mount.
  chmod 755 "$temp/cert"
  chmod 644 "$temp/cert/"*.pem
}
issue
ADMIN_SHA256=$(printf %s "domain-test-only" | sha256sum | cut -d' ' -f1)
export ADMIN_SHA256
previous=$(docker compose exec -T guotrace sha256sum /data/local.crt)
docker compose config --quiet
docker compose up -d --no-build --pull never --wait guotrace
id=$(docker compose ps -q guotrace)
test "$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/run/guotrace-tls"}}{{.RW}}{{end}}{{end}}' "$id")" = false
site() {
  curl -sS --noproxy '*' --max-time 6 --cacert "$temp/cert/fullchain.pem" \
    --resolve parcel.example.test:18445:127.0.0.1 --resolve mirror.example.test:18445:127.0.0.1 \
    -H 'X-GuoTrace: 1' -H 'Content-Type: application/json' "$@"
}
site -f -c "$temp/session" -H "Origin: $primary" -d '{"key":"domain-test-only"}' \
  -o /dev/null "$primary/api/unlock"
site -f -c "$temp/second-session" -H "Origin: $alternate" -d '{"key":"domain-test-only"}' \
  -o /dev/null "$alternate/api/unlock"
test "$(site -b "$temp/session" -H "Origin: $alternate" -d '{}' -w '%{http_code}' \
  -o /dev/null "$primary/api/list")" = 403
test "$(site -b "$temp/session" -H 'Origin: https://other.example.test' -d '{}' -w '%{http_code}' \
  -o /dev/null "$primary/api/list")" = 403
site -f -b "$temp/session" -H "Origin: $primary" -d '{}' "$primary/api/ha_status" \
  | jq -e '.local_address == "https://127.0.0.1:18445"' >/dev/null
# Verify the documented proxy target with the original LAN certificate and browser Host.
docker compose exec -T guotrace cat /data/local.crt > "$temp/lan.crt"
curl -fsS --noproxy '*' --max-time 6 --cacert "$temp/lan.crt" --resolve localhost:18445:127.0.0.1 \
  -H 'Host: parcel.example.test:18445' -H "Origin: $primary" -H 'X-GuoTrace: 1' \
  -H 'Content-Type: application/json' -d '{"key":"domain-test-only"}' \
  -o /dev/null https://localhost:18445/api/unlock
issue
# The listener checks for an updated key pair without invalidating a browser's current session.
for attempt in $(seq 1 42); do
  if site -f -b "$temp/session" -H "Origin: $primary" -d '{}' \
      -o /dev/null "$primary/api/list" 2>/dev/null; then
    break
  fi
  if [[ "$attempt" = 42 ]]; then
    echo 'Certificate rotation failed'
    exit 1
  fi
  sleep 2
done
site -f -b "$temp/second-session" -H "Origin: $alternate" -d '{}' -o /dev/null "$alternate/api/list"
test "$(docker compose ps -q guotrace)" = "$id"
test "$(docker compose exec -T guotrace sha256sum /data/local.crt)" = "$previous"
echo 'Domain, verified TLS, origin, session, certificate rotation and HA identity OK'
