"""Install a verified GuoTrace release on the Compose host. Python 3.9+, Linux."""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
REPO = "bilezhou/guotrace-docker"
FEED = f"https://github.com/{REPO}/releases/latest/download/guotrace-release.json"
API = f"https://api.github.com/repos/{REPO}/releases"
NETWORK_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead)
MAX_IMAGE = 1024 * 1024 * 1024
SERVICE = "guotrace"
COMPOSE = ("docker", "compose")
PROBE = """import json, ssl, urllib.request
with urllib.request.urlopen("https://127.0.0.1:8443/health",
    context=ssl._create_unverified_context(),timeout=5) as response:
    data=json.load(response)
    assert data['status']=='ok'
    print(data['version'])
"""


class UpdateError(Exception):
    pass


def run(*args, seconds=60):
    # Capture output. Compose config and container metadata can contain secrets.
    result = subprocess.run(args, cwd=ROOT, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=seconds)
    if result.returncode:
        raise UpdateError("命令失败，请检查 Docker 服务、权限、剩余空间与 Compose 配置：" +
                          " ".join(str(a) for a in args[:3]))
    return result.stdout.decode().strip()


def version(text):
    if not isinstance(text, str) or not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", text):
        raise UpdateError("版本号无效。")
    return tuple(map(int, text.split(".")))


def platform_arch():
    arch = run("docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
    if arch not in {"linux/amd64", "linux/arm64"}:
        raise UpdateError("自动更新仅支持 Linux amd64 和 arm64。")
    return arch.split("/")[1]


def verify_host(url):
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc not in {
            "github.com", "api.github.com", "objects.githubusercontent.com",
            "release-assets.githubusercontent.com"}:
        raise UpdateError("下载地址异常。")


class OfficialRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, url):
        verify_host(url)
        return super().redirect_request(req, fp, code, msg, headers, url)


def _open(url, timeout, accept="application/json"):
    verify_host(url)
    request = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "GuoTrace-NAS"})
    return urllib.request.build_opener(OfficialRedirect).open(request, timeout=timeout)


def _release(arch, *, api=False):
    url, limit = (API + "/latest", 262144) if api else (FEED, 16384)
    with _open(url, timeout=12) as response:
        verify_host(response.geturl())
        raw = response.read(limit + 1)
        if len(raw) > limit:
            raise UpdateError("版本清单过大。")
        meta = json.loads(raw)
    tag = meta["tag_name"]
    if meta["draft"] is not False or meta["prerelease"] is not False or not tag.startswith("v"):
        raise UpdateError("只接受正式版。")
    number = tag[1:]
    version(number)
    name = "guotrace-" + arch + ".tar.gz"
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    assets = [a for a in meta["assets"] if a["name"] == name]
    if len(assets) != 1:
        raise UpdateError("正式版缺少当前架构的镜像。")
    asset = assets[0]
    if (asset["browser_download_url"] != url or asset["state"] != "uploaded"
            or type(asset["size"]) is not int or not 0 < asset["size"] <= MAX_IMAGE
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or "")):
        raise UpdateError("镜像来源或 SHA-256 信息无效。")
    if api and (type(asset.get("id")) is not int or asset["id"] <= 0
                or asset.get("url") != API + "/assets/" + str(asset["id"])
                or meta.get("html_url") != f"https://github.com/{REPO}/releases/tag/{tag}"):
        raise UpdateError("备用清单与项目或镜像不符。")
    return number, asset


def release(arch):
    try:
        return _release(arch)
    except NETWORK_ERRORS:
        print("正式版清单暂时不可用，改查 GitHub Releases API。")
        return _release(arch, api=True)


def _transfer(asset, url, dest):
    checksum = hashlib.sha256()
    with _open(url, 90, "application/octet-stream") as stream:
        verify_host(stream.geturl())
        with dest.open("xb") as output:
            while chunk := stream.read(1024 * 1024):
                if output.tell() + len(chunk) > asset["size"]:
                    raise UpdateError("镜像过大。")
                checksum.update(chunk)
                output.write(chunk)
    if dest.stat().st_size != asset["size"] or "sha256:" + checksum.hexdigest() != asset["digest"]:
        raise UpdateError("下载不完整或校验失败，原容器保持不变。")


def download(asset, dest):
    # The temporary directory belongs to this invocation. Never append a partial image.
    if dest.exists():
        raise UpdateError("镜像临时文件已存在。")
    try:
        _transfer(asset, asset["browser_download_url"], dest)
    except NETWORK_ERRORS:
        dest.unlink(missing_ok=True)
        _, alternate = _release(platform_arch(), api=True)
        if any(alternate[k] != asset[k] for k in ("name", "size", "digest", "browser_download_url")):
            raise UpdateError("下载期间正式版已改变，本次未安装。")
        print("下载暂时中断，改用 GitHub 官方备用地址重新下载。")
        _transfer(asset, alternate["url"], dest)


def project():
    config = json.loads(run(*COMPOSE, "config", "--format", "json"))
    service = config["services"][SERVICE]
    alias = service["image"]
    mounts = [m for m in service["volumes"] if m["target"] == "/data"]
    if (alias != "guotrace-standalone:" + config["name"] + "-stable"
            or len(mounts) != 1 or mounts[0]["type"] != "volume"
            or mounts[0]["source"] != "guotrace_private"):
        raise UpdateError("请在原项目目录使用新版 compose.yaml，检查项目名及数据卷。")
    return alias, config["volumes"]["guotrace_private"]["name"]


