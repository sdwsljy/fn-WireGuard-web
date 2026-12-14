# WireGuard 管理器（fn-wg-web）

[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-1.1.1-green.svg)](#)
[![Platform](https://img.shields.io/badge/platform-fnOS%20x86_64%20%7C%20arm64-orange.svg)](#)
[![Docker](https://img.shields.io/badge/docker-linuxserver%2Fwireguard-lightgrey.svg)](#)

在飞牛 OS（fnOS）上以 Docker 容器方式部署 WireGuard 服务端的可视化 Web 管理面板。安装即用，浏览器全程操作，无需命令行：点击部署自动拉取 `linuxserver/wireguard:latest` 镜像并创建容器，可视化完成服务器配置、客户端创建与状态监控。

- 一键部署 WireGuard 服务端，不向系统安装任何 wireguard 软件包
- 配置目录映射选填：默认存在应用数据目录，也可授权 `/vol1/docker` 之类的共享目录后指定
- 客户端配置支持文本、二维码扫码、文件下载三种方式导出
- 实时展示客户端在线状态、握手时间与上下行流量
- 密码认证保护管理面板，配置一键导入导出便于备份迁移

## 功能特性

| 模块 | 说明 |
|------|------|
| Docker 部署 | 一键拉取镜像、创建容器（NET_ADMIN/SYS_MODULE 能力、UDP 端口映射、重启自愈）；自动接管已存在的同名容器 |
| 服务器配置 | 公网 IP/域名（Endpoint）、UDP 端口（默认 51820）、内网网段（默认 `10.13.13.0/24`）、DNS、KeepAlive、MTU、NAT 转发，公钥一键复制 |
| 客户端管理 | 一键创建、批量生成（自动编号）；全量代理或仅内网分流（AllowedIPs）；二维码扫码导入；配置下载/复制；重命名、启用/停用；搜索过滤；删除即时生效 |
| 密码认证 | PBKDF2-SHA256（26 万轮、随机盐）+ Cookie 会话令牌（HttpOnly、SameSite=Strict）；可设置/修改密码、随时关闭认证；修改密码自动吊销其他会话；未登录时拦截全部请求 |
| 配置备份 | 一键导出完整配置为 JSON 文件；从 JSON 导入恢复或迁移（保留当前密码认证设置） |
| 保存与应用分离 | 「保存设置」仅写配置，「应用到运行时」才重启容器生效，防止误操作 |
| 实时监控 | 容器/接口运行状态、配置一致性、客户端在线/离线、握手时间、上下行流量，10 秒自动刷新 |
| 数据持久化 | 配置存于 fnOS 官方持久卷，应用升级/卸载均不丢失；需要彻底清理时在应用内一键操作 |
| fnOS 原生集成 | 打包为 `.fpk` 应用，应用中心手动安装，桌面图标进入管理面板 |

## 快速开始

系统要求：fnOS（Debian 12，x86_64 / arm64）、已启用 Docker（应用以普通用户 `package` 运行，通过 `docker` 组访问 Docker）；公网接入需要公网 IP 或 DDNS 域名，并在路由器转发对应 UDP 端口。

1. 下载 `dist/fn-wg-web_1.1.1_all.fpk`
2. 登录飞牛 NAS 桌面 → 应用中心 → 左下角「手动安装」→ 选择 fpk 上传安装
3. 桌面出现「WireGuard 管理器」图标，打开应用
4. **首次使用先完成初始化**：打开后会自动进入「网络设置」页（概览页也会显示「服务器尚未初始化」横幅，点「开始初始化」同样跳转）。确认 UDP 端口、内网网段与公网地址后点 **「完成初始化」**，系统随即生成服务器密钥并自动下发一次配置
5. 容器由 fnOS 按 `docker/docker-compose.yaml` 自动创建并启动；之后如需改端口、网段或配置目录，到「容器」页点「部署容器」按新参数重建即可

> 如果任何操作提示「服务器尚未初始化」，说明第 4 步还没做：到左侧「网络设置」页点「完成初始化」。
> 需要重新初始化时，先到「网络设置 → 重置服务器」，再按第 4 步操作。

外部浏览器访问：登录飞牛 NAS 桌面后通过统一网关打开 `http://NAS_IP/app/fn-wg-web`（经 fnOS 登录态校验，无需开放独立管理端口）。

## 使用指南

### 部署容器（首次）

| 字段 | 说明 |
|------|------|
| 配置目录映射 | 容器 `/config` 映射的 NAS 目录（选填）。默认放在应用数据目录下（`/var/apps/fn-wg-web/var/wireguard`）；如需放到 `/vol1/docker` 之类的共享目录，先在「应用设置 → 授权目录」里授权该目录，再在这里填写授权目录下的路径 |
| UDP 端口 | WireGuard 监听端口，默认 `51820`（路由器需放行） |
| 内网网段 | `INTERNAL_SUBNET`，默认 `10.13.13.0/24`，服务器占用 `.1` |
| 公网 IP / 域名 | 客户端 Endpoint；留空则自动探测公网出口 IP，探测不到时回退内网 IP（客户端离开内网就连不上，建议填 DDNS 域名） |
| 客户端 DNS | 默认 `1.1.1.1, 8.8.8.8` |
| 拉取镜像 | 默认勾选，执行 `docker pull linuxserver/wireguard:latest`（镜像名固定，由 Docker 守护进程的镜像加速器透明加速）。已经 `docker load` 导入过镜像、或 NAS 无法访问 Docker Hub 时，取消勾选直接用本地镜像 |

点击部署后系统按序执行：创建配置映射目录 → 拉取镜像并创建容器 → 容器就绪后生成服务器密钥（若镜像已生成 `wg0.conf` 则直接接管其密钥）→ 应用配置、启动隧道。

拉取失败时容器页会显示具体原因与处理建议（配置 `registry-mirrors` / 离线 `docker save`+`docker load` / 用 `docker info` 确认加速器已生效）。

> 0.6.6 起容器以官方 Docker 应用形态交付：包内自带 `docker/docker-compose.yaml`，并通过
> `config/resource` 的 `docker-project` 声明交给 fnOS 托管。安装完成后 fnOS 会按 `docker/.env`
> 里的端口/网段/目录自动创建并启动容器，通常不需要再手动点「部署容器」；已部署过的老用户升级时
> 会自动接管原配置目录（旧 `docker run` 容器会在安装前置脚本里被移除，再按 compose 重建）。

安装或升级时若应用中心提示 **「初始化 docker-project 失败」**，按顺序排查（SSH 到 NAS 执行）：

```bash
# 1. 逐项检查依赖与编排文件（会打印是哪一步不满足）
python3 /var/apps/fn-wg-web/target/wg-manager.py --compose-check

# 2. 如果有旧版 docker run 容器占着容器名 / 51820/udp，先删掉（密钥在映射目录，不会丢）
docker ps -a | grep -E 'wireguard|fn-wg-web'
docker rm -f wireguard

# 3. 依赖都正常时，手动按当前设置拉起容器
python3 /var/apps/fn-wg-web/target/wg-manager.py --compose-up
```

0.6.7 起安装/升级的前置脚本会自动删除旧版同名容器，因此第 2 步通常不再需要。

### 创建客户端

右侧「创建客户端」：填写名称（支持批量，如填数字前缀一次生成多个）与路由模式（全量/分流）。创建后自动弹出二维码（手机扫码导入）与配置文件（下载/复制）。客户端增删改后通过 `wg syncconf` 热加载到运行中的容器，即时生效且**不会断开已连接的客户端**。

客户端卡片支持以下操作：二维码/配置查看、配置下载、重命名、启用/停用、删除。停用的客户端从 wg0.conf 移除并热加载生效，配置保留可随时重新启用。列表上方搜索框支持按名称或 IP 实时过滤。

### 密码认证

密码认证是**可选**功能：未设置密码时，打开管理面板即可直接使用（不会提示登录，也不会提示「会话已过期」）。此时面板顶部会显示安全提示条，提醒你设置密码。

在「安全与备份」区块点击「设置密码」可启用密码认证（密码至少 8 位）。启用后访问管理面板需输入密码登录（浏览器 Cookie 保持会话，有效期 7 天）。可随时修改密码或关闭认证——修改密码会自动注销其他浏览器上的会话。建议在内网之外访问时务必开启。

### 配置备份

在「安全与备份」区块点击「导出配置」下载完整配置 JSON 文件（含服务器密钥与全部客户端）。点击「导入配置」选择 JSON 文件可恢复或迁移配置（保留当前密码认证设置，导入后自动应用到运行时）。

### 修改配置

修改端口/域名/网段等参数 → 「保存设置」→ 「应用到运行时」（接口级参数变化会重启容器生效；仅客户端增删则自动热加载，无需手动操作）。已创建的客户端需重新下载配置。修改网段时会自动为现有客户端重新分配 IP；彻底变更可用「重置服务器」。

### 文件位置

| 路径 | 说明 |
|------|------|
| `<映射目录>/wg_confs/wg0.conf` | 服务器配置（容器内 wg-quick 加载） |
| `<映射目录>/` | 客户端配置、密钥、二维码 PNG（容器自动生成） |
| `TRIM_APPDEST`（`.../@appcenter/fn-wg-web/target`） | 管理服务（`wg-manager.py` + `web/`）+ 网关 Socket `app.sock` |
| `/var/apps/fn-wg-web/var/state.json` | 应用配置（官方持久卷，升级/卸载保留） |
| `/var/apps/fn-wg-web/var/fn-wg-web.log` | 管理服务日志（官方持久卷内） |

## 技术架构

- 访问模型：接入 fnOS 统一网关，不暴露独立 TCP 端口。桌面图标注册 `gatewayPrefix=/app/fn-wg-web` + `gatewaySocket=app.sock`，fnOS 校验登录态后将请求转发到 `${TRIM_APPDEST}/app.sock`（Unix Socket，`wg-manager.py --socket`）
- 后端：Python 3 标准库 REST API，零第三方依赖；以 `package` 用户运行（`config/privilege` 声明 `run-as: package` + `join-groups: ["docker"]`，`cmd/main` 用 `runuser` 降权启动）
- WireGuard 服务端完全运行于 `linuxserver/wireguard` 容器：状态查询走 `docker exec wireguard wg show`，配置应用走「写 `wg0.conf` + `docker restart wireguard`」
- 客户端密钥对由容器内 `wg genkey` / `wg pubkey` 生成，私钥仅存于 `state.json`
- 部署后自动从实际 `wg0.conf` 同步服务器密钥，保证客户端配置中的公钥与实际一致
- 前端：原生 HTML/CSS/JS + 本地 qrcode 库（二维码浏览器端生成，无需联网）

### 数据目录策略

配置（`state.json`）存放在 fnOS 官方持久卷 `/var/apps/fn-wg-web/var`（即 `/usr/local/apps/@appdata/fn-wg-web`），由应用中心统一管理。程序文件与数据目录分离：web 静态资源从 `TRIM_APPDEST`（`/usr/local/apps/@appcenter/fn-wg-web/target`）读取，配置写入持久卷。

### 升级与卸载语义

- 升级（应用中心升级 / 覆盖安装）：只刷新程序文件，不执行卸载清理，容器、映射目录、配置全部保留，无需重新部署
- 卸载应用：温和卸载，只停止管理服务、清理应用自身运行目录；容器与数据保留，VPN 服务不受影响
- 彻底清理：应用内「卸载并删除全部数据」按钮（双重确认），移除容器、删除映射目录与客户端数据、清空配置

## 目录结构

```
fn-wg-web/
├── README.md                 # 项目说明
├── LICENSE                   # MIT 协议
├── CHANGELOG.md              # 版本变更记录
├── .gitignore                # Git 忽略规则
├── pkg/
│   ├── files/               # 运行时文件
│   │   ├── wg-manager.py    # 管理服务（REST API + 容器编排）
│   │   └── web/             # 前端静态资源
│   │       ├── index.html
│   │       ├── app.js
│   │       ├── style.css
│   │       └── qrcode.min.js
│   └── fnos/                # fnOS 应用包内容（布局对齐官方 fnpack 约定）
│       ├── manifest         # 应用清单（统一网关接入；不声明 service_port）
│       ├── cmd/             # 生命周期脚本（main + install/upgrade/uninstall/config 的 init/callback）
│       ├── config/          # privilege + resource（含 docker-project 声明）
│       ├── app/ui/          # 桌面入口 config + images/icon_{64,256}.png
│       ├── app/docker/      # docker-compose.yaml（fnOS 借此托管容器启停）
│       ├── wizard/          # 安装/升级/卸载/配置 向导（JSON）
│       ├── ICON.PNG
│       └── ICON_256.PNG
├── build-tools/             # 打包脚本（make-icons.py / build_fpk.py）
├── build.ps1                # Windows 一键打包
├── build.sh                 # Linux / fnOS 一键打包
└── dist/                    # 发布用 .fpk 安装包
```

`dist/` 默认只保留发布用 `.fpk` 安装包；其他临时构建内容、`build/`、`__pycache__/` 已通过 `.gitignore` 排除。

## 本地开发与打包

```bash
# Windows
.\build.ps1
# Linux / fnOS
./build.sh
```

产物为 `dist/fn-wg-web_<version>_all.fpk`（tar.gz 格式）。

### 本地联调（无 docker 环境）

自动降级为模拟模式预览 UI：

```bash
WG_WEB_BASE=/tmp/wgm-test python3 pkg/files/wg-manager.py --port 51821
```

## 常见问题

**客户端无法连接？** 先在 NAS 上执行 `python3 /var/apps/fn-wg-web/target/wg-manager.py --diagnose`，
它会打印客户端配置里实际使用的 Endpoint、`wg show all` 与客户端清单；再依次确认：Endpoint 是否是公网可达地址
（填的是内网 IP 或占位符时，客户端离开内网必然连不上）、路由器/NAS 防火墙是否放行了 UDP 端口、
客户端是否用的是最新导出的配置。

**管理面板打不开？** 应用已接入 fnOS 统一网关（路径 `/app/fn-wg-web`），不再监听独立 TCP 端口 51821。请从飞牛 NAS 桌面点击「WireGuard 管理器」图标，或确认已登录 fnOS 后访问 `http://NAS_IP/app/fn-wg-web`。若提示无法访问，请确认应用为运行中状态并查看 `$TRIM_PKGVAR/fn-wg-web.log` 中是否出现 Socket 监听错误。

**修改配置后不生效？** 「保存设置」仅写入配置，需点击「应用到运行时」重启容器生效。

**想彻底删除所有数据？** 在管理面板底部点击「卸载并删除全部数据」，双重确认后移除容器、删除映射目录并清空配置。

**升级会丢配置吗？** 不会。配置存于官方持久卷，升级/卸载应用均自动保留。

## 安全说明

管理面板支持密码认证（v0.3.0+），在「安全与备份」区块设置管理密码后，所有网络访问（含内网）均需输入密码登录，API 请求需携带会话令牌。**建议始终开启密码认证**；未启用时管理面板无鉴权（打开即可用），存在安全风险，界面顶部会持续提示。

v0.5.0 起的安全加固（0.5.1 修复升级后白屏）：

- **管理 Socket 默认保持兼容**：`app.sock` 权限 `0666`（与 0.4.x 相同），服务端用 `SO_PEERCRED` 记录并告警连接方 uid；需要严格限制时设置 `WG_SOCKET_MODE=0660` 与 `WG_SOCKET_STRICT=1`，并用 `WG_SOCKET_ALLOW_UIDS=<uid>[,<uid>]` 追加允许项
- **防点击劫持但允许同源内嵌**：响应带 `X-Frame-Options: SAMEORIGIN` 与 CSP `frame-ancestors 'self'`（fnOS 桌面以同源 iframe 打开应用，`DENY` 会导致白屏）
- **写操作强制 CSRF 双提交校验**：浏览器访问自动获得，命令行/脚本调用需先 `GET /` 拿到 `wg_csrf` Cookie，再在请求头带同名 `X-CSRF-Token`，且 `Content-Type: application/json`
- **反代 HTTPS 场景**：设置 `WG_COOKIE_SECURE=1` 让会话 Cookie 附带 `Secure`
- **容器配置目录受限**：只能映射到数据目录、存储根（`/vol1`–`/vol5`、`/volume1`–`/volume5`）或「应用设置 → 授权目录」中授权的目录之下；「卸载并删除全部数据」只删除本应用部署时登记的目录
- **密钥与配置**：`state.json` 与数据目录权限收紧为 `0600`/`0700`；密码使用 PBKDF2-SHA256 存储，旧哈希在下次登录时自动升级

WireGuard 使用 UDP 协议，请确保防火墙放行监听端口。首次部署需要能拉取 `linuxserver/wireguard` 镜像：NAS 直连 Docker Hub 通常不通，请先在 Docker 设置里配好镜像加速（`registry-mirrors`），或离线 `docker save` / `docker load` 后取消勾选「拉取镜像」。

## 与 fnOS 应用规范对齐

v0.6.0 起按 <https://developer.fnnas.com/docs/> 的官方约定整理应用包结构，要点：

- **包结构**：`pkg/fnos/` 采用官方 `manifest + ICON.PNG + ICON_256.PNG + app/ui + cmd + config + wizard` 布局，可直接用官方 `fnpack build --directory pkg/fnos --nosign` 试打包（`wizard/` 缺失会导致 fnpack 检查失败，本仓库已补齐）
- **桌面入口**：`app/ui/config` 使用 `"icon": "images/icon_{0}.png"`（同时提供 `icon_64.png` / `icon_256.png`），并设为**仅管理员可见**：`"allUsers": false` + `"control": {"accessPerm": "readonly"}`
- **网关身份**：后端读取网关转发的 `X-Trim-Userid` / `X-Trim-Isadmin` / `X-Trim-Username`；非管理员只能访问状态与登录相关端点，其余管理接口返回 `403 admin_required`
- **不再声明 `service_port`**：本应用只经 Unix Socket 提供服务、不监听 TCP，声明端口会触发不存在的端口检查（`os_min_version` 随之标注为统一网关要求的 `1.1.3100`）
- **向导**：`wizard/install`、`upgrade`、`config` 提供说明，`wizard/uninstall` 提供「保留/删除配置与密钥」选项（`wizard_keep_data`），默认保留用户数据
- **Docker 应用形态（0.6.6 起）**：按官方 Docker 应用模板，包内提供 `docker/docker-compose.yaml`，并在 `config/resource` 中以 `{"docker-project": {"projects": [{"name": "fn-wg-web", "path": "docker"}]}}` 声明；容器启停由 fnOS 按 compose 托管，应用自身的部署/移除只是「按当前参数重建」或「立即停止」。`docker compose` 不可用时退回 `docker run`。
- **失败反馈**：生命周期脚本失败前把可执行的错误信息写入 `TRIM_TEMP_LOGFILE`
- **运行身份**：`config/privilege` 为 `run-as: package` + `join-groups: ["docker"]`，`cmd/main` 在 root 阶段完成迁移与属主修复后用 `runuser` 把服务进程降权到应用用户；容器模式依赖 `docker` 组权限（应用管理页会给出明确提示）。Native 模式需要写 `/etc/wireguard`，仅在系统工具/调试时以 root 手动运行。
- **默认配置目录**：容器挂载目录默认放在应用数据目录下的 `wireguard/`（应用自身可写）；若要放到 `/vol*` 共享目录，需先在 fnOS 中为该目录授予应用读写权限。

## License

[MIT](LICENSE)
