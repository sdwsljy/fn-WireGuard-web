# AGENTS.md — fn-wg-web 开发与维护约定

本文件面向所有在本仓库工作的编码代理/维护者。改代码前先读这里，尤其是「fnOS 应用规范」与「已知偏差」两节。

## 1. 项目定位

`fn-wg-web` 是飞牛 fnOS（fnOS）的第三方应用包（`.fpk`）：把 WireGuard 服务端跑在
`linuxserver/wireguard` Docker 容器里，用一个纯 Python 标准库的常驻进程
（`pkg/files/wg-manager.py`）提供管理界面，通过 **fnOS 统一网关**（Unix Socket `app.sock`）
对外提供 Web UI。**没有第三方 Python 依赖，也没有前端构建链**。

## 2. 目录结构

```
fn-WireGuard-web-main/
├── pkg/
│   ├── files/                 # 安装到 target（TRIM_APPDEST）的运行文件
│   │   ├── wg-manager.py      # 全部后端逻辑（HTTP 路由 / 认证 / wg0.conf / docker）
│   │   └── web/               # 前端静态资源（index.html / style.css / app.js / qrcode.min.js）
│   └── fnos/                  # 安装到 /var/apps/fn-wg-web/ 的应用骨架（按 fnOS 规范布局）
│       ├── manifest           # 应用元数据（无扩展名，ini 风格 key = value）
│       ├── ICON.PNG           # 64×64 包图标
│       ├── ICON_256.PNG       # 256×256 包图标
│       ├── app/ui/            # 应用入口：config（桌面图标/网关声明）+ images/icon_{64,256}.png
│       ├── app/docker/        # docker-compose.yaml（docker-project 声明的容器编排）
│       ├── cmd/               # 生命周期脚本（main / install_* / upgrade_* / uninstall_* / config_*）
│       ├── config/            # privilege（运行身份）+ resource（声明的系统资源）
│       └── wizard/            # 安装/升级/卸载/配置 向导（JSON 数组）
├── build-tools/build_signed.py # 生产打包器：装配 app/ → fnpack 签名 → dist/fn-wg-web_<ver>_all.fpk
├── build-tools/build_fpk.py   # 仅本地调试用的未签名打包器（禁止交付）
├── build.sh / build.ps1       # 生成图标 + 调用签名打包器
└── dist/                      # 产物（.fpk）
```

要点：**源码里入口配置在 `pkg/fnos/app/ui/`，打包后落到 fpk 根目录的 `ui/`**（`app/` 只是 fnpack
约定下的源码前缀）。应用运行时文件（`wg-manager.py` + `web/`）打进 `app.tgz`，安装到 `target/`。

## 3. 构建与验证

主机可能没有系统 Python/Node，使用 DSH 捆绑工具链：

```powershell
$py  = "C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
$node= "C:\Users\Administrator\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe"

& $py -m py_compile pkg\files\wg-manager.py     # 后端语法
& $node --check pkg\files\web\app.js            # 前端语法
& $py build-tools\build_signed.py              # 生产出包（必须签名）-> dist/fn-wg-web_<ver>_all.fpk
```

**生产红线：对外交付/上架的 fpk 必须签名。** `build_signed.py` 用官方 `fnpack` + 开发者证书
（`RSA-SHA256` + `META-INF/checksums.json`）打包并自检，缺证书直接失败；证书查找顺序
`--key/--cert` → `FNPACK_KEY/FNPACK_CERT` → `../证书/developer.{key,crt}` → `~/Desktop/证书/`，
fnpack 查找顺序 `FNPACK_BIN` → `../_tools/fnpack.exe` → `PATH`。
`build-tools/build_fpk.py` 产出的是**未签名**包，只用于本地调试，不得交付、不得上架。
`build.ps1` / `build.sh` 已默认调用签名构建。

Shell 脚本没有 bash 时可用 busybox 检查：`busybox sh -n pkg/fnos/cmd/*`。
回归测试脚本（工作区根目录，不随包分发）：`_selftest_backend.py`（mock 后端单测）、
`_selftest_http.py`（HTTP 端到端）、`_ui_smoke.js`（DOM 桩渲染冒烟）、`_verify_fpk.py`（包结构核验）。

**版本号要同时改 5 处**：`pkg/fnos/manifest` 的 `version`、`pkg/files/wg-manager.py` 的 `VERSION`、
`build-tools/build_fpk.py` 的 `APP_VERSION`、`README.md` 徽章与包名、`CHANGELOG.md` 顶部条目。
打包器会断言 manifest 与 `APP_VERSION` 一致，不一致直接失败。

## 4. 编码约定

- **UTF-8 无 BOM + LF**（`.gitattributes` 对无扩展名文件也声明了 `text eol=lf`）。
  Windows PowerShell 5.1 对无 BOM 的 UTF-8 中文会按 CP936 解码，写脚本时注意别用 PS 5.1 编辑含中文的 `.ps1`。
