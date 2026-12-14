# Changelog

所有重要变更记录在此文件。格式参照 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [1.1.1] - 2026-12-14

### 变更

- `pkg/fnos/manifest` 的 `maintainer_url` / `distributor_url` 从 `https://club.fnnas.com` 改为 `https://github.com/sdwsljy`（与 115 项目保持一致），应用中心详情页的维护者/发行者可点击跳转到 GitHub
- 版本号同步为 1.1.1；功能与 1.1.0 相同

## [1.1.0] - 2026-12-08

### 新增

- **客户端累计流量**：每个客户端新增累计下载/上传统计。后台按 60 秒节流采样
  `wg show wg0 dump` 的接口计数并持久化到 `state.json`，**容器重启后不清零**
  （接口计数归零时按新增量继续累加，不会出现负数或跳变）。
- 客户端列表「累计流量」列显示累计上下行，悬停可看本次会话流量；客户端详情弹窗
  显示累计下载/上传、本次会话与统计起始时间。
- 概览新增「累计流量」统计卡（全部客户端合计），并支持在客户端详情里**一键清零**
  （二次确认，清零后从当前接口计数继续累加）。
- 旧数据自动升级：`state_version` 升到 3，缺少 `traffic` 字段的客户端按 0 开始统计，无需手工迁移。

## [1.0.0] - 2026-12-06

### 变更

- 版本号从 0.6.9 提升为 1.0.0，**不包含任何功能或行为改动**（代码、配置、包结构与 0.6.9 完全一致）。

## [0.6.9] - 2026-12-06

### 修复

- **客户端配置里的 Endpoint 不可用**：未填写「公网 IP / 域名」时，导出的客户端配置会写成占位符
  `YOUR_SERVER_IP_OR_DOMAIN`，客户端永远连不上。现在未填写时会自动探测公网出口 IP，探测不到则回退内网 IP，
  并在配置顶部用注释说明当前用的是哪一类地址。
- **改配置时会重启容器、掉线**：容器内热加载误用了宿主机路径（容器里不存在），导致每次都退化重启容器。
  改为容器内固定路径 `/config/wg_confs/wg0.conf`，增删客户端不再断开在线连接。

### 新增

- 客户端详情弹窗会提示 Endpoint 的来源（自动探测的内网地址 / 占位符），避免下载到不可用的配置还不知道。
- `wg-manager.py --diagnose`：一条命令打印 Endpoint、wg0.conf、`wg show all` 与客户端清单，
  用于排查「客户端连不上」是地址问题、端口转发问题还是配置没下发。

## [0.6.8] - 2026-12-06

### 修复

- **未初始化时找不到「完成初始化」入口**：旧版 WebUI 改用「应用设置」保存，但从未调用初始化接口，
  于是点「创建客户端」只会看到「请先完成服务器初始化」，界面上却没有能完成初始化的按钮。
  现在概览页会显示「服务器尚未初始化」横幅（按钮「开始初始化」），设置页的保存按钮在未初始化时
  显示为「完成初始化」；首次打开应用会直接落到设置页，初始化成功后自动下发一次配置。
- 后端在未初始化时统一返回 `409 not_initialized`，前端据此自动跳转到设置页，而不是只弹一条错误。

### 说明

- 需要「重新初始化」时，先到「应用设置 → 重置服务器」，再按上面的入口完成初始化。

## [0.6.7] - 2026-12-06

### 修复

- **安装/升级时报「初始化 docker-project 失败」**：旧版本（≤ 0.6.5）用 `docker run` 直接创建
  名为 `wireguard` 的容器，它同时占着容器名和 `51820/udp`。0.6.6 改成 compose 项目托管后，
  `compose up` 会因为容器重名或端口被占用而失败。现在安装/升级的**前置脚本**（在容器初始化之前）
  会先删除这个旧容器；`wg_confs` 与密钥都在宿主机映射目录里，删容器不丢数据。
- 旧容器删除失败时不再静默：会提示手动执行 `docker rm -f wireguard` 后重试。

### 新增

- `wg-manager.py --compose-check`：逐项检查 Docker、docker compose、编排文件、变量文件并做
  `docker compose config` 校验，直接打印是哪一步不满足，用于排查容器初始化失败。
- `wg-manager.py --compose-up`：按当前设置手动执行 `compose up -d`，fnOS 侧初始化失败时的补救手段。

## [0.6.6] - 2026-12-06

### 变更

- **容器改为官方 Docker 应用形态（docker-project + compose）**：随包提供
  `docker/docker-compose.yaml`，并在 `config/resource` 里以 `docker-project` 声明。
  容器由飞牛 fnOS 按 compose 直接托管启停，安装完成后即按 `.env` 中的端口、内网网段、
  Endpoint、DNS 与配置目录自动拉起，不需要再手动点一次「部署容器」。
- **升级无感接管**：安装/升级回调会先生成 `docker/.env`，并把旧版 `docker run` 创建的同名
  容器移除（它没有 compose 标签，留着会让 compose 因重名启动失败）。配置目录里的
  `wg_confs` 与密钥都在宿主机上，升级不受影响。
- **「部署容器」语义变化**：容器已存在时不再报「已存在，请先移除」，而是按当前设置
  `compose up` 重建；设置变化同样走这条路径。
- `docker compose` 不可用时自动退回 `docker run`，功能保持一致。

### 说明

- 「移除容器」仍会立即停止并删除容器，但容器由 docker-project 声明，**应用下次启动时
  会按当前 `.env` 重新创建**；只想停机请用应用中心的「停止」。
- 端口、网段等设置变更后重启应用（或在容器页点「部署容器」）即可让 compose 用新值重建。

## [0.6.5] - 2026-12-06

### 修复

- **容器部署最后一步报「写入服务器配置失败：… Permission denied」**：`linuxserver/wireguard`
  以 `PUID=0` 运行，镜像启动时会把挂载目录 `/config` 递归 `chown` 成 `root`；而应用自 0.6.0
  起以普通用户 `package` 运行，直接覆盖 `wg_confs/wg0.conf` 必然 `EACCES`，导致容器已经跑起来、
  却在写配置这一步失败。现在容器运行期间改为「写临时文件 → `docker cp` 进容器」，
  由 `dockerd` 以 root 身份落盘，不再受宿主文件属主影响；`docker cp` 失败时仍回退为直接写宿主机。
