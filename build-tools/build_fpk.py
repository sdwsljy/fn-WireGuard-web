# -*- coding: utf-8 -*-
"""fn-wg-web fpk 打包器（纯标准库，Windows/Linux 通用）

生成 fnOS 可安装的 .fpk 应用包：
  fn-wg-web_<APP_VERSION>_all.fpk (tar.gz)
  ├── manifest / ICON.PNG / ICON_256.PNG
  ├── app.tgz   (wg-manager.py + web/)
  ├── cmd/      (main + *_init + *_callback)
  ├── config/   (privilege + resource)
  └── ui/       (config + images/)

构建是原子的：先写到 dist/.tmp-<pid>/，全部成功后才 os.replace 为最终 fpk；
失败时清理临时目录并保留上一版 dist 产物。
"""
import gzip
import hashlib
import os
import shutil
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES_DIR = os.path.join(ROOT, "pkg", "files")
FNOS_DIR = os.path.join(ROOT, "pkg", "fnos")
DIST_DIR = os.path.join(ROOT, "dist")

APP_VERSION = "1.1.1"
APPNAME = "fn-wg-web"

# 打进 fpk 的必需文件（与 pkg/fnos 现有目录完全对应；缺失即中止构建）
REQUIRED_FILES = [
    "manifest",
    "ICON.PNG",
    "ICON_256.PNG",
    "cmd/main",
    "cmd/install_init",
    "cmd/install_callback",
    "cmd/uninstall_init",
    "cmd/uninstall_callback",
    "cmd/upgrade_init",
    "cmd/upgrade_callback",
    "cmd/config_init",
    "cmd/config_callback",
    "app/ui/config",
    "app/ui/images/icon_64.png",
    "app/ui/images/icon_256.png",
    "app/docker/docker-compose.yaml",
    "config/privilege",
    "config/resource",
    "wizard/install",
    "wizard/upgrade",
    "wizard/uninstall",
    "wizard/config",
]

# fpk 根目录成员及打包顺序
FPK_MEMBERS = ["manifest", "app.tgz", "cmd", "config", "ICON.PNG", "ICON_256.PNG", "ui", "wizard"]


def _die(msg):
    sys.stderr.write("[build_fpk] %s\n" % msg)
    sys.exit(1)


def manifest_version(path):
    """读取 manifest 里的 version 字段（无扩展名 ini 风格，逐行解析）。"""
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() == "version":
                return value.strip()
    return ""


def check_version():
    """启动时断言 APP_VERSION 与 pkg/fnos/manifest 的 version 一致。"""
    mpath = os.path.join(FNOS_DIR, "manifest")
    if not os.path.isfile(mpath):
        _die("缺少 %s" % mpath)
    mver = manifest_version(mpath)
    if mver != APP_VERSION:
        _die(
            "版本不一致: build_fpk.py APP_VERSION=%s, pkg/fnos/manifest version=%s"
            % (APP_VERSION, mver or "(缺失)")
        )


def stage_rel(name):
    """源路径 → staging 路径。

    源码里入口配置放在 `pkg/fnos/app/ui/`（fnpack 约定），打包后落在 fpk 根的
    `ui/` 下，因此 `app/ui/xxx` 在 staging 里对应 `ui/xxx`。
    """
    if name.startswith("app/ui/"):
        return name[len("app/"):]
    if name.startswith("app/docker/"):
        return name[len("app/"):]
    return name


def preflight():
    """打包前自检 pkg/fnos 下必需文件存在。"""
    missing = [
        name for name in REQUIRED_FILES
        if not os.path.isfile(os.path.join(FNOS_DIR, name))
    ]
    if missing:
        _die("缺少必需文件:\n  " + "\n  ".join(missing))


def file_mode(arc):
    """目录 0755；cmd/*、*.sh 为 0755；其余普通文件 0644。"""
    if arc.startswith("cmd/") or arc.endswith(".sh"):
        return 0o755
    return 0o644


def _arc_join(prefix, rel):
    """拼接 tar 内路径（统一用 /）。"""
    rel = "" if rel == "." else rel.replace(os.sep, "/")
    if prefix and rel:
        return prefix + "/" + rel
    return prefix or rel


def add_dir(tf, arc):
    """显式写入目录条目（权限 0755，mtime 归零保证可复现）。"""
    info = tarfile.TarInfo(arc)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    info.size = 0
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    tf.addfile(info)


def add_file(tf, src, arc):
    """显式写入文件条目，权限由 file_mode 决定（不依赖宿主文件属性）。"""
    info = tf.gettarinfo(src, arcname=arc)
    info.mode = file_mode(arc)
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    with open(src, "rb") as fh:
        tf.addfile(info, fh)


