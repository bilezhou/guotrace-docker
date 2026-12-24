"""Real Compose transitions with synthetic data, isolated from every home instance."""
import hashlib
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import auto_update as u


def main():
    assert os.environ["COMPOSE_PROJECT_NAME"].startswith("guotrace-ci-")
    arch = u.platform_arch()
    number = sys.argv[1]
    archive = Path(sys.argv[2]).resolve()
    digest = hashlib.sha256()
    with archive.open("rb") as stream:
        while data := stream.read(1024 * 1024):
            digest.update(data)
    asset = dict(size=archive.stat().st_size, digest="sha256:" + digest.hexdigest(),
                 browser_download_url="https://github.com/test/local")
    alias, volume = u.project()
    assert u.running(volume) is None
    tag = f"guotrace-release:{number}-{arch}"
    # Simulate the previous version without any change to the real source tree.
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "Dockerfile").write_text(
            f"FROM {tag}\nUSER 0\n"
            f"RUN sed -i 's/{number}/0.0.1/' /app/bridge/custom_components/guotrace_bridge/manifest.json\n"
            "USER 12001:12001\n")
        u.run("docker", "build", "-t", alias, tmp, seconds=180)
    u.run(*u.COMPOSE, "up", "-d", "--no-build", "--pull", "never", "--wait", u.SERVICE, seconds=160)
    original = u.running(volume)
    assert original[1] == "0.0.1"
    def cert():
        return u.run(*u.COMPOSE, "exec", "-T", u.SERVICE, "sha256sum", "/data/local.crt")
    fingerprint = cert()
    class Stream:
        def __enter__(self):
            self.fp = archive.open("rb")
            return self
        def geturl(self):
            return "https://release-assets.githubusercontent.com/test"
        def read(self, n):
            return self.fp.read(n)
        def __exit__(self, *args):
            self.fp.close()
    def fail_after_start(image, name, vol, new):
        real(image, name, vol, new)
        if new == number:
            raise u.UpdateError("Simulated failed post-deployment check")
    real = u.activate
    with patch.object(u, "release", return_value=(number, asset)), patch.object(u.urllib.request, "urlopen", return_value=Stream()):
        with patch.object(u, "activate", side_effect=fail_after_start):
            try:
                u.update("once")
            except u.UpdateError as err:
                assert "已恢复旧镜像" in str(err)
            else:
                raise AssertionError("Expected a rollback")
        assert u.running(volume) == original and cert() == fingerprint
        print("Rollback preserved image, volume and certificate")
        u.update("once")
        assert u.running(volume)[1] == number and cert() == fingerprint
        cid = u.run(*u.COMPOSE, "ps", "-q", u.SERVICE)
        u.update("scheduled")
        assert u.run(*u.COMPOSE, "ps", "-q", u.SERVICE) == cid
        print("Upgrade preserved certificate. Already-current check did not restart.")


if __name__ == "__main__":
    main()
