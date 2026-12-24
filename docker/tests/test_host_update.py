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
        with patch.object(u, "_open", return_value=Payload(json.dumps(self.meta).encode())):
            self.assertEqual(u.release("arm64"), ("1.2.3", self.asset))
        for diff in [dict(prerelease=True),dict(draft=True),dict(tag_name="v0.1.2-beta"),
                     dict(assets=[]),dict(assets=[dict(self.asset, digest=None)]),
                     dict(assets=[dict(self.asset, browser_download_url="https://example.com/fake")])]:
            with patch.object(u, "_open", return_value=Payload(json.dumps({**self.meta, **diff}).encode())):
                with self.assertRaises(u.UpdateError):
                    u.release("arm64")

    def test_published_catalog_needs_no_api_or_token(self):
        for arch in ("amd64", "arm64"):
            (self.root / f"guotrace-{arch}.tar.gz").write_bytes(arch.encode())
        data = json.dumps(catalog(self.root,"0.4.1")).encode()
        for arch in ("amd64", "arm64"):
            with patch.object(u, "_open", return_value=Payload(data)) as fetch:
                number, asset = u.release(arch)
                fetch.assert_called_once_with("https://github.com/bilezhou/guotrace-docker/releases/latest/download/guotrace-release.json", timeout=12)
                self.assertEqual(number, "0.4.1")
                self.assertEqual(asset["digest"], "sha256:" + hashlib.sha256(arch.encode()).hexdigest())
        with patch.object(u, "_open", return_value=Payload(data + b" "*16384)), self.assertRaises(u.UpdateError):
            u.release("amd64")

    def test_bad_or_truncated_image_rejected_before_load(self):
        for data in [b"xxxx", b"te", b"extra"]:
            with patch.object(u, "_open", return_value=Payload(data)), self.assertRaises(u.UpdateError):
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

    def api(self, **diff):
        asset = dict(self.asset, id=12, url=u.API + "/assets/12")
        meta = dict(self.meta, html_url=f"https://github.com/{u.REPO}/releases/tag/v1.2.3",
                    assets=[asset])
        return Payload(json.dumps({**meta, **diff}).encode())

    def test_api_fallback_validates_tag_and_asset_id(self):
        with patch.object(u, "_open", side_effect=[TimeoutError, self.api()]) as fetch:
            self.assertEqual(u.release("arm64")[0], "1.2.3")
            self.assertEqual(fetch.call_args.args[0], u.API + "/latest")
        for diff in [dict(prerelease=True), dict(html_url="https://github.com/other"),
                     dict(assets=[dict(self.asset, id=12, url=u.API + "/assets/99")])]:
            with patch.object(u, "_open", side_effect=[TimeoutError, self.api(**diff)]), self.assertRaises(u.UpdateError):
                u.release("arm64")
        with patch.object(u, "_open", return_value=self.api(draft=True)) as fetch, self.assertRaises(u.UpdateError):
            u.release("arm64")
        self.assertEqual(fetch.call_count, 1)

    def test_resume_restarts_from_zero_only_for_same_image(self):
        class Broken(Payload):
            def read(self, size):
                if self.tell():
                    raise ConnectionResetError
                return super().read(size)
        dest = self.root / "image"
        for data, good in [(b"fake", False), (b"test", True)]:
            with patch.object(u, "platform_arch", return_value="arm64"), patch.object(
                    u, "_open", side_effect=[Broken(b"te"), self.api(), Payload(data)]) as fetch:
                if good:
                    u.download(self.asset, dest)
                    self.assertEqual(dest.read_bytes(), b"test")
                else:
                    with self.assertRaises(u.UpdateError):
                        u.download(self.asset, dest)
                self.assertEqual(fetch.call_args.args[0], u.API + "/assets/12")
                dest.unlink()
        with patch.object(u, "platform_arch", return_value="arm64"), patch.object(
                u, "_open", side_effect=[TimeoutError, self.api()]) as fetch, self.assertRaises(u.UpdateError):
            u.download(dict(self.asset, size=7), dest)
        self.assertEqual(fetch.call_count, 2)
        self.assertFalse(dest.exists())

    def test_redirect_and_scheduled_retry_boundaries(self):
        for url in ["http://github.com/file", "https://github.com.evil.invalid/",
                    "https://example.invalid@github.com/", "https://localhost:8443"]:
            with self.assertRaises(u.UpdateError):
                u.OfficialRedirect().redirect_request(None, None, 302, "", {}, url)
        with patch.object(u, "update", side_effect=[TimeoutError, ConnectionResetError, None]) as call, \
                patch.object(u.time, "sleep") as sleep:
            u.run_update("scheduled")
            self.assertEqual(call.call_count, 3)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [300, 600])
        for mode, failure in [("once", TimeoutError), ("scheduled", u.UpdateError)]:
            with patch.object(u, "update", side_effect=failure) as call, self.assertRaises(failure):
                u.run_update(mode)
            call.assert_called_once_with(mode)