- 后端只用标准库；前端不引入第三方库、**不用内联 `<script>`/`onclick`**（CSP 为
  `script-src 'self'`，登录页用 nonce 单独放行）。
- `Handler.protocol_version = "HTTP/1.0"` 且响应强制 `Connection: close`：**不要改回 HTTP/1.1**。
  fnOS 网关读 Unix Socket 是按「读到 EOF 才认为响应结束」，keep-alive 会让页面永远加载不出来（白屏）。
- 所有状态变更接口：`@state_locked` 装饰器 + `check_csrf()` + `_require_admin` 语义；错误统一走
  `self._err(http_code, msg, code)`，`code` 供前端区分 `unauthenticated` / `bad_password` / `csrf` 等。
- 涉及宿主机路径的接口必须经 `validate_config_dir()`（真实路径必须严格位于 `/vol1`–`/vol5`、
  `/volume1`–`/volume5` 或数据目录之下）；删除目录只允许 `remove_owned_dir()`（拒绝符号链接、
  必须含 `wg_confs/wg0.conf`）。**不要用 `str.startswith("/vol")` 这类前缀判断**。
- 客户端名会写进 `wg0.conf` 注释，必须过 `validate_peer_name()`；密钥必须过 `is_valid_key()`。

## 5. fnOS 应用规范（必须遵守）

以下提炼自 <https://developer.fnnas.com/docs/>（2026-12 版本），改包结构/脚本前逐条对照：

1. 安装后布局由系统创建：`/var/apps/{appname}/{cmd,config,manifest,ICON.PNG,ICON_256.PNG,target,etc,var,tmp,home,meta,shares,wizard}`；
   `target -> /vol{n}/@appcenter/{appname}`，`var -> @appdata`。**用 `TRIM_APPDEST`/`TRIM_PKGETC`/`TRIM_PKGVAR` 定位，禁止硬编码路径**。
2. `cmd/main` 的 `status`：运行 `exit 0`、未运行 `exit 3`、失败 `exit 1`；其它子命令未知时 `exit 1`。
3. 生命周期脚本失败前把**简短可执行**的错误写入 `TRIM_TEMP_LOGFILE`（本仓库统一用 `_fail()`）。
4. 生命周期脚本应可重复执行；升级前后系统可能自行停/启应用。
5. `manifest` 必需字段：`appname`、`version`、`display_name`、`desc`、`source=thirdparty`、
   `platform`、`maintainer(_url)`、`distributor(_url)`、`os_min_version`、`ctl_stop`、`install_type`、
   `desktop_uidir`、`desktop_applaunchname`（必须等于入口 ID）、`changelog`。
6. `platform=all` 只在**不含架构相关二进制**时使用；Docker 应用还需镜像支持 amd64 + arm64。
7. `config/privilege` 最简形式 `{"defaults":{"run-as":"package"}}`；默认应使用 package，
   root 仅用于生命周期里的特权准备，**长期对外服务的进程不应以 root 运行**（否则不能上架）。
8. 统一网关：入口写 `gatewayPrefix`（`/app/{appname}`，避免点号）+ `gatewaySocket`（**只写文件名**，落在
   `target` 下）；`protocol`/`port` 会被忽略。网关校验登录态后转发并附带
   `X-Trim-Userid`、`X-Trim-Isadmin`、`X-Trim-Username`；**业务鉴权仍须应用自己做**，管理接口要校验管理员。
9. 网关 Socket 必须在 `target/` 下且只写文件名；`/app/{appname}` 与 `/app/{appname}/xxx` 都要能路由。
10. `service_port` 只在真的监听固定端口时声明；不监听端口可以省略（本应用已省略）。声明的端口会被
    启动前检查，与实际不符会出现「装上了但打不开」。
11. `checkport` 默认 `true`；`os_min_version` 要按实际能力写：统一网关要求 `>= 1.1.3100`，
    多端口/向导端口/`TRIM_SYS_TIMEZONE` 要求 `>= 1.2.1200`。
12. 入口图标推荐 `"icon": "images/icon_{0}.png"`，并在 `app/ui/images/` 同时放 `icon_64.png` 与
    `icon_256.png`；包根 `ICON.PNG`(64×64)/`ICON_256.PNG`(256×256) 不得缺失，≤1024 KB。
13. 仅管理员可见的入口：**同时**设 `"allUsers": false` 与 `"control": {"accessPerm": "readonly"}`。
14. `wizard/{install,upgrade,uninstall,config}` 都是 JSON 数组（`stepTitle` + `items`）；字段名即环境变量名，
    自定义字段用 `wizard_` 前缀，**不要用 `TRIM_` 前缀**；`wizard/uninstall` 适合收集「是否保留数据」。