- **配置目录属主自动交还**：容器每次启动/重启后会执行一次 `chown -R <应用用户> /config`，
  保证之后的「销毁容器并删除配置目录」等宿主机侧操作不会再因 root 属主失败；
  删除目录时若仍遇到权限错误，也会先尝试交还属主再重试一次。
- **报错文案不再误导**：容器模式下写入失败不再提示「Native 模式需要 root 权限」，
  而是说明文件由容器以 root 创建、并给出确认容器运行 / 重新部署的建议。
- 容器模式下 `apply_config()` 改为**先确保容器在运行，再写配置**（`docker cp` 需要运行中的容器），
  顺带修掉「容器刚启动时直接返回、没有真正下发配置」的时序问题。

## [0.6.4] - 2026-12-06

### 新增

- **容器部署支持「不拉取镜像」**：容器页新增「拉取镜像」开关（默认开启）。已经用
  `docker save` / `docker load` 导入过 `linuxserver/wireguard:latest`，或在离线环境部署时，
  取消勾选即可直接用本地镜像，不再因为连不上 Docker Hub 而部署失败。
  未勾选时如果本地确实没有该镜像，会明确提示「本地没有镜像，请先 docker load 或勾选拉取」。

### 改进

- **镜像拉取失败的提示可执行化**：`docker pull` 失败时不再只把 daemon 原文抛给用户，而是识别
  `context deadline exceeded` / `registry-1.docker.io` 超时等情况，直接给出三条处理建议：
  给 Docker 配 `registry-mirrors` 并重启、离线 `docker save`/`load`、用 `docker info` 确认加速器已生效。
  容器页会把这整段建议显示在部署表单下方，而不是一闪而过的提示条。
- 明确一条产品约束：镜像名固定为官方全名 `linuxserver/wireguard:latest`，
  **由 Docker 守护进程的镜像加速器透明加速，应用不指定、也不支持填写仓库地址**，
  避免自定义半截地址又回落到官方源导致更难排查。
- **安装/升级后收紧文件权限**：fnpack 官方打包器会把包内成员写成 `0666`（文件）/`0777`（目录），
  现在安装与升级回调会把程序目录整理为目录 `0755`、文件 `0644`、生命周期脚本 `0755`。
  同时修掉一个隐性影响：`cmd/main` 没有可执行位时，回调里的重启分支会被跳过，升级后仍跑旧进程。

## [0.6.3] - 2026-12-05

### 修复

- **「部署容器」点了没反应 / 报「未检测到 docker」**：原来只用 `shutil.which("docker")` 判断有没有
  docker 命令，所以「命令在、但当前用户无权访问守护进程」也会被报成「未检测到 docker」，用户无从排查。
  现在改为真正执行 `docker version`，并把失败分成三类给出结论：命令不存在 / 无权限（提示 docker 组）/
  Docker 服务未启动；容器页在部署按钮下方直接显示这条自检结论，部署失败时后端也会返回具体原因。
- **部署表单输入为空时被误判为格式错误**：端口、内网网段、DNS、MTU 等字段被清空时，后端会把空字符串当成
  非法值并返回「端口必须是数字」，导致无法部署。现在空值按「沿用当前设置」处理。
- 配置目录被安全校验拒绝时，接口返回 400 并带上具体原因（此前会落到 500 的通用错误）。

## [0.6.2] - 2026-12-05

### 修复

- **移除已废弃的 `ui/index.cgi`**：飞牛 fnOS 在 2026-12-02 的文档变更中移除了 `index.cgi` 方案，
  静态页面与桌面入口统一走统一网关，因此删掉包内该跳转页（入口 `url` 本来就是 `/app/fn-wg-web`）。
- **`manifest` 显式声明 `ctl_stop = true`**：本应用有常驻服务，声明后应用中心才会显示启动/停止与运行状态。

## [0.6.1] - 2026-12-05

### 新增

- **授权目录**：应用设置页可授权 `/vol1/docker` 之类的目录，部署容器时直接把配置目录选在授权目录下；
  修改授权目录后自动重启管理进程生效。包内 `disable_authorization_path = false` 才会显示该设置项。
- 容器页的配置目录输入框会列出「已授权的目录 /wireguard」供选择，未授权时给出明确提示。

### 修复

- 默认配置目录说明与实际不一致：默认值现为应用数据目录下的 `wireguard/`（`package` 用户可写），
  `/vol1/docker/wireguard` 需要先授权才能使用。

## [0.6.0] - 2026-12-05

### 变更（影响部署方式）

- **由 root 改为 `package` 用户运行**：`config/privilege` 改为
  `{"defaults": {"run-as": "package"}, "join-groups": ["docker"]}`。这是应用中心上架的前提条件
  （官方文档明确：长期以 root 运行的 Web 服务不能上架）。
- `cmd/main` 在 root 阶段完成数据/程序目录的属主修复（`chown`）与权限收紧（`0700`），
  然后用 `runuser -u "$TRIM_USERNAME"` 启动 `wg-manager.py`，服务进程不再拥有 root 权限。
- 安装/升级回调同样会把 `var/`（数据）与 `target/`（程序）交给应用用户，避免降权后无法写入。
- **默认配置目录改为应用数据目录下的 `wireguard/`**（原来硬编码 `/vol1/docker/wireguard`）：
  普通用户对 `/vol1` 无写权限；如需放到共享目录，请先在 fnOS 中为应用授予该目录读写权限。
- 容器模式需要 `docker` 组权限；无权限时部署接口会直接提示「需要 docker 组」而不是报 500。
- 兼容 `fnpack` 打包布局：运行文件与 `web/`、`ui/` 同目录时自动以脚本所在目录为准。
- Native 模式写 `/etc/wireguard` 需要 root，普通用户下会给出明确错误（容器模式不受影响）。

### 构建

