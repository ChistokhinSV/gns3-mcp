# SSH proxy tests

The tests need the proxy's own dependencies (netmiko, ...) and the image's `runner` user
(commands of `/local/execute` switch to it, which needs root), so they run in the proxy
image. From the repository root:

```bash
docker build -t gns3-ssh-proxy:test ssh-proxy
# unit tests (auth, app, discovery, ubridge ports, commands as runner; GNS3 faked)
docker run --rm -v "$PWD/ssh-proxy/tests:/app/tests" gns3-ssh-proxy:test \
    sh -c "pip install -q pytest && python -m pytest -q tests"
# nginx + FastAPI end to end (key set, GNS3 unreachable)
docker run -d --name proxy-test -e PROXY_API_KEY=testkey -e CONTROLLER_HOST=127.0.0.1 \
    -e CONTROLLER_PORT=9 -v "$PWD/ssh-proxy/tests:/app/tests" gns3-ssh-proxy:test
docker exec proxy-test sh /app/tests/nginx_check.sh
docker rm -f proxy-test
```
