"""
Local network URL discovery helper.

Determines the host machine's Wi-Fi/LAN IP address and `.local` mDNS name
so phones and tablets on the same home network can open the app easily.
"""

import socket
from typing import Dict, List


def get_primary_lan_ip() -> str:
    """
    Detect the primary outbound LAN IP address without transmitting any packets.
    Connecting a UDP socket only queries the OS routing table to choose the
    appropriate local network interface.
    """
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(0.5)
        try:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            sock.close()
    except OSError:
        pass

    # Fallback: resolve the local machine's hostname.
    try:
        hostname = socket.gethostname()
        ip = socket.gethostbyname(hostname)
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass

    return "127.0.0.1"


def get_network_urls(port: int) -> Dict[str, object]:
    """Build the ordered list of reachable URLs (LAN IP, mDNS `.local`, localhost)."""
    ip = get_primary_lan_ip()
    hostname = socket.gethostname()
    mdns = hostname if hostname.endswith(".local") else f"{hostname}.local"

    urls: List[str] = []
    if ip and ip != "127.0.0.1":
        urls.append(f"http://{ip}:{port}")
    urls.append(f"http://{mdns}:{port}")
    urls.append(f"http://localhost:{port}")

    return {
        "primary_url": urls[0],
        "lan_ip": ip,
        "mdns_host": mdns,
        "port": port,
        "urls": urls,
    }