- **生产包必须签名**：新增 `build-tools/build_signed.py`——把运行文件装配进 `app/` 后用官方
  `fnpack` + 开发者证书打包（`RSA-SHA256` + `META-INF/checksums.json`），并在出包后自检
  版本、`privilege`、签名算法与文件校验清单；缺少证书直接失败。
  `build.ps1` / `build.sh` 已改为默认调用它。
- `build-tools/build_fpk.py`（未签名）降级为**本地调试专用**，其产物不得交付或上架。
- `dist/` 只保留签名后的 `fn-wg-web_<version>_all.fpk`。

## [0.5.4] - 2026-12-05

### 修复

- **升级后管理服务不重启的致命 bug**：`install_callback` / `upgrade_callback` 里用 `$TRIM_APPDEST/cmd/main` 判断脚本是否存在，但 `cmd/` 在 target 的**上一级**，该判断恒为假——于是升级只换文件、旧进程继续跑旧代码。现在改为 `$(cd "$TRIM_APPDEST/.." && pwd)/cmd/main`，升级后必定重启管理服务
- **docker 命令解析**：管理进程的 PATH 由生命周期脚本决定，`docker` 可能不在其中。新增 `WG_DOCKER_BIN` → PATH → 常见绝对路径（含 podman 兼容层）的解析，避免接口直接抛 `FileNotFoundError`
- **容器映射目录二次校验**：`deploy_container` 在创建 `wg_confs` 后再校验一次真实路径，防止「校验后、挂载前」被符号链接替换（TOCTOU）

### 变更

- **按 fnOS 官方规范重整应用包**（<https://developer.fnnas.com/docs/>）：
  - 源码布局改为 `pkg/fnos/{manifest,ICON.PNG,ICON_256.PNG,app/ui,cmd,config,wizard}`，可直接用官方 `fnpack build --directory pkg/fnos --nosign` 打包；补齐官方检查要求的 `wizard/` 目录
  - `manifest` 去掉 `service_port` / `checkport`（本应用只走 Unix Socket、不监听 TCP），`os_min_version` 调整为统一网关要求的 `1.1.3100`
  - 桌面入口改用 `"icon": "images/icon_{0}.png"` 并补齐 `icon_64.png` / `icon_256.png`；入口改为**仅管理员可见**（`allUsers: false` + `control.accessPerm: readonly`）
  - 新增 `wizard/{install,upgrade,uninstall,config}`：卸载向导提供「保留 / 删除配置与密钥」选项（`wizard_keep_data`，默认保留），配合 `uninstall_init` 与新增的 `--purge-data` 命令行
  - 生命周期脚本失败前把可执行错误写入 `TRIM_TEMP_LOGFILE`
- **网关管理员校验**：后端读取 `X-Trim-Userid` / `X-Trim-Isadmin` / `X-Trim-Username`，非管理员的请求只放行状态与登录相关端点，其余管理接口返回 `403 admin_required`
- 新增 `AGENTS.md` / `CLAUDE.md`：记录项目约定、构建验证命令、fnOS 规范要点，以及「生产只出签名包」的构建红线

## [0.5.3] - 2026-12-05

### 修复

- **修复「没设过密码却被要求输入旧密码」**：`api_auth_setup` 原先只判断 state 里是否存在 `password_hash`，于是「设置过密码 → 后又关闭认证 → 忘记密码」的场景会永久锁死，必须跑命令行才能重置。现在只有**密码真正生效**（已设密码 **且** 认证开启）时才校验旧密码与登录态；认证已关闭时直接覆盖旧哈希，日志记「认证已关闭，直接覆盖旧密码（无需旧密码校验）」
- **新增 `--reset-auth` 命令行**：忘记密码时在 NAS 上执行 `python3 .../wg-manager.py --reset-auth`，会清空密码哈希并吊销全部会话（回到「未设密码」状态），无需手改 `state.json`
- **前端登录闸门不再误判**：旧界面用 `has_password` 决定是否显示「当前密码」输入框，若关掉认证但哈希仍在就会要求旧密码；新界面用 `password_set && auth_enabled` 判断，并在闸门与密码弹窗中注明「忘记密码可用 `--reset-auth` 重置」

### 变更

- **WebUI 全量重构**（`pkg/files/web/` 三个文件重写，保持零第三方依赖、无内联脚本、CSP `script-src 'self'` 不变）：
  - 布局：左侧固定导航 + 右侧内容区，五个视图——概览 / 客户端 / 网络设置 / 容器 / 安全与备份；顶部栏显示版本、运行模式、状态胶囊与刷新按钮；≤900px 时侧边栏收为抽屉
  - 登录：由弹窗改为**整页闸门**（仅当 `has_password && !authed` 时出现），支持回车提交、错误内联展示、锁定态说明
  - 客户端：搜索 + 状态筛选、批量创建、重命名、启停、删除、客户端详情（二维码 + 完整配置复制/下载）、空态与筛选空态区分、移动端两行布局
  - 交互：脏表单保护（轮询不再覆盖正在编辑的设置）、Promise 化确认弹窗（危险操作二次确认）、toast 通知、15 秒静默轮询（仅概览/客户端视图、页面可见且无弹窗时）
  - 安全：所有列表渲染经 `esc()` 转义，`data-id` 走十六进制白名单；CSRF token 只从 Cookie 读取（不再写 localStorage）；退出/切换时清空内存中的配置与二维码
  - 视觉：CSS 变量设计系统、暗色模式跟随系统、统一按钮/卡片/表格/表单/开关/胶囊组件样式

## [0.5.2] - 2026-12-05

### 修复

- **修复「升级后仍然白屏」**（0.5.1 未彻底解决）：根因是 0.5.0 把 `protocol_version` 从默认的 HTTP/1.0 改成了 HTTP/1.1 keep-alive。fnOS 统一网关读 Unix Socket 时按「读到 EOF 才算响应结束」处理，连接一直不关闭就永远等不到页面，iframe 于是停在白屏。现恢复为与 0.4.x 一致的 HTTP/1.0，并在 `end_headers()` 里强制 `Connection: close` + `close_connection = True`
- **升级后旧进程不退出**：升级只替换磁盘文件，内存里仍是旧版本代码的进程会继续用旧逻辑服务（0.5.0 的 `DENY` 头就是这样让白屏「升级了也没变化」）。`cmd/main start` 现在用 `/proc/<pid>` 目录 mtime 与 `wg-manager.py` 的 mtime 比较，识别出「进程比代码旧」就 TERM→KILL 后重新拉起；`install_callback` / `upgrade_callback` 结束前也会强制 `stop → start`，双保险确保新代码生效

