"""Common isolated Chromium worker. The caller appends a site reader and run_worker()."""
import json
import os
import re
import select
import shutil
import signal
import stat
import sys
import tempfile
import time




class Page:
    def __init__(self, directory, profile=None):
        # Chromium uses file descriptors 3 (input) and 4 (output) for its
        # private debugging pipe. Use a new non-networked pipe per browser.
        read, self.write = os.pipe()
        self.read, write = os.pipe()
        self.buffer = bytearray()
        self.counter = 0
        self.session = None
        self.private_profile = bool(profile)
        self.on_event = None
        self.deadline = time.monotonic() + 45
        env = {"HOME": directory, "XDG_CACHE_HOME": directory, "XDG_CONFIG_HOME": directory,
               "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "TMPDIR": directory}
        args = ["/usr/bin/chromium", "--headless", "--no-sandbox", "--no-first-run", "--disable-sync",
                "--disable-background-networking", "--disable-extensions",
                "--user-data-dir=" + (profile or directory + "/profile"),
                "--disk-cache-dir=" + directory + "/cache", "--disable-component-update",
                "--remote-debugging-pipe", "about:blank"]
        self.pid = os.posix_spawn(args[0], args, env, setpgroup=0, file_actions=[
            (os.POSIX_SPAWN_DUP2, read, 3), (os.POSIX_SPAWN_DUP2, write, 4),
            (os.POSIX_SPAWN_OPEN, 0, "/dev/null", os.O_RDONLY, 0),
            (os.POSIX_SPAWN_OPEN, 1, "/dev/null", os.O_WRONLY, 0),
            (os.POSIX_SPAWN_OPEN, 2, "/dev/null", os.O_WRONLY, 0),
        ])
        os.close(read)
        os.close(write)

    def command(self, name, **params):
        self.counter += 1
        msg = {"id": self.counter, "method": name, "params": params}
        if self.session:
            msg["sessionId"] = self.session
        frame = json.dumps(msg).encode() + b"\0"
        while frame:
            frame = frame[os.write(self.write, frame):]
        while True:
            line, sep, rest = self.buffer.partition(b"\0")
            if sep:
                self.buffer = rest
                obj = json.loads(line)
                if self.on_event and "method" in obj:
                    self.on_event(obj["method"], obj.get("params", {}))
                if obj.get("id") == self.counter:
                    if "error" in obj:
                        raise RuntimeError(name)
                    return obj["result"]
                continue
            if not select.select([self.read], [], [], max(0, self.deadline - time.monotonic()))[0]:
                raise TimeoutError()
            chunk = os.read(self.read, 65536)
            if not chunk or len(self.buffer) > 4000000:
                raise RuntimeError("closed")
            self.buffer.extend(chunk)

    def attach(self):
        target = self.command("Target.createTarget", url="about:blank")["targetId"]
        self.session = self.command("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]

    def profile_names(self, cookies, url):
        """Check only the private profile's order-site identity inside this worker."""
        from urllib.parse import unquote
        names = set()
        for item in self.command("Network.getCookies", urls=[url]).get("cookies", []):
            if item["name"] == "pin" and unquote(item["value"]) != unquote(cookies["pin"]):
                raise ValueError("profile identity")
            names.add(item["name"])
        if "thor" in names and "pin" not in names:
            raise ValueError("profile identity")
        return names

    def open_jd(self, cookies, site="desktop"):
        # Never put the domestic session on a redirect target.
        url, domain = {
            "desktop": ("https://order.jd.com/center/list.action", ".jd.com"),
            "mobile": ("https://trade.m.jd.com/order/orderlist_jdm.shtml", ".m.jd.com"),
        }[site]
        self.attach()
        self.command("Network.enable")
        self.command("Network.setBlockedURLs", urls=["*://jd.hk/*", "*://*.jd.hk/*"])
        if site == "mobile":
            self.command("Emulation.setDeviceMetricsOverride", width=412, height=915,
                         deviceScaleFactor=1, mobile=True)
        # Never replace a newer browser-managed value with a stale import. This
        # worker only owns the newly created private directory for this entry.
        saved = self.profile_names(cookies, url) if self.private_profile else set()
        self.command("Network.setCookies", cookies=[
            {"name": name, "value": value, "domain": domain, "path": "/", "secure": True}
            for name, value in cookies.items() if value and name not in saved
        ])
        self.command("Page.navigate", url=url)

    def view(self, expression):
        result = self.command("Runtime.evaluate", expression=expression, returnByValue=True, userGesture=True)
        return result["result"].get("value")

    def open_jd_isolated(self, host, cookies):
        """Fresh context per origin. Host-only cookies never move between sites."""
        if host not in {"order.jd.hk", "details.jd.com"}:
            raise ValueError("Unexpected order site")
        self.session = None
        context = self.command("Target.createBrowserContext", disposeOnDetach=True)["browserContextId"]
        target = self.command("Target.createTarget", url="about:blank", browserContextId=context)["targetId"]
        self.session = self.command("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        self.command("Network.enable")
        self.command("Network.setCookies", cookies=[
            {"name": k, "value": v, "url": "https://" + host + "/", "path": "/", "secure": True}
            for k, v in cookies.items() if v
        ])
        return context

    def discard_jd_context(self, context):
        self.session = None
        self.command("Target.disposeBrowserContext", browserContextId=context)

    def close(self):
        self.session = None
        self.deadline = time.monotonic() + 1
        try:
            self.command("Browser.close")
        except Exception:
            pass
        os.close(self.write)
        os.close(self.read)
        for _ in range(20):
            if os.waitpid(self.pid, os.WNOHANG)[0]:
                return
            time.sleep(0.05)
        try:
            os.killpg(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(self.pid, 0)


def profile_dir(parent, key, *, remove=False):
    """A dedicated, non-root browser directory. Never open a supplied path."""
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("profile")
    if parent not in ("/data", "/data/guotrace"):
        raise ValueError("profile")
    if parent == "/data/guotrace":
        root = os.lstat(parent)
        if not stat.S_ISDIR(root.st_mode) or root.st_uid != os.geteuid() or stat.S_IMODE(root.st_mode) != 0o700:
            raise PermissionError("profile parent")
    base = parent + "/guotrace-jd-" + key
    if not remove:
        try:
            os.mkdir(base, 0o700)
        except FileExistsError:
            pass
    try:
        info = os.lstat(base)
    except FileNotFoundError:
        if remove:
            return None
        raise
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError("profile")
    # Keep an exclusive lease until the isolated worker exits. Never delete or
    # reseed a profile still being used by a refresh during options/reauth.
    import fcntl
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if not os.path.samestat(info, os.fstat(fd)):
        raise PermissionError("profile")
    if remove:
        if not shutil.rmtree.avoids_symlink_attacks:
            raise PermissionError("profile")
        shutil.rmtree(base)
        return None
    return base


def run_worker(reader):
    if os.geteuid() == 0:
        raise RuntimeError("root")
    def stop(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    options = json.load(sys.stdin)
    os.umask(0o077)
    key = options.get("profile")
    if key and options.get("remove_profile"):
        profile_dir(options["profile_parent"], key, remove=True)
        print('{"state":"removed"}')
        return
    profile = profile_dir(options["profile_parent"], key) if key and options.get("site") == "desktop" else None
    with tempfile.TemporaryDirectory(prefix="guotrace-browser-", ignore_cleanup_errors=True) as directory:
        page = Page(directory, profile)
        try:
            result = reader(page, options)
            if profile and result.get("state") in ("orders", "empty"):
                names = page.profile_names(options["cookies"], "https://order.jd.com/center/list.action")
                if not {"pin", "thor"} <= names:
                    result = {"state": "login"}
        except Exception:
            result = {"state": "unavailable"}
        finally:
            page.close()
    print(json.dumps(result, ensure_ascii=False))
