#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fn-wg-web - WireGuard 可视化 Web 管理服务（纯 Python 标准库实现）

运行模式（按优先级自动检测）：
  1. container   已部署 linuxserver/wireguard 容器（docker exec 管理）
  2. native      系统原生 wireguard-tools（wg / wg-quick）
  3. not_deployed docker 可用但容器未部署（前端显示部署向导）
  4. mock        无任何依赖（本机演示/联调）

功能：
  - 自动部署 linuxserver/wireguard:latest 容器，目录映射由用户选填
  - 服务器配置：公网 IP/域名(Endpoint)、UDP 端口(默认 51820)、内网网段 INTERNAL_SUBNET
  - 客户端管理：创建/删除客户端、自动分配内网 IP、生成客户端配置（文本 + 二维码）
  - 实时状态：容器/接口状态、各客户端最新握手时间与传输流量
"""
import argparse
import base64
import functools
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import socketserver
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, urlparse

VERSION = "1.1.1"

# 进程启动时刻（用于 /__ping 报告运行时长，排查白屏时很关键）
_BOOT_TS = time.time()

# 会话默认参数（Bug 3）
SESSION_TTL = 7 * 24 * 3600   # 7 天过期
MAX_BODY = 10 * 1024 * 1024   # 10MB 请求体上限（Bug 14）

# 密码最小长度（0.5.0：由 4 位提升到 8 位）
MIN_PASSWORD_LEN = 8
# PBKDF2-HMAC-SHA256 迭代次数（仅用标准库，不引入第三方依赖）
PBKDF2_ITERATIONS = 260000

# ---- 全局状态锁（RLock）----
# 所有「load_state → 修改 → save_state」必须在同一把锁内完成：原实现只有一把
# 保护「tmp 重命名」的锁，读改写过程完全没有串行化，并发请求会互相覆盖
# （分配出相同 IP、丢 peer、丢会话，见审查报告 H4）。
STATE_LOCK = threading.RLock()

# 登录失败计数（按 Unix Socket 对端 uid / TCP 源 IP 维度限速，Bug 8）
_login_failures = {}
_login_failures_lock = threading.Lock()
_LOGIN_WINDOW = 300        # 5 分钟窗口
_LOGIN_MAX_FAILS = 5       # 窗口内最多失败次数
_LOGIN_LOCK_SECONDS = 300  # 触发后锁定时长
_LOGIN_MAX_KEYS = 512      # 计数表容量上限，防止被刷爆内存

# CSRF：受保护方法（Bug 1）
_CSRF_METHODS = ("POST", "PUT", "DELETE", "PATCH")

# CSRF 双提交 Cookie 名（非 HttpOnly，前端 JS 可读；用于 fnOS 统一网关
# 改写 Host/Origin 后仍然能够完成 CSRF 校验，修复 Issue #4「CSRF 校验失败」）
_CSRF_COOKIE = "wg_csrf"

# ---- Unix Socket 访问控制 ----
# 生产模式经 fnOS 网关转发。0.5.0 起默认 0666（与 0.4.x 一致，保证网关进程
# 无论以哪个 uid 运行都能连上，避免升级后统一网关直接白屏），并用 SO_PEERCRED
# 记录/告警连接方 uid；设置 WG_SOCKET_STRICT=1 后改为按 uid 白名单拒绝。
# 注意：提权面已由「容器配置目录白名单 + owned_dirs 删除范围」从根上收窄，
# 不再依赖 socket 文件权限兜底（审查报告 P0-2）。
SOCKET_DEFAULT_MODE = 0o666
_SOCKET_ALLOW_UIDS = set()
_socket_warned_uids = set()


class _BodyTooLarge(Exception):
    """请求体超过 MAX_BODY 限制（Bug 14）。"""
    pass

# ---------------------------------------------------------------------------
# 路径与环境（对齐 fnOS 官方 resource / 环境变量规范）
# ---------------------------------------------------------------------------
# 完整 TRIM_* 官方目录与优先级（fnOS 安装后 /var/apps/<appname> 下的软链）：
#   target/  → TRIM_APPDEST   程序文件   /vol[x]/@appcenter/<appname>
#   etc/     → TRIM_PKGETC    静态配置   /vol[x]/@appconf/<appname>
#   var/     → TRIM_PKGVAR    运行时数据 /vol[x]/@appdata/<appname>
#   home/    → TRIM_PKGHOME   用户数据   /vol[x]/@apphome/<appname>
#   tmp/     → TRIM_PKGTMP    临时文件   /vol[x]/@apptemp/<appname>
#   meta/    → TRIM_PKGMETA   元数据     /vol[x]/@appmeta/<appname>
# 其他常用信息变量：
#   TRIM_APPNAME / TRIM_APPVER  来自 manifest 的应用名/版本
#   TRIM_SERVICE_PORT           manifest 中声明的服务端口
#   TRIM_TEMP_LOGFILE           生命周期脚本临时日志
#
# 目录策略：
#   BASE_DIR  程序文件目录    WG_WEB_BASE → TRIM_APPDEST → /usr/fn-wg-web（旧/本地）
#   ETC_DIR   静态配置目录    WG_ETC_BASE  → TRIM_PKGETC → DATA_DIR/etc（回退）
#   DATA_DIR  运行时数据目录  WG_DATA_BASE → TRIM_PKGVAR → BASE_DIR（本地回退）
#   LOG_FILE  运行日志        WG_LOG_FILE  → DATA_DIR/fn-wg-web.log → /var/log/fn-wg-web.log（兼容）
BASE_DIR = (
    os.environ.get("WG_WEB_BASE")
    or os.environ.get("TRIM_APPDEST")
    or "/usr/fn-wg-web"
)
# 0.6.0：run-as=package 与 fnpack 打包布局下，脚本与 web/ 同目录，以其为准。
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if not os.path.isdir(os.path.join(BASE_DIR, "web")) and os.path.isdir(
    os.path.join(_SCRIPT_DIR, "web")
):
    BASE_DIR = _SCRIPT_DIR
DATA_DIR = (
    os.environ.get("WG_DATA_BASE")
    or os.environ.get("TRIM_PKGVAR")
    or BASE_DIR
)
ETC_DIR = (
    os.environ.get("WG_ETC_BASE")
    or os.environ.get("TRIM_PKGETC")
    or os.path.join(DATA_DIR, "etc")
)
APP_NAME = os.environ.get("TRIM_APPNAME", "fn-wg-web")
APP_VER = os.environ.get("TRIM_APPVER") or VERSION or "0.0.0"

# Native 模式 wireguard 系统配置目录（不属于应用目录，系统级固定路径）
SYS_WG_CONF_DIR = "/etc/wireguard"
CONF_FILE = os.path.join(SYS_WG_CONF_DIR, "wg0.conf")

STATE_FILE = os.path.join(DATA_DIR, "state.json")
WEB_DIR = os.path.join(BASE_DIR, "web")
# fnpack 打包时静态资源随 app/ui 落到同一目录，此时 UI 目录本身就是 web 根。
if not os.path.isdir(WEB_DIR) and os.path.isdir(os.path.join(BASE_DIR, "ui")):
    WEB_DIR = os.path.join(BASE_DIR, "ui")
LOG_FILE = (
    os.environ.get("WG_LOG_FILE")
    or os.path.join(DATA_DIR, "fn-wg-web.log")
)

# fnOS 官方 Docker 应用模板：容器由 docker-project 资源声明、用 compose 管理。
# 打包后 compose 文件在 ${TRIM_APPDEST}/docker/docker-compose.yaml（与 app/ 同层）。
COMPOSE_PROJECT = "fn-wg-web"
COMPOSE_FILE = os.path.join(BASE_DIR, "docker", "docker-compose.yaml")
COMPOSE_ENV_FILE = os.path.join(BASE_DIR, "docker", ".env")

CONTAINER_NAME = os.environ.get("WG_CONTAINER_NAME", "wireguard")
CONTAINER_IMAGE = os.environ.get("WG_CONTAINER_IMAGE", "linuxserver/wireguard:latest")
# 容器内 wg0.conf 的固定路径（映射目录挂在 /config）。0.6.9 修复：此前热加载
# 用的是宿主机路径，容器里并不存在，导致每次改动都退化成重启容器。
CONTAINER_CONF_PATH = "/config/wg_confs/wg0.conf"

DEFAULT_PORT = 51820
DEFAULT_SUBNET = "10.13.13.0/24"
DEFAULT_DNS = "1.1.1.1, 8.8.8.8"
DEFAULT_KEEPALIVE = 25
# 0.6.0：应用以普通用户运行，默认配置目录放在应用数据目录（应用自己可写）；
# /vol* 属于共享目录，需要用户在 fnOS 中显式授权后才能写入。
DEFAULT_CONFIG_DIR = os.path.join(DATA_DIR, "wireguard")

# fnOS 统一网关前缀（ui/config 的 gatewayPrefix 声明）。
# 生产模式应用不再监听独立 TCP 端口，Web 界面经 /app/fn-wg-web 由 fnOS 网关转发到
# TRIM_APPDEST/app.sock（gatewaySocket）。--port 仅保留给本地开发/联调使用。
GW_PREFIX = os.environ.get("WG_GATEWAY_PREFIX", "/app/fn-wg-web")

# 容器 /config 映射目录允许的根（0.5.0 新增，审查报告 P0-1）。
# 只允许落在应用数据目录或 fnOS 存储卷下，杜绝把 / 或 /etc 挂进拥有
# NET_ADMIN/SYS_MODULE 的容器、以及一键卸载时误删系统目录。
_ALLOWED_CONFIG_ROOTS = [
    DATA_DIR,
    "/vol1", "/vol2", "/vol3", "/vol4", "/vol5",
    "/volume1", "/volume2", "/volume3", "/volume4", "/volume5",
]


def _real(path):
    """realpath + 去掉末尾斜杠，用于严格的前缀比较（防 symlink 逃逸）。"""
    try:
        return os.path.realpath(os.path.abspath(path)).rstrip("/") or "/"
    except Exception:
        return ""


def _under(path, root):
    """path 是否位于 root 之下（不含 root 本身）。"""
    path, root = _real(path), _real(root)
    if not path or not root or root == "/":
        return False
    return path != root and path.startswith(root + os.sep)


def authorized_paths():
    """用户在「应用设置 -> 授权目录」中允许应用访问的目录（由 fnOS 注入）。

    fnOS 把授权目录以 TRIM_DATA_ACCESSIBLE_PATHS 传给应用进程（多个用 `:` 分隔），
    这里只保留真实存在的目录，作为容器配置目录的候选位置与默认值来源。
    """
    raw = os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS") or os.environ.get("WG_AUTH_PATHS") or ""
    out = []
    for item in re.split(r"[:;]", raw):
        item = item.strip()
        if not item:
            continue
        real = _real(item)
        if real and real != "/" and os.path.isdir(real) and real not in out:
            out.append(real)
    return out


def _config_roots():
    """允许写入配置目录的根：数据目录 + 存储卷 + 用户授权的目录。"""
    roots = list(_ALLOWED_CONFIG_ROOTS)
    for extra in (os.environ.get("TRIM_PKGVAR", ""), os.environ.get("WG_CONFIG_ROOT", "")):
        if extra:
            roots.append(extra)
    roots.extend(authorized_paths())
    return [r for r in roots if r]


def default_config_dir():
    """默认配置目录：优先用第一个授权目录（用户就是这么授权的），否则用应用数据目录。"""
    paths = authorized_paths()
    if paths:
        return os.path.join(paths[0], "wireguard")
    return DEFAULT_CONFIG_DIR


def validate_config_dir(raw):
    """校验容器配置映射目录，返回规范化后的绝对路径；非法时抛 ValueError。"""
    raw = (raw or "").strip()
    if not raw:
        raw = default_config_dir()
    if "\x00" in raw or "\n" in raw or "\r" in raw:
        raise ValueError("配置目录包含非法字符")
    if not os.path.isabs(raw):
        raise ValueError("配置目录必须是绝对路径，例如 %s" % default_config_dir())
    if raw != "/" and raw.endswith("/"):
        raw = raw.rstrip("/")
    real = _real(raw)
    if not real or real == "/":
        raise ValueError("配置目录不能是根目录")
    for root in _config_roots():
        if _under(real, root):
            return real
    raise ValueError(
        "配置目录必须位于应用数据目录、存储卷或已授权的目录之下（允许的根：%s）"
        % "、".join(sorted({_real(r) for r in _config_roots() if r}))
    )


def remove_owned_dir(path):
    """只删除确实由本应用创建的目录：必须在 applied 白名单内且含 wg0.conf。

    返回 (ok, err)。删除前用 lstat 确认不是符号链接，避免 rmtree 跟链。
    """
    real = _real(path)
    if not real or real == "/":
        return False, "空路径或根目录"
    allowed = False
    for root in _config_roots():
        if root and _under(real, root):
            allowed = True
            break
    if not allowed:
        return False, "不在允许删除的目录范围内：%s" % real
    try:
        st = os.lstat(real)
    except OSError as e:
        return False, "路径不存在或不可访问：%s" % e
    import stat as _stat
    if _stat.S_ISLNK(st.st_mode):
        return False, "拒绝删除符号链接：%s" % real
    if not os.path.isdir(real):
        return False, "不是目录：%s" % real
    if not os.path.isfile(os.path.join(real, "wg_confs", "wg0.conf")):
        return False, "未发现 wg_confs/wg0.conf，无法确认是 wireguard 配置目录"
    try:
        shutil.rmtree(real)
        return True, None
    except Exception as e:
        # 容器以 root 身份写过该目录时宿主机属主会变成 root；先让运行中的容器
        # 把属主交还应用用户，再重试一次删除。
        first = e
        if _reclaim_conf_owner():
            try:
                shutil.rmtree(real)
                return True, None
            except Exception as e2:
                return False, str(e2)
        return False, str(first)

# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def log(msg):
    line = "%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        # errors="replace" 防止子进程输出中混入非 UTF-8 字节导致日志丢失（Bug 15）
        with open(LOG_FILE, "a", encoding="utf-8", errors="replace") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print(line, flush=True)


_DOCKER_CANDIDATES = (
    "/usr/bin/docker",
    "/usr/local/bin/docker",
    "/opt/bin/docker",
    "/usr/bin/podman",
)
_DOCKER_BIN_CACHE = []


def docker_bin():
    """解析 docker 可执行文件路径（0.5.4）。

    应用进程的 PATH 由生命周期脚本决定，fnOS 上 docker 未必在其中；少数设备
    只有 podman 兼容层。按 WG_DOCKER_BIN → PATH → 常见绝对路径的顺序解析，
    避免管理接口因 FileNotFoundError: docker 直接 500。
    """
    if _DOCKER_BIN_CACHE:
        return _DOCKER_BIN_CACHE[0]
    cand = (os.environ.get("WG_DOCKER_BIN") or "").strip()
    if cand and os.path.exists(cand):
        _DOCKER_BIN_CACHE.append(cand)
        return cand
    found = shutil.which("docker")
    if found:
        _DOCKER_BIN_CACHE.append(found)
        return found
    for c in _DOCKER_CANDIDATES:
        if os.path.exists(c):
            _DOCKER_BIN_CACHE.append(c)
            return c
    _DOCKER_BIN_CACHE.append("docker")
    return "docker"


def run_cmd(args, timeout=15, input_data=None):
    """执行命令，返回 (ok, stdout, stderr)。"""
    if args and args[0] == "docker":
        args = [docker_bin()] + list(args[1:])
    try:
        p = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, input=input_data
        )
        return p.returncode == 0, p.stdout.strip(), p.stderr.strip()
    except FileNotFoundError:
        return False, "", "command not found: %s" % args[0]
    except subprocess.TimeoutExpired:
        return False, "", "timeout: %s" % " ".join(args)
    except Exception as e:  # noqa: BLE001
        return False, "", str(e)


def which(bin_name):
    return shutil.which(bin_name)


def docker_available():
    return bool(shutil.which(docker_bin()) or os.path.exists(docker_bin()))


def docker_probe():
    """探测 docker CLI 与守护进程，返回 (ok, detail)（0.6.3）。

    原实现只用 shutil.which 判断「有没有 docker 命令」，于是「命令在但当前用户
    无权访问守护进程」也会被报成「未检测到 docker」，把权限问题伪装成未安装，
    用户完全无法自查。这里改成真正执行 `docker version` 并区分四类失败。
    """
    bin_path = docker_bin()
    if not (shutil.which(bin_path) or os.path.exists(bin_path)):
        return False, "未找到 docker 命令（已尝试 PATH 与 /usr/bin、/usr/local/bin、/opt/bin）"
    ok, out, err = run_cmd(["docker", "version", "--format", "{{.Server.Version}}"], timeout=8)
    if ok:
        return True, "Docker %s" % (out or "")
    msg = (err or out or "").strip()[:200]
    low = msg.lower()
    if "permission denied" in low:
        return False, (
            "当前用户无权访问 Docker（%s）。应用以 package 用户运行，需要 docker 组权限："
            "请确认 config/privilege 的 join-groups 含 docker，并重启应用使其生效。" % msg)
    if ("cannot connect" in low or "is the docker daemon running" in low
            or "connection refused" in low or "no such file or directory" in low and "sock" in low):
        return False, "Docker 服务未运行或未就绪（%s）。请先在 fnOS 应用中心启动 Docker。" % msg
    return False, "Docker 不可用（%s）" % (msg or "未知错误")


_DOCKER_DIAG_CACHE = []  # [ts, (ok, detail)]


def docker_diagnose(max_age=30):
    """带缓存的 docker 探测（status 每 15s 轮询，避免频繁起子进程）。"""
    now = time.time()
    if _DOCKER_DIAG_CACHE and now - _DOCKER_DIAG_CACHE[0] < max_age:
        return _DOCKER_DIAG_CACHE[1]
    result = docker_probe()
    _DOCKER_DIAG_CACHE[:] = [now, result]
    return result


def explain_pull_error(detail):
    """把 `docker pull` 的失败原文归类成可执行建议（0.6.4）。"""
    low = (detail or "").lower()
    if ("context deadline exceeded" in low or "i/o timeout" in low
            or "tls handshake timeout" in low or "connection timed out" in low
            or "registry-1.docker.io" in low or "no route to host" in low
            or "temporary failure in name resolution" in low):
        return (
            "\n无法访问 Docker Hub。Docker 守护进程当前没有可用的镜像加速器，"
            "或者加速器对该镜像未命中而回退到了官方源（官方源在国内通常不通）。\n"
            "三种解决办法任选其一：\n"
            "1. 在 fnOS 上给 Docker 配置镜像加速（/etc/docker/daemon.json 增加 "
            "\"registry-mirrors\": [\"https://docker.m.daocloud.io\"] 后重启 Docker 服务/应用），"
            "本应用始终使用朴素镜像名 linuxserver/wireguard:latest，由守护进程透明加速，无需填写地址；\n"
            "2. 在能上网的电脑上执行 docker save linuxserver/wireguard:latest -o wg.tar，"
            "把 wg.tar 拷到本机执行 docker load -i wg.tar，然后取消勾选"
            "「拉取镜像」再部署；\n"
            "3. 若已配置加速器，用 docker info 确认 Registry Mirrors 已列出，并在改动后重启过 Docker。"
        )
    if "permission denied" in low:
        return "\n当前用户无权访问 Docker，请确认应用具备 docker 组权限（config/privilege 的 join-groups 含 docker）。"
    if "no space left" in low:
        return "\n磁盘空间不足，请清理 Docker 数据目录后重试。"
    if "manifest unknown" in low or "not found" in low:
        return "\n镜像名或标签不存在，请检查镜像地址是否为 linuxserver/wireguard:latest。"
    return ""


def port_in_use(port):
    """检查本机 TCP 端口是否已被占用（Web 管理端口，默认 51821）。

    返回 True 表示端口已被其他进程监听，Web 服务无法启动。
    用于在 fnOS 应用中心 checkport 之外再提供一层启动前自检与清晰报错。
    """
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        try:
            s.bind(("0.0.0.0", port))
            return False
        except OSError:
            return True
    finally:
        s.close()


def container_exists(name=CONTAINER_NAME):
    if not docker_available():
        return False
    ok, out, _ = run_cmd(
        ["docker", "ps", "-a", "--format", "{{.Names}}"], timeout=8
    )
    return ok and name in (out or "").split()


def container_running(name=CONTAINER_NAME):
    if not container_exists(name):
        return False
    ok, out, _ = run_cmd(
        ["docker", "inspect", "-f", "{{.State.Status}}", name], timeout=8
    )
    return ok and out == "running"


def container_config_dir(name=CONTAINER_NAME):
    """从容器挂载信息解析 /config 的宿主目录。"""
    ok, out, _ = run_cmd(
        ["docker", "inspect", "-f", "{{json .Mounts}}", name], timeout=8
    )
    if not ok or not out:
        return ""
    try:
        mounts = json.loads(out)
        for m in mounts:
            if m.get("Destination") == "/config":
                return m.get("Source", "")
    except Exception:
        pass
    return ""


def get_mode():
    """运行模式判定。"""
    if container_exists():
        return "container"
    if which("wg"):
        return "native"
    if docker_available():
        return "not_deployed"
    return "mock"


def is_mock():
    return get_mode() == "mock"


# ---------------------------------------------------------------------------
# 密钥生成（容器模式走 docker exec，原生走 wg，否则伪密钥）
# ---------------------------------------------------------------------------

def wg_exec(args, stdin=None, timeout=8):
    """执行 wg 相关命令，容器模式自动包装 docker exec。"""
    if get_mode() == "container":
        cmd = ["docker", "exec"]
        if stdin is not None:
            cmd.append("-i")
        cmd.append(CONTAINER_NAME)
        cmd.extend(args)
        return run_cmd(cmd, timeout=timeout, input_data=stdin)
    return run_cmd(args, timeout=timeout, input_data=stdin)


_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")


def is_valid_key(k):
    """校验 WireGuard 私钥/公钥：44 字符、合法 base64、解码后正好 32 字节。

    原实现只判断长度 44 且非 MOCK 开头，任意 44 字符文本（如换行注入载荷）
    都能通过，进而被写入 wg0.conf / 客户端配置（审查报告 M3）。
    """
    if not isinstance(k, str) or not k:
        return False
    if is_mock():
        # 演示模式没有 wg，密钥为 MOCK 前缀的伪值，仅用于界面演示
        return k.startswith("MOCK")
    if k.startswith("MOCK") or len(k) != 44:
        return False
    if not _KEY_RE.match(k):
        return False
    try:
        return len(base64.b64decode(k, validate=True)) == 32
    except Exception:
        return False


def gen_key():
    """生成 WireGuard 密钥。演示模式（无任何环境）返回伪密钥；生产模式失败时抛异常。"""
    if get_mode() == "mock":
        return "MOCK%s" % (uuid.uuid4().hex + uuid.uuid4().hex)[:38]
    ok, out, _ = wg_exec(["wg", "genkey"])
    if ok and out and is_valid_key(out):
        return out
    raise RuntimeError(
        "无法生成 WireGuard 密钥（wg genkey 失败）。请确认 WireGuard 容器正在运行"
        "或系统已安装 wireguard-tools。"
    )


def derive_pub(priv):
    """由私钥推导公钥。演示模式返回伪公钥；生产模式失败时抛异常。"""
    if get_mode() == "mock":
        if priv.startswith("MOCK"):
            return "PUB%s" % priv[4:42]
        return "PUB%s" % (priv or "0" * 38)
    if not is_valid_key(priv):
        raise RuntimeError("服务器私钥无效，无法推导公钥，请重置服务器后重新初始化")
    ok, out, _ = wg_exec(["wg", "pubkey"], stdin=priv)
    if ok and out and is_valid_key(out):
        return out
    raise RuntimeError("无法推导服务器公钥（wg pubkey 失败），请确认 WireGuard 环境正常")


def detect_wan_iface():
    """检测默认路由出口网卡（原生模式 NAT 规则用）。"""
    ok, out, _ = run_cmd(["ip", "route", "show", "default"], timeout=5)
    if ok:
        m = re.search(r"dev\s+(\S+)", out)
        if m:
            return m.group(1)
    for cand in ("eth0", "enp2s0", "enp3s0", "br0", "lan0"):
        if os.path.exists("/sys/class/net/%s" % cand):
            return cand
    return "eth0"


_PUBLIC_IP_CACHE = []


def detect_lan_ip():
    """默认路由的源地址（NAS 内网 IP）。失败返回空串。"""
    ok, out, _ = run_cmd(["ip", "route", "get", "1.1.1.1"], timeout=5)
    if ok:
        m = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", out)
        if m:
            return m.group(1)
    return ""


def detect_public_ip(max_age=600):
    """尽力探测公网出口 IP（用于客户端配置的 Endpoint）。

    NAS 直连 Docker Hub 通常不通的环境往往也访问不了这些服务，因此：
    - 每个源 4 秒超时，全部失败就返回空串，调用方回退到内网 IP；
    - 结果缓存 max_age 秒，避免每次下载配置都发请求。
    """
    now = time.time()
    if _PUBLIC_IP_CACHE and now - _PUBLIC_IP_CACHE[0] < max_age:
        return _PUBLIC_IP_CACHE[1]
    if is_mock():
        return ""
    ip = ""
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip", "https://ipinfo.io/ip"):
        ok, out, _ = run_cmd(["curl", "-sS", "--max-time", "3", url], timeout=5)
        cand = (out or "").strip()
        if ok and re.match(r"^\d{1,3}(\.\d{1,3}){3}$", cand):
            try:
                if ipaddress.ip_address(cand).is_global:
                    ip = cand
                    break
            except Exception:
                continue
    _PUBLIC_IP_CACHE[:] = [now, ip]
    return ip


def client_endpoint(state):
    """客户端配置里应使用的 Endpoint 主机名/IP，返回 (host, source)。

    source: "manual"（用户填写）/ "public"（探测到的公网 IP）/ "lan"（内网 IP）/ "placeholder"。
    0.6.8 及更早版本在未填写时直接写占位符 YOUR_SERVER_IP_OR_DOMAIN，
    导出的客户端配置因此完全不可用（0.6.9 修复）。
    """
    endpoint = (state["settings"].get("endpoint") or "").strip()
    if endpoint:
        return endpoint, "manual"
    pub = detect_public_ip()
    if pub:
        return pub, "public"
    lan = detect_lan_ip()
    if lan:
        return lan, "lan"
    return "YOUR_SERVER_IP_OR_DOMAIN", "placeholder"


# ---------------------------------------------------------------------------
# 状态持久化
# ---------------------------------------------------------------------------

DEFAULT_STATE = {
    "state_version": 3,
    "settings": {
        "endpoint": "",
        "port": DEFAULT_PORT,
        "subnet": DEFAULT_SUBNET,
        "dns": DEFAULT_DNS,
        "keepalive": DEFAULT_KEEPALIVE,
        "mtu": 1280,
        "nat": True,
        "wan_iface": "auto",
    },
    "server_private_key": "",
    "server_public_key": "",
    "server_ip": "",
    "peers": [],
    "config_dirty": False,
    "container": {
        "name": CONTAINER_NAME,
        "config_dir": "",
        "deployed": False,
        # 由本应用创建、允许 destroy 时删除的目录白名单（0.5.0 新增）。
        # 删除动作只认这个列表，不再根据「请求里的路径 + wg0.conf 存在」推断，
        # 避免 config_dir 被导入/构造为 /etc 等系统目录后被递归删除（P0-1）。
        "owned_dirs": [],
    },
    "auth": {
        "enabled": False,
        "password_hash": "",
        "salt": "",
        "kdf": "",
        # Bug 3：多会话令牌列表，每项 {token_hash, created_at, last_used, ua}
        "sessions": [],
    },
}


def _safe_migrate_file(src, dst):
    """
    无损迁移+清理单个文件（Python 侧与 shell 侧 _safe_migrate_file 同构）。
    三步：1) 目标不存在才 copy2；2) 校验 src/dst 都存在、dst 非空、字节数一致；
          3) 校验通过才删除 src 原件，绝不盲删。
    返回 True 表示执行了「复制→校验→删除源」全部流程（即迁移并清理成功）。
    """
    try:
        if not os.path.isfile(src):
            return False
        # Step 1: 复制（仅当目标不存在）
        if not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
            import shutil
            shutil.copy2(src, dst)
        # Step 2: 校验
        if not (os.path.isfile(src) and os.path.isfile(dst)):
            return False
        ss = os.path.getsize(src)
        ds = os.path.getsize(dst)
        if ds <= 0 or ss != ds:
            return False
        # Step 3: 删除 src 原件（仅单文件）
        try:
            os.remove(src)
        except Exception:
            return False
        # 再次确认 src 不存在，才算清理成功
        return not os.path.exists(src)
    except Exception:
        return False


def _migrate_legacy_data_on_startup():
    """
    无损升级：Python 进程内最后一层迁移兜底（与 install_callback/upgrade_callback/main 同构）。
    每类迁移执行【复制（仅目标不存在）→ 校验目标非空且字节数等于源 → 删除原件】三步；
    目录仅用非递归 os.rmdir 清理完全空的壳；不保留未识别的文件在 LEGACY_DIR 里（只删已确认迁移的）。
    """
    LEGACY_DIR = "/usr/fn-wg-web"
    LEGACY_BACKUP = os.path.join(DATA_DIR, "legacy-backup")
    cleaned_any = False

    # 1) state.json
    legacy_state = os.path.join(LEGACY_DIR, "state.json")
    if os.path.isfile(legacy_state):
        if os.path.isfile(STATE_FILE):
            # state.json 已在持久卷；尺寸一致时删旧副本
            try:
                ss = os.path.getsize(legacy_state)
                ds = os.path.getsize(STATE_FILE)
                if ds > 0 and ss == ds:
                    try:
                        os.remove(legacy_state)
                        if not os.path.exists(legacy_state):
                            log("启动迁移兜底：已清理与持久卷一致的旧 state.json (%s, %dB)" % (legacy_state, ds))
                            cleaned_any = True
                    except Exception:
                        pass
            except Exception:
                pass
        else:
            if _safe_migrate_file(legacy_state, STATE_FILE):
                log("启动迁移兜底：state.json 已迁移并清理原件 %s → %s" % (legacy_state, STATE_FILE))
                cleaned_any = True

    # 2) 旧日志 /var/log/fn-wg-web.log* → DATA_DIR
    var_log = "/var/log"
    if os.path.isdir(var_log):
        try:
            for name in os.listdir(var_log):
                if name == "fn-wg-web.log" or name.startswith("fn-wg-web.log."):
                    src = os.path.join(var_log, name)
                    dst = os.path.join(DATA_DIR, name)
                    if _safe_migrate_file(src, dst):
                        log("启动迁移兜底：旧日志已迁移并清理原件 %s → %s" % (src, dst))
                        cleaned_any = True
        except Exception:
            pass

    # 3) LEGACY_DIR/etc → ETC_DIR（逐文件；迁完自底向上清理空目录壳）
    legacy_etc = os.path.join(LEGACY_DIR, "etc")
    if os.path.isdir(legacy_etc):
        files_touched = []
        for root, _dirs, files in os.walk(legacy_etc):
            for f in files:
                src = os.path.join(root, f)
                rel = os.path.relpath(src, legacy_etc)
                dst = os.path.join(ETC_DIR, rel)
                if _safe_migrate_file(src, dst):
                    log("启动迁移兜底：静态配置已迁移并清理原件 %s → %s" % (src, dst))
                    cleaned_any = True
                    files_touched.append(src)
        # 自底向上 rmdir 清理 legacy_etc 下所有空目录
        try:
            for r, dirs, fs in os.walk(legacy_etc, topdown=False):
                for d in dirs:
                    p = os.path.join(r, d)
                    try:
                        os.rmdir(p)
                    except Exception:
                        pass
            try:
                os.rmdir(legacy_etc)
            except Exception:
                pass
        except Exception:
            pass

    # 4) LEGACY_DIR 下散落的 *.json/*.conf → legacy-backup/（state.json 除外）
    if os.path.isdir(LEGACY_DIR):
        try:
            for name in os.listdir(LEGACY_DIR):
                if not (name.endswith(".json") or name.endswith(".conf")):
                    continue
                src = os.path.join(LEGACY_DIR, name)
                if not os.path.isfile(src):
                    continue
                os.makedirs(LEGACY_BACKUP, exist_ok=True)
                dst = os.path.join(LEGACY_BACKUP, name)
                if name == "state.json" and os.path.isfile(STATE_FILE):
                    continue  # state.json 已经主路径处理
                if _safe_migrate_file(src, dst):
                    log("启动迁移兜底：散落配置已备份并清理原件 %s → %s" % (src, dst))
                    cleaned_any = True
        except Exception:
            pass

    # 最后：LEGACY_DIR 若完全空 → 删除目录壳
    if os.path.isdir(LEGACY_DIR):
        try:
            # 自底向上 rmdir 清 LEGACY_DIR 的空子目录
            for r, dirs, fs in os.walk(LEGACY_DIR, topdown=False):
                for d in dirs:
                    p = os.path.join(r, d)
                    try:
                        os.rmdir(p)
                    except Exception:
                        pass
            try:
                os.rmdir(LEGACY_DIR)
                if not os.path.isdir(LEGACY_DIR):
                    log("启动迁移兜底：旧运行目录 %s 已空，已清理壳目录" % LEGACY_DIR)
                    cleaned_any = True
            except Exception:
                pass
        except Exception:
            pass

    return cleaned_any


def _load_state_unlocked():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("state.json 根节点不是对象")
        for k, v in DEFAULT_STATE.items():
            if k not in data:
                data[k] = json.loads(json.dumps(v))
            elif isinstance(v, dict):
                for kk, vv in v.items():
                    data[k].setdefault(kk, vv)
        # Bug 3 兼容旧版：清理遗留的 session_token 字段
        a = data.get("auth", {})
        if "session_token" in a:
            a.pop("session_token", None)
        if "sessions" not in a:
            a["sessions"] = []
        if not isinstance(data.get("peers"), list):
            data["peers"] = []
        # state_version 3：为每个客户端补齐累计流量字段（旧数据从 0 开始）
        for p in data["peers"]:
            if not isinstance(p, dict):
                continue
            tr = p.get("traffic")
            if not isinstance(tr, dict):
                tr = {}
                p["traffic"] = tr
            for f in ("rx", "tx", "last_rx", "last_tx"):
                try:
                    tr[f] = max(0, int(tr.get(f) or 0))
                except (TypeError, ValueError):
                    tr[f] = 0
            try:
                tr["since"] = int(tr.get("since") or p.get("created_at") or time.time())
            except (TypeError, ValueError):
                tr["since"] = int(time.time())
        try:
            if int(data.get("state_version") or 0) < 3:
                data["state_version"] = 3
        except (TypeError, ValueError):
            data["state_version"] = 3
        c = data.get("container", {})
        if not isinstance(c.get("owned_dirs"), list):
            c["owned_dirs"] = []
        return data
    except Exception:
        return json.loads(json.dumps(DEFAULT_STATE))


def load_state():
    """读取状态快照（只读，不加锁）。

    _save_state_unlocked 通过 os.replace 原子替换文件，读者要么看到旧文件、
    要么看到新文件，不会读到半截内容；因此只读请求无需等待写操作完成
    （否则一次 docker restart 会把状态轮询全部卡住）。
    """
    return _load_state_unlocked()


def _save_state_unlocked(state):
    os.makedirs(DATA_DIR, exist_ok=True)
    try:
        # state.json 内含服务器与全部客户端私钥，目录/文件都不应对其他用户可读
        os.chmod(DATA_DIR, 0o700)
    except OSError:
        pass
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, STATE_FILE)
    try:
        os.chmod(STATE_FILE, 0o600)
    except OSError:
        pass


def save_state(state):
    with STATE_LOCK:
        _save_state_unlocked(state)


def state_locked(fn):
    """装饰器：把整个请求处理过程放进 STATE_LOCK（可重入）。

    用于所有会写 state.json 的 handler，保证「读-改-写」原子化；只读 handler
    不需要挂它（load_state 自身已加锁，能拿到一致快照）。
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with STATE_LOCK:
            return fn(*args, **kwargs)
    return wrapper


