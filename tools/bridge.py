"""Build the exact same HA bundle for HACS and the Docker download page."""
from io import BytesIO
from pathlib import Path
import sys
from zipfile import ZipFile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "docker"))
from bridge_api import bridge_zip


def main():
    bundle = bridge_zip()
    prefix = "custom_components/guotrace_bridge/"
    with ZipFile(BytesIO(bundle)) as z:
        files = {name: z.read(name) for name in z.namelist() if name.startswith(prefix)}
    assert files and all(name.startswith(prefix) and ".." not in name.split("/") for name in files)
    if "--sync" in sys.argv:
        for name, data in files.items():
            p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
    stored = {p.relative_to(root).as_posix(): p.read_bytes()
              for p in (root / "custom_components").rglob("*")
              if p.is_file() and "__pycache__" not in p.parts}
    if files != stored:
        raise SystemExit("Run python tools/bridge.py --sync and remove any stale connector files")
    out = root / ".dist"
    out.mkdir(exist_ok=True)
    (out / "ha-bridge.zip").write_bytes(bundle)
    print(f"Verified {len(files)} HACS files against the packaged connector")


if __name__ == "__main__":
    main()
