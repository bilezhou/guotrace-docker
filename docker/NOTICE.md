# 来源与二次开发声明

**裹迹 · GuoTrace Docker** 是独立运行的快递管理服务，可通过随附的只读连接器接入 Home Assistant。项目按 [GPL-3.0-only](LICENSE) 发布。

## 上游代码

- [O96u/ParcelHelper](https://github.com/O96u/ParcelHelper) 的 [Swift 参考版本](https://github.com/O96u/ParcelHelper/tree/3065526033c8ec38e30e473f8c809053945f6398) 提供了菜鸟会话、MTOP 请求签名、包裹列表和轨迹协议的实现。原项目采用 GPL-3.0-only。
- 非官方 Android 移植版 `ParcelHelper-Android-v0.2.0-alpha` 以同一 Swift 项目为基础，采用 GPL-3.0-only。开发时对照了该版本的包裹归并和状态处理逻辑。

2026 年 12 月，GuoTrace 贡献者将上述逻辑改写为 Python 异步客户端，增加 Home Assistant 配置流程、多账号隔离、包裹状态统计、诊断和 WebSocket 接口，并实现配套的 Lovelace 卡片。具体修改见仓库提交历史。

Docker 版沿用原裹迹 HA 集成 v0.11.15 的平台客户端、订单解析和离线地图，新增独立网页、按账号保存的浏览器目录和只读接口。独立浏览器和登录核对流程参考了 DouYinSparkFlow 的思路。下方涉及原 HA 集成的功能仅说明来源，当前 Docker 功能见 [使用说明](https://github.com/bilezhou/guotrace-docker)。

## 离线地图数据

地形轮廓和水系取自 [Natural Earth](https://www.naturalearthdata.com/) 1:10m 公共领域数据。城市索引基于 [88250/city-geo](https://github.com/88250/city-geo) 筛选、简化和投影，按木兰宽松许可证第 2 版提供，许可文本随地图一同保存在 [static/atlas-license.txt](static/atlas-license.txt)。

## 其他参考与致谢

| 项目 | 参考内容 |
| --- | --- |
| [ParcelHelper · 多账号管理](https://github.com/O96u/ParcelHelper/tree/2e1f876d847f27d963a150589b9d13cd9704d821) 与 [码上取 · 登录态守护](https://github.com/njpemo/MaShangQu-APP/tree/f24fa4bf7022865aa1b2b8829a7f5ffd5bcaf4b5) | 分账号登录、状态提示与重新登录引导。Docker 版在本机保存账号授权 |
| [O96u/ParcelHelper · v1.2.5 功能对照](https://github.com/O96u/ParcelHelper/tree/2e1f876d847f27d963a150589b9d13cd9704d821) | 取件统计、短信确认导入、驿站别名、手动已取、按需刷新和同步诊断的交互思路。裹迹使用 HA 的卡片、存储和自动化实现 |
| [njpemo/MaShangQu-APP · 码上取](https://github.com/njpemo/MaShangQu-APP/blob/f24fa4bf7022865aa1b2b8829a7f5ffd5bcaf4b5/app/platform/pdd/src/main/kotlin/com/aggapp/platform/pdd/PddAdapter.kt#L243-L343) | 拼多多快递助手列表的待取状态与取件码字段。裹迹额外核对本账号的订单和运单 |
| [O96u/ParcelHelper · PddOrderSync](https://github.com/O96u/ParcelHelper/blob/2e1f876d847f27d963a150589b9d13cd9704d821/App/PddOrderSync.swift#L338-L360) | 拼多多订单物流页中轨迹和驿站信息的字段位置 |
| [YUNXI-fi/Pickup-Code-Display](https://github.com/YUNXI-fi/Pickup-Code-Display/blob/034aad94559e8448644f4670408412ba7222a10d/app/server/pdd.js#L58-L80) | 从待收货订单核对取件码、避免使用历史码的思路 |
| [ZhuoerYu/taobao-crawler](https://github.com/ZhuoerYu/taobao-crawler/tree/8845231fe4beb50b4a4732eefed751b302227a68) | 淘宝二维码生成和状态查询流程 |
| [Halo0sama/ExpressAssistant](https://github.com/Halo0sama/ExpressAssistant/tree/b00c1360d0c110fe962b14ae2cde519453bd4004) | 多账号数据源、订单异步加载和物流状态边界 |
| [Do1e/mijia-api](https://github.com/Do1e/mijia-api/blob/main/mijiaAPI/apis.py) | 小米账号二维码和长轮询字段 |
| [Chromium Headless](https://developer.chrome.com/docs/chromium/headless) | 京东订单页面的可选本地渲染 |
| [lixia051/tianji-pickup](https://github.com/lixia051/tianji-pickup) | 取件码展示与点按复制交互 |
| [Mac-XK/parcel-assistant](https://github.com/Mac-XK/parcel-assistant) | 按驿站组织待取包裹的界面思路 |

感谢以上项目及其贡献者。裹迹与 O96u、Home Assistant 和各电商、物流平台均无官方隶属关系。第三方名称和商标归各自权利人所有。分发时请保留来源与许可说明，并按许可证提供相应源代码。
