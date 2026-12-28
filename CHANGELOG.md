# 裹迹 Docker 更新日志

## Docker 版 0.4.15 · 2026-12-28

- **拼多多退货轨迹**　按订单补查时核对运单号，过滤与当前包裹无关的发货轨迹。升级后首次成功同步会重新核对旧轨迹。[反馈 #15](https://github.com/bilezhou/guotrace-docker/issues/15)
- **[快捷指令取件提醒](https://github.com/bilezhou/guotrace-docker/blob/main/shortcuts.md)**　用独立令牌读取待取码和匿名编号，可选 1 年或直到手动撤销。网页自动锁定时间保持不变。[反馈 #16](https://github.com/bilezhou/guotrace-docker/issues/16)
- **[小爱音箱指南](https://github.com/bilezhou/guotrace-docker/blob/main/automation.md#示例--让小爱音箱播报到站)**　补充试播示例和蓝图提示，说明如何选择播放控制实体。[反馈 #17](https://github.com/bilezhou/guotrace-docker/issues/17)
- **升级**　保留数据卷，更新 Docker 或 HAOS 应用，刷新网页并同步拼多多账号。要看新版蓝图提示可另行更新连接器。已配置的自动化无需重建。

## Docker 版 0.4.14 · 2026-12-28

- **[按站点取件](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#按站点取件)**　点「待取件」，按站点集中查看已接入账号的取件码。缺码时提示查看原平台，符合条件的包裹可直接补录。未新增抖音直连或第三方查件。[反馈 #11](https://github.com/bilezhou/guotrace-docker/issues/11)
- **[显示设置](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#显示设置)**　按平台和状态选择网页列表、计数和地图显示的包裹。偏好保存在当前浏览器，不影响同步、HA 统计和提醒。[反馈 #14](https://github.com/bilezhou/guotrace-docker/issues/14)
- **HA 图标**　HACS 连接器和网页下载包均附带两种尺寸的集成图标，适用于 HA 2026.3 及以上版本。[反馈 #13](https://github.com/bilezhou/guotrace-docker/issues/13)
- **升级**　保留数据卷，升级 Docker 或 HAOS 应用并刷新网页。需要新图标时另行更新连接器并重启 HA，无需重建账号。

## Docker 版 0.4.13 · 2026-12-28

- **菜鸟与淘宝**　通过「官网扫码」保存的已启用账号，首屏读取遇到临时令牌更新失败时，会用该账号的浏览器副本打开原订单页。每小时最多尝试一次，身份和包裹列表验证通过后才替换原会话。[反馈 #12](https://github.com/bilezhou/guotrace-docker/issues/12)
- **恢复边界**　原有直接扫码、手动 Cookie 和正常同步流程保持不变。需要扫码、验证或重新授权时仍由本人完成。[查看适用条件](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#菜鸟和淘宝的临时令牌)
- **网页列表**　忽略晚到的旧刷新结果，避免隐藏后的包裹又出现，也避免锁定后旧列表重新显示。
- **升级**　更新 Docker 服务或 HAOS 应用并保留原数据卷，重新加载网页。仅更新 HACS 连接器无法启用官网恢复。

## Docker 版 0.4.12 · 2026-12-28

- **HAOS 升级入口**　商店里的新应用标为「裹迹 Docker · 独立仓库」。应用网页的版本窗口可以直接打开 HA 应用，也能核对仓库来源。[反馈 #10](https://github.com/bilezhou/guotrace-docker/issues/10)
- **连接器提示**　连接 0.3.3 或 0.4.1 服务时，更新实体会提示核对来源并链接升级指南。版本号不能单独判断安装来源，原有更新状态和包裹统计保持不变。
- **升级选择**　已使用独立仓库可原地升级。旧仓库用户请[先备份并保留旧应用](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md#haos-应用)，换装新实例后新增 HA 条目。仅更新 HACS 连接器不会升级应用。

## Docker 版 0.4.11 · 2026-12-27

- **历史包裹地图**　修复菜鸟和淘宝补查已签收、已取件包裹时，一件超时导致后面的包裹一直查不到轨迹的问题。[反馈 #3](https://github.com/bilezhou/guotrace-docker/issues/3)
- **超时后继续**　保留本轮已查到的路线。下轮有空位时从下一件继续，之后再试超时的包裹。重启后进度保留，在途件仍优先，每个账号每轮最多查 6 件详情。
- **升级方法**　[更新 Docker 服务或 HAOS 应用](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md)后等正常同步即可，无需重新登录或更换 HA 令牌。只更新 HACS 连接器无法改变补查顺序。[查看地图排查指南](https://github.com/bilezhou/guotrace-docker/blob/main/automation.md#地图上找不到包裹)

## Docker 版 0.4.10 · 2026-12-27

- **取件码漏显**　物流里同时出现打码的联系电话和完整取件码时，可正常识别取件码。支持明确标注的「取件号」和全角短横线，保留开头的 0。
- **避免错码**　取件码本身带星号、圆点或省略号，或同一条物流里有多个不同的码时，不再把可见片段当成完整码。已签收取走或平台明确隐藏的码不会显示。
- **升级后**　[更新 Docker 服务或 HAOS 应用](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md)，在「账号管理」刷新对应账号。HA 已授权包裹明细时会自动读取。无需重新登录或重建令牌。[仍没有取件码时怎么处理](https://github.com/bilezhou/guotrace-docker#补录取件码)

## Docker 版 0.4.9 · 2026-12-27

- **多个访问地址**　感谢 [PR #8](https://github.com/bilezhou/guotrace-docker/pull/8) 提出的多域名方案。Docker 和 HAOS 应用可同时配置多个 HTTPS 域名或端口，例如内网直连和反向代理。[填写示例](https://github.com/bilezhou/guotrace-docker/blob/main/HTTPS.md#同时使用多个地址)
- **证书与 HA**　直连时检查同一张证书是否覆盖全部已列域名。续期遗漏某个域名时保留上次可用证书。内网证书与 HA 只读令牌保持不变。
- **升级方法**　[升级 Docker 服务或 HAOS 应用](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md)。仅使用内网 IP 或已配置单个地址时无需修改配置。

## Docker 版 0.4.8 · 2026-12-27

- **自有域名与证书**　[反馈 #7](https://github.com/bilezhou/guotrace-docker/issues/7) · Compose 可只读挂载自签或 Let's Encrypt 证书，续期后自动重新加载。Docker 和 HAOS 应用也支持设置反向代理的 HTTPS 地址，保留来源校验。[配置教程](https://github.com/bilezhou/guotrace-docker/blob/main/HTTPS.md)
- **接入 HA**　通过域名打开网页时，「接入 HA」仍显示原内网地址。独立配置的网页证书更新后，HA 继续使用原内网证书与只读令牌。
- **升级与下载**　先[更新服务或应用](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md)，按需启用域名。仅使用内网 IP 的用户无需改配置。正式版附件只列出安装包、镜像、更新清单和校验文件。

## Docker 版 0.4.7 · 2026-12-27

- **单件刷新**　菜鸟、淘宝、拼多多在「查看物流」里更新轨迹后，同步更新可确认的状态和取件码。本人签收后清除旧码。京东、丰巢、小米改为「刷新当前账号」，有未保存的备注或补录内容时保留弹窗。
- **驿站取件**　识别门店送达后的凭码取件提示。已在驿站待取的包裹，仅出现「已签收」时保留待取。较早的列表记录不会盖过有明确时间的签收。
- **多账号与地图**　修正跨年扫描时间、驿站代收时间导致的排序偏差。全角星号、圆点等脱敏单号分开显示。网页有异常件时可单独筛选。
- **HA 提醒与隐私**　隐藏或恢复同一运单的重复记录时，包裹动态提醒跳过未变化的旧进度。卡片设置 `show_pickup: false` 后，列表和摘要同时隐藏取件码与驿站。
- **升级方法**　先[升级 Docker 服务或 HAOS 应用](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md)，再[升级 HA 连接器](https://github.com/bilezhou/guotrace-docker/blob/main/automation.md#升级)并重启 HA。保留原账号、数据卷和只读令牌，无需重建自动化。

## Docker 版 0.4.6 · 2026-12-26

- **门店待取**　[反馈 #5](https://github.com/bilezhou/guotrace-docker/issues/5) · 物流写着「已送达」并明确要求到店取件时，即使店名没写「驿站」，也能识别为待取。本人签收、已取件等明确完成记录仍优先。
- **同一运单的图文**　[反馈 #6](https://github.com/bilezhou/guotrace-docker/issues/6) · 在 Docker 和 HA 的「全部账号」里，同一完整运单可用另一个可见账号补齐缺失的商品名和图片。单独查看账号时保留原始内容。
- **升级后**　更新 Docker 服务或 HAOS 应用，刷新网页并同步涉及的账号。仅更新 HACS 连接器不会改变物流识别。平台没有提供取件码时可按[补录步骤](https://github.com/bilezhou/guotrace-docker#补录取件码)处理。

## Docker 版 0.4.5 · 2026-12-24

- **京东网页登录**　[反馈 #4](https://github.com/bilezhou/guotrace-docker/issues/4) · 导入 Cookie 时可以指定电脑网页或手机网页。自动识别遇到同账号两套完整字段时优先电脑网页，账号管理会显示本次使用的入口。字段不完整或账号冲突时提示检查输入。
- **订单识别和缓存**　京东部分卡片缺少状态时继续读取其余可确认的订单。有未能确认运单的已发货订单且本次没有读到任何运单时，保留上次已读到的包裹。官网明确返回空列表时仍正常更新。
- **HAOS 迁移**　更正[换仓库步骤](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md#haos-应用)。新应用需新增连接器条目，误用「重新配置」时会提示正确入口。只更新 HACS 连接器时保留原条目。
- **升级后**　已有账号能正常同步就不必重登。遇到问题请先看[京东网页排查步骤](https://github.com/bilezhou/guotrace-docker#京东网页-cookie)。本次无需更换 HA 只读令牌。

## Docker 版 0.4.4 · 2026-12-24

- **历史件补轨迹**　[反馈 #3](https://github.com/bilezhou/guotrace-docker/issues/3) · 菜鸟和淘宝优先查未完成件，有余量时分批补查已签收、已取件的路线。每轮仍最多查 6 件详情，跳过已隐藏的历史件。
- **地图中转城市**　HA 现在会在平台路线的已知节点之间补入时间线里的扫描城市。保留同一包裹此前获取的城市路线，旧轨迹不会改写新状态。
- **怎么查看**　更新 Docker 服务或 HAOS 应用和 HA 连接器，重启 HA。若只想查一件，可在 Docker 网页点「查看物流 → 更新轨迹」。[地图排查指南](https://github.com/bilezhou/guotrace-docker/blob/main/automation.md#地图上找不到包裹)

## Docker 版 0.4.3 · 2026-12-24

- **HA 完整运单号**　[反馈 #1](https://github.com/bilezhou/guotrace-docker/issues/1) · 在 Docker「接入 HA」中单独授权后，可在物流摘要里按需查看，也可用 `show_tracking_number: true` 在仪表盘卡片直接显示。原令牌继续脱敏。
- **已完成包裹范围**　[反馈 #2](https://github.com/bilezhou/guotrace-docker/issues/2) · HA 可单独选仅未完成、近 3 / 7 / 14 / 30 天或全部已同步记录。默认仍是 14 天，未完成包裹不受限制。
- **如何启用**　先更新 Docker 或 HAOS 应用和 HA 连接器。只有更改授权或时间范围时才需要重新生成令牌，并在 HA 的原连接器上重新配置。[完整单号和历史范围教程](https://github.com/bilezhou/guotrace-docker#完整单号和历史范围)

## Docker 版 0.4.2 · 2026-12-24

- **网页和 HA 版本提醒**　版本文件超时时改查 GitHub Releases。两个渠道都失败时保留上次成功记录，开启每日检查后会在约 15 分钟后再试，最多补试两次。查件不受影响。
- **NAS 自动更新**　正式版清单或镜像下载出现网络问题时，自动尝试 GitHub 官方备用接口。镜像必须与原版本、架构、大小和 SHA-256 一致，校验失败不安装。
- **旧版 NAS 用户请留意**　更新容器后，还需把安装包里的 `auto_update.py` 覆盖到原项目目录一次，才能启用主机备用下载。已使用原版定时任务的用户无需重新启用。HAOS 应用不需要该脚本。

## Docker 版 0.4.1 · 2026-12-24

- **自动更新**　主机从正式版的公开清单读取版本、架构、镜像大小和 SHA-256，不消耗 GitHub API 匿名配额，也无需令牌。下载失败或文件不符时保留原容器。
- **从 0.4.0 升级**　把新版安装包中的 `auto_update.py` 复制到原目录替换同名脚本，然后运行 `python3 auto_update.py --once`。已设置的定时任务可继续使用。
- **从 0.3.x 升级**　先备份，保留项目名、数据卷和 `.env`。请按迁移教程同时更新 Compose 文件和脚本。

## Docker 版 0.4.0 · 2026-12-24

- **独立仓库**　Docker 服务、HAOS 应用、地图、蓝图和只读连接器一起发布。原 HA 集成继续停维。
- **NAS 自动更新**　首次安装可直接下载 amd64 或 arm64 镜像。可选主机定时任务校验正式版，仅在需要时升级。启动失败会尝试恢复旧镜像。
- **HACS**　可将 `bilezhou/guotrace-docker` 作为自定义集成仓库安装连接器，沿用已有配置和只读令牌。
- **旧版迁移**　先备份，保留原 Compose 目录、项目名、`.env` 和数据卷。自动安装需单独开启。

## Docker 版 0.3.3 · 2026-12-24

- **京东扫码**　修复 HAOS 应用保存授权后从错误目录读取京东订单的问题。扫码、首次核对和后续同步使用该账号的同一个浏览器目录。[问题 #19](https://github.com/bilezhou/homeassistant-guotrace/issues/19)
- **保存失败提示**　登录窗口结束后停止获取画面，保留首次错误提示。点「返回登录设置」可沿用平台、账号名称和登录方式。
- **升级提示**　HAOS 请[更新裹迹应用](docker/DOCS.md#升级)，再重新打开登录窗口。Compose 用户按[原目录升级](automation.md#升级)。无需重新配置 HA 只读令牌。

## Docker 版 0.3.2 · 2026-12-23

- **网页改码**　初次用安装码解锁时，可直接设置自己的访问码。以后从右上角「访问码」修改。新码保存在原数据卷中，其他浏览器需要重新解锁。[设置与重置](README.md#修改访问码)
- **取件与筛选**　有待取件时突出提示，列表里点取件码即可复制。支持只看关注和隐藏件计数。清除筛选保留已选的完成件显示天数。
- **手机布局**　把筛选项收进搜索框旁的「筛选」，修复账号管理按钮文字被挤出的问题。切换账号后显示该账号的同步时间。
- **升级提示**　保留原配置和数据卷，[更新 Docker](automation.md#升级) 即可使用。已有 HA 只读连接无需重配。

## Docker 版 0.3.1 · 2026-12-23

- **HA 连接器更新提醒**　新增「连接器更新」实体，比较 HA 已安装版本、Docker 自带版本和可选的 GitHub 检查结果。通过「全部账号」设备可进入本机下载页。[使用说明](automation.md#连接器更新提醒) · [建议 #17](https://github.com/bilezhou/homeassistant-guotrace/issues/17)
- **自动锁定**　解锁时可选择 15 分钟到 30 天，默认 1 小时。私人设备可在关闭浏览器后保留会话，后台轮询不会延长时限。[设置方法](README.md#自动锁定) · [建议 #18](https://github.com/bilezhou/homeassistant-guotrace/issues/18)
- **升级提示**　使用更新实体需[同时更新 Docker 和连接器](automation.md#升级)。只用网页的用户升级服务即可。原 HA 集成版保持停更。

## Docker 版 0.3.0 · 2026-12-23

- **版本提醒**　在网页底部点版本号，可立即检查更新或开启每日检查。默认关闭，网络异常不影响查件。发现新版本后可查看更新内容并选择升级时间。[建议 #16](https://github.com/bilezhou/homeassistant-guotrace/issues/16)
- **HAOS 应用（实验）**　可通过应用商店添加本仓库，由宿主机本地构建同一套 Docker 服务。支持 amd64 和 aarch64 配置，仍待完整 HAOS 环境验证。[安装步骤](docker/DOCS.md)
- **已有用户**　Compose 用户请[在原目录升级](automation.md#升级)，无需迁移到 HAOS。连接器仍独立安装，原 HA 集成版维持停更。

## Docker 版 0.2.2 · 2026-12-23

- **分批查件**　修复列表较长时反复查询前 6 件的问题。菜鸟、淘宝、拼多多和小米各账号独立保存查询位置，重启后接着查。单轮仍最多选 6 件。
- **取件码**　[补录取件码和驿站](README.md#补录取件码)，支持修改、撤销和按码查找。只保存到自己的 Docker，按授权同步给 HA。不会代替本人向菜鸟 App 添加运单。[相关建议 #14](https://github.com/bilezhou/homeassistant-guotrace/issues/14)
- **去重和权限**　同一运单在同一时间既有完成又有待取记录时优先显示完成。完成件超过显示天数后，全部账号中更早的在途记录也不会重新出现。HA 数量模式继续隐藏取件信息，明细模式标注补录来源。
- [升级容器和连接器](automation.md#升级)，保留原有账号、数据卷和只读令牌。

## Docker 版 0.2.1 · 2026-12-23

- **菜鸟、淘宝**　修复首屏临时令牌更新失败会被判为登录过期的问题。保留上次结果，到下个定时同步周期再试。翻页或详情限流时保留已读记录，并暂停该账号自动同步。平台要求验证或明确注销的账号仍需本人处理。
- **HA 卡片与侧边栏**　全部账号按原因汇总同步提示。切换账号查看具体建议和上次成功时间。仅授权数量也可以查看。[账号状态说明](README.md#账号状态) · [相关反馈 #11](https://github.com/bilezhou/homeassistant-guotrace/issues/11)
- **升级**　[更新容器并重新安装配套连接器](automation.md#升级)。保留数据卷和令牌。旧版已暂停的账号不会被自动启用。

## Docker 版 0.2.0 · 2026-12-21

- [连接器升级说明和图文教程](automation.md)。同时更新容器与连接器，保留现有数据卷、账号和令牌。原 HA 集成版本不变。
- HA 自动添加独立侧边栏地图。保留已有的 Docker 仪表盘。支持切换账号、按状态筛选、定位包裹和查看摘要。缺少结构化城市时尝试从已扫描节点提取城市名。
- 新增两份自动化蓝图，可在数量增加或具体物流变化时提醒。支持小爱、TTS、手机、邮件及跨午夜勿扰。自动化由用户自行创建，首次同步不播放历史。
- Docker 网页可设置账号默认关注或逐件关注。明细授权下支持按关注范围、单件或多件标识过滤。只读接口不提供登录凭据与原始物流文本。

## Docker 版 0.1.1 · 2026-12-21

- 提供单容器网页、账号独立浏览器目录、定时同步、包裹列表和城市地图。
- 京东网页扫码遇到空白画面会有限重试。支持放大二维码、识别扫码后的授权，保存时验证国内订单页。
- 提供可撤销的只读令牌和 HA 连接器，可选包裹明细、取件码和地图卡片。详见[部署与接入教程](README.md)。