### 新增

- **`GET /__ping` 免认证诊断端点**：返回 `ok fn-wg-web version=… mode=… pid=… uptime=… auth_enabled=…`。排查白屏时直接访问 `http://<NAS>:5666/app/fn-wg-web/__ping`——能出这行文本说明服务与网关都正常，问题就在浏览器渲染层；打不开则说明服务或网关侧没起来

### 说明

- 0.5.1 的响应头调整（`SAMEORIGIN` / `frame-ancestors 'self'`）与 socket `0666` 兼容策略保持不变；0.5.0 的其余安全加固不受影响

## [0.5.1] - 2026-12-05

### 修复

- **修复升级到 0.5.0 后管理面板白屏**：0.5.0 给所有响应加了 `X-Frame-Options: DENY` 与 CSP `frame-ancestors 'none'`，而 fnOS 桌面是把应用放在**同源 iframe** 中打开的，浏览器据此拒绝渲染被框住的文档，表现为整页纯白。现改为 `X-Frame-Options: SAMEORIGIN` / CSP `frame-ancestors 'self'`，既允许 fnOS 桌面正常内嵌，也不放弃跨站点击劫持防护
- **Socket 权限改为兼容优先**：`app.sock` 默认权限从 `0660` 回调为 `0666`（与 0.4.x 一致），`SO_PEERCRED` 的 uid 校验默认只记录告警，避免 fnOS 网关进程 uid 不可预知时连不上 socket、表现为「统一网关未就绪」或 502 白屏。需要收紧时设置 `WG_SOCKET_MODE=0660` 与 `WG_SOCKET_STRICT=1` 即可按白名单拒绝（`WG_SOCKET_ALLOW_UIDS` 追加）

### 说明

- 0.5.0 的其余安全加固（强制 CSRF、PBKDF2 密码、配置目录白名单、销毁只删 `owned_dirs`、导入严格校验、安全响应头等）保持不变；提权链条已由上述目录白名单与删除范围收窄从根上切断，不再依赖 socket 文件权限兜底

## [0.5.0] - 2026-12-05

本版本针对一次完整代码审计的结果做了安全加固与缺陷修复，**包含若干默认行为变化（见文末「升级须知」）**。

### 安全修复（严重）

- **未设置密码时强制 CSRF 校验**：原 `check_csrf()` 在 `auth["enabled"]` 为 false 时直接返回 `True`，默认部署下任意网页都能用 `Content-Type: text/plain` 的简单请求对 `/app/fn-wg-web/api/*` 发起跨站写操作（建客户端、部署容器、重置服务器）。现在无论是否启用密码，写请求都必须满足「`X-CSRF-Token` 与 `wg_csrf` 双提交 Cookie 一致、或与某个会话的 csrf_token 一致、或 Origin/Referer 与 Host 同源」三者之一；同时后端只接受 `Content-Type: application/json`（否则 415），HTML 表单无法构造该类型，形成纵深防御
- **收窄管理 Socket 的提权面**：`app.sock` 不再固定 `0777`（默认 `0666`，可用 `WG_SOCKET_MODE` 收紧到 `0660`），服务端用 `SO_PEERCRED` 记录并告警连接方 uid，设置 `WG_SOCKET_STRICT=1` 后改为按白名单拒绝（root、自身、Socket 目录属主与 `WG_SOCKET_ALLOW_UIDS`）。真正堵住提权链的是「容器配置目录白名单 + 销毁只删 `owned_dirs`」：此前本机任意用户可直连 socket，再用任意宿主目录挂载拿到 root
- **一键销毁不再按请求路径删目录**：删除范围改为「部署时登记在 `container.owned_dirs` 中的目录」，每个目录必须是绝对路径、位于允许的存储根（`WG_DATA_BASE`、`/vol1`–`/vol5`、`/volume1`–`/volume5`）之下、自身不是符号链接、且包含 `wg_confs/wg0.conf`。原实现只要目录里有该文件就 `rmtree`，`config_dir` 可被导入数据构造为任意路径
- **容器配置目录白名单**：部署时校验 `config_dir` 必须是存储根之下的可写目录（拒绝 `/`、`/etc`、`..`、相对路径与符号链接），不再无条件 `os.makedirs` 任意宿主机路径
- **wg0.conf 配置注入**：客户端名称、公钥、IP 在写入 `[Peer]` 段前统一校验；名称中的换行/控制字符/`#`/`[`/`]` 被剔除，公钥必须是合法 base64（44 字符、解码 32 字节），IP 必须可解析。此前名称含换行即可向 `wg0.conf` 注入 `PostUp` 等任意指令
- **配置导入严格校验**：逐字段校验 `settings`/`server_private_key`/`peers`/`container`，任何一项非法整体拒绝。原实现把导入 JSON 原样合并进 `state.json`，`peers[].id` 可含任意字符（前端拼进 `data-id` 属性 → 存储型 XSS，可窃取导出接口里的全部私钥）

### 安全修复（高）

