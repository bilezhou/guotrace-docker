"""Generate GitHub release notes from the matching changelog section."""
from pathlib import Path
import re
import sys

version = sys.argv[1]
text = Path("CHANGELOG.md").read_text(encoding="utf-8")
entries = re.split(r"(?m)^## ", text)[1:]
item = entries[0]
if not item.startswith(f"Docker 版 {version} · "):
    raise SystemExit("Update the first CHANGELOG.md entry before releasing")
repo = "https://github.com/bilezhou/guotrace-docker"
print(item.split("\n",1)[1].strip())
print(f"""
### 安装和升级

- **新安装**　下载下方的 `guotrace-docker.zip`，按[安装教程]({repo}#安装)启动。镜像包由主机脚本自动选择。
- **已有 NAS**　保留原项目名、数据卷和 `.env`，按[迁移与自动更新]({repo}/blob/main/UPDATING.md)操作。
- **HAOS 应用**　查看[应用安装说明]({repo}/blob/main/docker/DOCS.md)。
- **HA 连接器**　通过 [HACS 自定义仓库]({repo}#接入说明)更新，也可下载 `ha-bridge.zip` 手动安装。
""")
