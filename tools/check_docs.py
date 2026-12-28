"""Validate user-facing install links, the issue picker and the release version."""
from hashlib import sha1
from pathlib import Path
import json
import re
from urllib.parse import unquote, urlsplit

import yaml


root = Path(__file__).resolve().parents[1]
forms = root / ".github/ISSUE_TEMPLATE"
for name in ("bug_report", "feature_request"):
    form = yaml.safe_load((forms / f"{name}.yml").read_text(encoding="utf-8"))
    fields = [item for item in form["body"] if item["type"] != "markdown"]
    assert form["name"] and form["description"]
    assert len({item["id"] for item in fields}) == len(fields)
    assert any(item.get("validations", {}).get("required") for item in fields)

for path in [*root.glob("*.md"), root / "docker/DOCS.md", root / "docker/bridge/README.md"]:
    text = path.read_text(encoding="utf-8")
    assert text.count("```") % 2 == 0, path
    for link in re.findall(r'(?:\]\(|(?:src|href)=")([^)"]+)', text):
        url = urlsplit(link)
        if url.scheme or not url.path:
            continue
        target = (path.parent / unquote(url.path)).resolve()
        assert target.is_relative_to(root) and target.is_file(), (path, link)

component = root / "custom_components/guotrace_bridge"
manifest = json.loads((component / "manifest.json").read_bytes())
for key in ("domain", "version", "name", "codeowners", "documentation", "issue_tracker"):
    assert manifest[key], key
assert manifest["domain"] == component.name
number = manifest["version"]
app = yaml.safe_load((root / "docker/config.yaml").read_text(encoding="utf-8"))
repo = yaml.safe_load((root / "repository.yaml").read_text(encoding="utf-8"))
assert app["version"] == number
assert app["slug"] == "guotrace" and repo["url"] == "https://github.com/bilezhou/guotrace-docker"
assert "独立仓库" in app["name"] and "独立仓库" in repo["name"], "HAOS entries must be distinct from the old repository"
# Supervisor derives the app identifier from the canonical repository URL and slug.
repo_id = sha1(repo["url"].lower().encode(), usedforsecurity=False).hexdigest()[:8]
app_link = f"https://my.home-assistant.io/redirect/supervisor_app/?app={repo_id}_{app['slug']}"
for path in ("UPDATING.md", "docker/DOCS.md", "docker/static/app.js"):
    assert app_link in (root / path).read_text(encoding="utf-8"), path
first_entry = (root / "CHANGELOG.md").read_text(encoding="utf-8").split("\n## ", 1)[1]
assert first_entry.startswith(f"Docker 版 {number} · ")
assert (root / "docker/LICENSE").read_bytes().replace(b"\r\n", b"\n") == (root / "LICENSE").read_bytes().replace(b"\r\n", b"\n")
print("Feedback forms, local documentation links, HA manifest and changelog verified")