- **密码哈希升级为 PBKDF2-SHA256**（260000 轮、每密码独立随机盐，格式 `pbkdf2_sha256$iters$salt$hash`）；旧 SHA-256 加盐哈希在用户下次成功登录时自动升级，`/api/status` 会提示「密码仍使用旧版弱哈希」。密码最小长度由 4 位提高到 8 位
- **修改密码后吊销其他会话**：`/api/auth/setup` 成功后清空全部旧会话，只签发当前这一个
- **登录限速不再误伤全局**：限速键由「`client_address[0]`（Unix Socket 下为空，所有人为同一键）」改为 `SO_PEERCRED` 的 uid（TCP 模式退化为源 IP），并加入过期清理与 512 条上限。此前任何匿名者试错 5 次即可把管理员锁死 5 分钟
- **会话 Cookie 补齐属性**：`Path=/; HttpOnly; SameSite=Strict; Max-Age=30 天`，设置 `WG_COOKIE_SECURE=1` 时追加 `Secure`（HTTPS 反向代理场景）
- **统一安全响应头**：所有响应带 `Content-Security-Policy`（默认 `script-src 'self'`；登录页用一次性 nonce 放行内联样式/脚本）、`X-Frame-Options: SAMEORIGIN`、`X-Content-Type-Options: nosniff`、`Referrer-Policy`、`Cross-Origin-Opener-Policy`、`Cross-Origin-Resource-Policy`，密钥相关响应 `Cache-Control: no-store`（`SAMEORIGIN` 而非 `DENY`：fnOS 桌面是把应用放在同源 iframe 里打开的，`DENY` 会让面板白屏，见 0.5.1）
- **登录页移除内联事件处理器**：`onclick="doSubmit()"` 改为 `addEventListener`，配合 nonce CSP 不再需要 `'unsafe-inline'`
- **前端存储型 XSS**：客户端卡片渲染时 `data-id` 先经白名单过滤（仅保留十六进制字符），其余插值统一 `esc()`；非法 id 在导入时会被重新生成
- **CSRF 比较不再因非 ASCII 崩溃**：`hmac.compare_digest` 前统一转 `str`，任意 Unicode 输入不会抛 `TypeError`（500）

### 修复（其他）

- **并发丢配置**：所有写接口（初始化、设置、部署/销毁/重置、客户端增删改/批量/开关、导入、应用）改为在 `STATE_LOCK`（`RLock`）内「读-改-写」，`save_state` 以临时文件 + `fsync` + `os.replace` 原子替换并保持 `state.json` 0600；`/api/auth/check` 的 `last_used` 更新改为锁内重新读取，不再用旧快照覆盖并发写入
- **参数校验**：端口/MTU/心跳改为显式 `int()` 校验并返回 400 而非 500；`nat` 用严格的布尔解析（`"false"`/`"0"` 以前会被当成 True）；内网网段限定 IPv4 `/8`–`/30`；DNS 逐个校验 IP（可含换行注入）、最多 4 个、统一 `", "` 分隔；公网地址支持域名/IPv4/`[IPv6]` 并拒绝空白与特殊字符
- **网段变更后重新分配客户端 IP**（服务器地址保留给 `.1`，客户端从 `.2` 起连续分配），地址不足时明确报错而不写入冲突配置
- **容器热加载**：增删/启停客户端改用 `wg syncconf`（容器内 `wg-quick strip` + `syncconf`）热加载，只有端口/网段/MTU/DNS/NAT/心跳这类接口级参数变化才重启容器。原实现每次改动都 `docker restart`，断开所有在线客户端并阻塞约 3 秒
- **密钥校验**：`is_valid_key()` 现在真的校验 base64 与 32 字节长度（原实现只看长度 44 且不以 `MOCK` 开头）；演示模式（无 wg/docker）仍接受 `MOCK` 前缀伪密钥
- **错误响应契约**：统一返回 `{"ok": false, "error": "...", "code": "..."}`，401 区分 `unauthenticated` / `bad_password`，403 为 `csrf`，415 `unsupported_media_type`，429 `rate_limited`；前端据此区分「未登录」与「密码错误」，不再把所有 401/403 都当成会话过期
- **请求体防护**：超过 10 MB 返回 413；提前返回错误时丢弃未读请求体，避免残留字节被解析成下一个请求（HTTP/1.1 keep-alive 下的请求走私式串扰）
- **`protocol_version = "HTTP/1.1"`**：支持 keep-alive，204 响应补齐 `Content-Length: 0`
- **启动更稳**：发现已有进程在监听 socket 时报错退出，不再先删 socket 导致网关 502；`/api/config/export` 导出前清除会话令牌的行为保留

### 变更

- 版本号 0.4.2 → **0.5.0**（`pkg/fnos/manifest`、`wg-manager.py`、`build-tools/build_fpk.py`、`build.ps1`、README 安装包名同步）
- `/api/status` 新增 `security` 字段（`auth_enabled`、`password_set`、`warnings`），前端在未设密码或使用旧哈希时显示顶部安全提示条
- 构建脚本 `build-tools/build_fpk.py`：改为原子构建（临时目录 → 校验 → 整体替换 `dist/`）、写入包内 manifest 的 md5、显式设置文件权限（目录与可执行脚本 0755，其余 0644）、构建后自检必需文件与版本一致性；`build.ps1` 检查每步退出码，Pillow 缺失不再静默产出无图标安装包
- `pkg/fnos/cmd/main`、`install_callback`、`upgrade_callback`、`uninstall_callback` 加固：启动锁 + 精确 kill（pidfile/`pgrep -f` 精确匹配）、迁移按 sha256 比对且原子写入、卸载只把旧数据目录改名为 `legacy-backup-<时间戳>` 而不再 `rm -rf`
- 前端：请求统一超时（默认 20 秒，部署/销毁/重置等长操作 180 秒）、私钥在登出/关闭详情/页面隐藏时清除、设置表单在用户编辑中不再被轮询覆盖、导出前二次确认、批量创建显示逐条失败原因、登录框在未认证时不可关闭、复制按钮带降级提示

### 升级须知（行为变化）

1. **Socket 权限**：默认 `0666`（与 0.4.x 相同，保证网关能连），只记录/告警连接方 uid；要收紧请设 `WG_SOCKET_MODE=0660` + `WG_SOCKET_STRICT=1`，白名单可用 `WG_SOCKET_ALLOW_UIDS=<uid>` 追加
2. **CSRF 强制**：所有写请求必须携带 `X-CSRF-Token`（浏览器打开面板会自动获得 `wg_csrf` Cookie）；纯脚本调用 API 需先 `GET /` 取 Cookie 再带同名头
3. **密码至少 8 位**：已有 4–7 位密码不会被强制重置，但下一次改密需满足新规则；使用旧 SHA-256 哈希的账号在下次登录时自动升级
4. **销毁范围**：只删除本应用部署时登记的 `owned_dirs`；历史版本部署的目录若未登记，请在文件管理器中手动删除
5. **配置文件权限**：`state.json` 与临时文件固定 `0600`，数据目录固定 `0700`

