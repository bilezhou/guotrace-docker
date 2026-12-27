# 裹迹 Docker 连接器

1. 将 custom_components 下的 guotrace_bridge 目录放到 Home Assistant 的 /config/custom_components/ 下，重启 HA。
2. 在裹迹 Docker 的「账号管理 → 接入 HA」生成只读令牌。需要取件码时，生成前勾选明细。
3. 在 HA「设置 → 设备与服务 → 添加集成」搜索「裹迹 Docker」，粘贴 Docker 的局域网 HTTPS 地址和只读令牌。
4. 刷新浏览器，在侧边栏查看「裹迹 Docker」。明细授权可以使用城市地图。打开「设置 → 自动化与场景 → 蓝图」，选择「裹迹 Docker · 新增待取件提醒」或「裹迹 Docker · 包裹动态提醒」。[图文教程](https://github.com/bilezhou/guotrace-docker/blob/main/automation.md)
5. 在仪表盘选择「添加卡片 → 裹迹 Docker」。手动卡片类型为 `custom:guotrace-docker-card`。完整列表可用地图，设置 `card_height: 360` 可在首页显示紧凑列表。

[使用自己的域名和证书](https://github.com/bilezhou/guotrace-docker/blob/main/HTTPS.md)时，HA 仍填第 2 步显示的内网 IPv4 地址。按教程独立配置的网页证书续期后，无需更换只读令牌。

HA 每分钟读取 NAS 缓存。全部账号和各账号均有状态传感器。隐藏件排除，完成件默认统计近 14 天。0.4.3 起可在「接入 HA」中更改范围，也可单独允许完整单号。更改选项后重新生成令牌并在原条目重新配置。[显示完整单号和设置历史范围](https://github.com/bilezhou/guotrace-docker#完整单号和历史范围)。明细模式下，待取件实体的 `parcels` 属性可包含 `pickup_code` 和 `pickup_station`。[在 Docker 网页补录的取件码](https://github.com/bilezhou/guotrace-docker/blob/main/README.md#补录取件码)会标注 `pickup_source: manual`。有该实体读取权限的用户均能看到相关内容。

地图上缺少轨迹时，先在 Docker 网页点「查看物流」，按平台选择「更新轨迹」或「刷新当前账号」，再[核对账号、日期范围和扫描城市](https://github.com/bilezhou/guotrace-docker/blob/main/automation.md#地图上找不到包裹)。

仅限可信局域网。无需向 Docker 提供 HA 管理令牌。令牌可在 Docker 网页撤销或重新生成。同一实例更换令牌后，在原条目重新配置。仅更新 HACS 连接器不用新增条目。若[换装新仓库的 HAOS 应用](https://github.com/bilezhou/guotrace-docker/blob/main/UPDATING.md#haos-应用)，先停用并保留旧实例，再按第 3 步新增条目，重新核对实体、卡片和自动化。连接器可与旧版裹迹集成并存，设备和实体各自独立。
