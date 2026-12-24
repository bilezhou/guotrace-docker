"""Host installer validation. No real Docker host or crontab is touched."""
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import auto_update as u
from tools.release_feed import catalog


class Payload(io.BytesIO):
    def geturl(self):
        return "https://release-assets.githubusercontent.com/file"


class HostUpdateTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        root = patch.object(u, "ROOT", self.root)
        self.addCleanup(root.stop)
        root.start()
        self.asset = dict(name="guotrace-arm64.tar.gz", size=4, state="uploaded",
                          digest="sha256:" + hashlib.sha256(b"test").hexdigest(),
                          browser_download_url=f"https://github.com/{u.REPO}/releases/download/v1.2.3/guotrace-arm64.tar.gz")
        self.meta = dict(tag_name="v1.2.3", draft=False, prerelease=False, assets=[self.asset])

    def test_only_final_official_artifacts(self):
        with patch.object(u.urllib.request, "urlopen", return_value=Payload(json.dumps(self.meta).encode())):
            self.assertEqual(u.release("arm64"), ("1.2.3", self.asset))
        for diff in [dict(prerelease=True),dict(draft=True),dict(tag_name="v0.1.2-beta"),
                     dict(assets=[]),dict(assets=[dict(self.asset, digest=None)]),
                     dict(assets=[dict(self.asset, browser_download_url="https://example.com/fake")])]:
            with patch.object(u.urllib.request, "urlopen", return_value=Payload(json.dumps({**self.meta, **diff}).encode())):
                with self.assertRaises(u.UpdateError):
                    u.release("arm64")

    def test_published_catalog_needs_no_api_or_token(self):
        for arch in ("amd64", "arm64"):
            (self.root / f"guotrace-{arch}.tar.gz").write_bytes(arch.encode())
        data = json.dumps(catalog(self.root,"0.4.1")).encode()
        for arch in ("amd64", "arm64"):
            with patch.object(u.urllib.request, "urlopen", return_value=Payload(data)) as fetch:
                number, asset = u.release(arch)
                fetch.assert_called_once_with("https://github.com/bilezhou/guotrace-docker/releases/latest/download/guotrace-release.json", timeout=30)
                self.assertEqual(number, "0.4.1")
                self.assertEqual(asset["digest"], "sha256:" + hashlib.sha256(arch.encode()).hexdigest())
        with patch.object(u.urllib.request, "urlopen", return_value=Payload(data + b" "*16384)), self.assertRaises(u.UpdateError):
            u.release("amd64")

    def test_bad_or_truncated_image_rejected_before_load(self):
        for data in [b"xxxx", b"te", b"extra"]:
            with patch.object(u.urllib.request, "urlopen", return_value=Payload(data)), self.assertRaises(u.UpdateError):
                u.download(self.asset, self.root / data.decode())

    def test_different_volume_or_stopped(self):
        for state in [True, False]:
            meta = dict(State=dict(Running=state), Mounts=[dict(Destination="/data",Name="unexpected")])
            with patch.object(u, "run", side_effect=["a"*64, json.dumps([meta])]), self.assertRaises(u.UpdateError):
                u.running("existing")

    def test_cron_preserves_other_jobs_and_removes_ours_only(self):
        lines = ["0 0 * * * /bin/true"]
        def crontab(args, **kw):
            if args[1] == "-l":
                return subprocess.CompletedProcess(args,0,"\n".join(lines)+"\n","")
            lines[:] = kw["input"].splitlines()
        with patch.object(u.shutil, "which",return_value="crontab"), patch.object(u.subprocess,"run",side_effect=crontab), \
                patch.object(u,"project",return_value=("alias","volume")),patch.object(u,"running",return_value=("id","0.3.3")):
            u.schedule(True)
            u.schedule(True)
            self.assertEqual(len(lines), 2)
            self.assertIn("--scheduled", lines[1])
            u.schedule(False)
            self.assertEqual(lines, ["0 0 * * * /bin/true"])

    def test_no_downgrade_and_failed_release_is_not_retried(self):
        with patch.object(u,"project",return_value=("alias","volume")),patch.object(u,"running",return_value=("id","0.10.0")), \
                patch.object(u,"platform_arch",return_value="arm64"),patch.object(u,"download") as download:
            with patch.object(u, "release",return_value=("0.9.0",self.asset)):
                u.update("scheduled")
            (self.root/".guotrace-failed").write_text("1.2.3")
            with patch.object(u, "release",return_value=("1.2.3",self.asset)), self.assertRaises(u.UpdateError):
                u.update("scheduled")
            download.assert_not_called()
