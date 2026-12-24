"""Publish a small public image catalog alongside the immutable release assets."""
from pathlib import Path
import hashlib
import json
import re
import sys


def catalog(directory, version):
    if not re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", version):
        raise ValueError("Invalid version")
    tag = "v" + version
    assets = []
    for arch in ("amd64", "arm64"):
        image = directory / f"guotrace-{arch}.tar.gz"
        h = hashlib.sha256()
        with image.open("rb") as stream:
            while part := stream.read(1024 * 1024):
                h.update(part)
        assets.append(dict(
            name=image.name, size=image.stat().st_size, digest="sha256:" + h.hexdigest(),
            state="uploaded", browser_download_url=(
                f"https://github.com/bilezhou/guotrace-docker/releases/download/{tag}/{image.name}"
            )))
    return dict(tag_name=tag, prerelease=False, draft=False, assets=assets)


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    (folder / "guotrace-release.json").write_text(
        json.dumps(catalog(folder, sys.argv[2]), indent=2) + "\n", encoding="utf-8")