def is_initialized(state):
    return bool(state.get("server_private_key"))


# ---------------------------------------------------------------------------
# 密码认证
# ---------------------------------------------------------------------------

def hash_password(password, salt=None):
    """PBKDF2-HMAC-SHA256 加盐哈希（0.5.0）。

    原实现是单轮 SHA-256(salt + password)，GPU/CPU 均可高速爆破，对一个
    root 权限、持有全部 VPN 私钥的管理口令来说强度不足（审查报告 M1）。
    返回值仍为 (stored_hash, salt) 以保持调用方兼容；stored_hash 中自带算法与
    迭代次数，便于以后无痛升级。
    """
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERATIONS)
    return "pbkdf2_sha256$%d$%s$%s" % (PBKDF2_ITERATIONS, salt, dk.hex()), salt


def _legacy_hash(password, salt):
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


def verify_password(password, stored_hash, salt):
    """校验密码，兼容 0.4.x 的旧哈希（升级后首次登录会被无缝重算）。"""
    if not stored_hash:
        return False
    try:
        if stored_hash.startswith("pbkdf2_sha256$"):
            _algo, iters, s, digest = stored_hash.split("$", 3)
            iters = int(iters)
            if iters <= 0 or iters > 20000000:
                return False
            dk = hashlib.pbkdf2_hmac(
                "sha256", password.encode("utf-8"), s.encode("utf-8"), iters)
            return hmac.compare_digest(dk.hex(), digest)
        return hmac.compare_digest(_legacy_hash(password, salt or ""), stored_hash)
    except Exception:
        return False


def password_needs_rehash(stored_hash):
    """旧格式（单轮 SHA-256）或迭代次数过低时需要重算哈希。"""
    if not stored_hash:
        return False
    if not stored_hash.startswith("pbkdf2_sha256$"):
        return True
    try:
        return int(stored_hash.split("$", 2)[1]) < PBKDF2_ITERATIONS
    except Exception:
        return True


def hash_token(token):
    """会话令牌的哈希存储（避免 state.json 泄露后 token 仍可用，Bug 3）。"""
    return hashlib.sha256(b"wg-session-v1:" + token.encode("utf-8")).hexdigest()


def auth_enabled(state):
    """是否启用了密码认证。"""
    a = state.get("auth", {})
    return bool(a.get("enabled") and a.get("password_hash"))


def _gc_sessions(sessions, now=None):
    """清理过期会话（Bug 3：TTL 7 天）。返回清理后的列表。"""
    if now is None:
        now = int(time.time())
    kept = []
    for s in sessions or []:
        try:
            created = int(s.get("created_at") or 0)
            last_used = int(s.get("last_used") or created)
            if now - last_used > SESSION_TTL:
                continue  # 过期
            if now - created > SESSION_TTL * 4:
                continue  # 绝对寿命上限
        except Exception:
            continue
        kept.append(s)
    return kept


def _get_cookie(handler, name):
    """读取请求 Cookie 中的指定字段，不存在返回空串。"""
    cookie_header = handler.headers.get("Cookie", "") or ""
    for part in cookie_header.split(";"):
        part = part.strip()
        if part.startswith(name + "="):
            return part[len(name) + 1:]
    return ""