def running(volume):
    cid = run(*COMPOSE, "ps", "-a", "-q", SERVICE)
    if not cid:
        return None
    if not re.fullmatch("[a-f0-9]{12,64}", cid):
        raise UpdateError("项目含多个裹迹容器，已停止。")
    meta = json.loads(run("docker", "inspect", cid))[0]
    if not meta["State"]["Running"]:
        raise UpdateError("原服务未启动，跳过更新。")
    if not any(m["Destination"] == "/data" and m.get("Name") == volume for m in meta["Mounts"]):
        raise UpdateError("当前数据卷与原容器不一致，已停止。")
    number = run("docker", "exec", cid, "python", "-c", PROBE)
    version(number)
    return meta["Image"], number


def activate(image, alias, volume, number):
    run("docker", "image", "tag", image, alias)
    run(*COMPOSE, "up", "-d", "--no-deps", "--no-build", "--pull", "never",
        "--force-recreate", "--wait", "--wait-timeout", "125", SERVICE, seconds=210)
    if running(volume) != (image, number):
        raise UpdateError("新容器镜像、版本或数据卷核验失败。")


def update(mode):
    alias, volume = project()
    before = running(volume)
    if mode == "install" and before:
        raise UpdateError("已安装，请使用 --once。")
    if not before and mode != "install":
        raise UpdateError("找不到原容器。请核对目录和项目名，首次安装用 --install。")
    arch = platform_arch()
    number, asset = release(arch)
    print(f"当前 {before[1] if before else '未安装'}，正式版 {number}，平台 {arch}。")
    if mode == "check" or (before and version(number) <= version(before[1])):
        return
    failed = ROOT / ".guotrace-failed"
    if mode == "scheduled" and failed.exists() and failed.read_text().strip() == number:
        raise UpdateError("此版本曾回滚，暂停自动重试。排查后可用 --once 重试。")
    with tempfile.TemporaryDirectory(prefix="guotrace-") as folder:
        path = Path(folder) / "release.tar.gz"
        download(asset, path)
        run("docker", "image", "load", "-i", str(path), seconds=600)
    tag = f"guotrace-release:{number}-{arch}"
    info = json.loads(run("docker", "image", "inspect", tag))[0]
    if (info["Os"], info["Architecture"], info["Config"]["Labels"].get("org.opencontainers.image.version")) != (
            "linux", arch, number):
        raise UpdateError("镜像版本或架构不符。")
    if running(volume) != before:
        raise UpdateError("下载期间容器已改变，跳过本次更新。")
    if before:
        run("docker", "image", "tag", before[0], alias + "-previous")
    try:
        activate(info["Id"], alias, volume, number)
    except (Exception, KeyboardInterrupt):
        if not before:
            raise
        try:
            activate(before[0], alias, volume, before[1])
        except Exception:
            raise UpdateError("新版启动失败，旧镜像恢复也失败。请按 UPDATING.md 手动回滚。") from None
        failed.write_text(number + "\n")
        raise UpdateError("新版未通过检查，已恢复旧镜像并验证原服务。") from None
    if failed.exists():
        failed.unlink()
    print(f"裹迹 {number} 已运行，镜像、数据卷及 HTTPS 健康检查通过。")


def schedule(enable):
    if not shutil.which("crontab"):
        raise UpdateError("未找到 crontab。请在 NAS 计划任务中使用 --scheduled，详见 UPDATING.md。")
    marker = "# guotrace-" + hashlib.sha256(os.fsencode(ROOT)).hexdigest()[:16]
    result = subprocess.run(["crontab", "-l"], capture_output=True, text=True,
                            env={**os.environ, "LC_ALL": "C"}, timeout=15)
    if result.returncode and not (result.returncode == 1 and "no crontab for" in result.stderr):
        raise UpdateError("无法读取现有计划，未修改。请使用 NAS 计划任务。")
    old = result.stdout.splitlines()
    entries = [line for line in old if not line.endswith(" " + marker)]
    if enable:
        _, volume = project()
        if not running(volume):
            raise UpdateError("请先启动裹迹。")
        command = shlex.join([sys.executable, str(ROOT / "auto_update.py"), "--scheduled"])
        path = os.environ.get("PATH", "/usr/bin:/bin")
        if any(c in command + path for c in "\n\r%"):
            raise UpdateError("安装目录或 PATH 包含计划任务不支持的字符。")
        entries.append(f"17 4 * * * PATH={shlex.quote(path)} {command} {marker}")
    if entries != old:
        payload = "".join(line + "\n" for line in entries)
        subprocess.run(["crontab", "-"], input=payload, text=True, check=True, timeout=15)
    print("已写入每天 04:17 的检查任务，请确保 cron 正在运行。" if enable else "已移除本项目的 cron 任务。")


def run_update(mode):
    # Only retry transient transport failures. Validation and activation failures stop here.
    delays = (300, 600) if mode == "scheduled" else ()
    for delay in delays:
        try:
            return update(mode)
        except NETWORK_ERRORS:
            print(f"GitHub 暂时无法连接，{delay // 60} 分钟后重试。", flush=True)
            time.sleep(delay)
    update(mode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    for mode in ("check", "once", "scheduled", "install", "enable", "disable"):
        group.add_argument("--" + mode, dest="mode", action="store_const", const=mode)
    mode = parser.parse_args().mode
    if sys.platform != "linux":
        raise UpdateError("请在 Linux Docker 主机运行。")
    import fcntl
    with (ROOT / "auto_update.py").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise UpdateError("本项目已有更新任务在运行。") from None
        if mode in ("enable", "disable"):
            schedule(mode == "enable")
        else:
            run_update(mode)


if __name__ == "__main__":
    try:
        main()
    except UpdateError as exc:
        sys.exit(str(exc))
    except Exception as exc:
        sys.exit(f"更新中止（{type(exc).__name__}）。请检查网络、Docker 和磁盘空间。")
