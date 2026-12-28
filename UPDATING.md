# 裹迹 Docker 升级与回滚

[首次安装](README.md#安装) · [更新日志](CHANGELOG.md) · [HA 连接器](README.md#接入说明)

| 运行方式 | 谁负责更新 | 需要做什么 |
| --- | --- | --- |
| Linux NAS / Compose | 主机上的 `auto_update.py` | 首次选择定时任务，之后自动下载、核验和重启裹迹 |
| HAOS 应用 | Home Assistant 应用商店 | 在应用详情里管理更新 |
| HA 只读连接器 | HACS 或手动更新 | 安装后按提示重启 HA，继续使用原令牌 |

**使用自有域名**　0.4.8 起可[配置 HTTPS 直连或反向代理](HTTPS.md)。定时更新不会替换本地 Compose 配置。直连时保留 `compose.override.yaml` 和独立证书目录。更改配置后需手动重建服务，版本相同时定时任务会跳过重建。

## 从 0.4.0 或 0.4.1 升级

以下步骤仅适用于 NAS 或 Linux 主机。用 HAOS 应用请[跳到应用仓库核对](#haos-应用)。

**容器和主机脚本分开更新。** 网页提醒随 Docker 镜像升级，NAS 自动安装的备用渠道需要新版主机脚本。即使网页已经显示 0.4.2，旧脚本也需要替换一次。

1. 将[正式版 ZIP](https://github.com/bilezhou/guotrace-docker/releases/latest/download/guotrace-docker.zip)解压到临时目录。备份原项目目录和数据卷，只将新版 `auto_update.py` 复制到原项目目录，保留原 `.env`、项目名和端口。不要重新初始化。
2. 在原目录运行下面两条命令。第一条显示本机和远端版本，第二条只在有新版时切换容器。

```sh
python3 auto_update.py --check
python3 auto_update.py --once
```

3. 打开「账号管理 → 版本更新 → 立即检查」，核对版本和上次成功时间。已有原版定时任务沿用原路径。首次启用见[开启定时更新](#开启定时更新)。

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

## GitHub 访问超时怎么办

| 功能 | 首选 | 网络异常时 |
| --- | --- | --- |
| 网页提醒和 HA 更新实体 | GitHub 上的稳定版版本文件 | 等待约 3 秒后改查 GitHub Releases API，备用请求最多约 6 秒 |
| NAS 选择正式版 | 正式版附件中的公开清单 | 从相同仓库的 GitHub Releases API 核对版本和镜像信息 |
| NAS 下载镜像 | 正式版附件直链 | 核对附件信息后，从官方 API 重新下载完整镜像 |

备用检查自动生效，无需配置 GitHub 令牌或第三方镜像站。GitHub API 匿名请求仍有配额限制。两个渠道都无法连接时，网页保留最近成功的版本和日期，每日检查会以约 15 分钟的间隔补试两次。手动检查一分钟内复用结果。网页提醒失败不表示主机任务停用。

主机定时任务遇到网络错误会等 5 分钟再试，仍失败再等 10 分钟，下一轮按原计划运行。手动命令不做这两次等待。版本不一致、校验失败或服务启动失败不会触发网络重试。若备用下载也无法连接，请检查 NAS 能否访问 GitHub 及其附件域名。备用接口和直链可能使用同一附件服务器。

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

### 刷新后仍然是 0.3.3 或 0.4.1

先打开「设置 → 应用 → 应用商店 → 右上角菜单 → 仓库」，对照下表。旧界面可能叫「加载项」。若同时添加了多个仓库，点开**已安装的应用**核对来源和完整版本。旧应用也叫「裹迹 Docker」，只看名称或版本容易选错。

| 仓库地址末尾 | 该怎么做 |
| --- | --- |
| `homeassistant-guotrace`（旧主分支，0.3.3） | 旧来源停在这里。先备份，按下面的换仓步骤迁移。 |
| `homeassistant-guotrace#docker`（旧分支，0.4.1） | 同样需要换仓。只添加独立仓库不会替换已安装的旧应用。 |
| `guotrace-docker`（独立仓库） | 在应用商店检查更新，备份后从原应用详情更新。若商店仍读不到新版，检查 HA 的 Supervisor 日志中是否有仓库刷新或网络错误。无需重装。 |

[添加独立仓库](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fbilezhou%2Fguotrace-docker) · [打开独立仓库的应用](https://my.home-assistant.io/redirect/supervisor_app/?app=94242326_guotrace)

直达链接适用于按上面标准地址添加的仓库。打不开时，在应用商店搜索「裹迹 Docker · 独立仓库」。从 0.4.12 起显示这个名称，已有独立仓库安装可原地更新。刷新裹迹网页、检查版本或更新 HACS 连接器都不会给旧应用更换仓库。

### 连接器要重新配置还是新增

先确认有没有更换运行裹迹的应用。**应用保存账号和包裹，连接器负责把数据读进 HA。** HAOS 请用应用商店，不要运行上面的 NAS 脚本。

| 当前操作 | HA 里怎么做 |
| --- | --- |
| 同一仓库原地更新应用，或仅从 HACS 更新连接器，仍用原服务 | 保留原条目。地址和令牌没变就不用重填。 |
| 同一个服务换地址、证书或只读令牌 | 在原条目右侧点「⋮ → 重新配置」，填写同一实例的地址和匹配的令牌。 |
| 从旧仓库换装新应用，使用独立数据目录 | **新增「裹迹 Docker」条目**。即使地址和端口相同，新实例也不能覆盖原条目。 |

### 从旧仓库切换到新应用

1. **备份并保留旧应用。** 在「设置 → 系统 → 备份」备份 HA 配置和旧应用数据，记下旧实体、卡片和自动化。保留旧仓库和原条目。只看网页的用户可以跳过连接器相关操作。
2. **停止旧服务。** 暂停依赖旧实体的提醒，禁用旧连接器条目。关闭旧应用的开机启动和看门狗（如有），停止旧应用，避免端口冲突和重复同步。先不要卸载。
3. **配置新应用。** 按[应用安装步骤](docker/DOCS.md#1-添加应用仓库)添加新仓库，安装并启动新应用。登录账号，先在网页核对包裹。旧应用的登录和历史记录不会自动转入新应用。
4. **在 HA 新增条目。** 在新网页的「账号管理 → 接入 HA」生成只读令牌，按需勾选明细。在 HA「设置 → 设备与服务 → 添加集成」搜索「裹迹 Docker」，填写新应用的 HTTPS 地址和新令牌。已安装连接器的用户无需重复下载。
5. **核对后再清理。** 从新条目打开实体，核对全部包裹和待取数量。检查侧边栏、仪表盘卡片的服务器选择和蓝图自动化的传感器，改用新实体后测试一次提醒。确认正常后再决定是否清理旧条目和旧应用。

**已经提示「这不是原来连接的 Docker 实例」？** 退出「重新配置」，按第 4 步新增条目即可。无需反复生成令牌。若没有换应用，请先核对地址是否指向原服务。

**需要退回？** 停用新条目和新应用，确认新应用不会自动启动后，再启动旧应用、恢复旧条目和原提醒。不要同时运行两套服务同步同一账号。