def check_auth(handler):
    """检查请求是否已认证。
    - 未设置密码 → 返回 True：密码认证是可选功能，未设置时面板直接可用
      （0.4.1 及以前这里返回 False 且 auth/status 谎报 auth_enabled=True，
       导致从未设置过密码的用户被强制要求「设置密码/登录」，并不断收到
       「会话已过期，请重新登录」的误导提示）
    - 已设置密码但未启用认证（用户主动关闭）→ 返回 True
    - 认证已启用 → 校验 Cookie 中的会话令牌是否在 sessions 列表中且未过期
    """
    state = load_state()
    a = state.get("auth", {})
    if not a.get("password_hash") or not a.get("enabled"):
        return True
    token = _get_cookie(handler, "wg_token")
    if not token:
        return False
    token_h = hash_token(token)
    now = int(time.time())
    sessions = _gc_sessions(a.get("sessions") or [], now)
    matched = None
    for s in sessions:
        if _safe_eq(s.get("token_hash"), token_h):
            matched = s
            break
    if not matched:
        return False
    # 更新最后使用时间（节流写盘：每 60s 一次）。必须在锁内重新读取最新 state，
    # 否则会拿本请求早先读到的旧快照覆盖其他并发写入（审查报告 H4）。
    if now - int(matched.get("last_used") or 0) > 60:
        with STATE_LOCK:
            st = _load_state_unlocked()
            for s in st.get("auth", {}).get("sessions") or []:
                if _safe_eq(s.get("token_hash"), token_h):
                    if now - int(s.get("last_used") or 0) > 60:
                        s["last_used"] = now
                        try:
                            _save_state_unlocked(st)
                        except Exception:
                            pass
                    break
    return True


def _safe_eq(a, b):
    """常数时间比较，且不会因非 ASCII 输入抛 TypeError（原实现会 500）。"""
    if a is None or b is None:
        return False
    try:
        return hmac.compare_digest(str(a), str(b))
    except Exception:
        return False


def _same_origin(handler):
    """Origin/Referer 的主机名是否与 Host / X-Forwarded-Host 一致。"""
    host = (handler.headers.get("Host", "") or "").strip().lower()
    fwd = (handler.headers.get("X-Forwarded-Host", "") or "").split(",")[0].strip().lower()
    origin = handler.headers.get("Origin", "") or handler.headers.get("Referer", "") or ""
    if not origin:
        return False
    try:
        o = urlparse(origin)
    except Exception:
        return False
    if not o.scheme or not o.hostname:
        return False
    oh = o.hostname.lower()
    for candidate in (host, fwd):
        if not candidate:
            continue
        ch = candidate.split(":")[0]
        if ch and _safe_eq(oh, ch):
            return True
    return False


def check_csrf(handler, allow_origin_only=False):
    """CSRF 校验（0.5.0 收紧）。

    原实现在「未设置密码」时直接 return True，等于零防护：任意网页都能用
    `Content-Type: text/plain` 的简单请求 POST JSON 到 /app/fn-wg-web/api/...，
    创建客户端、部署容器乃至重置服务器（审查报告 P0-3）。

    现在无论是否启用密码认证都要求双提交令牌：
      1) X-CSRF-Token 头 与 wg_csrf Cookie 一致（跨站攻击者既读不到也改不了）；
      2) 退一步：X-CSRF-Token 与某个会话的 csrf_token 一致；
      3) 再退一步：Origin/Referer 与 Host 同源（兼容不带 Cookie 的脚本客户端）。
    三者都不满足 → 拒绝。allow_origin_only 参数仅为兼容旧调用保留。
    """
    if handler.command not in _CSRF_METHODS:
        return True
    header = (handler.headers.get("X-CSRF-Token", "") or "").strip()
    cookie = (_get_cookie(handler, _CSRF_COOKIE) or "").strip()
    if header and cookie and _safe_eq(header, cookie):
        return True
    if header:
        state = load_state()
        for s in state.get("auth", {}).get("sessions") or []:
            if s.get("csrf_token") and _safe_eq(header, s["csrf_token"]):
                return True
    # 兜底：Origin/Referer 与 Host 同源（不含"无 Origin 直接放行"的旧逻辑）
    return _same_origin(handler)


def gateway_identity(handler):
    """读取飞牛 fnOS 统一网关转发的身份上下文。

    返回 (userid, is_admin, username)；头缺失时对应值为 None。
    直连 Unix Socket（不经过网关）时三个值都是 None，此时视为本机管理员——
    本机 root/网关进程本来就能直接操作 docker，无需额外限制。

    文档要求：不要信任客户端自己传的用户 ID，只能使用网关转发的头；
    并且网关只负责确认「已登录」，业务鉴权仍由应用自己负责。
    """
    def _h(name):
        try:
            v = handler.headers.get(name) if handler.headers else None
        except Exception:
            return None
        if not isinstance(v, str):
            return None
        v = v.strip()
        return v or None

    uid = _h("X-Trim-Userid")
    raw_admin = _h("X-Trim-Isadmin")
    uname = _h("X-Trim-Username")
    is_admin = None if raw_admin is None else (raw_admin.lower() == "true")
    return uid, is_admin, uname


# 非管理员也可以访问的端点：健康检查、只读状态、登录/登出。
# 注意「设置密码」「关闭认证」属于安全策略变更，必须管理员操作。
_GATEWAY_NONADMIN_PATHS = (
    "/__ping",
    "/api/status",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/logout",
)


def require_gateway_admin(handler, path):
    """网关明确标识「当前用户不是管理员」时，拒绝管理类请求。

    管理类请求包括：客户端增删改、密钥/配置导出、网络设置、容器部署与销毁、
    备份导入、重置服务器、修改或关闭管理密码。返回 True 表示放行。
    """
    uid, is_admin, _ = gateway_identity(handler)
    if is_admin is None or is_admin:
        return True
    if path in _GATEWAY_NONADMIN_PATHS:
        return True
    log("拒绝非管理员的请求：uid=%s path=%s" % (uid or "?", path))
    handler._err(403, "该操作需要管理员身份", "admin_required")
    return False