## [0.4.2] - 2026-11-22

### 修复

- **修复「未设置密码，却提示会话已过期、要求重新登录并输入密码」**：
  - 根因 1：`check_auth()` 在 `password_hash` 为空时返回 `False`，`/api/auth/status` 又谎报 `auth_enabled: true`，导致从未设置过密码的用户一打开面板就被拦到自包含登录页（「设置密码并登录」），所有 API 返回 401；前端 401/403 分支一律弹出登录框，403 还会提示「会话已过期，请重新登录」——用户从未设置密码，却被要求输入密码
  - 根因 2：`check_csrf()` 只按 `Host` 与 `Origin/Referer` 比较同源，fnOS 统一网关转发时会改写 `Host`，导致所有写操作（含「设置密码」）返回 403，前端又把它翻译成「会话已过期，请重新登录」
  - 现在密码认证真正成为可选功能：未设置密码或用户主动关闭认证时，面板直接可用，API 正常返回 200，不再出现登录框与「会话已过期」提示
  - `/api/auth/status` 在未设置密码时返回 `auth_enabled: false`、`authed: true`、`need_setup: true`（`need_setup` 仅作「建议设置密码」的提示，绝不强制跳转）
  - 前端 `api()`：仅当认证确实启用时才把 401/403 当作需要重新登录，其余情况展示服务端错误原文
  - 「设置密码」按钮改为在未启用认证时直接可用，不再需要先登录

- **修复设置密码/登录报「CSRF 校验失败」（Issue #4）**：
  - 新增 `wg_csrf` 双提交 Cookie（非 HttpOnly、`SameSite=Lax`，服务端在客户端缺失时下发），前端读取后放入 `X-CSRF-Token` 头；跨站攻击者既读不到也无法伪造该 Cookie，安全性不降级
  - `check_csrf()` 改为按「会话 csrf_token → 双提交 Cookie → Origin/Referer 同源（含 `X-Forwarded-Host` 与忽略端口的兜底）」多级校验，兼容 fnOS 统一网关改写 `Host`/端口
  - 未启用密码认证时直接跳过 CSRF 校验：此时没有登录态可被 CSRF 借用，面板本就对该网络开放，避免网关场景下写操作被误判 403
  - 自包含登录页同步携带 `X-CSRF-Token`，403 时提示「CSRF 校验失败，请刷新页面后重试」而不是笼统的网络错误

### 变更

- 版本号 0.4.1 → 0.4.2（`manifest`、`wg-manager.py`、`build_fpk.py`、README 徽章与安装包名同步）

## [0.4.1] - 2026-08-29

### 修复

- **修复升级后启动崩溃（「统一网关未就绪」）**：
  - 根因：部分 fnOS 版本在 `manifest` 缺失 `service_port` 时，会向 `TRIM_SERVICE_PORT` 环境变量注入非法文本（如一段 traceback），`wg-manager.py` 解析 `--port` 默认值时 `int()` 抛 `ValueError`，进程启动即退出、Socket 未创建，`cmd/main` 等待超时报「统一网关 Socket 未就绪」
  - `manifest` 恢复 `service_port = 51821` + `checkport = false`：按官方文档「不监听固定端口可设置 checkport=false」的方式，仅作声明保留、不检查/不占用端口，避免 fnOS 注入非法值
  - `wg-manager.py` 新增 `_env_int()`：`--port` 默认值安全解析，`TRIM_SERVICE_PORT` 非法时回退 51821，启动不再受环境变量污染影响
  - 统一网关接入方式不变：界面仍经 `/app/fn-wg-web` 访问，不开放独立 TCP 端口

## [0.4.0] - 2026-08-29

### 变更

- **改用 fnOS 统一网关代替独立 TCP 端口（开放 API / 网关接入）**：
  - 应用不再监听 TCP `51821`，Web 管理界面经 fnOS 系统域名统一网关路径 `/app/fn-wg-web` 访问：由 fnOS 校验 NAS 登录态后转发请求，无需在路由器/防火墙开放管理端口
  - `manifest` 移除 `service_port` / `checkport`（不再有固定 TCP 端口，符合官方「不监听固定端口可省略 service_port」规范）
  - `ui/config` 注册统一网关入口：`gatewayPrefix=/app/fn-wg-web`、`gatewaySocket=app.sock`（`protocol`/`port` 不再参与路由）
  - `cmd/main` 启动改为 `wg-manager.py --socket ${TRIM_APPDEST}/app.sock`，等待 Socket 就绪后退出；stop 清理 Socket 文件
  - `wg-manager.py` 新增 `UnixThreadingHTTPServer`（`ThreadingMixIn + UnixStreamServer`），路由支持剥离网关前缀（`/app/fn-wg-web` 裸路径 302 到带尾斜杠）；`--port` 仅保留给本地开发/联调
  - 前端 `index.html` / `app.js` 全部改为相对路径（`api/...`、`style.css` 等），使资源与 API 在网关挂载点 `/app/fn-wg-web/` 下正确解析
  - `ui/index.cgi` 由端口检测页改为跳转到统一网关路径
  - 访问方式由 `http://NAS_IP:51821` 变为 fnOS 系统域名下 `/app/fn-wg-web`（需已登录 fnOS，可结合应用内密码认证做二次校验）

## [0.3.10] - 2026-08-29

### 变更

- **按 fnOS 官方手册优化 Web 管理端口 51821**：
  - `manifest` 开启 `checkport = true`（官方默认值）：应用中心在启动应用前检查 `service_port` 是否被占用，与 wg-easy 等同样占用 51821 的服务冲突时会明确报错，不再静默失败
  - `wg-manager.py` 启动前自检 Web 端口占用：端口被占时给出可操作的错误提示（提示 wg-easy 默认占用 51821、释放端口后重启应用），绑定失败日志同步补充冲突提示
  - `ui/index.cgi` 回退端口由硬编码 `51821` 改为读取官方环境变量 `TRIM_SERVICE_PORT`（`manifest.service_port` 声明，缺失/非法时回退 51821），与 `manifest` / `ui/config` / `cmd/main` 保持一致
  - `cmd/main` 本已按官方规范使用 `TRIM_SERVICE_PORT`，无需改动