def add_tree(tf, src, arc_prefix=""):
    """递归将 src 加入 tar：目录 0755、脚本 0755、其余 0644。"""
    for cur, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        rel = os.path.relpath(cur, src)
        arc_dir = _arc_join(arc_prefix, rel)
        if arc_dir:
            add_dir(tf, arc_dir)
        for name in sorted(files):
            if name.endswith(".pyc") or name.endswith(".pyo"):
                continue
            full = os.path.join(cur, name)
            arc = _arc_join(arc_dir, name)
            add_file(tf, full, arc)


def write_tar_gz(out_path, fill):
    """写 gzip tar（mtime=0 可复现）；fill(tarfile) 负责填充成员。"""
    with open(out_path, "wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
            with tarfile.open(fileobj=gz, mode="w") as tf:
                fill(tf)


def md5_of(path):
    """app.tgz 的 md5（写入 fpk 内 manifest 的 checksum 行）。"""
    with open(path, "rb") as fh:
        return hashlib.md5(fh.read()).hexdigest()


def patch_manifest_checksum(manifest_path, digest):
    """只改写「打进 fpk 的 manifest 副本」的 checksum 行，源 manifest 保持空值。"""
    with open(manifest_path, "r", encoding="utf-8", newline="") as fh:
        lines = fh.readlines()
    out = []
    patched = False
    for line in lines:
        if line.split("=", 1)[0].strip() == "checksum":
            out.append("%-16s= %s\n" % ("checksum", digest))
            patched = True
        else:
            out.append(line)
    if not patched:
        out.append("%-16s= %s\n" % ("checksum", digest))
    with open(manifest_path, "w", encoding="utf-8", newline="") as fh:
        fh.write("".join(out))


def main():
    check_version()
    preflight()

    pkg_name = "%s_%s_all.fpk" % (APPNAME, APP_VERSION)
    out_fpk = os.path.join(DIST_DIR, pkg_name)
    tmp_dir = os.path.join(DIST_DIR, ".tmp-%d" % os.getpid())

    # 只清理本次自己的临时目录；绝不先 rmtree(dist)，失败时上一版产物原样保留
    os.makedirs(DIST_DIR, exist_ok=True)
    if os.path.isdir(tmp_dir):
        shutil.rmtree(tmp_dir)
    os.makedirs(tmp_dir)

    try:
        stage = os.path.join(tmp_dir, "stage")
        os.makedirs(stage)

        # 1. app.tgz（wg-manager.py + web/ + ui/）
        #    ui/ 冗余打进 app.tgz：确保安装后 target/ui 一定存在，
        #    应用中心据此读取 ui/config 注册桌面图标。
        app_tgz = os.path.join(stage, "app.tgz")

        def fill_app_tgz(tf):
            add_tree(tf, FILES_DIR, "")
            add_tree(tf, os.path.join(FNOS_DIR, "app", "ui"), "ui")
            add_tree(tf, os.path.join(FNOS_DIR, "app", "docker"), "docker")

        write_tar_gz(app_tgz, fill_app_tgz)

        # 2. 复制清单 / 图标 / cmd / config / ui
        for name in ("manifest", "ICON.PNG", "ICON_256.PNG"):
            shutil.copy2(os.path.join(FNOS_DIR, name), os.path.join(stage, name))
        for name in ("cmd", "config", "wizard"):
            shutil.copytree(os.path.join(FNOS_DIR, name), os.path.join(stage, name))
        shutil.copytree(os.path.join(FNOS_DIR, "app", "ui"), os.path.join(stage, "ui"))
        # docker-compose.yaml（fnOS docker-project 声明，0.6.6 起）随 app.tgz 一起落到 target/
        shutil.copytree(os.path.join(FNOS_DIR, "app", "docker"), os.path.join(stage, "docker"))

        # 3. app.tgz 的 md5 写入「包内 manifest 副本」的 checksum 行
        patch_manifest_checksum(os.path.join(stage, "manifest"), md5_of(app_tgz))

        # 4. 打包前自检 staging 必需文件（含刚生成的 app.tgz）
        missing = [
            name for name in REQUIRED_FILES + ["app.tgz"]
            if not os.path.isfile(os.path.join(stage, stage_rel(name)))
        ]
        if missing:
            _die("staging 缺少必需文件:\n  " + "\n  ".join(missing))

        # 5. 打包 fpk：先写临时文件，成功后再原子替换 dist/<pkg>
        def fill_fpk(tf):
            for m in FPK_MEMBERS:
                src = os.path.join(stage, m)
                if os.path.isfile(src):
                    add_file(tf, src, m)
                else:
                    add_tree(tf, src, m)

        tmp_fpk = os.path.join(tmp_dir, pkg_name)
        write_tar_gz(tmp_fpk, fill_fpk)
        os.replace(tmp_fpk, out_fpk)
    except BaseException:
        # 失败：清理临时目录，保留上一版 dist 产物
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    shutil.rmtree(tmp_dir, ignore_errors=True)
    size_kb = os.path.getsize(out_fpk) / 1024.0
    print("OK -> %s (%.1f KB)" % (out_fpk, size_kb))
    print("Install: fnOS App Center -> Manual install -> select this fpk file")


if __name__ == "__main__":
    main()
