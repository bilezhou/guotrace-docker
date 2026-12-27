"""Prepare the Supervisor data directory, then drop privileges before serving."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import sys


def options_env(options):
    if not isinstance(options, dict):
        raise ValueError
    host = ipaddress.IPv4Address(str(options.get("lan_ip", "")))
    if not any(host in ipaddress.IPv4Network(block) for block in
               ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError
    password = options.get("admin_password")
    if not isinstance(password, str) or not 16 <= len(password.strip()) <= 128 or password != password.strip():
        raise ValueError
    port = options.get("web_port", 18445)
    interval = options.get("interval_minutes", 30)
    if type(port) is not int or not 1024 <= port <= 65535 or type(interval) is not int or not 15 <= interval <= 1440:
        raise ValueError
    env = {"BIND_IP":str(host), "PORT":str(port), "INTERVAL":str(interval),
           "ADMIN_SHA256":hashlib.sha256(password.encode()).hexdigest()}
    origin = options.get("web_origin", "")
    if not isinstance(origin, str):
        raise ValueError
    if origin:
        env["WEB_ORIGIN"] = origin
    return env


def supervisor_env():
    path = Path("/data/guotrace")
    try:
        opts = options_env(json.loads(Path("/data/options.json").read_bytes()))
    except (ValueError, TypeError, OSError):
        raise SystemExit("请在应用配置中填写局域网 IPv4、16 至 128 位独立访问码，核对端口与同步间隔。") from None
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise SystemExit("应用数据目录异常。")
    os.chown(path,12001,12001)
    os.chmod(path,0o700)
    # Supervisor owns options.json. The service only needs to traverse /data.
    parent = path.parent.stat()
    if parent.st_uid == 0 and not parent.st_mode & 0o001:
        os.chown(path.parent, -1, 12001)
        os.chmod(path.parent, 0o710)
    env = {k:os.environ[k] for k in ("PATH","LANG","TZ","PYTHONUNBUFFERED","PYTHONDONTWRITEBYTECODE") if k in os.environ}
    env.update(opts, GT_DATA=str(path), HOME="/tmp/home", GT_SUPERVISOR="1")
    return env


def main():
    os.umask(0o077)
    if "ADMIN_SHA256" in os.environ and not Path("/data/options.json").exists():
        # Preserve manual docker builds using the original standalone settings.
        env = dict(os.environ)
    else:
        env = supervisor_env()
    if os.getuid() == 0:
        os.setgroups([])
        os.setgid(12001)
        os.setuid(12001)
    if os.getuid() != 12001:
        raise SystemExit("Unexpected service user")
    os.execve(sys.executable,[sys.executable,"/app/server.py"],env)


if __name__ == "__main__":
    main()