15. `fnpack build` 的打包检查要求：`manifest`、`config/privilege`、`config/resource`（合法 JSON）、
    `ICON.PNG`、`ICON_256.PNG`、`app/`、`cmd/`、`wizard/` 均存在；声明 `desktop_uidir` 时 `app/{desktop_uidir}/` 必须存在。
    本仓库的 `pkg/fnos/` 已按此对齐；生产构建走 `build-tools/build_signed.py`（把运行文件装配进 `app/` 后签名打包），
    `fnpack build --directory pkg/fnos --nosign` 只能用来快速验证结构，产物不得交付。
16. 上架必须用开发者证书签名，`--nosign` 包仅用于本地调试；私钥不得进仓库/安装包。
17. **Docker 应用（0.6.6 起）**：按官方模板在 `app/docker/docker-compose.yaml` 提供编排，
    并在 `config/resource` 里写 `{"docker-project":{"projects":[{"name":"fn-wg-web","path":"docker"}]}}`
    （`path` 相对 `app/`）。容器启停由 fnOS 按 compose 托管，**应用不自己维护 compose 生命周期**：
    安装/升级回调先跑 `wg-manager.py --write-compose-env` 生成 `docker/.env`（端口/网段/Endpoint/DNS/配置目录），
    再让系统拉起容器；`deploy_container()` 用 `compose up -d --remove-orphans` 按当前参数重建，
    compose 不可用时退回 `docker run`。compose 里的 `container_name` 必须与后端 `CONTAINER_NAME` 一致。

## 6. 已知偏差与待办

- **运行身份已从 root 迁移到 package（0.6.0）**：`config/privilege` =
  `{"defaults":{"run-as":"package"},"join-groups":["docker"]}`；`cmd/main` 以 root 做属主修复后
  用 `runuser -u "$TRIM_USERNAME"` 降权启动；`install_callback`/`upgrade_callback` 会把 `var/`
  与 `target/` 交给应用用户。注意：容器模式依赖 `docker` 组，Native 模式需 root（仅调试）。
  默认容器映射目录改为 `$TRIM_PKGVAR/wireguard`（普通用户对 `/vol1` 无写权限）。
- `manifest` 的 `checksum` 字段官方文档未记载，但 **fnpack 打包时自己会写入**（`app.tgz` 的 md5，安装器据此校验）；
  仓库侧留空即可，完整性最终由 `META-INF/checksums.json` + 签名保证。
- **Socket 对端 uid 默认「告警放行」**（`SOCKET_DEFAULT_MODE=0o666`）：网关进程 uid 在 fnOS 上不可预知，默认 strict 会导致装了打不开。
  安全要求高的部署可设 `WG_SOCKET_STRICT=1`；注意此时本机其它进程伪造 `X-Trim-Isadmin` 的路径才被真正切断。
- 核对脚本：`../_audit_fnos_compliance.py`（逐条对照官方手册，FAIL 时退出码 1），改动包结构后应先跑它。
- **容器由 fnOS 托管（0.6.6）**：`docker-project` 声明后，fnOS 在应用启动时会执行 compose，
  因此「移除容器」只是立即停止并删除，**下次启动应用会按 `docker/.env` 重建**；
  真正的停机请用应用中心的「停止」。改动端口/网段后让 compose 重建即可生效。
- 入口 ID 为 `fn-wg-web.Application`（上游历史命名，前缀符合规范）；改名会改变桌面图标链接，暂不调整。
- **旧容器会挡住 compose（0.6.7 修复）**：≤ 0.6.5 用 `docker run` 创建的 `wireguard` 容器占着
  容器名和 `51820/udp`，会让 fnOS 报「初始化 docker-project 失败」。`cmd/install_init` 与
  `cmd/upgrade_init`（在容器初始化之前运行）会先删掉它；改动这两个脚本时不要去掉这段清理。
  排障入口：`wg-manager.py --compose-check`（逐项检查 docker/compose/编排文件/.env 并做
  `docker compose config`）、`--compose-up`（按当前设置手动拉起容器）。
- `platform=all` 依赖 `linuxserver/wireguard` 同时提供 amd64/arm64 镜像；改动镜像 tag 时需双架构验证。

## 7. 交付物

- `dist/fn-wg-web_<ver>_all.fpk`：**已签名**安装包（手动安装：应用中心 → 手动安装 → 选择 fpk；上架也用这个）。
  未签名的 `fn-wg-web_<ver>_all_unsigned.fpk` 若存在，仅代表调试产物，**不得交付**。
- `CHANGELOG.md`：每个版本的用户可见变更（面向用户措辞，简洁）
- 大改动后在 PR/提交说明里附：`py_compile`、`node --check`、`_selftest_*`、`build_signed.py` 的自检输出摘要