# 登录失败速率限制（Bug 8）
def _peer_uid(handler):
    """获取 Unix Socket 对端 uid；非 Unix Socket / 非 Linux 返回 None。

    AF_UNIX 下 client_address 是空串，原实现把所有人都归到 "unknown" 这个键上，
    任意匿名者试错 5 次即可锁死管理员 5 分钟（审查报告 P0-5）。
    """
    if not hasattr(socket, "SO_PEERCRED"):
        return None
    try:
        sock = handler.connection
        creds = sock.getsockopt(
            socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", creds)
        return uid
    except Exception:
        return None


def _client_label(handler):
    """日志/限速用的客户端标识：Unix Socket 用 uid，TCP 用源 IP。"""
    uid = _peer_uid(handler)
    if uid is not None:
        return "uid:%d" % uid
    try:
        return "ip:%s" % handler.client_address[0]
    except Exception:
        return "unknown"


def _login_fail_key(handler):
    return _client_label(handler)


def _prune_login_failures(now):
    """清理过期条目并限制表大小，避免长期运行后无界增长。"""
    stale = [k for k, v in _login_failures.items()
             if not v.get("fails") and now - v.get("locked_at", 0) > _LOGIN_WINDOW]
    for k in stale:
        _login_failures.pop(k, None)
    if len(_login_failures) > _LOGIN_MAX_KEYS:
        _login_failures.clear()


def login_too_many_fails(handler):
    """是否已触发登录锁定。"""
    key = _login_fail_key(handler)
    now = time.time()
    with _login_failures_lock:
        _prune_login_failures(now)
        rec = _login_failures.get(key)
        if not rec:
            return False
        fails = [t for t in rec.get("fails", []) if now - t < _LOGIN_WINDOW]
        rec["fails"] = fails
        if not fails:
            _login_failures.pop(key, None)
            return False
        if len(fails) >= _LOGIN_MAX_FAILS:
            if now - rec.get("locked_at", 0) < _LOGIN_LOCK_SECONDS:
                return True
            # 锁定过期，清零
            _login_failures.pop(key, None)
            return False
        return False


def record_login_failure(handler):
    key = _login_fail_key(handler)
    now = time.time()
    with _login_failures_lock:
        _prune_login_failures(now)
        rec = _login_failures.setdefault(key, {"fails": [], "locked_at": 0})
        rec["fails"].append(now)
        rec["fails"] = [t for t in rec["fails"] if now - t < _LOGIN_WINDOW]
        if len(rec["fails"]) >= _LOGIN_MAX_FAILS:
            rec["locked_at"] = now


def clear_login_failures(handler):
    with _login_failures_lock:
        _login_failures.pop(_login_fail_key(handler), None)


# ---------------------------------------------------------------------------
# 配置生成与应用
# ---------------------------------------------------------------------------

def ipaddress_ip_network(subnet):
    import ipaddress
    return ipaddress.ip_network(subnet, strict=False)


def ipaddress_ip_address(addr):
    import ipaddress
    return ipaddress.ip_address(addr)


def conf_path(state=None):
    """当前模式下 wg0.conf 的路径（优先使用传入的内存 state，避免依赖磁盘写入时序）。"""
    if get_mode() == "container":
        cfg = (state or load_state()).get("container", {}).get("config_dir", "")
        if cfg:
            return os.path.join(cfg, "wg_confs", "wg0.conf")
    return CONF_FILE


_PEER_NAME_FORBIDDEN = re.compile(r"[\x00-\x1f\x7f#\[\]]")


def _sanitize_peer_name(name):
    """把名字安全化为 wg0.conf 注释：剔除控制字符/#/方括号，限长 32。"""
    name = _PEER_NAME_FORBIDDEN.sub("", str(name or "")).strip()
    return name[:32] or "peer"


def validate_peer_name(name):
    """校验用户输入的客户端名称；返回规范化结果，非法抛 ValueError。

    原实现只做 strip + 长度 + 去重，名字里的换行会被写进 wg0.conf 的
    `# <name>` 注释行，从而注入任意 [Peer] 指令（审查报告 H6）。
    """
    name = str(name or "").strip()
    if not name:
        raise ValueError("客户端名称不能为空")
    if len(name) > 32:
        raise ValueError("客户端名称过长（最多 32 字符）")
    if _PEER_NAME_FORBIDDEN.search(name):
        raise ValueError("客户端名称不能包含控制字符、#、[ 或 ]")
    return name


def build_wg0_conf(state):
    """生成 wg-quick 兼容的 wg0.conf 文本。"""
    s = state["settings"]
    net = ipaddress_ip_network(s["subnet"])
    server_ip = "%s/%s" % (str(net.network_address + 1), net.prefixlen)
    if get_mode() == "container":
        wan = "eth0"
    else:
        # Bug 11：尊重用户设置的出口网卡，"auto" 时再自动探测
        wan_cfg = (s.get("wan_iface") or "auto").strip()
        if wan_cfg and wan_cfg != "auto":
            wan = wan_cfg
        else:
            wan = detect_wan_iface()
    mtu = int(s.get("mtu") or 1280)
    lines = []
    lines.append("[Interface]")
    lines.append("PrivateKey = %s" % state["server_private_key"])
    lines.append("Address = %s" % server_ip)
    lines.append("ListenPort = %d" % int(s["port"]))
    lines.append("MTU = %d" % mtu)
    if s.get("nat", True):
        lines.append("PostUp = iptables -t nat -A POSTROUTING -s %s -o %s -j MASQUERADE" % (s["subnet"], wan))
        lines.append("PostUp = iptables -A FORWARD -i wg0 -j ACCEPT")
        lines.append("PostUp = iptables -A FORWARD -o wg0 -j ACCEPT")
        lines.append("PostDown = iptables -t nat -D POSTROUTING -s %s -o %s -j MASQUERADE" % (s["subnet"], wan))
        lines.append("PostDown = iptables -D FORWARD -i wg0 -j ACCEPT")
        lines.append("PostDown = iptables -D FORWARD -o wg0 -j ACCEPT")
    for peer in state["peers"]:
        if not peer.get("enabled", True):
            continue  # 已停用的客户端不写入配置
        name = _sanitize_peer_name(peer.get("name"))
        pub = peer.get("public_key") or ""
        if not is_valid_key(pub):
            log("跳过公钥非法的客户端（name=%s），请用「重置服务器」清掉异常数据" % name)
            continue
        try:
            addr = ipaddress.ip_address(str(peer.get("ip") or "").strip())
        except Exception:
            log("跳过 IP 非法的客户端（name=%s）" % name)
            continue
        lines.append("")
        lines.append("[Peer]")
        lines.append("# %s" % name)
        lines.append("PublicKey = %s" % pub)
        if addr.version == 6:
            lines.append("AllowedIPs = %s/128" % addr)
        else:
            lines.append("AllowedIPs = %s/32" % addr)
    lines.append("")
    return "\n".join(lines)


def _reclaim_conf_owner():
    """把容器挂载目录 /config 的属主改回应用用户。

    linuxserver/wireguard 以 PUID=0/PGID=0 启动，s6 初始化时会 `chown -R` 整个
    /config，于是宿主机上的 wg0.conf、wg_confs 变成 root 属主；应用以 package
    用户运行时既不能覆盖也不能删除。配置写入已改走 docker cp，这里再顺手把属主
    拿回来，保证「销毁容器并删除配置目录」等宿主侧操作也能成功。
    """
    if get_mode() != "container" or not container_running():
        return False
    ok, out, err = wg_exec(
        ["chown", "-R", "%d:%d" % (os.geteuid(), os.getegid()), "/config"], timeout=60
    )
    if not ok:
        log("恢复 /config 属主失败（不影响运行）：%s" % (err or out))
    return ok


def _write_conf_via_container(state, text):
    """容器模式写配置：先落到应用数据目录的临时文件，再 docker cp 进容器。

    镜像以 PUID=0/PGID=0 运行，它在挂载目录 /config 下生成的 wg0.conf 属主是
    root；应用自 0.6.0 起以 package 用户运行，直接写宿主机会 EACCES（现象：
    「写入服务器配置失败：… Permission denied」）。docker cp 由 dockerd 以 root
    身份落盘，不受宿主文件属主影响。
    """
    fd, tmp = tempfile.mkstemp(prefix="wg0-", suffix=".conf", dir=DATA_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        ok, out, err = run_cmd(
            ["docker", "cp", tmp, "%s:/config/wg_confs/wg0.conf" % CONTAINER_NAME],
            timeout=30,
        )
        if not ok:
            raise RuntimeError((err or out or "docker cp 失败").strip())
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def write_conf(state):
    """写入 wg0.conf；写入前校验服务器私钥合法，防止 MOCK/非法密钥破坏容器。"""
    priv = state.get("server_private_key") or ""
    if get_mode() != "mock" and not is_valid_key(priv):
        raise RuntimeError("服务器私钥无效或缺失，无法写入配置。请重置服务器后重新初始化")
    path = conf_path(state)
    text = build_wg0_conf(state)
    container_mode = get_mode() == "container"
    if container_mode and container_running():
        # 容器在跑就交给 dockerd 写：既绕开 root 属主文件，也保证容器内看到的是
        # 同一份内容（bind mount）。
        try:
            _write_conf_via_container(state, text)
            return path
        except RuntimeError as e:
            log("通过容器写入 wg0.conf 失败，回退为直接写宿主机：%s" % e)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except PermissionError as e:
        if container_mode:
            raise RuntimeError(
                "无法写入 %s：%s。该文件由容器以 root 身份创建，应用以普通用户运行时不具备"
                "写权限。请确认容器处于运行状态（运行时会通过 docker cp 写入）；"
                "若仍失败，请移除容器与配置目录后重新部署。" % (path, e)
            )
        raise RuntimeError(
            "无法写入 %s：%s。Native 模式需要 root 权限；应用以普通用户运行时请改用容器模式。"
            % (path, e)
        )
    return path


def iface_exists():
    if get_mode() == "container":
        ok, out, _ = wg_exec(["wg", "show", "interfaces"])
        return ok and "wg0" in (out or "")
    ok, out, _ = run_cmd(["ip", "link", "show", "wg0"], timeout=5)
    return ok


def enable_ip_forward():
    if get_mode() == "container":
        return
    run_cmd(["sysctl", "-w", "net.ipv4.ip_forward=1"], timeout=5)
    try:
        os.makedirs("/etc/sysctl.d", exist_ok=True)
        with open("/etc/sysctl.d/99-fn-wg-web.conf", "w", encoding="utf-8") as f:
            f.write("net.ipv4.ip_forward = 1\n")
    except Exception:
        pass


_APPLY_LOCK = threading.Lock()  # 串行化「写配置 + 应用」，不与 STATE_LOCK 嵌套


def _syncconf_container(state):
    """容器内热加载 wg0.conf（不重启容器）。失败时调用方回退为 restart。"""
    cmd = "wg syncconf wg0 <(wg-quick strip %s)" % CONTAINER_CONF_PATH
    return wg_exec(["bash", "-lc", cmd], timeout=25)


def apply_config(state, restart=False):
    """写入 wg0.conf 并应用。

    restart=False（默认）：容器内 `wg syncconf` 热加载，客户端增删/启停不再
    断连全部在线客户端，也不再固定等待 3 秒（审查报告 M11）。
    restart=True：端口/网段/MTU/DNS/NAT 等接口级参数变化时必须重启容器。
    """
    if get_mode() == "mock":
        log("[mock] 跳过真实接口操作")
        return True, "mock mode: 未执行真实接口操作"
    if get_mode() == "not_deployed":
        # 0.6.6 起容器由 fnOS 按 compose 托管：应用刚装好、容器还没创建时没有
        # 可作用的运行时，这里只把 wg0.conf 落盘，等应用启动/「部署容器」后生效。
        try:
            write_conf(state)
        except RuntimeError as e:
            return False, str(e)
        return True, "配置已保存；容器尚未创建，应用启动时会自动创建并生效"
    with _APPLY_LOCK:
        container_mode = get_mode() == "container"
        # 先确保容器在运行：容器模式写配置走 docker cp（见 write_conf），
        # 容器停着时没有可用的写入通道。
        if container_mode and not container_running():
            ok, out, err = run_cmd(["docker", "start", CONTAINER_NAME], timeout=30)
            if not ok:
                return False, err or "容器启动失败"
            time.sleep(2)
            _reclaim_conf_owner()
        try:
            write_conf(state)
        except RuntimeError as e:
            return False, str(e)
        if container_mode:
            if not restart:
                ok, out, err = _syncconf_container(state)
                if ok:
                    return True, "配置已热加载（wg syncconf），在线客户端未断线"
                log("syncconf 失败，回退为重启容器：%s" % (err or out))
            ok, out, err = run_cmd(["docker", "restart", CONTAINER_NAME], timeout=60)
            if not ok:
                return False, err or "容器重启失败"
            time.sleep(3)
            _reclaim_conf_owner()
            return True, "容器已重启，配置已生效"
        enable_ip_forward()
        if iface_exists():
            ok, out, err = run_cmd(
                ["bash", "-c", "wg syncconf wg0 <(wg-quick strip wg0)"], timeout=20
            )
            if ok:
                return True, "syncconf 已应用"
            ok2, out2, err2 = run_cmd(["wg", "setconf", "wg0", CONF_FILE], timeout=20)
            if ok2:
                return True, "setconf 已应用"
            return False, err2 or err or "应用配置失败"
        ok, out, err = run_cmd(["wg-quick", "up", "wg0"], timeout=30)
        if ok:
            return True, "接口已启动"
        return False, err or out or "wg-quick up 失败"


def stop_iface():
    if get_mode() == "container":
        run_cmd(["docker", "stop", CONTAINER_NAME], timeout=30)
        return True
    if get_mode() == "mock":
        return True
    run_cmd(["wg-quick", "down", "wg0"], timeout=20)
    return True


# ---------------------------------------------------------------------------
# 容器部署
# ---------------------------------------------------------------------------

def build_docker_cmd(state, config_dir):
    """构建 docker run 命令。"""
    s = state["settings"]
    subnet = ipaddress_ip_network(s["subnet"])
    # linuxserver/wireguard 镜像 INTERNAL_SUBNET 预期完整 CIDR（如 10.13.13.0/24）
    internal_subnet = str(subnet)
    endpoint = (s.get("endpoint") or "").strip() or "auto"
    dns = (s.get("dns") or "").strip() or "auto"
    keepalive = int(s.get("keepalive") or DEFAULT_KEEPALIVE)
    port = int(s.get("port") or DEFAULT_PORT)
    cmd = [
        "docker", "run", "-d",
        "--name", CONTAINER_NAME,
        "--cap-add=NET_ADMIN",
        "--cap-add=SYS_MODULE",
        "-e", "PUID=0",
        "-e", "PGID=0",
        "-e", "TZ=%s" % (os.environ.get("TZ", "Asia/Shanghai")),
        "-e", "SERVERURL=%s" % endpoint,
        "-e", "SERVERPORT=%d" % port,
        "-e", "PEERS=0",
        "-e", "PEERDNS=%s" % dns,
        "-e", "INTERNAL_SUBNET=%s" % internal_subnet,
        "-e", "ALLOWEDIPS=0.0.0.0/0, ::/0",
        "-e", "PERSISTENTKEEPALIVE_PEERS=",
        "-e", "LOG_CONFS=false",
        "-p", "%d:51820/udp" % port,
        "-v", "%s:/config" % config_dir,
        "-v", "/lib/modules:/lib/modules:ro",
        "--sysctl", "net.ipv4.conf.all.src_valid_mark=1",
        "--sysctl", "net.ipv4.ip_forward=1",
        "--restart", "unless-stopped",
        CONTAINER_IMAGE,
    ]
    return cmd


def read_conf_private_key(path):
    """从 wg0.conf 解析 PrivateKey。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line.startswith("PrivateKey"):
                    return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return ""


# ---------------------------------------------------------------------------
# Docker Compose（官方 docker-project 资源声明用的编排文件）
# ---------------------------------------------------------------------------

_COMPOSE_CMD = []


def compose_cmd():
    """返回 compose 命令前缀（list）；docker compose 不可用时返回 []。

    优先 `docker compose`（Docker 20.10+ 自带插件），退化为独立的
    `docker-compose`。compose 文件不存在时同样返回 []，调用方回退到 `docker run`。
    """
    if _COMPOSE_CMD:
        return _COMPOSE_CMD[0]
    result = []
    if os.path.isfile(COMPOSE_FILE):
        d = docker_bin()
        if d and os.path.exists(d):
            ok, _out, _err = run_cmd([d, "compose", "version"], timeout=15)
            if ok:
                result = [d, "compose"]
        if not result:
            dc = shutil.which("docker-compose")
            if dc:
                result = [dc]
    if not result:
        log("未检测到 docker compose，容器将退化为 docker run 方式创建")
    _COMPOSE_CMD.append(result)
    return result


def _env_value(value):
    """按 .env 规则给值加引号（compose 会去掉外层引号）。"""
    s = str(value)
    if re.search(r"[^A-Za-z0-9_./:@%+=~,-]", s):
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return s


def write_compose_env(state, config_dir):
    """生成 compose 的 .env（端口/网段/Endpoint/DNS/配置目录/时区）。

    文件落在 `${TRIM_APPDEST}/docker/.env`，与 docker-compose.yaml 同目录，
    fnOS 与应用自身执行 compose 时都会读到它。
    """
    s = state.get("settings") or {}
    lines = [
        "# 由 fn-wg-web 自动生成：改设置后会被覆盖，请勿手工编辑。",
        "WG_IMAGE=%s" % _env_value(CONTAINER_IMAGE),
        "WG_CONTAINER_NAME=%s" % _env_value(CONTAINER_NAME),
        "WG_PORT=%d" % int(s.get("port") or DEFAULT_PORT),
        "WG_SUBNET=%s" % _env_value(s.get("subnet") or DEFAULT_SUBNET),
        "WG_ENDPOINT=%s" % _env_value((s.get("endpoint") or "").strip()),
        "WG_DNS=%s" % _env_value((s.get("dns") or "").strip()),
        "WG_CONFIG_DIR=%s" % _env_value(config_dir),
        "WG_TZ=%s" % _env_value(os.environ.get("TZ") or "Asia/Shanghai"),
        "WG_MODULES_PATH=/lib/modules",
        "",
    ]
    os.makedirs(os.path.dirname(COMPOSE_ENV_FILE), exist_ok=True)
    tmp = COMPOSE_ENV_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    os.chmod(tmp, 0o600)
    os.replace(tmp, COMPOSE_ENV_FILE)
    return COMPOSE_ENV_FILE


def compose_up(state, config_dir):
    """用 compose 创建/更新容器（返回 (ok, detail)）。"""
    cb = compose_cmd()
    if not cb:
        return False, "docker compose 不可用"
    write_compose_env(state, config_dir)
    ok, out, err = run_cmd(
        cb + ["-f", COMPOSE_FILE, "-p", COMPOSE_PROJECT, "up", "-d", "--remove-orphans"],
        timeout=300,
    )
    return ok, (err or out or "").strip()


def compose_down():
    """停止并移除 compose 项目（容器 + 网络），失败不抛异常。"""
    cb = compose_cmd()
    if not cb:
        return False
    ok, _out, _err = run_cmd(
        cb + ["-f", COMPOSE_FILE, "-p", COMPOSE_PROJECT, "down", "--remove-orphans"],
        timeout=120,
    )
    return ok


def container_owned_by_compose(name=CONTAINER_NAME):
    """容器是否由本应用的 compose 项目创建（用于升级时识别旧版 docker run 容器）。"""
    ok, out, _err = run_cmd(
        ["docker", "inspect", "--format",
         '{{index .Config.Labels "com.docker.compose.project"}}', name],
        timeout=10,
    )
    return ok and (out or "").strip() == COMPOSE_PROJECT


def deploy_container(state, config_dir, pull=True):
    """部署 linuxserver/wireguard 容器（先部署容器，容器就绪后再生成密钥）。"""
    ok_docker, docker_detail = docker_probe()
    if not ok_docker:
        raise RuntimeError(docker_detail)
    # 0. 严格校验挂载目录：必须是允许根（DATA_DIR 或 /vol*）之下的真实子目录，
    #    且不含符号链接逃逸。原实现接受任意宿主机路径并 os.makedirs + 以 root
    #    挂进带 NET_ADMIN/SYS_MODULE 的容器（审查报告 P0-6）。
    config_dir = validate_config_dir((config_dir or "").strip() or default_config_dir())
    # 0.6.6 起容器由 compose/docker-project 管理：已存在时不再报错，而是按新参数
    # 重建（compose up 会自动 recreate），配置目录里的数据保留。
    if container_exists():
        log("检测到已存在的容器 %s，将按当前设置重建" % CONTAINER_NAME)

    # ---- 第一步：部署 Docker 容器（不涉及密钥） ----
    # 1. 创建配置目录（容器挂载需要，仅建目录不写配置）
    try:
        os.makedirs(os.path.join(config_dir, "wg_confs"), exist_ok=True)
    except OSError as e:
        raise RuntimeError(
            "无法创建配置目录 %s：%s。应用以普通用户运行，请改用应用数据目录下的路径"
            "（默认 %s），或在 fnOS 中为该共享目录授予应用读写权限。"
            % (config_dir, e, DEFAULT_CONFIG_DIR)
        )
    # 创建后再校验一次：防止校验与创建之间目录被替换成符号链接（TOCTOU）。
    # 规范化后的真实路径若已逃逸出允许根，validate_config_dir 会抛 ValueError。
    config_dir = validate_config_dir(config_dir)
    state["container"]["config_dir"] = config_dir
    state["container"]["deployed"] = False
    owned = state["container"].setdefault("owned_dirs", [])
    if config_dir not in owned:
        owned.append(config_dir)
    save_state(state)

    # 2. 拉取镜像（可选）。镜像名固定为官方全名 linuxserver/wireguard:latest，
    #    由 Docker 守护进程的 registry-mirrors 透明加速——应用不做任何地址替换，
    #    也不支持「自定义镜像地址」，避免用户填一半地址又回落官方源。
    if pull:
        log("拉取镜像 %s ..." % CONTAINER_IMAGE)
        ok, out, err = run_cmd(["docker", "pull", CONTAINER_IMAGE], timeout=600)
        if not ok:
            detail = (err or out or "").strip()
            raise RuntimeError(
                "镜像拉取失败：%s%s" % (detail or "网络异常", explain_pull_error(detail)))
    else:
        ok, out, err = run_cmd(
            ["docker", "image", "inspect", "--format", "{{.Id}}", CONTAINER_IMAGE], timeout=15)
        if not ok:
            raise RuntimeError(
                "本地没有镜像 %s。请先在能上网的机器上执行 "
                "docker save %s -o wg.tar，把 wg.tar 拷到本机后执行 docker load -i wg.tar；"
                "或者勾选「拉取镜像」让本机自行下载。"
                % (CONTAINER_IMAGE, CONTAINER_IMAGE))
        log("使用本地已有镜像 %s，跳过拉取" % CONTAINER_IMAGE)

    # 3. 创建/更新容器：优先用 compose（docker-project 资源声明，fnOS 也用它管理
    #    应用启停）；compose 不可用时退回 docker run。
    used_compose = False
    cb = compose_cmd()
    if cb:
        if container_exists() and not container_owned_by_compose():
            # 0.6.5 及更早版本用 docker run 创建的同名容器没有 compose 标签，
            # compose 会因容器名冲突报错 —— 先移除（配置数据在宿主目录，不受影响）。
            log("移除旧版 docker run 容器，改用 compose 管理")
            run_cmd(["docker", "rm", "-f", CONTAINER_NAME], timeout=60)
        ok, detail = compose_up(state, config_dir)
        if not ok:
            raise RuntimeError(
                "容器创建失败（docker compose）：%s。可尝试在 fnOS 应用中心停止再启动本应用，"
                "或确认 docker compose 插件可用。" % (detail or "未知错误"))
        used_compose = True
    else:
        cmd = build_docker_cmd(state, config_dir)
        ok, out, err = run_cmd(cmd, timeout=120)
        if not ok:
            raise RuntimeError("容器创建失败：%s" % (err or out or "docker run 失败"))
    log("容器已创建（%s）" % ("docker compose" if used_compose else "docker run"))

    # 4. 等待容器就绪
    for _ in range(10):
        time.sleep(1)
        if container_running():
            break
    if not container_running():
        ok, logs, _ = run_cmd(["docker", "logs", "--tail", "30", CONTAINER_NAME], timeout=8)
        raise RuntimeError("容器未正常运行，最近日志：%s" % (logs or "无"))
    log("Docker 容器已就绪: %s" % CONTAINER_NAME)
    # 镜像启动时会 chown -R /config（PUID=0），把属主交还应用用户，
    # 否则后续宿主机侧写/删都会 EACCES。
    _reclaim_conf_owner()

    # ---- 第二步：容器安装完成后生成/同步密钥 ----
    # 5. 若容器已自动生成 wg0.conf（镜像 server 模式行为），直接接管其密钥
    actual_conf = os.path.join(config_dir, "wg_confs", "wg0.conf")
    actual_priv = read_conf_private_key(actual_conf)
    if actual_priv and is_valid_key(actual_priv):
        log("接管容器已生成的服务器密钥")
        state["server_private_key"] = actual_priv
        state["server_public_key"] = derive_pub(actual_priv)
    elif is_valid_key(state.get("server_private_key")):
        # 6. 升级/重装场景：state 已保存有效密钥 → 复用，保证客户端配置继续有效
        log("复用已保存的服务器密钥（升级/重装保留配置）")
    else:
        # 7. 全新部署：由应用生成密钥并写入 wg0.conf，重启容器生效
        log("生成新的服务器密钥...")
        state["server_private_key"] = gen_key()
        state["server_public_key"] = derive_pub(state["server_private_key"])
    net = ipaddress_ip_network(state["settings"]["subnet"])
    state["server_ip"] = str(net.network_address + 1)
    state["config_dirty"] = True
    save_state(state)
    # 7. 写入完整 wg0.conf（含服务器密钥与现有 [Peer] 段）并应用
    ok, msg = apply_config(state)
    if not ok:
        raise RuntimeError("写入服务器配置失败：%s" % msg)
    state["container"]["deployed"] = True
    state["config_dirty"] = False
    save_state(state)
    log("密钥生成完成，配置已应用到容器: %s (config=%s)" % (CONTAINER_NAME, config_dir))
    return config_dir


def remove_container(state):
    """移除容器（保留 config_dir 数据）。

    注意：容器由 docker-project 资源声明，fnOS 在应用启动时会重新创建它；
    本操作等价于「立即停止并移除」，重启应用后会按 .env 里的参数重建。
    """
    if container_exists() and container_owned_by_compose():
        compose_down()
    if container_exists():
        run_cmd(["docker", "rm", "-f", CONTAINER_NAME], timeout=60)
    state["container"]["deployed"] = False
    save_state(state)
    log("容器已移除（配置数据保留在映射目录）")


def restart_container():
    if not container_exists():
        raise RuntimeError("容器不存在")
    ok, out, err = run_cmd(["docker", "restart", CONTAINER_NAME], timeout=60)
    if not ok:
        raise RuntimeError("容器重启失败：%s" % (err or out))
    time.sleep(2)
    return True


# ---------------------------------------------------------------------------
# 客户端管理
# ---------------------------------------------------------------------------

def next_client_ip(net, peers):
    """从网段第 2 个地址开始分配未占用的 IP。"""
    base = net.network_address + 1  # 服务器
    used = set()
    for p in peers:
        try:
            used.add(int(ipaddress_ip_address(p["ip"])))
        except Exception:
            pass
    idx = 1
    while True:
        candidate = base + idx
        if candidate >= net.broadcast_address:
            raise RuntimeError("网段地址已用尽")
        if int(candidate) not in used:
            return str(candidate)
        idx += 1


def reallocate_peer_ips(subnet, peers):
    """网段变更后为新网段内的每个客户端重新分配 IP（.1 留给服务器）。"""
    net = ipaddress_ip_network(subnet)
    used = {int(net.network_address) + 1}
    result = []
    for _p in peers:
        candidate = int(net.network_address) + 2
        while candidate in used:
            candidate += 1
        if candidate >= int(net.broadcast_address):
            raise RuntimeError("新网段地址不足")
        used.add(candidate)
        result.append(str(ipaddress_ip_address(candidate)))
    return result


_PEER_ID_RE = re.compile(r"^[0-9a-f]{6,32}$")
_PEER_MAX = 200


def sanitize_imported_peers(peers_in, state):
    """校验并规范化导入的客户端列表（0.5.0）。

    原实现把 imported["peers"] 原样写进 state：id 可含任意字符（前端把它拼进
    data-id 属性 → 存储型 XSS）、ip 可越界/重复/占用服务器地址、pub/priv 不校验，
    随后 build_wg0_conf 把未经校验的值写进内核配置。这里逐条拒绝非法数据。
    """
    if not isinstance(peers_in, list):
        raise ValueError("peers 字段必须是数组")
    if len(peers_in) > _PEER_MAX:
        raise ValueError("客户端数量超出上限（%d）" % _PEER_MAX)
    net = ipaddress_ip_network(state["settings"]["subnet"])
    first, last = int(net.network_address), int(net.broadcast_address)
    server_ip = state.get("server_ip") or str(net.network_address + 1)
    used_ips = {server_ip}
    used_names, used_ids = set(), set()
    out = []
    for idx, p in enumerate(peers_in):
        if not isinstance(p, dict):
            raise ValueError("第 %d 个客户端数据格式错误" % (idx + 1))
        name = validate_peer_name(str(p.get("name") or ("client-%d" % (idx + 1))))
        if name in used_names:
            raise ValueError("客户端名称重复：%s" % name)
        used_names.add(name)
        ip = str(p.get("ip") or "").strip()
        try:
            addr = ipaddress_ip_address(ip)
        except Exception:
            raise ValueError("客户端 %s 的 IP 格式不正确" % name)
        if addr.version != 4 or not (first < int(addr) < last) or int(addr) == int(ipaddress_ip_address(server_ip)):
            raise ValueError("客户端 %s 的 IP 不能是网络地址、广播地址或服务器地址" % name)
        if ip in used_ips:
            raise ValueError("客户端 %s 的 IP 与其他客户端重复" % name)
        used_ips.add(ip)
        pub = str(p.get("public_key") or p.get("pub") or "").strip()
        if not is_valid_key(pub):
            raise ValueError("客户端 %s 的公钥格式不正确" % name)
        priv = str(p.get("private_key") or p.get("priv") or "").strip()
        if priv and not is_valid_key(priv):
            raise ValueError("客户端 %s 的私钥格式不正确" % name)
        pid = str(p.get("id") or "").strip().lower()
        if not _PEER_ID_RE.match(pid) or pid in used_ids:
            pid = uuid.uuid4().hex[:8]
        used_ids.add(pid)
        route = p.get("route") or {"mode": "full", "cidr": ""}
        if not isinstance(route, dict) or route.get("mode") not in ("full", "split"):
            raise ValueError("客户端 %s 的路由配置不正确" % name)
        cidr = str(route.get("cidr") or "").strip()
        if route.get("mode") == "split":
            try:
                ipaddress_ip_network(cidr, strict=False)
            except Exception:
                raise ValueError("客户端 %s 的分流网段格式不正确" % name)
        else:
            cidr = ""
        try:
            created_at = int(p.get("created_at") or 0) or int(time.time())
        except (TypeError, ValueError):
            created_at = int(time.time())
        out.append({
            "id": pid,
            "name": name,
            "ip": ip,
            "public_key": pub,
            "private_key": priv,
            "enabled": bool(p.get("enabled", True)),
            "created_at": created_at,
            "route": {"mode": route["mode"], "cidr": cidr},
        })
    return out


def build_client_config(state, peer):
    """生成客户端配置；路由由 peer 的 route 字段决定（full=全量 / split=分流）。"""
    s = state["settings"]
    host, source = client_endpoint(state)
    port = int(s.get("port") or DEFAULT_PORT)
    route = peer.get("route") or {}
    if route.get("mode") == "split" and route.get("cidr"):
        allowed = route["cidr"]
    else:
        allowed = "0.0.0.0/0, ::/0"
    lines = []
    if source == "lan":
        lines.append("# 注意：Endpoint 自动探测到的是内网地址 %s，只能在同一内网使用；" % host)
        lines.append("# 如需外网连接，请到「网络设置」把公网 IP / 域名填写清楚。")
    elif source == "placeholder":
        lines.append("# 注意：未能自动探测公网地址，Endpoint 仍是占位符；")
        lines.append("# 请到「网络设置」填写公网 IP / 域名后重新下载本配置。")
    elif source == "public":
        lines.append("# Endpoint 为自动探测到的公网地址；若使用 DDNS 域名，建议在「网络设置」里显式填写。")
    lines.append("[Interface]")
    lines.append("PrivateKey = %s" % peer["private_key"])
    lines.append("Address = %s/%s" % (peer["ip"], ipaddress_ip_network(s["subnet"]).prefixlen))
    mtu = int(s.get("mtu") or 1280)
    if mtu > 0:
        lines.append("MTU = %d" % mtu)
    dns = (s.get("dns") or "").strip()
    if dns:
        lines.append("DNS = %s" % dns)
    lines.append("")
    lines.append("[Peer]")
    lines.append("PublicKey = %s" % state["server_public_key"])
    lines.append("Endpoint = %s:%d" % (host, port))
    lines.append("AllowedIPs = %s" % allowed)
    lines.append("PersistentKeepalive = %d" % int(s.get("keepalive") or DEFAULT_KEEPALIVE))
    lines.append("")
    return "\n".join(lines)


def _alloc_peer(state, name, route=None):
    """内部辅助：在内存中分配一个客户端（不写盘、不应用）。

    供单次与批量创建共用：避免批量创建时每个客户端都触发一次容器重启。
    返回 (peer, error)，name 重复等校验失败时 peer 为 None 且 error 非空。
    """
    try:
        name = validate_peer_name(name)
    except ValueError as e:
        return None, str(e)
    for p in state["peers"]:
        if p.get("name") == name:
            return None, "客户端名称已存在"
    try:
        priv = gen_key()
        pub = derive_pub(priv)
    except RuntimeError as e:
        return None, str(e)
    net = ipaddress_ip_network(state["settings"]["subnet"])
    ip = next_client_ip(net, state["peers"])
    peer = {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "public_key": pub,
        "private_key": priv,
        "ip": ip,
        "created_at": int(time.time()),
        "enabled": True,
        "route": route or {"mode": "full", "cidr": ""},
        # 累计流量（state_version 3）：rx/tx 是跨容器重启的累计值，
        # last_rx/last_tx 是上一次采样到的接口计数，用于计算增量。
        "traffic": {"rx": 0, "tx": 0, "last_rx": 0, "last_tx": 0,
                    "since": int(time.time())},
    }
    return peer, None


def create_peer(state, name, route=None):
    """创建单个客户端并立即应用（容器重启生效）。"""
    peer, err = _alloc_peer(state, name, route)
    if err:
        raise ValueError(err)
    state["peers"].append(peer)
    save_state(state)
    ok, msg = apply_config(state)
    if ok:
        state["config_dirty"] = False
        save_state(state)
    return peer, ok, msg


def batch_create_peers(state, count, name_prefix, route=None):
    """批量生成客户端；一次性写入配置并应用，避免逐个重启容器。
    返回 (created, errors)，errors 为 [(name, msg), ...] 形式的失败明细（Bug 5）。
    """
    count = int(count or 1)
    if count < 1 or count > 50:
        raise ValueError("批量数量必须在 1-50 之间")
    name_prefix = (name_prefix or "").strip() or "client"
    try:
        name_prefix = validate_peer_name(name_prefix)
    except ValueError as e:
        raise ValueError("名称前缀不合法：%s" % e)
    if len(name_prefix) > 20:
        raise ValueError("名称前缀过长（最多 20 字符）")
    created = []
    errors = []  # Bug 5：记录每个失败明细
    for i in range(count):
        name = "%s-%02d" % (name_prefix, i + 1)
        peer, err = _alloc_peer(state, name, route)
        if err:
            errors.append((name, err))
            continue  # 继续尝试后续，不静默 break
        state["peers"].append(peer)
        created.append(peer)
    if created:
        save_state(state)
        # 批量创建仅在最后统一应用一次，避免逐个 docker restart
        ok, msg = apply_config(state)
        if ok:
            state["config_dirty"] = False
            save_state(state)
        log("批量创建 %d 个客户端（失败 %d 个）并应用：%s" % (
            len(created), len(errors), "成功" if ok else msg))
    return created, errors


def delete_peer(state, peer_id):
    peer = next((p for p in state["peers"] if p["id"] == peer_id), None)
    if not peer:
        raise ValueError("客户端不存在")
    state["peers"] = [p for p in state["peers"] if p["id"] != peer_id]
    save_state(state)
    ok, msg = apply_config(state)
    if ok:
        state["config_dirty"] = False
        save_state(state)
    return peer, ok, msg


def rename_peer(state, peer_id, new_name):
    """重命名客户端（仅修改名称，不涉及密钥/IP，无需重启容器）。"""
    new_name = validate_peer_name(new_name)
    peer = next((p for p in state["peers"] if p["id"] == peer_id), None)
    if not peer:
        raise ValueError("客户端不存在")
    for p in state["peers"]:
        if p["id"] != peer_id and p.get("name") == new_name:
            raise ValueError("客户端名称已存在")
    old_name = peer["name"]
    peer["name"] = new_name
    save_state(state)
    return peer, old_name


def toggle_peer(state, peer_id):
    """切换客户端启用/停用状态（停用的客户端从 wg0.conf 中移除，重启容器生效）。"""
    peer = next((p for p in state["peers"] if p["id"] == peer_id), None)
    if not peer:
        raise ValueError("客户端不存在")
    peer["enabled"] = not peer.get("enabled", True)
    save_state(state)
    ok, msg = apply_config(state)
    if ok:
        state["config_dirty"] = False
        save_state(state)
    return peer, ok, msg


# ---------------------------------------------------------------------------
# 实时状态
# ---------------------------------------------------------------------------

def read_wg_dump():
    """解析 `wg show wg0 dump`，返回 {public_key: {...}}。

    dump 输出格式（tab 分隔）：
      接口行 4 列:  private_key  public_key  listen_port  fwmark
      peer 行 8 列:  public_key  preshared_key  endpoint  allowed_ips
                     latest_handshake  rx_bytes  tx_bytes  persistent_keepalive
    注意 peer 行第一个字段就是公钥本身，没有 "peer" 前缀标记。
    """
    ok, out, _ = wg_exec(["wg", "show", "wg0", "dump"])
    peers = {}
    if not ok:
        return peers
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 8:
            continue  # 接口行只有 4 列，跳过
        pub = parts[0]
        if not is_valid_key(pub):
            continue
        endpoint = parts[2]
        if endpoint in ("(none)", "(null)", ""):
            endpoint = ""
        peers[pub] = {
            "endpoint": endpoint,
            "allowed_ips": parts[3],
            "handshake": parts[4],
            "rx": parts[5],
            "tx": parts[6],
        }
    return peers


def fmt_bytes(v):
    try:
        n = float(v)
    except (TypeError, ValueError):
        return "0 B"
    units = ["B", "KiB", "MiB", "GiB", "TiB"]
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024.0
        i += 1
    if i == 0:
        return "%d B" % int(n)
    return "%.1f %s" % (n, units[i])


def fmt_handshake(ts, now):
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return "从未"
    if ts <= 0:
        return "从未"
    d = now - ts
    if d < 0:
        return "刚刚"
    if d < 60:
        return "%d 秒前" % d
    if d < 3600:
        return "%d 分钟前" % (d // 60)
    if d < 86400:
        return "%d 小时前" % (d // 3600)
    return "%d 天前" % (d // 86400)


def _peer_traffic(peer, now):
    """取出（必要时初始化）某个客户端的累计流量记录。"""
    tr = peer.get("traffic")
    if not isinstance(tr, dict):
        tr = {"rx": 0, "tx": 0, "last_rx": 0, "last_tx": 0, "since": now}
        peer["traffic"] = tr
    return tr


TRAFFIC_SAVE_INTERVAL = 60  # 累计流量最多每 60 秒落盘一次，避免每次轮询都写文件
_traffic_last_save = 0.0


def _maybe_save_traffic(state):
    """把累计流量合并回磁盘（节流 + 只读合并，不会覆盖并发的写接口改动）。

    做法：重新读一遍磁盘状态，只把本进程算出的 traffic 字段贴进去再写回，
    因此同一时间发生的设置/客户端变更不会被旧快照覆盖。
    """
    global _traffic_last_save
    now = time.time()
    if now - _traffic_last_save < TRAFFIC_SAVE_INTERVAL:
        return
    if not STATE_LOCK.acquire(blocking=False):
        return  # 有写接口正在改状态，下一轮再存
    try:
        fresh = load_state()
        by_key = {}
        for p in state.get("peers") or []:
            if isinstance(p, dict) and isinstance(p.get("traffic"), dict):
                by_key[p.get("public_key") or p.get("id")] = p["traffic"]
        for p in fresh.get("peers") or []:
            if not isinstance(p, dict):
                continue
            key = p.get("public_key") or p.get("id")
            if key not in by_key:
                continue
            tr_new = by_key[key]
            tr_old = p.get("traffic") if isinstance(p.get("traffic"), dict) else {}
            try:
                since_new = int(tr_new.get("since") or 0)
                since_old = int(tr_old.get("since") or 0)
            except (TypeError, ValueError):
                since_new = since_old = 0
            # 磁盘上的统计起点更新（例如刚才被「清零」过）就不要用旧快照覆盖
            if since_new >= since_old:
                p["traffic"] = tr_new
        _save_state_unlocked(fresh)
        _traffic_last_save = now
    except Exception as e:  # 统计失败不能影响页面
        log("保存累计流量失败：%s" % e)
    finally:
        STATE_LOCK.release()


def collect_peers_status(state):
    dump = read_wg_dump()
    now = int(time.time())
    changed = False
    result = []
    for p in state["peers"]:
        live = dump.get(p["public_key"], {})
        tr = _peer_traffic(p, now)
        if live:
            # 接口在跑才有计数；接口停着时保持 last_* 不变，避免重启后被当作巨量增量
            for cur_key, last_key, total_key in (("rx", "last_rx", "rx"),
                                                 ("tx", "last_tx", "tx")):
                try:
                    cur = max(0, int(live.get(cur_key) or 0))
                except (TypeError, ValueError):
                    continue
                try:
                    last = max(0, int(tr.get(last_key) or 0))
                except (TypeError, ValueError):
                    last = 0
                # 接口重启后计数会归零：cur < last 说明被重置，本次的 cur 全是新增量
                delta = cur - last if cur >= last else cur
                if delta > 0:
                    tr[total_key] = int(tr.get(total_key) or 0) + delta
                    changed = True
                if cur != last:
                    tr[last_key] = cur
                    changed = True
        handshake = fmt_handshake(live.get("handshake", 0), now)
        online = bool(live.get("handshake")) and (now - int(live.get("handshake", 0) or 0) < 180)
        total_rx = int(tr.get("rx") or 0)
        total_tx = int(tr.get("tx") or 0)
        result.append({
            "id": p["id"],
            "name": p["name"],
            "ip": p["ip"],
            "public_key": p["public_key"],
            "created_at": p["created_at"],
            "enabled": p.get("enabled", True),
            "route": p.get("route") or {"mode": "full", "cidr": ""},
            "endpoint": live.get("endpoint", ""),
            "handshake": handshake,
            "online": online,
            # 本次会话（接口计数，容器重启会归零）
            "rx": fmt_bytes(live.get("rx", 0)),
            "tx": fmt_bytes(live.get("tx", 0)),
            # 累计流量（跨重启持久化）
            "traffic": {
                "rx": total_rx,
                "tx": total_tx,
                "rx_text": fmt_bytes(total_rx),
                "tx_text": fmt_bytes(total_tx),
                "since": int(tr.get("since") or now),
            },
        })
    if changed:
        _maybe_save_traffic(state)
    return result


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------

def _socket_mode():
    """Socket 文件权限：默认 0666（兼容 fnOS 网关的各种运行 uid），可用 WG_SOCKET_MODE 覆盖。

    0.4.x 固定 0777。真正的提权链条（任意宿主目录挂载 + 按请求路径递归删除）已在
    0.5.0 由「配置目录白名单 + owned_dirs」收窄；如需把本机其他用户挡在门外，
    可设 WG_SOCKET_MODE=0660 并配合 WG_SOCKET_STRICT=1。
    """
    raw = os.environ.get("WG_SOCKET_MODE", "").strip()
    if raw:
        try:
            mode = int(raw, 8)
            if 0 <= mode <= 0o777:
                return mode
        except ValueError:
            pass
    return SOCKET_DEFAULT_MODE


def _socket_strict():
    """WG_SOCKET_STRICT=1 时按 uid 白名单拒绝 Socket 连接（默认只告警放行）。"""
    return os.environ.get("WG_SOCKET_STRICT", "").strip().lower() in (
        "1", "true", "yes", "on")


def _socket_allowed_uids(sock_path):
    """允许连接 Socket 的 uid 集合：root、自身、Socket 父目录属主，以及环境变量追加项。"""
    allowed = {0, os.geteuid()}
    try:
        parent = os.path.dirname(os.path.abspath(sock_path)) or "."
        allowed.add(os.stat(parent).st_uid)
    except OSError:
        pass
    for item in os.environ.get("WG_SOCKET_ALLOW_UIDS", "").split(","):
        item = item.strip()
        if item.isdigit():
            allowed.add(int(item))
    return allowed


def _socket_alive(path):
    """探测已有 socket 文件是否仍有进程在监听（避免抢删正在服务的 socket）。"""
    if UnixThreadingHTTPServer is None:
        return False
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(0.3)
        probe.connect(path)
        return True
    except OSError:
        return False
    finally:
        try:
            probe.close()
        except OSError:
            pass


# fnOS 统一网关模式：监听 Unix Socket 的线程化 HTTP 服务（不占用 TCP 端口）。
# 仅当平台支持 AF_UNIX（fnOS/Linux）时可用；Windows 本地开发仅走 --port。
if hasattr(socket, "AF_UNIX"):
    class UnixThreadingHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True
        allowed_uids = {0}

        def verify_request(self, request, client_address):
            """记录本机连接方 uid；默认只告警，WG_SOCKET_STRICT=1 时按白名单拒绝。"""
            try:
                creds = request.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                _pid, uid, _gid = struct.unpack("3i", creds)
            except Exception:
                uid = None
            if uid is None or uid in self.allowed_uids:
                return True
            if _socket_strict():
                log("拒绝来自 uid=%d 的 Socket 连接（WG_SOCKET_STRICT=1，允许列表 %s）"
                    % (uid, sorted(self.allowed_uids)))
                try:
                    request.close()
                except OSError:
                    pass
                return False
            # 默认放行：fnOS 网关进程的 uid 因版本/安装方式而异，硬拒绝会导致
            # 升级后整个面板白屏。这里只告警一次，便于按需收紧。
            if uid not in _socket_warned_uids:
                _socket_warned_uids.add(uid)
                log("注意：Socket 连接来自 uid=%d（不在建议列表 %s 中）；"
                    "如需拒绝请设置 WG_SOCKET_STRICT=1" % (uid, sorted(self.allowed_uids)))
            return True
else:
    UnixThreadingHTTPServer = None


_LOGIN_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>WireGuard 管理器 · 登录</title>
<style nonce="__CSP_NONCE__">
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  background:linear-gradient(135deg,#0f172a 0%,#1e293b 100%);min-height:100vh;display:flex;align-items:center;justify-content:center}
.card{background:rgba(30,41,59,.95);border:1px solid rgba(99,102,241,.2);border-radius:16px;padding:40px 36px;width:380px;max-width:90vw;
  box-shadow:0 20px 60px rgba(0,0,0,.4)}
.logo{display:flex;align-items:center;gap:12px;margin-bottom:28px}
.logo svg{width:36px;height:36px;color:#818cf8;flex-shrink:0}
.logo h1{font-size:20px;color:#e2e8f0;font-weight:600}
.logo p{font-size:12px;color:#94a3b8;margin-top:2px}
.field{margin-bottom:20px}
.field label{display:block;font-size:13px;color:#cbd5e1;margin-bottom:6px}
.field input{width:100%;padding:12px 14px;border:1px solid rgba(148,163,184,.2);border-radius:8px;
  background:rgba(15,23,42,.6);color:#e2e8f0;font-size:15px;outline:none;transition:border .2s}
.field input:focus{border-color:#818cf8}
.field input::placeholder{color:#64748b}
.btn{width:100%;padding:13px;border:none;border-radius:8px;font-size:15px;font-weight:600;cursor:pointer;transition:all .2s}
.btn-primary{background:linear-gradient(135deg,#6366f1,#818cf8);color:#fff}
.btn-primary:hover{opacity:.9;transform:translateY(-1px)}
.btn-primary:disabled{opacity:.5;cursor:not-allowed;transform:none}
.error{color:#f87171;font-size:13px;margin-top:12px;min-height:18px}
.hint{color:#64748b;font-size:12px;margin-top:16px;text-align:center}
.hidden{display:none}
</style>
</head>
<body>
<div class="card">
  <div class="logo">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
      <path d="M12 3v6"/><circle cx="12" cy="12" r="3"/><path d="M12 15v6"/>
      <path d="M5.6 5.6l4.2 4.2"/><path d="M18.4 5.6l-4.2 4.2"/><path d="M5.6 18.4l4.2-4.2"/><path d="M18.4 18.4l-4.2-4.2"/>
    </svg>
    <div>
      <h1>WireGuard 管理器</h1>
      <p>fnOS 可视化 VPN 管理</p>
    </div>
  </div>
  <div id="setupField" class="field hidden">
    <label for="confirmPwd">确认密码</label>
    <input id="confirmPwd" type="password" placeholder="再次输入密码" autocomplete="new-password">
  </div>
  <div class="field">
    <label id="pwdLabel" for="pwd">密码</label>
    <input id="pwd" type="password" placeholder="请输入管理密码" autocomplete="current-password">
  </div>
  <button id="loginBtn" type="button" class="btn btn-primary">登录</button>
  <p id="errMsg" class="error"></p>
  <p class="hint">连续 5 次密码错误将临时锁定，请稍后再试</p>
</div>
<script nonce="__CSP_NONCE__">
(function(){
  "use strict";
  var needSetup = false;
  var mode = "login";
  var pwdEl = document.getElementById("pwd");
  var confirmEl = document.getElementById("confirmPwd");
  var btn = document.getElementById("loginBtn");
  var errEl = document.getElementById("errMsg");
  var idleText = "登录";
  function readCookie(n){
    var m = document.cookie.match(new RegExp("(?:^|; )" + n + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }
  function setBusy(busy, text){
    btn.disabled = !!busy;
    btn.textContent = busy ? "请稍候..." : (text || idleText);
  }
  fetch("api/auth/status", {cache: "no-store"}).then(function(r){ return r.json(); }).then(function(d){
    if (d && d.need_setup && !d.authed) {
      needSetup = true;
      mode = "setup";
      idleText = "设置密码并登录";
      document.getElementById("pwdLabel").textContent = "设置密码";
      pwdEl.placeholder = "设置管理密码（至少 8 位）";
      pwdEl.autocomplete = "new-password";
      document.getElementById("setupField").classList.remove("hidden");
      btn.textContent = idleText;
    } else if (d && d.auth_enabled === false && d.authed) {
      location.reload();
    }
  }).catch(function(){});
  function doSubmit(){
    var pwd = pwdEl.value;
    errEl.textContent = "";
    if (!pwd) { errEl.textContent = "请输入密码"; return; }
    if (mode === "setup") {
      if (pwd !== confirmEl.value) { errEl.textContent = "两次输入的密码不一致"; return; }
      if (pwd.length < 8) { errEl.textContent = "密码长度至少 8 位"; return; }
    }
    setBusy(true);
    var url = mode === "setup" ? "api/auth/setup" : "api/auth/login";
    fetch(url, {
      method: "POST",
      cache: "no-store",
      headers: {"Content-Type": "application/json", "X-CSRF-Token": readCookie("wg_csrf")},
      body: JSON.stringify({password: pwd})
    }).then(function(r){
      if (r.status === 403) { throw new Error("CSRF 校验失败，请刷新页面后重试"); }
      if (r.status === 429) { throw new Error("尝试过于频繁，请稍后再试"); }
      return r.json();
    }).then(function(d){
      if (d && d.ok) { location.reload(); return; }
      errEl.textContent = (d && d.error) || "操作失败";
      setBusy(false);
    }).catch(function(e){
      errEl.textContent = (e && e.message) || "网络错误，请重试";
      setBusy(false);
    });
  }
  btn.addEventListener("click", doSubmit);
  pwdEl.addEventListener("keydown", function(e){
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); doSubmit(); }
  });
  confirmEl.addEventListener("keydown", function(e){
    if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); doSubmit(); }
  });
})();
</script>
</body>
</html>
"""


_HTTP_CODES = {
    400: "bad_request", 401: "unauthenticated", 403: "csrf", 404: "not_found",
    405: "method_not_allowed", 413: "payload_too_large", 415: "unsupported_media_type",
    429: "rate_limited", 500: "server_error",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "fn-wg-web/" + VERSION
    # 与 0.4.x 保持一致用 HTTP/1.0（每个响应结束后关连接）。0.5.0 改成 HTTP/1.1
    # keep-alive 后，fnOS 统一网关等待 EOF 读不到结束标记，直接白屏。
    protocol_version = "HTTP/1.0"

    # ---- 辅助 ----
    @staticmethod
    def _security_headers():
        # X-Frame-Options / frame-ancestors 必须是 SAMEORIGIN / 'self'：
        # fnOS 桌面是把应用放进**同源 iframe** 里打开的（统一网关 /app/fn-wg-web），
        # 早前设成 DENY / 'none' 会直接让 iframe 变成白屏（浏览器拒绝渲染被框住的文档）。
        return [
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "SAMEORIGIN"),
            ("Referrer-Policy", "same-origin"),
            ("Cross-Origin-Opener-Policy", "same-origin"),
            ("Cross-Origin-Resource-Policy", "same-origin"),
            ("Content-Security-Policy", getattr(
                Handler, "_csp_default",
                "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                "form-action 'self'; frame-ancestors 'self'")),
            ("Cache-Control", "no-store"),
        ]

    def send_header(self, keyword, value):
        """去重：安全头由 end_headers 统一补发，业务代码重复设置时不产生重复头。"""
        sent = getattr(self, "_sent_headers", None)
        if sent is None:
            sent = self._sent_headers = set()
        low = keyword.lower()
        if low in sent and low != "set-cookie":
            return
        sent.add(low)
        BaseHTTPRequestHandler.send_header(self, keyword, value)

    def end_headers(self):
        """统一收尾：安全响应头 + 双提交 CSRF Cookie（0.5.0）。

        CSRF Cookie 故意不是 HttpOnly —— 前端 JS 需要读取它放进 X-CSRF-Token
        头；跨站页面受同源策略限制既读不到也改不了它，这正是双提交校验的前提。

        另外强制 `Connection: close`：fnOS 统一网关读 Unix Socket 时按「读到 EOF
        才算响应结束」处理，0.5.0 把 protocol_version 提到 HTTP/1.1 后连接不再关闭，
        网关会一直等待 → iframe 白屏。这里与 0.4.x 行为对齐，每个响应都关连接。
        """
        csp = getattr(self, "_csp_override", None)
        for k, v in self._security_headers():
            if k == "Content-Security-Policy" and csp:
                v = csp
            self.send_header(k, v)
        try:
            if self.command in ("GET", "POST") and not _get_cookie(self, _CSRF_COOKIE):
                self.send_header(
                    "Set-Cookie",
                    "%s=%s; Path=/; SameSite=Lax" % (_CSRF_COOKIE, secrets.token_hex(16)))
        except Exception:
            pass
        self.send_header("Connection", "close")
        self.close_connection = True
        BaseHTTPRequestHandler.end_headers(self)

    def _json(self, obj, code=200, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _drain_body(self):
        """提前返回错误响应时丢弃未读的请求体，避免残留字节被当成下一个请求。"""
        if getattr(self, "_body_consumed", False):
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return
        if 0 < length <= MAX_BODY:
            try:
                self.rfile.read(length)
            except Exception:
                pass
        self._body_consumed = True

    @staticmethod
    def _bool(raw):
        """宽松布尔解析：'false'/'0'/'no' 视为 False（原实现用 bool() 会全部为 True）。"""
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        return str(raw).strip().lower() in ("1", "true", "yes", "on")

    def _err(self, http_code, error, code=None, headers=None):
        """统一错误响应：HTTP 状态 + 稳定机器码（前端据此区分"未登录"与"密码错"）。"""
        self._drain_body()
        self._json({"ok": False, "error": error,
                    "code": code or _HTTP_CODES.get(http_code, "error")},
                   http_code, headers)

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        # Bug 14：拒绝过大的请求体，防止内存耗尽
        if length > MAX_BODY:
            self._err(413, "请求体过大（>%d MB）" % (MAX_BODY // (1024 * 1024)))
            raise _BodyTooLarge()  # 由 do_POST/PUT/DELETE 统一捕获
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            # 关键：只接受 JSON。HTML 表单无法构造该 Content-Type，这条规则本身
            # 就挡住了绝大多数跨站简单请求（与 CSRF 令牌互为纵深防御）。
            self._err(415, "请求体必须为 application/json")
            raise _BodyTooLarge()
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            self._body_consumed = True
            self._err(400, "请求体不是合法的 JSON")
            raise _BodyTooLarge()
        self._body_consumed = True
        return data if isinstance(data, dict) else {}

    def _bad(self, msg):
        self._err(400, msg)

    def _norm_path(self, raw):
        """剥离 fnOS 统一网关前缀，得到应用内部路径（兼容网关 /app/fn-wg-web 与直连两种模式）。"""
        p = raw.rstrip("/") or "/"
        if GW_PREFIX and p.startswith(GW_PREFIX):
            p = p[len(GW_PREFIX):]
            if not p:
                p = "/"
        return p

    # ---- 路由 ----
    def do_GET(self):
        try:
            return self._do_get_safe()
        except Exception as e:
            log("do_GET 异常: %s %s" % (self.path, e))
            try:
                self._json({"ok": False, "error": "服务器内部错误"}, 500)
            except Exception:
                pass

    def _do_get_safe(self):
        parsed = urlparse(self.path)
        raw_path = parsed.path
        # fnOS 统一网关：前缀裸路径（/app/fn-wg-web，无尾斜杠）302 到带尾斜杠，
        # 保证相对资源（style.css / app.js / api/...）在网关挂载点下解析正确。
        if GW_PREFIX and raw_path == GW_PREFIX:
            self.send_response(302)
            self.send_header("Location", GW_PREFIX + "/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        path = self._norm_path(raw_path)

        # 免认证健康检查：排查「面板白屏」时用来判断服务是否真的在运行、代码是不是新版本。
        # 只暴露版本/模式/pid/运行时长，不涉及任何配置或密钥，因此不需要登录。
        if path == "/__ping":
            body = ("ok fn-wg-web version=%s mode=%s pid=%d uptime=%ds "
                    "auth_enabled=%s\n" % (
                        VERSION, "mock" if is_mock() else "real", os.getpid(),
                        max(0, int(time.time() - _BOOT_TS)),
                        "yes" if auth_enabled(load_state()) else "no")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        # 无需认证的 API 路由
        if path == "/api/auth/status":
            return self.api_auth_status()

        # 认证检查：启用认证且未登录时，所有请求（含静态文件、内网访问）均需认证
        if not check_auth(self):
            # API 请求 → 返回 401 JSON（前端 fetch 可识别）
            if path.startswith("/api/"):
                self._err(401, "未登录", "unauthenticated")
                return
            # 非API请求 → 返回自包含登录页（不暴露完整应用界面）
            return self.serve_login_page()

        # 统一网关身份：非管理员只能看只读状态，其余 API（客户端列表、
        # 密钥/配置导出、配置下载等）一律拒绝（文档：管理接口需要管理员身份）。
        if path.startswith("/api/") and not require_gateway_admin(self, path):
            return

        # 已认证 → 正常路由
        if path == "/" or path == "/index.html" or path == "/index.cgi":
            return self.serve_file("index.html", "text/html; charset=utf-8")
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/style.css":
            return self.serve_file("style.css", "text/css; charset=utf-8")
        if path == "/app.js":
            return self.serve_file("app.js", "application/javascript; charset=utf-8")
        if path == "/qrcode.min.js":
            return self.serve_file("qrcode.min.js", "application/javascript; charset=utf-8")
        if path == "/api/status":
            return self.api_status()
        if path == "/api/peers":
            return self.api_peers_list()
        if path == "/api/config/export":
            return self.api_config_export()
        m = re.match(r"^/api/peers/([0-9a-f]+)/config$", path)
        if m:
            return self.api_peer_config(m.group(1))
        m = re.match(r"^/api/peers/([0-9a-f]+)$", path)
        if m:
            return self.api_peer_get(m.group(1))
        # 未知 API → 明确 404；其余未知路径统一返回管理首页（避免 iframe 显示 JSON 404）
        if path.startswith("/api/"):
            self._err(404, "接口不存在")
            return
        return self.serve_file("index.html", "text/html; charset=utf-8")

    def do_POST(self):
        try:
            return self._route_post()
        except _BodyTooLarge:
            return  # 已发送 413 响应
        except Exception as e:
            log("do_POST 异常: %s %s" % (self.path, e))
            try:
                self._json({"ok": False, "error": "服务器内部错误"}, 500)
            except Exception:
                pass

    def _route_post(self):
        parsed = urlparse(self.path)
        path = self._norm_path(parsed.path)

        # 无需认证的路由（setup/login 等无会话场景使用 allow_origin_only 宽松 CSRF，避免死锁）
        if path == "/api/auth/setup":
            if not check_csrf(self, allow_origin_only=True):
                self._err(403, "CSRF 校验失败")
                return
            return self.api_auth_setup()
        if path == "/api/auth/login":
            if not check_csrf(self, allow_origin_only=True):
                self._err(403, "CSRF 校验失败")
                return
            return self.api_auth_login()

        # 以下路由需要认证
        if not check_auth(self):
            self._err(401, "未登录", "unauthenticated")
            return
        # Bug 1：所有状态变更接口必须通过 CSRF 校验
        if not check_csrf(self):
            self._err(403, "CSRF 校验失败")
            return
        # 网关身份：非管理员只允许登出/改密等账号自身操作
        if not require_gateway_admin(self, path):
            return

        # Bug 2：logout 移到需要认证组（不再允许未认证调用 → DoS 管理员）
        if path == "/api/auth/logout":
            return self.api_auth_logout()
        if path == "/api/auth/disable":
            return self.api_auth_disable()

        if path == "/api/init":
            return self.api_init()
        if path == "/api/settings":
            return self.api_settings()
        if path == "/api/apply":
            return self.api_apply()
        if path == "/api/peers":
            return self.api_peer_create()
        if path == "/api/peers/batch":
            return self.api_peer_batch()
        if path == "/api/container/deploy":
            return self.api_container_deploy()
        if path == "/api/container/remove":
            return self.api_container_remove()
        if path == "/api/container/destroy":
            return self.api_container_destroy()
        if path == "/api/container/restart":
            return self.api_container_restart()
        if path == "/api/reset":
            return self.api_reset()
        if path == "/api/config/import":
            return self.api_config_import()
        if path == "/api/peers/toggle":
            return self.api_peer_toggle()
        m = re.match(r"^/api/peers/([0-9a-f]+)/reset-traffic$", path)
        if m:
            return self.api_peer_reset_traffic(m.group(1))
        self._err(404, "接口不存在")

    def do_PUT(self):
        try:
            parsed = urlparse(self.path)
            path = self._norm_path(parsed.path)
            if not check_auth(self):
                self._json({"ok": False, "error": "未登录", "need_auth": True}, 401)
                return
            if not check_csrf(self):
                self._json({"ok": False, "error": "CSRF 校验失败"}, 403)
                return
            if not require_gateway_admin(self, path):
                return
            m = re.match(r"^/api/peers/([0-9a-f]+)$", path)
            if m:
                return self.api_peer_rename(m.group(1))
            self._json({"ok": False, "error": "not found"}, 404)
        except _BodyTooLarge:
            return
        except Exception as e:
            log("do_PUT 异常: %s %s" % (self.path, e))
            try:
                self._json({"ok": False, "error": "服务器内部错误"}, 500)
            except Exception:
                pass

    def do_DELETE(self):
        try:
            parsed = urlparse(self.path)
            path = self._norm_path(parsed.path)
            if not check_auth(self):
                self._json({"ok": False, "error": "未登录", "need_auth": True}, 401)
                return
            if not check_csrf(self):
                self._json({"ok": False, "error": "CSRF 校验失败"}, 403)
                return
            if not require_gateway_admin(self, path):
                return
            m = re.match(r"^/api/peers/([0-9a-f]+)$", path)
            if m:
                return self.api_peer_delete(m.group(1))
            self._json({"ok": False, "error": "not found"}, 404)
        except _BodyTooLarge:
            return
        except Exception as e:
            log("do_DELETE 异常: %s %s" % (self.path, e))
            try:
                self._json({"ok": False, "error": "服务器内部错误"}, 500)
            except Exception:
                pass

    # ---- 静态文件 ----
    def serve_file(self, name, ctype):
        fp = os.path.join(WEB_DIR, name)
        if not os.path.isfile(fp):
            self._err(404, "静态资源不存在", "not_found")
            return
        with open(fp, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # ---- 登录页（自包含，不依赖外部 CSS/JS；CSP 用 nonce 白名单） ----
    def serve_login_page(self):
        nonce = secrets.token_hex(16)
        # 登录页是唯一允许内联 <style>/<script> 的页面：用 nonce 精确放行，
        # 而不是 CSP 里开 'unsafe-inline'（审查报告 M2）。
        self._csp_override = (
            "default-src 'none'; script-src 'nonce-%s'; style-src 'nonce-%s'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'self'" % (nonce, nonce))
        html = _LOGIN_PAGE_TEMPLATE.replace("__CSP_NONCE__", nonce)
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---- 认证 ----
    def api_auth_status(self):
        state = load_state()
        a = state.get("auth", {})
        has_password = bool(a.get("password_hash"))
        enabled = auth_enabled(state)
        if not has_password:
            # 未设置密码：密码认证是可选功能，面板直接可用（authed=True），
            # need_setup 只作为「建议设置密码」的提示，绝不强制跳转登录/设置页。
            self._json({
                "ok": True,
                "auth_enabled": False,
                "authed": True,
                "need_setup": True,
                "has_password": False,
            })
            return
        authed = check_auth(self) if enabled else True
        self._json({
            "ok": True,
            "auth_enabled": enabled,
            "authed": authed,
            "need_setup": False,
            "has_password": True,
        })

    def _issue_session(self, state, handler):
        """创建新会话并返回 (token, csrf_token)。Bug 3：多会话列表。"""
        token = secrets.token_hex(32)
        csrf_token = secrets.token_hex(24)
        now = int(time.time())
        ua = handler.headers.get("User-Agent", "")[:200]
        session = {
            "token_hash": hash_token(token),
            "csrf_token": csrf_token,
            "created_at": now,
            "last_used": now,
            "ua": ua,
        }
        a = state.setdefault("auth", {})
        sessions = _gc_sessions(a.get("sessions") or [])
        sessions.append(session)
        # 限制最大保留会话数，防止内存膨胀
        if len(sessions) > 20:
            sessions = sessions[-20:]
        a["sessions"] = sessions
        return token, csrf_token

    @staticmethod
    def _session_cookie(token):
        """会话 Cookie：HttpOnly + SameSite=Strict + 与 SESSION_TTL 一致的 Max-Age。

        Secure 由环境变量 WG_COOKIE_SECURE=1 打开（fnOS 网关走 HTTPS 时建议开启）。
        """
        attrs = "Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % SESSION_TTL
        if os.environ.get("WG_COOKIE_SECURE") == "1":
            attrs += "; Secure"
        return "wg_token=%s; %s" % (token, attrs)

    @state_locked
    def api_auth_setup(self):
        body = self._read_body()
        password = str(body.get("password") or "")
        if len(password) < MIN_PASSWORD_LEN:
            self._bad("密码长度至少 %d 位" % MIN_PASSWORD_LEN)
            return
        state = load_state()
        a = state.setdefault("auth", {})
        # 只有「密码正在生效（已启用认证）」时修改密码才必须验证旧密码。
        # 兼容两种历史状态：①从没设置过密码（password_hash 为空）；②设置过但
        # 后来关闭了认证——此时任何人本来就能直接管理面板，再要求旧密码毫无意义，
        # 反而把忘了密码的用户彻底锁死。
        password_active = bool(a.get("password_hash")) and auth_enabled(state)
        if password_active:
            if not check_auth(self):
                self._err(401, "请先登录后再修改密码", "unauthenticated")
                return
            old_password = str(body.get("old_password") or "")
            if not old_password:
                self._bad("修改密码必须提供当前密码")
                return
            if not verify_password(old_password, a.get("password_hash", ""), a.get("salt", "")):
                record_login_failure(self)
                log("修改密码失败：旧密码错误（%s）" % _client_label(self))
                self._err(401, "当前密码错误", "bad_password")
                return
        elif a.get("password_hash"):
            log("认证已关闭，直接覆盖旧密码（无需旧密码校验）")
        pwd_hash, salt = hash_password(password)
        a["password_hash"] = pwd_hash
        a["salt"] = salt
        a["enabled"] = True
        a["kdf"] = "pbkdf2_sha256"
        # 改密码后吊销全部旧会话，只保留本次新建的（审查报告 M3）
        a["sessions"] = []
        token, csrf_token = self._issue_session(state, self)
        save_state(state)
        log("密码认证已启用/修改")
        self._json({
            "ok": True,
            "message": "密码已设置，认证已启用",
            "csrf_token": csrf_token,  # Bug 1：返回 CSRF token 给前端
        }, headers={"Set-Cookie": self._session_cookie(token)})

    @state_locked
    def api_auth_login(self):
        body = self._read_body()
        password = str(body.get("password") or "")
        state = load_state()
        a = state.get("auth", {})
        if not auth_enabled(state):
            self._json({"ok": True, "message": "认证未启用", "authed": True})
            return
        # Bug 8：登录速率限制（0.5.0 起按 Unix Socket 对端 uid 计数）
        if login_too_many_fails(self):
            log("登录被锁定（%s，失败次数过多）" % _client_label(self))
            self._err(429, "登录失败次数过多，请 5 分钟后再试", "rate_limited")
            return
        if not verify_password(password, a.get("password_hash", ""), a.get("salt", "")):
            record_login_failure(self)
            log("登录失败：密码错误（%s）" % _client_label(self))
            self._err(401, "密码错误", "bad_password")
            return
        clear_login_failures(self)
        # 0.4.x 的 sha256 哈希在下次成功登录时无感升级为 PBKDF2
        if password_needs_rehash(a.get("password_hash", "")):
            pwd_hash, salt = hash_password(password)
            a["password_hash"] = pwd_hash
            a["salt"] = salt
            a["kdf"] = "pbkdf2_sha256"
            log("已将旧版哈希的管理密码升级为 PBKDF2-SHA256")
        token, csrf_token = self._issue_session(state, self)
        save_state(state)
        log("用户登录成功（%s）" % _client_label(self))
        self._json({
            "ok": True,
            "message": "登录成功",
            "csrf_token": csrf_token,
        }, headers={"Set-Cookie": self._session_cookie(token)})

    @state_locked
    def api_auth_logout(self):
        """登出当前会话（仅清除当前 token，不影响其他设备会话）。Bug 3"""
        state = load_state()
        a = state.setdefault("auth", {})
        token = _get_cookie(self, "wg_token") or ""
        if token:
            token_h = hash_token(token)
            sessions = _gc_sessions(a.get("sessions") or [])
            a["sessions"] = [s for s in sessions if s.get("token_hash") != token_h]
            save_state(state)
        self._json({"ok": True, "message": "已退出登录"},
                   headers={"Set-Cookie": "wg_token=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"})

    @state_locked
    def api_auth_disable(self):
        """关闭密码认证（需要先登录）。Bug 3：清空所有会话。"""
        state = load_state()
        a = state.setdefault("auth", {})
        a["enabled"] = False
        a["sessions"] = []  # 清空所有会话
        save_state(state)
        log("密码认证已关闭")
        self._json({"ok": True, "message": "密码认证已关闭"})

    # ---- 状态 ----
    def api_status(self):
        state = load_state()
        mode = get_mode()
        initialized = is_initialized(state)
        s = state["settings"]
        online = False
        if mode == "container":
            online = container_running()
        elif mode == "native" and initialized:
            online = iface_exists()
        c = state.get("container", {})
        if mode == "container" and not c.get("config_dir"):
            c["config_dir"] = container_config_dir()
        auth = state.get("auth", {})
        _ep_host, _ep_source = client_endpoint(state)
        warnings = []
        if not auth.get("password_hash"):
            warnings.append(
                "未设置管理密码：任何能打开本页面的人都可以管理 VPN 与查看全部密钥，建议立即设置密码。")
        elif password_needs_rehash(auth.get("password_hash", "")):
            warnings.append("管理密码仍使用旧版弱哈希，请重新设置一次密码以升级为 PBKDF2。")
        self._json({
            "ok": True,
            "version": VERSION,
            "mode": mode,
            "mock": mode == "mock",
            "initialized": initialized,
            "interface_up": online,
            "config_dirty": bool(state.get("config_dirty")),
            "auth_enabled": auth_enabled(state),
            "settings": s,
            "server_ip": state.get("server_ip", ""),
            "server_public_key": state.get("server_public_key", ""),
            "peer_count": len(state["peers"]),
            # 0.6.9：客户端配置实际会用的 Endpoint（未填写时自动探测公网/内网 IP）
            "client_endpoint": "{}:{}".format(*((_ep_host, int(s.get("port") or DEFAULT_PORT)))),
            "client_endpoint_source": _ep_source,
            "wan_iface": s.get("wan_iface") if s.get("wan_iface") and s.get("wan_iface") != "auto" else detect_wan_iface(),  # Bug 11：优先用户配置
            "authorized_paths": authorized_paths(),
            "default_config_dir": default_config_dir(),
            "container": {
                "name": c.get("name", CONTAINER_NAME),
                "image": CONTAINER_IMAGE,
                "config_dir": c.get("config_dir", ""),
                "deployed": mode == "container",
                "running": mode == "container" and online,
                "docker_ok": docker_diagnose()[0],
                "docker_detail": docker_diagnose()[1],
            },
            "security": {
                "auth_enabled": auth_enabled(state),
                "password_set": bool(auth.get("password_hash")),
                "warnings": warnings,
            },
        })

    # ---- 配置校验 ----
    def _parse_settings(self, body, base):
        """把设置解析为规范化 dict，非法输入抛 ValueError（0.5.0）。

        原实现返回 errors 列表，但 port/mtu/keepalive 在调用点被裸 int() 二次
        解析，非数字输入会直接 500；dns 完全没校验（可写入换行，注入客户端
        配置的 DNS 行）；nat 用 bool() 导致字符串 "false" 被当成 True。
        """
        base = base or {}

        def _int_field(key, default, lo, hi, label):
            raw = body.get(key, base.get(key, default))
            # 空字符串/None 视为「未提供」，回退 base（0.6.3 修复：部署表单里
            # 端口/MTU 等输入框被清空时曾直接报「必须是数字」，导致无法部署）。
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                raw = base.get(key, default)
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                raw = default
            if isinstance(raw, bool):
                raise ValueError("%s必须是数字" % label)
            try:
                v = int(str(raw).strip())
            except (TypeError, ValueError):
                raise ValueError("%s必须是数字" % label)
            if not (lo <= v <= hi):
                raise ValueError("%s必须在 %d-%d 之间" % (label, lo, hi))
            return v

        def _bool_field(key, default):
            raw = body.get(key, base.get(key, default))
            if isinstance(raw, bool):
                return raw
            if isinstance(raw, (int, float)):
                return bool(raw)
            return str(raw).strip().lower() in ("1", "true", "yes", "on")

        port = _int_field("port", DEFAULT_PORT, 1, 65535, "端口")
        mtu = _int_field("mtu", 1280, 576, 9000, "MTU")
        keepalive = _int_field("keepalive", DEFAULT_KEEPALIVE, 0, 65535, "心跳间隔")

        subnet = str(body.get("subnet") or base.get("subnet") or DEFAULT_SUBNET).strip()
        try:
            net = ipaddress.ip_network(subnet, strict=False)
        except Exception:
            raise ValueError("内网网段格式不正确，示例：10.13.13.0/24")
        if net.version != 4:
            raise ValueError("目前仅支持 IPv4 内网网段")
        if not (8 <= net.prefixlen <= 30):
            raise ValueError("内网网段前缀必须在 /8 - /30 之间（例如 10.13.13.0/24）")
        if net.num_addresses < 4:
            raise ValueError("网段太小，至少需要 /30")
        subnet = str(net)

        endpoint = str(body.get("endpoint", base.get("endpoint", "")) or "").strip()
        if endpoint and endpoint != "auto":
            if re.search(r"[\s/\\?#@]", endpoint) or len(endpoint) > 253:
                raise ValueError("公网 IP/域名格式不正确（不能包含空白、斜杠或特殊符号）")
            m6 = re.match(r"^\[([0-9A-Fa-f:.]+)\]$", endpoint)  # [IPv6]:端口形式不带端口
            if m6:
                try:
                    ipaddress.IPv6Address(m6.group(1))
                except Exception:
                    raise ValueError("IPv6 地址格式不正确")
            else:
                try:
                    ipaddress.IPv4Address(endpoint)
                except Exception:
                    if not re.match(
                            r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$",
                            endpoint):
                        raise ValueError("公网 IP/域名格式不正确")
                    if endpoint.rsplit(".", 1)[-1].isdigit():
                        raise ValueError("公网 IP/域名格式不正确")

        dns_items = []
        raw_dns = body.get("dns", base.get("dns", DEFAULT_DNS))
        for item in str(raw_dns or "").replace("，", ",").split(","):
            item = item.strip()
            if not item:
                continue
            try:
                ipaddress.ip_address(item)
            except Exception:
                raise ValueError("DNS 服务器格式不正确：%s" % item[:40])
            dns_items.append(item)
        if len(dns_items) > 4:
            raise ValueError("DNS 最多填写 4 个")

        wan = str(body.get("wan_iface", base.get("wan_iface", "auto")) or "auto").strip() or "auto"
        if wan != "auto" and not re.match(r"^[A-Za-z0-9._-]{1,15}$", wan):
            raise ValueError("出口网卡名称格式不正确")

        return {
            "port": port,
            "subnet": subnet,
            "endpoint": endpoint,
            "dns": ", ".join(dns_items),
            "mtu": mtu,
            "keepalive": keepalive,
            "nat": _bool_field("nat", True),
            "wan_iface": wan,
        }

    # ---- 初始化 / 设置 / 应用 ----
    @state_locked
    def api_init(self):
        body = self._read_body()
        state = load_state()
        if is_initialized(state):
            self._bad("服务器已初始化，如需修改请使用「网络设置」，或先重置服务器")
            return
        try:
            cfg = self._parse_settings(body, state.get("settings", {}))
        except ValueError as e:
            self._bad(str(e))
            return
        state["settings"].update(cfg)
        try:
            state["server_private_key"] = gen_key()
            state["server_public_key"] = derive_pub(state["server_private_key"])
        except RuntimeError as e:
            self._json({"ok": False, "error": str(e)}, 500)
            return
        net = ipaddress_ip_network(cfg["subnet"])
        state["server_ip"] = str(net.network_address + 1)
        state["config_dirty"] = True
        save_state(state)
        log("服务器配置已保存: endpoint=%s port=%d subnet=%s" % (
            cfg["endpoint"] or "(空)", cfg["port"], cfg["subnet"]))
        self._json({
            "ok": True,
            "message": "初始化完成",
            "server_public_key": state["server_public_key"],
            "initialized": True,
            "need_apply": True,
        })

    @state_locked
    def api_apply(self):
        """将已保存配置应用到运行时（容器重启 / wg-quick up / syncconf）。"""
        state = load_state()
        if not is_initialized(state):
            self._err(409, "服务器尚未初始化：请在「网络设置」页填写参数后点「完成初始化」", "not_initialized")
            return
        if get_mode() == "mock":
            state["config_dirty"] = False
            save_state(state)
            self._json({"ok": True, "message": "模拟模式：已标记为已应用"})
            return
        ok, msg = apply_config(state, restart=True)
        if not ok:
            self._json({"ok": False, "error": "应用到运行时失败：%s" % msg}, 500)
            return
        state["config_dirty"] = False
        save_state(state)
        log("配置已应用到运行时")
        self._json({"ok": True, "message": "已应用到运行时，接口状态：" + ("运行中" if iface_exists() else "已就绪")})

    @state_locked
    def api_settings(self):
        body = self._read_body()
        state = load_state()
        if not is_initialized(state):
            self._err(409, "服务器尚未初始化：请在「网络设置」页填写参数后点「完成初始化」", "not_initialized")
            return
        old = state["settings"]
        try:
            cfg = self._parse_settings(body, old)
        except ValueError as e:
            self._bad(str(e))
            return
        subnet_changed = cfg["subnet"] != old.get("subnet")
        if subnet_changed and state["peers"]:
            try:
                new_ips = reallocate_peer_ips(cfg["subnet"], state["peers"])
            except RuntimeError as e:
                self._bad("网段变更后无法重新分配客户端 IP：%s，请先删除全部客户端或使用「重置服务器」" % e)
                return
            for p, new_ip in zip(state["peers"], new_ips):
                p["ip"] = new_ip
        changed = (
            cfg["port"] != old.get("port")
            or cfg["subnet"] != old.get("subnet")
            or cfg["endpoint"] != old.get("endpoint")
            or cfg["mtu"] != old.get("mtu", 1280)
            or cfg["dns"] != old.get("dns")
            or cfg["keepalive"] != old.get("keepalive")
            or cfg["nat"] != old.get("nat", True)
            or cfg["wan_iface"] != old.get("wan_iface", "auto")
        )
        state["settings"].update(cfg)
        net = ipaddress_ip_network(cfg["subnet"])
        state["server_ip"] = str(net.network_address + 1)
        if changed:
            state["config_dirty"] = True
        save_state(state)
        applied_msg = ""
        if changed and get_mode() == "container":
            # 端口/网段/MTU/DNS/NAT/心跳属于接口级参数，syncconf 不会重建接口，必须重启容器
            ok, msg = apply_config(state, restart=True)
            if ok:
                state["config_dirty"] = False
                save_state(state)
                applied_msg = "，已重启容器生效"
            else:
                applied_msg = "，但应用到运行时失败：%s（可稍后点击「应用到运行时」重试）" % msg
        elif changed:
            applied_msg = "，请点击「应用到运行时」使其生效"
        self._json({
            "ok": True,
            "message": "设置已保存" + applied_msg,
            "config_changed": changed,
            "need_apply": bool(state.get("config_dirty")),
        })

    # ---- 容器管理 ----
    @state_locked
    def api_container_deploy(self):
        body = self._read_body()
        state = load_state()
        try:
            cfg = self._parse_settings(body, state.get("settings", {}))
        except ValueError as e:
            self._bad(str(e))
            return
        state["settings"].update(cfg)
        config_dir = (body.get("config_dir") or "").strip() or default_config_dir()
        try:
            actual_dir = deploy_container(state, config_dir, pull=self._bool(body.get("pull", True)))
        except ValueError as e:  # validate_config_dir 的拒绝原因要原样告诉用户
            self._bad("配置目录不可用：%s" % e)
            return
        except RuntimeError as e:
            self._json({"ok": False, "error": str(e), "code": "deploy_failed"}, 500)
            return
        log("容器部署完成: %s" % actual_dir)
        self._json({
            "ok": True,
            "message": "WireGuard 容器部署成功",
            "config_dir": actual_dir,
        })

    @state_locked
    def api_container_remove(self):
        state = load_state()
        remove_container(state)
        self._json({"ok": True, "message": "容器已移除（映射目录中的配置数据已保留）"})

    @state_locked
    def api_container_destroy(self):
        """一键卸载并删除数据：移除容器 + 删除本应用登记过的配置目录 + 清空应用数据。

        0.5.0 起不再按"请求里传来的路径 + 是否存在 wg0.conf"来删目录（原实现只要
        目录里有 wg_confs/wg0.conf 就 rmtree，攻击者/误配置可构造出任意路径），
        而是只删除部署时登记在 state["container"]["owned_dirs"] 中的目录，并且
        每个目录都必须位于允许的存储根之下。
        """
        state = load_state()
        if container_exists() and container_owned_by_compose():
            compose_down()
        if container_exists():
            run_cmd(["docker", "rm", "-f", CONTAINER_NAME], timeout=60)
        removed = []
        failed = []
        owned = state.get("container", {}).get("owned_dirs") or []
        for path in owned:
            if not isinstance(path, str) or not path:
                continue
            ok_dir, err = remove_owned_dir(path)
            if ok_dir:
                removed.append(path)
            else:
                failed.append("%s: %s" % (path, err))
        fresh = json.loads(json.dumps(DEFAULT_STATE))
        fresh["settings"] = json.loads(json.dumps(state["settings"]))  # 保留服务器设置（端口/网段等）
        fresh["auth"] = json.loads(json.dumps(state.get("auth", {})))  # 保留密码认证
        fresh["container"]["deployed"] = False
        fresh["container"]["owned_dirs"] = []
        save_state(fresh)
        log("一键卸载完成：容器已移除，配置目录 %s 已删除，配置数据已清空（失败：%s）" % (
            ", ".join(removed) or "无",
            "; ".join(failed) or "无"))
        shown = ", ".join((os.path.basename(p.rstrip("/")) or p) for p in removed) or "无"
        self._json({
            "ok": True,
            "message": "已卸载并删除全部数据：容器、配置映射目录（%s）与应用配置均已清除%s" % (
                shown,
                ("；失败项：" + "; ".join(failed)) if failed else ""),
            "config_dir_removed": removed,
            "config_dir_failed": failed,
        })

    @state_locked
    def api_container_restart(self):
        try:
            restart_container()
        except RuntimeError as e:
            self._json({"ok": False, "error": str(e)}, 500)
            return
        self._json({"ok": True, "message": "容器已重启"})

    # ---- 重置 ----
    @state_locked
    def api_reset(self):
        """重置服务器：清空全部客户端并重新生成服务器密钥，恢复可用状态（不停容器）。"""
        state = load_state()
        try:
            new_priv = gen_key()
            new_pub = derive_pub(new_priv)
            net = ipaddress_ip_network(state["settings"]["subnet"])
            state["server_private_key"] = new_priv
            state["server_public_key"] = new_pub
            state["server_ip"] = str(net.network_address + 1)
            state["peers"] = []
            state["config_dirty"] = True
            save_state(state)
            ok, msg = apply_config(state)
            if not ok:
                self._json({"ok": False, "error": "重置后应用配置失败：%s" % msg}, 500)
                return
            log("服务器已重置，已重新生成密钥并应用")
            self._json({
                "ok": True,
                "message": "服务器已重置，已生成新的服务器密钥并恢复运行，原客户端全部失效",
                "server_public_key": new_pub,
            })
        except RuntimeError as e:
            self._json({"ok": False, "error": "重置失败：%s" % e}, 500)

    # ---- 客户端 ----
    def api_peers_list(self):
        state = load_state()
        self._json({"ok": True, "peers": collect_peers_status(state)})

    def api_peer_get(self, peer_id):
        state = load_state()
        peer = next((p for p in state["peers"] if p["id"] == peer_id), None)
        if not peer:
            self._bad("客户端不存在")
            return
        self._json({"ok": True, "peer": peer})

    @state_locked
    def api_peer_reset_traffic(self, peer_id):
        """清零某个客户端的累计流量（会话计数保留为基线，不影响后续累加）。"""
        state = load_state()
        peer = next((p for p in state["peers"] if p["id"] == peer_id), None)
        if not peer:
            self._err(404, "客户端不存在", "not_found")
            return
        now = int(time.time())
        tr = _peer_traffic(peer, now)
        tr["rx"] = 0
        tr["tx"] = 0
        tr["since"] = now
        save_state(state)
        log("清零客户端流量: %s (%s)" % (peer.get("name"), peer.get("ip")))
        self._json({"ok": True, "message": "已清零 %s 的累计流量" % peer.get("name")})

    @state_locked
    def api_peer_create(self):
        body = self._read_body()
        state = load_state()
        if not is_initialized(state):
            self._err(409, "服务器尚未初始化：请先在「网络设置」页点「完成初始化」", "not_initialized")
            return
        name = body.get("name") or ""
        try:
            route = self._parse_route(body)
            peer, ok, msg = create_peer(state, name, route)
        except ValueError as e:
            self._bad(str(e))
            return
        config = build_client_config(state, peer)
        log("创建客户端: %s (%s)" % (peer["name"], peer["ip"]))
        self._json({"ok": True, "peer": peer, "config": config, "applied": ok, "apply_message": msg})

    @state_locked
    def api_peer_batch(self):
        body = self._read_body()
        state = load_state()
        if not is_initialized(state):
            self._err(409, "服务器尚未初始化：请先在「网络设置」页点「完成初始化」", "not_initialized")
            return
        count = body.get("count") or 1
        name_prefix = body.get("name_prefix") or ""
        try:
            route = self._parse_route(body)
            created, errors = batch_create_peers(state, count, name_prefix, route)
        except ValueError as e:
            self._bad(str(e))
            return
        log("批量创建客户端: %d 个（前缀 %s，失败 %d 个）" % (
            len(created), name_prefix or "client", len(errors)))
        # Bug 5：返回 errors 让前端能展示失败明细
        msg = "已批量创建 %d 个客户端" % len(created)
        if errors:
            msg += "，%d 个失败" % len(errors)
        self._json({
            "ok": True,
            "peers": created,
            "errors": [{"name": n, "error": e} for n, e in errors],
            "message": msg,
            "has_failures": bool(errors),
        })

    def _parse_route(self, body):
        """解析客户端路由：full=全量代理 / split=分流（指定内网网段）。"""
        mode = body.get("route_mode") or "full"
        if mode not in ("full", "split"):
            raise ValueError("路由模式不正确")
        route = {"mode": mode, "cidr": ""}
        if mode == "split":
            cidr = (body.get("route_cidr") or "").strip()
            if not cidr:
                raise ValueError("分流模式下必须填写客户端路由（内网网段），例如 192.168.1.0/24")
            try:
                import ipaddress
                ipaddress.ip_network(cidr, strict=False)
            except Exception:
                raise ValueError("客户端路由网段格式不正确，示例：192.168.1.0/24")
            route["cidr"] = cidr
        return route

    def api_peer_config(self, peer_id):
        state = load_state()
        peer = next((p for p in state["peers"] if p["id"] == peer_id), None)
        if not peer:
            self._bad("客户端不存在")
            return
        config = build_client_config(state, peer)
        safe_name = re.sub(r"[^\w\-]+", "_", peer["name"])
        filename = "wg-%s.conf" % safe_name
        # RFC 5987：中文文件名走 filename*（UTF-8 百分号编码），ASCII 兜底保证兼容
        quoted_ascii = filename.encode("ascii", "replace").decode("ascii")
        quoted_ascii = re.sub(r'[^A-Za-z0-9._\-]', "_", quoted_ascii)
        from urllib.parse import quote
        filename_utf8 = quote(filename, safe="")
        body = config.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header(
            "Content-Disposition",
            "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (quoted_ascii, filename_utf8)
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @state_locked
    def api_peer_delete(self, peer_id):
        state = load_state()
        try:
            peer, ok, msg = delete_peer(state, peer_id)
        except ValueError as e:
            self._bad(str(e))
            return
        log("删除客户端: %s (%s)" % (peer["name"], peer["ip"]))
        self._json({"ok": True, "message": "已删除客户端 %s" % peer["name"], "applied": ok, "apply_message": msg})

    @state_locked
    def api_peer_rename(self, peer_id):
        body = self._read_body()
        new_name = body.get("name") or ""
        state = load_state()
        try:
            peer, old_name = rename_peer(state, peer_id, new_name)
        except ValueError as e:
            self._bad(str(e))
            return
        log("重命名客户端: %s → %s" % (old_name, peer["name"]))
        self._json({"ok": True, "message": "已重命名为 %s" % peer["name"], "peer": peer})

    @state_locked
    def api_peer_toggle(self):
        body = self._read_body()
        peer_id = body.get("id") or ""
        state = load_state()
        try:
            peer, ok, msg = toggle_peer(state, peer_id)
        except ValueError as e:
            self._bad(str(e))
            return
        action = "启用" if peer.get("enabled", True) else "停用"
        log("%s客户端: %s (%s)" % (action, peer["name"], peer["ip"]))
        self._json({"ok": True, "message": "已%s客户端 %s" % (action, peer["name"]),
                     "enabled": peer.get("enabled", True), "applied": ok, "apply_message": msg})

    def api_config_export(self):
        """导出完整配置（state.json）为 JSON 文件下载。"""
        state = load_state()
        # 导出时清除会话令牌（安全考虑）
        export = json.loads(json.dumps(state))
        if "auth" in export:
            # Bug 3：清除会话列表（不再用 session_token）
            export["auth"]["sessions"] = []
        body = json.dumps(export, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="fn-wg-web-config.json"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @state_locked
    def api_config_import(self):
        """从 JSON 导入配置（覆盖当前配置）；0.5.0 起逐字段严格校验。"""
        body = self._read_body()
        if not body:
            self._bad("导入数据为空")
            return
        state = load_state()
        # 保留当前认证配置（不允许通过导入覆盖密码）
        current_auth = dict(state.get("auth", {}))
        current_auth["sessions"] = _gc_sessions(current_auth.get("sessions") or [])
        imported = body.get("data") if "data" in body else body
        if not isinstance(imported, dict):
            self._bad("导入数据格式错误：应为 JSON 对象")
            return
        fresh = json.loads(json.dumps(DEFAULT_STATE))
        fresh["auth"] = current_auth
        try:
            settings = imported.get("settings")
            if settings is not None:
                if not isinstance(settings, dict):
                    raise ValueError("settings 字段格式错误")
                fresh["settings"].update(self._parse_settings(settings, fresh["settings"]))
            priv = str(imported.get("server_private_key") or "").strip()
            if priv:
                if not is_valid_key(priv):
                    raise ValueError("服务器私钥格式不正确")
                fresh["server_private_key"] = priv
                # 公钥永远由私钥推导，不采信导入文件里的 server_public_key
                fresh["server_public_key"] = derive_pub(priv)
            if fresh["server_private_key"]:
                net = ipaddress_ip_network(fresh["settings"]["subnet"])
                fresh["server_ip"] = str(net.network_address + 1)
            peers_in = imported.get("peers")
            if peers_in is not None:
                fresh["peers"] = sanitize_imported_peers(peers_in, fresh)
            cont = imported.get("container")
            if isinstance(cont, dict):
                cfg_dir = cont.get("config_dir")
                if cfg_dir:
                    fresh["container"]["config_dir"] = validate_config_dir(cfg_dir)
                clean_owned = []
                for p in cont.get("owned_dirs") or []:
                    if not isinstance(p, str):
                        continue
                    try:
                        clean_owned.append(validate_config_dir(p))
                    except ValueError:
                        continue
                fresh["container"]["owned_dirs"] = sorted(set(clean_owned))
        except ValueError as e:
            self._bad("导入配置校验失败：%s" % e)
            return
        fresh["container"]["name"] = CONTAINER_NAME
        fresh["container"]["deployed"] = False
        save_state(fresh)
        applied = True
        apply_msg = ""
        if is_initialized(fresh) and get_mode() != "mock":
            ok, msg = apply_config(fresh)
            applied = ok
            apply_msg = msg
            fresh["config_dirty"] = not ok
            save_state(fresh)
        log("配置已导入（应用 %s）" % ("成功" if applied else "失败：" + apply_msg))
        if applied:
            self._json({"ok": True, "message": "配置已导入并应用到运行时"})
        else:
            self._json({
                "ok": True,
                "message": "配置已导入，但应用到运行时失败（可稍后点击「应用到运行时」重试）：%s" % apply_msg,
                "apply_failed": True,
                "apply_message": apply_msg,
            })

    # ---- 日志 ----
    def log_message(self, fmt, *args):
        # Bug 13：直接使用 client IP/uid 字符串，避免反向 DNS 查询拖慢请求；
        # Unix Socket 模式下 client_address 为空，改用 SO_PEERCRED 的 uid。
        try:
            ip = _client_label(self)
        except Exception:
            ip = "?"
        log("[http] %s - %s" % (ip, fmt % args))


def _env_int(name, default):
    """安全读取环境变量为整数：部分 fnOS 版本在 manifest 无 service_port 时会把
    TRIM_SERVICE_PORT 注入为非法文本，绝不能让其导致应用启动崩溃。"""
    try:
        return int(os.environ.get(name, ""))
    except (TypeError, ValueError):
        return default


def main():
    ap = argparse.ArgumentParser(description="fn-wg-web WireGuard 管理服务")
    ap.add_argument("--socket", default=None,
                    help="fnOS 统一网关 Unix Socket 路径（生产模式，如 ${TRIM_APPDEST}/app.sock，不占用 TCP 端口）")
    ap.add_argument("--port", type=int, default=_env_int("TRIM_SERVICE_PORT", 51821),
                    help="TCP 端口（仅本地开发/联调；生产模式请用 --socket）")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--reset-auth", action="store_true",
                    help="清除管理密码并吊销全部会话，然后退出（忘记密码时使用）")
    ap.add_argument("--purge-data", action="store_true",
                    help="删除 WireGuard 容器、应用登记过的配置目录、状态与日志，然后退出（卸载向导选择删除数据时由脚本调用）")
    ap.add_argument("--write-compose-env", action="store_true",
                    help="只生成 docker/.env（compose 变量：端口/网段/Endpoint/DNS/配置目录）后退出，"
                         "供安装/升级回调在 fnOS 拉起容器前调用")
    ap.add_argument("--compose-check", action="store_true",
                    help="只检查 Docker / docker compose / 编排文件 / 变量文件是否就绪，打印结论后退出"
                         "（排查「初始化 docker-project 失败」时使用）")
    ap.add_argument("--compose-up", action="store_true",
                    help="按当前设置手动执行 compose up 创建/重建容器后退出（fnOS 初始化失败时的补救手段）")
    ap.add_argument("--diagnose", action="store_true",
                    help="只打印服务端状态（Endpoint、wg0.conf、wg show、客户端清单）后退出，"
                         "用于排查「客户端连不上」")
    args = ap.parse_args()

    try:
        os.makedirs(BASE_DIR, exist_ok=True)
        os.makedirs(ETC_DIR, exist_ok=True)
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(WEB_DIR, exist_ok=True)
    except Exception as e:
        log("初始化目录失败: %s" % e)

    if args.reset_auth:
        # 忘记密码的兜底出口：清空哈希与会话，回到「未设密码」状态。
        st = load_state()
        st.setdefault("auth", {})
        st["auth"]["enabled"] = False
        st["auth"]["password_hash"] = ""
        st["auth"]["salt"] = ""
        st["auth"]["kdf"] = ""
        st["auth"]["sessions"] = []
        save_state(st)
        log("已清除管理密码并吊销全部会话，请重新打开管理页面设置新密码")
        sys.exit(0)

    if args.write_compose_env:
        # 容器的 compose 编排由 fnOS 的 docker-project 资源在应用启动时执行，
        # 因此 .env 必须在容器被拉起之前就写好（安装/升级回调先调本命令）。
        st = load_state()
        cdir = (st.get("container", {}).get("config_dir") or "").strip()
        if not cdir:
            cdir = default_config_dir()
        try:
            os.makedirs(os.path.join(cdir, "wg_confs"), exist_ok=True)
            path = write_compose_env(st, cdir)
            log("已生成 compose 变量文件: %s（配置目录 %s）" % (path, cdir))
        except Exception as e:
            log("生成 compose 变量文件失败: %s" % e)
            sys.exit(1)
        sys.exit(0)

    if args.compose_check:
        # 排障入口：逐项检查 compose 启动所需的依赖，把结论直接打印出来。
        # 应用中心报「初始化 docker-project 失败」时，先跑这条命令看是哪一步不满足。
        problems = []
        ok_docker, docker_detail = docker_probe()
        print("[1/5] docker: %s" % ("OK（%s）" % docker_detail if ok_docker else "FAIL - %s" % docker_detail))
        if not ok_docker:
            problems.append("docker 不可用")
        cb = compose_cmd()
        print("[2/5] docker compose: %s"
              % ("OK（%s）" % " ".join(cb) if cb else "FAIL - 未找到 compose 插件或 docker-compose 命令"))
        if not cb:
            problems.append("缺少 docker compose")
        print("[3/5] 编排文件: %s"
              % ("OK（%s）" % COMPOSE_FILE if os.path.isfile(COMPOSE_FILE)
                 else "FAIL - 文件不存在: %s" % COMPOSE_FILE))
        if not os.path.isfile(COMPOSE_FILE):
            problems.append("缺少编排文件")
        st = load_state()
        cdir = (st.get("container", {}).get("config_dir") or "").strip() or default_config_dir()
        try:
            env_path = write_compose_env(st, cdir)
            print("[4/5] 变量文件: OK（%s，配置目录 %s）" % (env_path, cdir))
        except Exception as e:
            print("[4/5] 变量文件: FAIL - %s" % e)
            problems.append("变量文件生成失败")
        if cb and os.path.isfile(COMPOSE_FILE):
            ok_cfg, out_cfg, err_cfg = run_cmd(
                cb + ["-f", COMPOSE_FILE, "-p", COMPOSE_PROJECT, "config"], timeout=60)
            print("[5/5] compose 配置校验: %s" % ("OK" if ok_cfg else "FAIL"))
            detail = (out_cfg if ok_cfg else (err_cfg or out_cfg or "")).strip()
            if detail:
                print(detail)
            if not ok_cfg:
                problems.append("compose 配置校验失败")
        else:
            print("[5/5] compose 配置校验: 跳过（缺少 compose 或编排文件）")
        if container_exists():
            print("同名容器 %s 已存在，由本应用 compose 项目创建: %s"
                  % (CONTAINER_NAME, "是" if container_owned_by_compose() else "否（旧版 docker run 容器，需要删除）"))
        print("结论: %s" % ("可以正常启动 compose" if not problems else "存在问题: " + "、".join(problems)))
        sys.exit(0 if not problems else 1)

    if args.compose_up:
        # 补救入口：fnOS 侧初始化失败（或用户手动删了容器）时，用它按当前设置把容器拉起来。
        ok_docker, docker_detail = docker_probe()
        if not ok_docker:
            log("docker 不可用: %s" % docker_detail)
            sys.exit(1)
        st = load_state()
        cdir = (st.get("container", {}).get("config_dir") or "").strip() or default_config_dir()
        try:
            os.makedirs(os.path.join(cdir, "wg_confs"), exist_ok=True)
            write_compose_env(st, cdir)
            ok_up, detail = compose_up(st, cdir)
        except Exception as e:
            log("compose up 失败: %s" % e)
            sys.exit(1)
        log("compose up %s%s" % ("成功" if ok_up else "失败", "" if ok_up else ": " + detail))
        sys.exit(0 if ok_up else 1)

    if args.diagnose:
        # 「客户端连不上」的排障入口：一次打印服务端视角的全部关键状态，
        # 用户把输出贴出来就能判断是 Endpoint 错、端口没转发、还是配置没下发。
        st = load_state()
        mode = get_mode()
        s = st["settings"]
        print("== 服务端 ==")
        print("version: %s | mode: %s | initialized: %s" % (VERSION, mode, is_initialized(st)))
        print("容器: 存在=%s 运行=%s" % (container_exists(), container_running()))
        host, source = client_endpoint(st)
        print("客户端 Endpoint: %s:%d（来源: %s）" % (host, int(s.get("port") or DEFAULT_PORT), source))
        if source == "lan":
            print("  !! 只能内网使用：自动探测到的是内网地址 %s，外网连接需要填写公网 IP / DDNS 域名。" % host)
        elif source == "placeholder":
            print("  !! Endpoint 仍是占位符：无法自动探测公网地址，请在「网络设置」填写公网 IP / 域名。")
        print("内网网段: %s（服务器 %s）" % (s.get("subnet"), st.get("server_ip")))
        print("服务器公钥: %s" % st.get("server_public_key"))
        conf = conf_path(st)
        exists = os.path.isfile(conf)
        print("wg0.conf: %s（%s）" % (conf, "存在" if exists else "不存在"))
        if exists:
            try:
                txt = open(conf, encoding="utf-8").read()
                print("  已启用客户端数（[Peer] 段）: %d" % txt.count("[Peer]"))
            except OSError as e:
                print("  读取失败: %s" % e)
        print("")
        print("== 运行中的 WireGuard 接口（wg show all）==")
        ok_show, out_show, err_show = wg_exec(["wg", "show", "all"], timeout=15)
        if ok_show and (out_show or "").strip():
            print(out_show.strip())
        else:
            print("执行失败: %s" % ((err_show or out_show or "无输出").strip()))
            print("  常见原因：容器未运行、或容器内 wg0 未启动（看 docker logs %s）" % CONTAINER_NAME)
        print("")
        print("== 客户端清单（应用登记）==")
        if not st["peers"]:
            print("  （无）")
        for p in st["peers"]:
            print("  %-14s %-16s enabled=%s pub=%s…" % (
                p.get("name"), p.get("ip"), p.get("enabled", True), (p.get("public_key") or "")[:12]))
        print("")
        print("== 排查顺序 ==")
        print("  1) 客户端能否握手：wg show 里对应 peer 的 latest handshake 是否有时间")
        print("  2) 没有握手 -> Endpoint/端口问题：确认路由器已把 UDP %s 转发到 NAS，且 Endpoint 是公网可达地址"
              % int(s.get("port") or DEFAULT_PORT))
        print("  3) 有握手但上不了网 -> NAT/转发问题：确认容器以 NET_ADMIN 运行、wg0.conf 的 PostUp 规则已生效")
        print("  4) 容器日志: docker logs --tail 80 %s" % CONTAINER_NAME)
        sys.exit(0)

    if args.purge_data:
        # 卸载时用户明确选择「删除全部数据」才会走到这里（wizard/uninstall 的
        # wizard_keep_data=delete）。只删应用自己创建过的目录，绝不碰用户其它数据。
        st = load_state()
        if container_exists() and container_owned_by_compose():
            compose_down()
        if container_exists():
            ok, out, err = run_cmd(["docker", "rm", "-f", CONTAINER_NAME], timeout=60)
            log("删除容器 %s: %s" % (CONTAINER_NAME, "成功" if ok else (err or out or "失败")))
        for d in list(st.get("container", {}).get("owned_dirs") or []):
            ok, err = remove_owned_dir(d)
            log("删除配置目录 %s: %s" % (d, "成功" if ok else err))
        for name in ("state.json", "state.json.tmp", "wg-manager.pid", "fn-wg-web.log"):
            fp = os.path.join(DATA_DIR, name)
            if os.path.exists(fp):
                try:
                    os.remove(fp)
                    log("已删除 %s" % fp)
                except OSError as e:
                    log("删除 %s 失败: %s" % (fp, e))
        log("已清除应用数据（容器、配置目录、状态与日志）")
        sys.exit(0)

    # 无损升级：最后一层 Python 侧迁移兜底（仅当目标不存在才迁，原件保留不删）
    try:
        _migrate_legacy_data_on_startup()
    except Exception as e:
        log("旧数据迁移兜底阶段异常（已忽略）: %s" % e)

    # ---- 第 0 步：先绑定监听（Socket/端口），避免 get_mode()（可能调用 docker，较慢）
    # 阻塞就绪时间，导致 cmd/main 的 [ -S ] 等待超时误报「统一网关未就绪」。
    try:
        if args.socket:
            if UnixThreadingHTTPServer is None:
                log("当前平台不支持 Unix Socket（--socket 仅用于 fnOS/Linux 统一网关模式），请改用 --port 本地联调")
                sys.exit(1)
            sock_path = args.socket
            # 清理陈旧的 socket 文件：先探测是否仍有进程在监听，活着就报错退出，
            # 绝不抢删别人正在服务的 socket（审查报告 S1 的第二个成因）
            if os.path.exists(sock_path):
                if _socket_alive(sock_path):
                    log("Socket %s 已被其他进程监听，拒绝启动（如需重启请先停止旧进程）" % sock_path)
                    sys.exit(1)
                try:
                    os.remove(sock_path)
                except OSError as e:
                    log("清理陈旧 Socket 失败: %s" % e)
            server = UnixThreadingHTTPServer(sock_path, Handler)
            server.allowed_uids = _socket_allowed_uids(sock_path)
            mode = _socket_mode()
            try:
                os.chmod(sock_path, mode)
                if os.geteuid() == 0:
                    # 交给 Socket 目录属主/属组，网关进程通常与目录同属主
                    parent = os.path.dirname(os.path.abspath(sock_path)) or "."
                    st = os.stat(parent)
                    os.chown(sock_path, st.st_uid, st.st_gid)
            except OSError as e:
                log("警告：Socket 权限设置失败（fnOS 网关可能无法连接）: %s" % e)
            log("Socket 权限 %04o，uid 校验%s（白名单建议值 %s；可用 WG_SOCKET_MODE / "
                "WG_SOCKET_ALLOW_UIDS / WG_SOCKET_STRICT 覆盖）" % (
                    mode,
                    "已开启（拒绝名单外 uid）" if _socket_strict() else "为告警模式",
                    sorted(server.allowed_uids)))
            listen_desc = "Unix Socket %s（统一网关 %s）" % (sock_path, GW_PREFIX)
        else:
            svc_port = args.port
            # 启动前自检 Web 管理端口：被占用时给出明确报错（如 wg-easy 默认占用 51821），
            # 避免静默绑定失败导致管理面板打不开。
            if port_in_use(svc_port):
                log("端口 %d 已被占用，Web 管理服务无法启动。请检查是否有其他应用/容器占用该端口"
                    "（如 wg-easy 默认 Web 端口 51821），释放端口后重启应用。" % svc_port)
                sys.exit(1)
            server = ThreadingHTTPServer((args.host, svc_port), Handler)
            listen_desc = "%s:%d" % (args.host, svc_port)
    except OSError as e:
        log("服务监听失败: %s（%s）" % (
            e,
            "统一网关 Socket %s" % args.socket if args.socket
            else "端口 %d 可能已被其他服务占用，例如 wg-easy 默认使用 51821" % args.port))
        sys.exit(1)

    # ---- 第 1 步：模式检测（可能调用 docker，不影响监听就绪）----
    mode = get_mode()
    log("%s %s 启动，监听 %s（程序目录 %s，配置目录 %s，数据目录 %s，日志 %s，模式 %s）" % (
        APP_NAME, APP_VER, listen_desc, BASE_DIR, ETC_DIR, DATA_DIR, LOG_FILE, mode))

    if mode == "container":
        try:
            cfg = container_config_dir()
            if cfg:
                log("已接管容器 %s，配置目录 %s" % (CONTAINER_NAME, cfg))
                state = load_state()
                state["container"]["config_dir"] = cfg
                state["container"]["deployed"] = True
                conf = os.path.join(cfg, "wg_confs", "wg0.conf")
                priv = read_conf_private_key(conf)
                if priv and priv != state.get("server_private_key") and is_valid_key(priv):
                    # 同步实际服务器密钥（避免与 wg0.conf 不一致导致客户端无法握手）
                    state["server_private_key"] = priv
                    state["server_public_key"] = derive_pub(priv)
                elif not (priv and is_valid_key(priv)) and not is_valid_key(state.get("server_private_key")):
                    # wg0.conf 密钥缺失/非法（如之前被写入伪密钥）→ 生成真实密钥修复并重启容器
                    log("检测到 wg0.conf 密钥无效，正在生成真实密钥修复...")
                    try:
                        state["server_private_key"] = gen_key()
                        state["server_public_key"] = derive_pub(state["server_private_key"])
                        write_conf(state)
                        run_cmd(["docker", "restart", CONTAINER_NAME], timeout=60)
                        time.sleep(3)
                    except RuntimeError as e:
                        log("自动修复密钥失败：%s" % e)
                if state.get("server_public_key") and not state.get("server_ip"):
                    net = ipaddress_ip_network(state["settings"]["subnet"])
                    state["server_ip"] = str(net.network_address + 1)
                save_state(state)
        except Exception as e:
            log("容器模式初始化异常（不影响 Web 服务启动）: %s" % e)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("服务停止")
    except Exception as e:
        log("服务异常: %s" % e)
        sys.exit(2)
    finally:
        if args.socket:
            try:
                os.remove(args.socket)
            except OSError:
                pass


if __name__ == "__main__":
    main()
