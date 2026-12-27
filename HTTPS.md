# 用自己的域名打开裹迹

适用于 **0.4.8 及以上的 Docker 服务或 HAOS 应用**。继续用内网 IP 的用户无需改动。只更新 HACS 连接器无法启用此功能。

| 证书由谁管理 | 选用方式 | HA 连接器 |
| --- | --- | --- |
| 裹迹直接读取现有证书文件 | [Compose 直连](#方式一-compose-直连) | 继续用原内网 IP 和只读令牌 |
| NAS 反向代理或 Nginx 管理证书 | [反向代理](#方式二-反向代理)，也适用于 HAOS | 同上 |

先在可信内网把域名解析到 NAS 或代理的内网 IP。示例域名 `parcel.example.com` 请换成自己的。**不要把管理页开放到公网。** `WEB_ORIGIN` 填浏览器实际访问的完整 HTTPS 地址，非 443 端口要写上。不支持路径前缀或通配符。国际化域名请用 ASCII 形式。0.4.9 起可[同时使用多个地址](#同时使用多个地址)。

## 方式一 Compose 直连

1. [安装](README.md#安装)或[升级](UPDATING.md)后，先通过内网 IP 正常解锁。保留原来的 `.env`、项目名、端口和命名卷。自动更新只换镜像，旧安装需从[正式版 ZIP](https://github.com/bilezhou/guotrace-docker/releases/latest/download/guotrace-docker.zip)取出 [compose.https.example.yaml](compose.https.example.yaml)，放到原 `compose.yaml` 旁边。
2. 在项目外准备专用目录，例如 `/srv/guotrace-tls`。仅放以下两个文件，确保容器内用户 `12001:12001` 能读取。普通 Linux 主机可用属主和组 `root:12001`，目录权限 `0750`，文件 `0640`。私钥不要设为所有人可读。

   | 文件 | 要求 |
   | --- | --- |
   | `fullchain.pem` | PEM 格式，首张为有效的站点证书，后接中间证书。SAN 必须覆盖使用的域名。自签证书需先在客户端核对并信任。 |
   | `privkey.pem` | 配套的未加密 PEM 私钥。不要把私钥放到代码仓库、Issue、日志或网页表单里。 |

3. 在原 `.env` 追加以下两行。保留 `BIND_IP` 为 NAS 内网 IPv4，`PORT` 与访问端口一致。不要把域名填进 `BIND_IP`。

   ```dotenv
   WEB_ORIGIN=https://parcel.example.com:18445
   WEB_TLS_HOST_DIR=/srv/guotrace-tls
   ```

4. 在原目录把示例复制为 `compose.override.yaml`，再执行下面的命令。已有同名文件时请把示例中的环境变量和只读挂载合并进去，保留原配置。[Compose 默认会合并两个文件](https://docs.docker.com/compose/how-tos/multiple-compose-files/merge/)。若用 `-f` 或 `COMPOSE_FILE`，每次都要包含这两个文件。

   ```sh
   cp -n compose.https.example.yaml compose.override.yaml
   docker compose config --quiet
   docker compose up -d --no-build --pull never --wait guotrace
   ```

5. 访问 `https://parcel.example.com:18445/`，检查浏览器显示的证书，再用原访问码解锁。新域名需要单独解锁，原账号和包裹仍在。

**续期**　裹迹不负责申请证书。使用 Let's Encrypt 等工具时，续期成功后把两个实际文件更新到同一个已挂载目录，保留读取权限。不要挂载整个证书库，也不要只复制指向目录外的软链接。服务每 60 秒检查一次，文件配对有效后新 TLS 连接会使用新证书。运行中更新失败会保留上次加载的证书并记录警告。启动时文件无效会停止启动，需修正配置。

## 方式二 反向代理

由代理管理浏览器看到的证书。以 `https://parcel.example.com` 为例，代理再通过 HTTPS 连接 `192.168.1.20:18445`。此方式无需把代理的私钥挂给裹迹。

- **Compose**　在原 `.env` 中设置 `WEB_ORIGIN=https://parcel.example.com`。若原 `compose.yaml` 未包含 `WEB_ORIGIN`，在 `services.guotrace.environment` 下加一行 `WEB_ORIGIN: "${WEB_ORIGIN:-}"`。执行上面的 `config` 和 `up` 两行即可，跳过证书挂载与 `cp`。
- **HAOS**　在应用配置的可选项 `web_origin` 填写 `https://parcel.example.com`，保留 `lan_ip` 和 `web_port`，保存并重启应用。证书在代理端设置。

代理须保留浏览器原始 `Host`（含非默认端口）与 `Origin`。仅转发 `X-Forwarded-Host` 无效。裹迹[核对请求来源](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html#using-standard-headers-to-verify-origin)时要求两者一致。

以下是已有 HTTPS 站点的 [Nginx 转发示例](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_set_header)。先从可信内网获取裹迹的内网公有证书，核对其 SHA256 与容器日志一致，保存到代理的 `/etc/nginx/guotrace-lan.crt`。裹迹默认内网证书包含 `localhost`，这里用它做[上游证书名称校验](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_ssl_name)。只配置这一条专用站点，避免与其他应用共用路径。

```nginx
location / {
    proxy_pass https://192.168.1.20:18445;
    proxy_set_header Host $http_host;
    proxy_ssl_trusted_certificate /etc/nginx/guotrace-lan.crt;
    proxy_ssl_name localhost;
    proxy_ssl_verify on;
}
```

## 同时使用多个地址

0.4.9 起可以用英文逗号分隔多个完整地址。比如同一个域名既要从内网直连 18445 端口，也要经过代理访问 443 端口，就把两项都写出来。只填第一项时，第二项不会自动生效。

```dotenv
WEB_ORIGIN=https://parcel.example.com:18445,https://parcel.example.com
```

- **不同域名** 同样逐项填写，例如 `https://parcel.example.com,https://pickup.example.com`。在 HAOS 的 `web_origin` 中只贴等号右边的内容。各域名分别解锁，管理的是同一套账号和包裹。
- **证书覆盖范围** 使用直连挂载时，同一张证书的 SAN 必须覆盖列出的全部域名。若续期文件遗漏某个域名，运行中的服务会保留上次的证书并提示。不同域名用不同证书时，请交给反向代理分别管理，裹迹只填地址列表。
- **只允许实际使用的入口** 每个地址都要写 `https://`，不要留空项。即使两个地址都在列表中，请求的 `Origin` 与 `Host` 也必须相符。证书里的通配符不会自动开放其他子域名。
- 修改后按对应方式重建容器或重启应用。仅使用一个域名时保留原配置即可。正式版沿用 `WEB_ORIGIN`，无需再设置 `SERVER_NAMES`。

## 检查与恢复

- **网页能打开，解锁报 403**　对照地址栏、`WEB_ORIGIN` 和代理传入的 `Host` 检查端口。保存后确认容器已重建或应用已重启。不要关闭来源校验或在代理里伪造 `Origin`。
- **证书不匹配**　确认使用了配置的域名，证书未过期、SAN 匹配、文件可读。直连时按 [TLS SNI](https://docs.python.org/3.11/library/ssl.html#ssl.SSLContext.sni_callback) 选择域名证书，用 IP 打开仍会看到内网证书。
- **接入 HA**　从「账号管理 → 接入 HA」复制内网 HTTPS 地址。不要用网页域名替代它。若以前手工覆盖了 `/data/local.crt` 和 `/data/local.key`，先备份，再成对恢复原内网证书与密钥。只有指纹不再匹配时，才需重新生成只读令牌并在原 HA 条目重新配置。切勿改动 `/data/private.key`，它保护账号数据。
- **恢复仅 IP 访问**　删除本次加的域名配置和证书挂载，保留所有原配置与数据卷。Compose 重新运行上面的 `config` 和 `up`，HAOS 清空 `web_origin` 后重启应用即可。