## [0.3.9] - 2026-08-14

### 变更

- **无损升级后清理旧文件（四层同步升级安全删除流程）**：将 0.3.8 的「仅复制保留原件」策略升级为【复制→校验→删除原件】三步安全流程，在 4 个入口同构执行：
  - 校验条件：src/dst 都存在、dst **非空**、**字节数完全相等**，三者同时满足才删除源；任一不满足则保留原件并日志告警
  - 只删**单个具体文件**，绝不使用任何 `rm -rf` 或递归删除目录命令
  - 目录清理仅使用非递归 `rmdir`/`os.rmdir`，只移除**完全空**的目录壳
  - `LEGACY_DIR (/usr/fn-wg-web)` 自底向上尝试 `rmdir` 清空壳目录，任何非空目录都会自然保留
- **覆盖的四类旧数据**（与 0.3.8 相同，但全部升级为迁完清理）：
  1. `state.json`：`/usr/fn-wg-web/state.json` → `$TRIM_PKGVAR/state.json`（持久卷已有时按尺寸校验删旧副本）
  2. 日志：`/var/log/fn-wg-web.log*`（含 `.1`/`.2` 轮转历史）→ `$DATA_DIR/`
  3. 静态配置：`/usr/fn-wg-web/etc/**/*` → `$TRIM_PKGETC/**/*`（文件迁完清空 ETC 空目录壳）
  4. 散落配置备份：`/usr/fn-wg-web/*.{json,conf}` → `$DATA_DIR/legacy-backup/`（state.json 已迁过主路径则跳过）

## [0.3.8] - 2026-08-14

### 变更

- **无损升级迁移四层兜底增强**：迁移逻辑在 4 个独立入口同构、幂等、目标不存在才迁、原件保留不删，确保跨版本升级绝对无损：
  - ① `cmd/install_callback`（安装/覆盖安装阶段）
  - ② `cmd/upgrade_callback`（升级阶段）
  - ③ `cmd/main start`（服务启动前，shell 侧）
  - ④ `wg-manager.py` `_migrate_legacy_data_on_startup()`（Python 进程内最后一层兜底）
- **迁移覆盖 4 类旧数据**：
  1. `state.json`：`/usr/fn-wg-web/state.json` → `$TRIM_PKGVAR/state.json`（主配置）
  2. 旧日志：`/var/log/fn-wg-web.log*`（含轮转历史） → `$DATA_DIR/`（与新日志共存于官方持久卷）
  3. 静态配置：`/usr/fn-wg-web/etc/**/*` → `$TRIM_PKGETC`（递归、保持相对路径）
  4. 散落配置备份：`/usr/fn-wg-web/*.{json,conf}` → `$DATA_DIR/legacy-backup/`（无损兜底，state.json 迁过主路径后不再重复备份）
- 所有迁移均为「复制 + 目标不存在才覆盖」策略，`/usr/fn-wg-web` 旧目录下的原件完整保留，便于用户随时手动回滚/核对。

## [0.3.7] - 2026-08-14

### 变更

- **完整对齐 fnOS 官方规范（查缺补漏）**：
  - 补齐对 `TRIM_PKGETC`（静态配置目录）的感知，目录解析优先级：`WG_ETC_BASE` → `TRIM_PKGETC` → `DATA_DIR/etc`（回退），并在启动时自动 `mkdir -p`
  - 补齐 `TRIM_APPNAME` / `TRIM_APPVER`（manifest 信息）在启动日志中的展示
  - 补齐 `TRIM_TEMP_LOGFILE` 输出：`cmd/main` 未知命令错误写入官方临时日志
  - 运行日志从硬编码 `/var/log/fn-wg-web.log` 改为优先写入 `$TRIM_PKGVAR/fn-wg-web.log`（持久卷内），与应用数据共存；升级时自动迁移旧日志
  - `cmd/main` 显式通过环境变量 `WG_WEB_BASE/WG_ETC_BASE/WG_DATA_BASE/WG_LOG_FILE` 传递目录决策，避免 Python 端对 `TRIM_*` 的回退依赖在边界场景错位
  - `manifest` 新增 `disable_authorization_path = true`：本应用不使用 fnOS 系统目录授权机制（用户直接在 Web UI 填写路径），隐藏无用「授权目录」设置项
  - `manifest` 新增 `changelog` 字段，在应用中心更新页面展示更新摘要
  - `uninstall_callback` 日志清理同时覆盖持久卷新位置与历史 `/var/log` 位置，`state.json` 保留便于用户重装复用

## [0.3.6] - 2026-08-14

### 变更

