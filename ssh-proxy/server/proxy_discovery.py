"""
Lab proxy discovery through the GNS3 API (GM-139)

Lab proxies are GNS3 Docker nodes running the gns3-ssh-proxy image. The main proxy
lists the started ones in opened projects: node id, name, project and console port all
come from GNS3, so the proxy needs no Docker socket. Before 0.7.0 it listed containers
through /var/run/docker.sock, which gave anyone with a proxy login root on the host.
"""

import logging
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)

PROXY_IMAGE = "chistokhinsv/gns3-ssh-proxy"


class ProxyInfo:
    """Information about a discovered lab proxy"""

    def __init__(
        self,
        proxy_id: str,
        hostname: str,
        project_id: str,
        container_id: str,
        image: str,
        url: Optional[str] = None,
        console_port: Optional[int] = None,
    ):
        self.proxy_id = proxy_id  # GNS3 node_id (persistent)
        self.hostname = hostname  # Exact GNS3 node name
        self.project_id = project_id
        self.container_id = container_id  # For reference only
        self.image = image
        self.url = url  # http://<CONTROLLER_HOST>:<console_port>
        self.console_port = console_port

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for JSON serialization"""
        return {
            "proxy_id": self.proxy_id,
            "hostname": self.hostname,
            "project_id": self.project_id,
            "container_id": self.container_id,
            "image": self.image,
            "url": self.url,
            "console_port": self.console_port,
            "discovered_via": "gns3_api",
        }


def proxy_from_node(node: Dict[str, Any], gns3_host: str, image: str = PROXY_IMAGE) -> Optional[ProxyInfo]:
    """A ProxyInfo for a started gns3-ssh-proxy Docker node, else None."""
    properties = node.get("properties") or {}
    node_image = properties.get("image") or ""
    if node.get("node_type") != "docker" or image not in node_image:
        return None
    if node.get("status") != "started" or not node.get("console"):
        return None
    console_port = int(node["console"])
    return ProxyInfo(
        proxy_id=node["node_id"],
        hostname=node.get("name", ""),
        project_id=node["project_id"],
        container_id=(properties.get("container_id") or "")[:12],
        image=node_image,
        url=f"http://{gns3_host}:{console_port}",
        console_port=console_port,
    )


class GNS3ProxyDiscovery:
    """Finds lab proxies among the nodes of opened GNS3 projects"""

    def __init__(self, client: httpx.AsyncClient, gns3_host: str, image: str = PROXY_IMAGE):
        """
        Args:
            client: httpx client with base_url = the GNS3 controller and GNS3Login auth
            gns3_host: host put in the proxy URLs (the MCP swaps "localhost" for its GNS3 host)
            image: image name a node must use to count as a lab proxy
        """
        self.client = client
        self.gns3_host = gns3_host
        self.image = image

    async def _get(self, path: str) -> Any:
        response = await self.client.get(path)
        response.raise_for_status()
        return response.json()

    async def discover_proxies(self) -> List[ProxyInfo]:
        """All started lab proxies; raises httpx errors when GNS3 cannot be asked"""
        proxies: List[ProxyInfo] = []
        for project in await self._get("/v3/projects"):
            if project.get("status") != "opened":
                continue
            try:
                nodes = await self._get(f"/v3/projects/{project['project_id']}/nodes")
            except httpx.HTTPStatusError as e:
                # A project closed between the two calls
                logger.debug("Skipping project %s: %s", project.get("name"), e)
                continue
            for node in nodes:
                node.setdefault("project_id", project["project_id"])
                proxy = proxy_from_node(node, self.gns3_host, self.image)
                if proxy:
                    proxies.append(proxy)
                    logger.info("Discovered lab proxy %s (%s) at %s", proxy.hostname, proxy.proxy_id, proxy.url)
        return proxies
