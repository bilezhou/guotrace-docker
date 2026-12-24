# 开发与发布

只在本仓库维护 Docker、HAOS 应用、连接器和教程。原集成仓库只保留迁移入口和旧问题。

## 本地验证

```sh
python -m pip install -r docker/requirements.txt
python tools/bridge.py --sync
python tools/bridge.py
cd docker
python -m unittest discover -s tests -q
python tests/bridge_smoke.py /path/to/temporary-ha/bin/python
python tests/ui_smoke.py
python tests/panel_smoke.py
```

临时环境需安装 HA Core 2026.2.3 和 home-assistant-frontend。浏览器测试可设置 `TEST_BROWSER_BIN`。只使用虚构包裹、独立空卷和测试用账号，勿提交真实数据或凭据。

## 两种连接器安装方式

在 `docker/bridge/` 和 `docker/static/` 修改源文件，运行 `python tools/bridge.py --sync` 生成根目录供 HACS 使用的 `custom_components/guotrace_bridge/`。删除源文件时同步移除生成目录里的同名文件。CI 会对比 Docker 在线下载包和 HACS 文件。

## 正式发布

1. 同步更新 `docker/config.yaml`、连接器 manifest、前端资源版本和 `CHANGELOG.md` 顶部新版本条目。使用三段式递增版本号。破坏数据兼容性的升级必须先提供可回退的迁移方案。
2. 将候选提交推到 `qa/` 开头的分支。检查临时 HA、手机和桌面布局、两种 Linux 架构的容器安装、失败回滚和 HAOS 持久化测试。通过后快进主分支。
3. 主分支自动重新验证。新版本会生成正式 Release、双架构压缩镜像、安装 ZIP、连接器和 SHA256SUMS。已发布版本不会被覆盖。成功后 `stable` 分支跟进，服务从这里读取最新正式版本。
4. 在 Actions 手动运行 **Verify public install**，核实公开安装包可用。确认下载页、HACS 文件和更新日志一致，再回复相关问题。实机登录结果只在确实验证过时写明。
