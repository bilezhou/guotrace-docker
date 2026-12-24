# 裹迹 Docker 升级与回滚

[首次安装](README.md#安装) · [更新日志](CHANGELOG.md) · [HA 连接器](README.md#接入说明)

| 运行方式 | 谁负责更新 | 需要做什么 |
| --- | --- | --- |
| Linux NAS / Compose | 主机上的 `auto_update.py` | 首次选择定时任务，之后自动下载、核验和重启裹迹 |
| HAOS 应用 | Home Assistant 应用商店 | 在应用详情里管理更新 |
| HA 只读连接器 | HACS 或手动更新 | 安装后按提示重启 HA，继续使用原令牌 |

**如果已安装 0.4.0**　请从[新安装包](https://github.com/bilezhou/guotrace-docker/releases/latest/download/guotrace-docker.zip)单独取出 `auto_update.py` 覆盖到原目录，运行 `python3 auto_update.py --once`。原定时任务不用重建。这样以后查询版本也无需 GitHub API 匿名配额。

## 从旧仓库升级

适用于**原 Docker 版**。原生 HA 集成 `guotrace` 请看[迁移清单](README.md#从原集成迁移)。仅 HAOS 应用用户请跳到[应用说明](#haos-应用)。

1. 在原目录运行 `docker compose ps` 确认是现有项目，记录项目名、网页版本和最近同步。按 NAS 的方式先停服务，备份原目录（含隐藏的 `.env`）和整个 `guotrace_private` 命名卷，再启动原服务。请勿执行 `docker compose down -v`。
2. 下载[正式版 ZIP](https://github.com/bilezhou/guotrace-docker/releases/latest/download/guotrace-docker.zip)，解压到临时目录。将里面的 **`compose.yaml` 和 `auto_update.py`** 复制到原 `compose.yaml` 所在目录，保留 `.env` 和项目名。若改过端口、挂载或资源上限，先比对并保留自己的配置。想保留本地构建能力，再复制整个 `docker/` 子目录。不要运行 `setup_local.py`。
3. 在原目录运行下方命令。以前用过 `-p` 指定项目名的，请把相同的 `COMPOSE_PROJECT_NAME` 固定在 `.env`。若找不到原容器，请先检查项目名和目录，切勿当作新安装。

```sh
python3 auto_update.py --check
python3 auto_update.py --once
docker compose ps
```

4. 打开原地址，核对底部版本、账号和最近同步。重建服务后需重新输入网页管理访问码。只读令牌和证书继续使用原数据卷。确认无误再开启定时更新。

## 开启定时更新

适用 Linux 主机、Python 3.9+、Docker Compose v2，支持 amd64 和 arm64。任务由可以运行 Docker 且信任的本机用户执行。安装目录只允许管理员写入。**下面两种方式选一种。**

### 有 cron 的主机

在项目目录执行。需要已有正常运行的 cron 服务和 `crontab` 命令。

```sh
python3 auto_update.py --enable
crontab -l
```

每天按主机时间 04:17 检查一次。重复开启只保留本项目的一条任务。用 `python3 auto_update.py --disable` 移除本项目的任务。主机休眠或 cron 未运行时不会执行。

### NAS 自带计划任务

新建每日任务，选一个低峰时段。将路径替换为本机实际绝对路径。执行用户需要能在非交互环境找到 `docker` 和 Compose 插件。先手动运行任务并检查日志。停用时在 NAS 上禁用该任务。

```sh
/usr/bin/python3 /volume1/docker/guotrace/auto_update.py --scheduled
```

## 更新时会发生什么

- 主机只查询本仓库 GitHub Releases 的最新正式版。网页「每天自动检查一次」独立控制版本提醒，关闭它不会关闭主机任务。不会上传运单、登录信息或只读令牌。
- 已是最新版、版本更高、服务已停止或原数据卷不匹配时不替换容器。下载时旧服务继续运行。校验正式版公开清单中的 SHA-256、文件长度、平台和版本后才切换。需要临时下载空间和可容纳两版镜像的磁盘空间。
- 只重建当前项目的 `guotrace`，不改其他容器、HA 或系统配置。会短暂停止查件。新版本必须通过 Compose 健康检查、HTTPS 版本和数据卷核验。请尽量避开扫码登录时段。
- 启动检查失败会尝试切回已保留的原镜像，验证通过后暂停该版本的定时重试。排查后可用 `--once` 手动重试。新版本发布后自动恢复检查。**镜像回滚不恢复数据卷内容**，请定期备份。安装脚本和 Compose 配置本身不会被替换，涉及手工迁移的更新会在更新日志中说明。
- 这里分发 GitHub Release 镜像文件。单独运行 `docker compose pull` 不会更新，容器也无需访问宿主机的 Docker 套接字。

## 手动回滚

先关闭定时任务。在原目录执行。请先用 `docker compose config --images` 确认只有一个 `guotrace-standalone:项目名-stable` 镜像。保留上次升级前的镜像时可以执行下列命令。

```sh
image="$(docker compose config --images guotrace)"
docker image inspect "$image-previous" --format '{{.Id}}' &&
docker image tag "$image-previous" "$image" &&
docker compose up -d --no-build --pull never --no-deps --force-recreate --wait guotrace
```

若镜像或数据不兼容，请停止操作，按备份一起恢复原目录和原数据卷。勿删除现有卷。

## 本地构建

不能下载预制镜像时，从相同正式版 ZIP 取出 `docker/` 和 `compose.yaml`。保留 `.env` 后在根目录执行 `docker compose up -d --build --wait guotrace`。构建仍需要访问基础镜像及依赖源。切回手工构建前请停用主机更新任务。

## HAOS 应用

新安装使用[新仓库](docker/DOCS.md)。应用商店里可更新已安装应用，如该设备提供自动更新开关可按需开启。勿在 HAOS 运行上述 NAS 脚本。

已经从旧仓库安装的应用请保留旧实例并先备份。不同仓库的应用目录相互独立，添加新仓库不会迁移原登录资料。切换时先停止原实例，避免端口冲突和账号重复同步。在新应用配置并登录，再在现有 HA 连接器中重新配置对应的地址和令牌。验证完再决定是否移除旧实例。
