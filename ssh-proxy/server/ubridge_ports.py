"""ubridge hypervisor ports for traffic widgets (GM-139)

GNS3 starts one ubridge per node with "-H <host>:<port>"; widgets read link counters
from those TCP ports. Only a process that sees the host's PIDs can find them.

Before 0.7.0 the main proxy itself ran with `pid: host`. Now a separate small container
does it (the `gns3-ssh-proxy-ubridge` service in docker-compose.yml: `pid: host`, user
nobody, no capabilities, no network, read-only) and writes the ports to a file in a
volume shared with the proxy:

    python -m server.ubridge_ports --out /run/gns3-proxy/ubridge-ports.json

The proxy reads that file and falls back to its own /proc (works with `pid: host`).
"""

import argparse
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

PORTS_FILE = "/run/gns3-proxy/ubridge-ports.json"
SCAN_INTERVAL = 5  # seconds between scans in the scanner container
MAX_AGE = 60  # seconds; an older file means the scanner stopped

_HOST_PORT = re.compile(r"(?:.*:)?(\d+)$")


def port_from_cmdline(raw: bytes) -> Optional[int]:
    """The -H port of a ubridge command line (NUL separated), else None"""
    args = raw.decode(errors="replace").split("\x00")
    if not args or os.path.basename(args[0]) != "ubridge" or "-H" not in args:
        return None
    index = args.index("-H") + 1
    match = _HOST_PORT.match(args[index]) if index < len(args) else None
    return int(match.group(1)) if match else None


def scan(proc: str = "/proc") -> List[int]:
    """Ports of all ubridge processes visible in this PID namespace"""
    ports = set()
    try:
        entries = os.listdir(proc)
    except OSError as e:
        logger.warning("Cannot list %s: %s", proc, e)
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            raw = Path(proc, entry, "cmdline").read_bytes()
        except OSError:
            continue  # process exited
        port = port_from_cmdline(raw)
        if port:
            ports.add(port)
    return sorted(ports)


def write(path: str, ports: List[int]) -> None:
    """Replace the ports file in one step (readers never see half a file)"""
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".ubridge-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"ports": ports, "updated": time.time()}, f)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read(path: str = PORTS_FILE, max_age: float = MAX_AGE) -> Optional[List[int]]:
    """Ports from the scanner's file; None when it is missing, unreadable or stale"""
    try:
        data = json.loads(Path(path).read_text())
        ports = [int(p) for p in data["ports"]]
        age = time.time() - float(data["updated"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        logger.warning("Ignoring ubridge ports file %s: %s", path, e)
        return None
    if age > max_age:
        logger.warning("ubridge ports file %s is %.0f s old: is the scanner container running?", path, age)
        return None
    return ports


def main() -> None:
    parser = argparse.ArgumentParser(description="Write ubridge hypervisor ports to a file")
    parser.add_argument("--out", default=PORTS_FILE)
    parser.add_argument("--proc", default="/proc")
    parser.add_argument("--interval", type=float, default=SCAN_INTERVAL)
    parser.add_argument("--once", action="store_true", help="scan once and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(message)s", datefmt="%H:%M:%S %d.%m.%Y")

    last = None
    while True:
        ports = scan(args.proc)
        write(args.out, ports)
        if ports != last:
            logger.info("ubridge ports: %s", ports)
            last = ports
        if args.once:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
