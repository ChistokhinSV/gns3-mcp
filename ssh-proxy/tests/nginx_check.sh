#!/bin/sh
# nginx + FastAPI access control end to end, inside a running proxy container started
# with PROXY_API_KEY=testkey and an unreachable controller (see tests/README.md).
set -u
P=http://127.0.0.1:8022
KEY="X-API-Key: testkey"
fail=0
expect() {  # expect <name> <wanted> <got>
    if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: wanted [$2] got [$3]"; fail=1; fi
}
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }

python /app/tests/echo_server.py & ECHO=$!
sleep 1

expect "nginx config" "0" "$(nginx -t >/dev/null 2>&1; echo $?)"
expect "health public" "200" "$(code $P/health)"
expect "version public" "200" "$(code $P/version)"
expect "static UI -> login" "302 /login?next=/app.js" \
    "$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' $P/app.js | sed "s#http://127.0.0.1:8022##")"
expect "http-proxy -> login" "302" "$(code $P/http-proxy/127.0.0.1:9000/x)"
expect "_auth not reachable" "404" "$(code $P/_auth)"
expect "registry without login" "401" "$(code $P/proxy/registry)"
expect "registry with key" "200" "$(code -H "$KEY" $P/proxy/registry)"
V=$(grep -o '__version__ = "[^"]*"' /app/server/main.py | cut -d'"' -f2)
expect "whoami with key" "{\"user\":\"api-key\",\"version\":\"$V\"}" "$(curl -s -H "$KEY" $P/whoami)"
expect "local execute without login" "401" "$(code -X POST -H 'Content-Type: application/json' -d '{"command":"id"}' $P/local/execute)"
expect "token, GNS3 unreachable" "503" "$(code -H 'Authorization: Bearer abc' $P/proxy/registry)"
expect "tftp traversal" "400" "$(code -X POST -H "$KEY" -H 'Content-Type: application/json' -d '{"action":"download","filename":"../../etc/passwd"}' $P/tftp)"

# Device behind /http-proxy/ sees none of the proxy's credentials
seen=$(curl -s -H "$KEY" -H 'Authorization: Bearer abc' -H 'Cookie: a=1; gns3proxy_main=s1; b=2; gns3proxy_lab=s2' \
    $P/http-proxy/127.0.0.1:9000/echo)
expect "device: no api key" "" "$(echo "$seen" | python -c 'import json,sys; print(json.load(sys.stdin).get("x-api-key",""))')"
expect "device: no bearer" "" "$(echo "$seen" | python -c 'import json,sys; print(json.load(sys.stdin).get("authorization",""))')"
expect "device: own cookies kept" "a=1; b=2" "$(echo "$seen" | python -c 'import json,sys; print(json.load(sys.stdin).get("cookie",""))')"
seen=$(curl -s -H "$KEY" -H 'Authorization: Basic dXNlcjpwdw==' $P/http-proxy/127.0.0.1:9000/echo)
expect "device: basic auth kept" "Basic dXNlcjpwdw==" "$(echo "$seen" | python -c 'import json,sys; print(json.load(sys.stdin).get("authorization",""))')"

# Browser login with the key: cookie opens pages and devices, not the API
jar=/tmp/jar.txt
expect "login" "303" "$(code -c $jar -X POST --data 'username=&password=testkey&next=/' $P/login)"
expect "page with cookie" "200" "$(code -b $jar $P/app.js)"
expect "device with cookie" "200" "$(code -b $jar $P/http-proxy/127.0.0.1:9000/x)"
expect "API with cookie" "401" "$(code -b $jar -X POST -H 'Content-Type: application/json' -d '{"command":"id"}' $P/local/execute)"

kill $ECHO
exit $fail
