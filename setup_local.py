"""Generate an admin code once on a trusted local terminal."""
import hashlib
import ipaddress
from pathlib import Path
import secrets
import sys

if __name__ == "__main__":
    ip = ipaddress.IPv4Address(sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1")
    if not ip.is_private or ip.is_unspecified:
        raise SystemExit("请使用回环或局域网 IPv4 地址")
    key = secrets.token_urlsafe(24)
    with Path(".env").open("x", encoding="utf-8") as f:
        f.write(f"BIND_IP={ip}\nPORT=18445\nADMIN_SHA256={hashlib.sha256(key.encode()).hexdigest()}\n")
    print(f"打开 https://{ip}:18445/ ，请将一次性显示的管理访问码存入密码管理器\n{key}")
