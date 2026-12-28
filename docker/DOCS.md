# 在 HAOS 安装裹迹 Docker

**实验功能**　适合有 Home Assistant OS 应用商店、希望在同一台设备上查件的用户。安装后可在应用商店查看版本和更新。完整 HAOS 商店安装、实体机登录和 ARM 设备仍待实测。

**只有刷了 HAOS 的盒子也可以尝试。** 不需要另购 NAS 或打开 SSH。先检查「设置 → 应用」是否有应用商店，再到「设置 → 系统 → 修复」右上角菜单的[系统信息](https://www.home-assistant.io/more-info/system-information/)中查看架构。若是 32 位 ARM，请勿安装这个应用。

已有 NAS 或正在用 Compose？继续用[原来的安装方式](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#安装)即可。两处数据彼此独立，不会自动迁移。请避免在两处同时同步同一账号。

> **已经从原仓库安装了应用？** 先备份，保留原实例。新仓库的应用会使用独立数据目录，直接重装不会带回原账号。先停止旧应用，给新应用**新增「裹迹 Docker」条目**。请勿在旧条目里重新配置新实例。详细说明见[升级指南](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md#haos-应用)。

## 1. 添加应用仓库

支持 amd64 和 aarch64。需要下载基础镜像、Chromium 和 Python 依赖并在本机构建，建议先检查可用磁盘和内存。仅运行 HA Container 或 Core 的用户请用 Compose。

[**在 Home Assistant 中添加仓库**](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fbilezhou%2Fguotrace-docker)

也可以在 **设置 → 应用 → 应用商店 → 右上角菜单 → 仓库** 中添加下面的地址。旧版界面可能显示「加载项」或「Add-ons」。

```text
https://github.com/bilezhou/guotrace-docker
```

刷新商店，搜索 **裹迹 Docker · 独立仓库**，或[直接打开应用](https://my.home-assistant.io/redirect/supervisor_app/?app=94242326_guotrace)，确认来源后点击安装。若看不到实验应用，检查个人资料的高级模式和商店筛选条件。请使用上面的完整仓库地址，勿附加分支名或子目录。

## 2. 配置后启动

打开裹迹应用的「配置」，填写以下选项并保存。

| 设置 | 如何填写 |
| --- | --- |
| `lan_ip` | HA 主机的固定局域网 IPv4，例如 `192.168.1.20`，不带协议和端口。支持 10、172.16 至 172.31、192.168 私网地址段。 |
| `admin_password` | 自行生成 16 至 128 位的随机管理访问码，首尾不留空格。请单独保存，不要复用 HA 或电商账号密码。 |
| `web_port` | 默认 `18445`，须与「网络」中容器端口 8443 对应的主机端口一致。如冲突，两处一起改。 |
| `web_origin` | 可选。由内网反向代理提供 HTTPS 时，填写浏览器使用的完整地址，例如 `https://parcel.example.com`。多个地址用英文逗号分隔，每项均填 `https://` 和实际使用的域名与端口。[代理配置与证书校验](https://github.com/bilezhou/guotrace-docker/blob/main/HTTPS.md#方式二-反向代理) |
| `interval_minutes` | 自动同步间隔，默认 30 分钟，可选 15 至 1440。 |

1. 启动应用，打开日志，找到 `GuoTrace HTTPS SHA256` 证书指纹。
2. 在可信内网用浏览器打开 `https://192.168.1.20:18445/`，换成上表里的地址和端口。若未配置反向代理而「打开网页」用了域名，请手动改用该 IPv4。核对自签名证书指纹一致后再输入访问码。
3. 在 **账号管理 → 添加账号** 完成授权，选择「保存并同步」。回到包裹列表，与官方订单页核对。

首次用配置页的访问码解锁时，可直接设置个人访问码。以后点右上角 **访问码** 即可修改，修改后原码失效，其他浏览器需要重新解锁。忘记访问码时，在应用配置中将 `admin_password` 换成一个全新的随机码并重启应用，再用新码进入。正常升级请保留原配置和数据卷。

用 iPhone 添加取件提醒时，在 **账号管理 → 快捷指令** 生成只读取件令牌。[查看设置教程](https://github.com/bilezhou/guotrace-docker/blob/main/shortcuts.md)。

私人设备可在解锁页[自定义自动锁定时长](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#自动锁定)。重启应用后需重新输入访问码。

持有访问码的人可以管理全部账号。应用使用独立 HTTPS 端口，请勿映射到公网。应用配置与备份可能包含访问码和登录资料，请妥善保管。

### 侧边栏只有少数包裹，或地图缺少轨迹

请先对比同一账号。HA 已完成件默认只看近 14 天。要查看更早记录，可在网页「账号管理 → 接入 HA」调整范围。要查单件路线，请点「查看物流」，按平台选择「更新轨迹」或「刷新当前账号」。[地图和历史记录排查指南](https://github.com/bilezhou/guotrace-docker/blob/main/automation.md#地图上找不到包裹)

### 菜鸟或淘宝提示「临时令牌更新未完成」

将**应用**升级到 0.4.13 或更高版本，保留原应用和数据目录。通过官网扫码保存的已启用账号，首屏读取遇到这条提示时，会用原浏览器副本尝试一次恢复，每个账号每小时最多一次。在网页「账号管理」查看上次成功时间和凭据更新时间。

直接扫码和 Cookie 导入没有这个浏览器目录。需要切换时，在原账号上重新登录并选择「官网扫码」。安全验证仍需本人处理。[查看恢复条件和操作步骤](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#菜鸟和淘宝的临时令牌)

### 京东网页 Cookie 获取不到包裹

0.4.5 起可从原账号「重新登录 → Cookie」中选择电脑或手机网页。请先确认应用版本和[京东订单页来源](https://github.com/bilezhou/guotrace-docker#京东网页-cookie)。读取订单由应用负责，只更新 HACS 连接器不会改变读取方式。

### 京东扫码后保存失败

如果已显示「已收到京东登录授权」，点「保存并同步」后却出现「登录工作区已结束」，请看网页底部版本号。

1. **0.3.0 至 0.3.2**　按下方步骤升级裹迹应用至 0.3.3 或更高版本，重新加载网页。只更新 HA 只读连接器无法修复扫码问题。
2. **重新打开登录窗口**　在「账号管理」中对原账号点「重新登录」。列表中没有该账号时选择「添加账号 → 京东 → 官网扫码」。旧窗口无法继续使用。
3. **核对结果**　手机确认授权后再点「保存并同步」，查看账号卡片上的「上次成功」。显示「京东国内订单页显示暂无订单」表示已核实空列表。若仍提示无法核实，请先确认京东国内站「我的订单」能正常打开，避免反复扫码。

仍有问题请到[独立仓库反馈](https://github.com/bilezhou/guotrace-docker/issues/new/choose)，提供应用版本、主机架构和保存后的第一条提示。请勿提交二维码、访问码、Cookie 或订单信息。

### 只看需要的包裹

应用网页中点「我的包裹 → 待取件」，按站点查看已同步的包裹和取件码。点搜索框旁的「显示设置」可以取消勾选平台或状态。设置只保存在此浏览器，不影响 HA 统计和提醒。[取件及显示说明](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#按站点取件)

## 3. 可选接入 HA

只查网页可跳过。在裹迹网页的 **账号管理 → 接入 HA** 下载只读连接器，生成令牌。需要地图、取件码或逐件提醒时，先勾选明细。按[连接器图解](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#接入说明)填写应用的内网 IPv4 HTTPS 地址和只读令牌。网页使用自有域名时，连接器仍填内网地址。无需向应用提供 HA 长期访问令牌。

## 升级

**一直停在 0.3.3 或 0.4.1？** 先[核对应用仓库](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md#haos-应用)。独立仓库从 0.4.12 起在商店名称中注明来源，原有独立仓库安装可以直接升级。旧仓库的应用不会自动切换，请先保留旧应用和备份。

**换仓库安装新应用**　请按[迁移清单](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md#haos-应用)切换实例。完成新实体、卡片和自动化核对后再清理旧应用。

**原地更新**　先在 HA 的「设置 → 系统 → 备份」创建包含裹迹应用数据的备份，再在应用商店刷新仓库、查看更新并确认安装。更新后检查应用日志、网页底部版本号和最近同步时间。不要卸载再重装。若已接入 HA，请按[连接器升级步骤](https://github.com/bilezhou/guotrace-docker/blob/main/automation.md#升级)单独更新连接器。