- **存储结构对齐 fnOS 官方 resource 规范**（[官方文档](https://developer.fnnas.com/docs/core-concepts/resource/)）：
  - 程序文件直接从官方安装目标 `TRIM_APPDEST` 运行，不再每次启动复制到自建 `/usr/fn-wg-web`（去除冗余拷贝）
  - 持久数据改用官方持久卷环境变量 `TRIM_PKGVAR`，不再硬编码 `/var/apps/fn-wg-web/var`
  - `wg-manager.py` 的 `BASE_DIR`/`DATA_DIR` 解析优先级调整为：显式覆盖（`WG_WEB_BASE`/`WG_DATA_BASE`）→ 官方变量（`TRIM_APPDEST`/`TRIM_PKGVAR`）→ 旧路径/本地开发回退
  - 生命周期脚本（main/install/upgrade/uninstall）统一改用官方环境变量，旧版本 `/usr/fn-wg-web` 数据在安装/升级时一次性迁移到官方持久卷
  - 卸载时程序文件交由官方流程清理，仅清理历史遗留运行目录与日志

## [0.3.3] - 2026-08-11

### 修复

- **批量创建客户端忽略「分流」路由**：`/api/peers/batch` 未解析 `route_mode`/`route_cidr`，`batch_create_peers` 也未透传 `route`，导致批量生成的客户端固定为「全量代理」，UI 选择「分流」无效；现在批量创建与单创建同样按用户选择写入 `AllowedIPs`
- **批量创建逐个重启容器 → 一次性应用**：原实现每生成一个客户端即 `apply_config` 触发 `docker restart wireguard`，50 个客户端会重启 50 次导致已连客户端全部瞬断；重构为内存统一分配密钥/IP，仅在最后一次性写入 `wg0.conf` 并重启容器
- **配置导入未报告应用失败**：`/api/config/import` 即便 `apply_config` 失败仍返回「配置已导入并应用」；现区分为成功（已应用到运行时）与失败（已导入但需要手动「应用到运行时」重试），前端可据此给出准确提示
- **部署容错**：`deploy_container` 中宿主配置目录创建失败时直接抛错；现容忍 `os.makedirs` 失败（docker 挂载会自动创建目标目录），配合后续 docker run 落地主机路径
- **`INTERNAL_SUBNET` 缺前缀长度**：传给 `linuxserver/wireguard` 镜像的环境变量为 `10.13.13.0`（缺 `/24`），与镜像模板预期不符；现传入完整 CIDR（如 `10.13.13.0/24`）

## [0.3.2] - 2026-08-08

### 修复

- 修复首次使用时登录页无法显示：`/api/auth/status` 在未设置密码时返回 `auth_enabled: true`，登录页 JS 优先检查 `need_setup` 再检查 `auth_enabled`，避免无限刷新导致白屏

## [0.3.1] - 2026-08-08

### 变更

- 内网访问强制认证：启用密码认证后，所有网络访问（含内网）均需先登录，未认证时仅返回自包含登录页，不再暴露完整管理界面（HTML/CSS/JS）和任何 API
- 新增独立登录页：未认证时由后端动态生成自包含登录页面（内联 CSS/JS），支持首次设置密码与登录两种模式，登录成功后自动加载完整应用

## [0.3.0] - 2026-08-08

### 新增

- 密码认证：支持设置管理密码，启用后访问管理面板需登录（SHA-256 加盐哈希 + Cookie 会话令牌），可随时修改密码或关闭认证
- 客户端重命名：支持在线重命名客户端，无需删除重建，不涉及密钥/IP 变更
- 客户端启用/停用：支持一键停用客户端（从 wg0.conf 移除并重启容器生效），停用后配置保留可随时重新启用
- MTU 配置：服务器配置与部署向导中可自定义 MTU 值（576-9000，默认 1280），客户端配置同步生效
- 配置导入/导出：支持一键导出完整配置（state.json）为 JSON 文件，支持从 JSON 文件导入恢复或迁移配置（保留当前密码认证设置）
- 客户端搜索：客户端列表新增搜索框，支持按名称或 IP 实时过滤

### 变更

- 客户端卡片新增重命名、停用/启用操作按钮
- 安全与备份区块整合密码认证与配置备份功能
- 启动流程优先检查认证状态，未登录时自动弹出登录窗口
- 周期刷新增加登录状态检查，未登录时暂停自动刷新

## [0.2.9] - 2026-08-03

### 变更

- 卸载应用不再删除 docker 容器与数据：卸载（应用中心删除）只停止管理服务、清理应用自身运行目录，wireguard 容器、配置映射目录、客户端数据全部保留，VPN 服务不受影响
- 新增应用内「卸载并删除全部数据」按钮（服务器配置区底部、重置按钮下方）：用户双重确认后一键移除容器、删除配置映射目录（含所有客户端密钥与配置）、清空应用配置

## [0.2.8] - 2026-08-03

### 修复

- 修复打开界面报 `{"ok": false, "error": "static missing: index.html"}`：程序文件目录与数据目录彻底分离，web 资源从 `/usr/fn-wg-web` 读取，配置写入官方持久卷 `/var/apps/fn-wg-web/var`

## [0.2.7] - 2026-08-03

### 变更

- 按 fnOS 官方 fpk 标准重构升级/卸载语义：
  - 数据目录迁移到官方持久卷（`/var/apps/fn-wg-web/var`），升级/卸载均自动保留，首次启动自动迁移旧配置
  - 升级只刷新程序文件，不删容器、不删映射目录、不删配置；按容器实况保持「已部署」
  - 卸载时完整清理容器与映射数据

## [0.2.6] - 2026-08-03

### 修复

- 修复升级/更新会删除 docker 容器与映射目录、导致需要重新部署：卸载脚本不再删除容器与映射目录；升级/重装后按容器实况设置状态，无需重新部署

## [0.2.5] - 2026-08-03

### 修复

- 彻底修复点击图标提示 `{"ok": false, "error": "not found"}`：管理服务对任意未知路径统一回退到管理首页；图标入口使用 fnOS 官方 `http://${host}:51821/` 模板

## [0.2.4] - 2026-08-03

### 修复

- 修复升级/覆盖安装后配置被清空：`upgrade_init`/`install_init` 升级前先备份配置到持久目录，`install_callback`/`upgrade_callback` 安装后自动恢复；重新部署容器时沿用已保存的服务器密钥

## [0.2.3] - 2026-08-03

### 修复

- 修复点击桌面图标提示 `{"ok": false, "error": "not found"}` 无法进入界面：图标 url 改为直接打开管理端口根路径，并让 `/index.cgi` 兼容返回管理首页

## [0.2.2] - 2026-08-03

### 修复

- 修复握手状态一直显示"从未"、无流量统计：修正 `wg show wg0 dump` 的 peer 行字段解析（第一个字段即公钥，无 `peer` 前缀标记）
- 修复桌面图标未生成：`ui/` 目录冗余打进 `app.tgz`，确保安装后 `target/ui` 一定存在

## [0.2.1] - 2026-08-03

### 修复

- 修复密钥被写坏的问题（0.2.1）：
  - `wg genkey` 失败时直接报错，绝不写入伪密钥
  - 重置服务器不再停止容器，而是重新生成真实密钥并立即恢复运行
  - 启动/接管容器时自动检测并修复被写坏的密钥
  - 写入配置前校验密钥格式，非法密钥直接拒绝
  - 修复并发请求导致的状态文件写入冲突（加锁）
