# CLAUDE.md

本项目的开发约定集中写在 **[AGENTS.md](AGENTS.md)**，请先完整阅读它。下面是必须知道的最小集：

- **不要引入依赖**：后端仅标准库（`pkg/files/wg-manager.py`），前端无构建链、无第三方库、无内联 `<script>`/`onclick`（CSP 为 `script-src 'self'`）。
- **HTTP 语义不可改**：`Handler.protocol_version = "HTTP/1.0"` + 响应强制 `Connection: close`。fnOS 网关按 EOF 读取 Socket，改回 keep-alive 会让页面白屏。
- **改状态必须加锁**：写接口用 `@state_locked` + `check_csrf()`；错误统一 `self._err(http_code, msg, code)`。
- **路径安全**：宿主机路径必须过 `validate_config_dir()`；删除目录只走 `remove_owned_dir()`；禁止 `startswith("/vol")` 式判断。
- **版本号 5 处同步**：`pkg/fnos/manifest`、`wg-manager.py` 的 `VERSION`、`build-tools/build_fpk.py` 的 `APP_VERSION`、`README.md` 徽章与包名、`CHANGELOG.md`。
- **构建/验证**见 AGENTS.md 第 3 节（用 DSH 捆绑的 Python/Node；`python -m py_compile`、`node --check`、`python build-tools/build_signed.py`）。
- **生产只出签名包**：交付/上架一律 `build-tools/build_signed.py`（官方 fnpack + 开发者证书，RSA-SHA256）；`build-tools/build_fpk.py` 的未签名包只能本地调试，禁止交付或上架。
- **编码**：UTF-8 无 BOM + LF；不要用 Windows PowerShell 5.1 编辑含中文的脚本（会按 CP936 解码）。
- 包结构必须符合 fnOS 规范：`pkg/fnos/{manifest,ICON.PNG,ICON_256.PNG,app/ui,app/docker,cmd,config,wizard}`，缺 `wizard/` 会导致 `fnpack build` 失败。
- **容器由 fnOS 按 compose 托管**（`config/resource` 的 `docker-project` + `app/docker/docker-compose.yaml`）：
  不要自己接管容器启停；部署用 `compose up -d --remove-orphans` 重建，`.env` 由 `--write-compose-env` 生成。
