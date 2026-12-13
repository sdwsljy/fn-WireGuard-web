# -*- coding: utf-8 -*-
"""生产构建：把 pkg/ 组装成 fnpack 工程 → 用开发者证书签名 → 输出 dist/fn-wg-web_<ver>_all.fpk。

设计原则（0.6.0 起）：
- **生产交付物必须签名**。本脚本没有“跳过签名”的开关；本地调试请直接用
  build-tools/build_fpk.py（未签名，禁止作为交付物）。
- 签名用 fnOS 官方 fnpack（RSA-SHA256 + META-INF/checksums.json），签名后逐项自检。

用法：
    python build-tools/build_signed.py
    python build-tools/build_signed.py --key D:\\certs\\developer.key --cert D:\\certs\\developer.crt
    python build-tools/build_signed.py --keep-staging

证书查找顺序：--key/--cert → 环境变量 FNPACK_KEY/FNPACK_CERT →
    工作区上级目录的 证书/developer.{key,crt} → %USERPROFILE%\\Desktop\\证书\\
fnpack 查找顺序：环境变量 FNPACK_BIN → 仓库上级的 _tools/fnpack.exe → PATH 里的 fnpack。
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FNS_DIR = os.path.join(REPO, "pkg", "fnos")
FILES_DIR = os.path.join(REPO, "pkg", "files")
DIST_DIR = os.path.join(REPO, "dist")
MANIFEST = os.path.join(FNS_DIR, "manifest")
MANAGER = os.path.join(FILES_DIR, "wg-manager.py")
WEB_DIR = os.path.join(FILES_DIR, "web")


def die(msg):
    sys.stderr.write("[build_signed] 错误: %s\n" % msg)
    sys.exit(1)


def read_text(path):
    with io.open(path, "r", encoding="utf-8") as f:
        return f.read()


def manifest_version():
    for line in read_text(MANIFEST).splitlines():
        s = line.strip()
        if s.startswith("version") and "=" in s:
            return s.split("=", 1)[1].strip()
    die("manifest 中找不到 version")


def check_versions():
    ver = manifest_version()
    src = read_text(MANAGER)
    if 'VERSION = "%s"' % ver not in src:
        die("wg-manager.py 的 VERSION 与 manifest(%s) 不一致" % ver)
    builder = read_text(os.path.join(REPO, "build-tools", "build_fpk.py"))
    if 'APP_VERSION = "%s"' % ver not in builder:
        die("build_fpk.py 的 APP_VERSION 与 manifest(%s) 不一致" % ver)
    return ver


def find_fnpack():
    cand = (os.environ.get("FNPACK_BIN") or "").strip()
    if cand and os.path.isfile(cand):
        return cand
    sibling = os.path.join(os.path.dirname(REPO), "_tools", "fnpack.exe")
    if os.path.isfile(sibling):
        return sibling
    found = shutil.which("fnpack") or shutil.which("fnpack.exe")
    if found:
        return found
    die(
        "找不到 fnpack。请下载对应平台版本（https://static2.fnnas.com/fnpack/fnpack-1.3.4-<platform>），"
        "放到 %s 或用 FNPACK_BIN 指定。" % os.path.dirname(REPO) + os.sep + "_tools"
    )


def find_certs(key, cert):
    if key and cert:
        return key, cert
    env_key = (os.environ.get("FNPACK_KEY") or "").strip()
    env_cert = (os.environ.get("FNPACK_CERT") or "").strip()
    if env_key and env_cert:
        return env_key, env_cert
    roots = [
        os.path.join(os.path.dirname(REPO), "证书"),
        os.path.join(os.path.expanduser("~"), "Desktop", "证书"),
        os.path.join(os.path.expanduser("~"), "Desktop"),
    ]
    for root in roots:
        k = os.path.join(root, "developer.key")
        c = os.path.join(root, "developer.crt")
        if os.path.isfile(k) and os.path.isfile(c):
            return k, c
    die(
        "找不到开发者证书（developer.key/developer.crt）。生产包必须签名："
        "用 --key/--cert 指定，或设置 FNPACK_KEY/FNPACK_CERT。"
    )


def stage_project(workdir):
    proj = os.path.join(workdir, "proj")
    shutil.copytree(FNS_DIR, proj)
    app = os.path.join(proj, "app")
    os.makedirs(app, exist_ok=True)
    shutil.copy2(MANAGER, os.path.join(app, "wg-manager.py"))
    shutil.copytree(WEB_DIR, os.path.join(app, "web"))
    for junk in ("__pycache__", ".DS_Store"):
        for base, dirs, _files in os.walk(proj):
            if junk in dirs:
                shutil.rmtree(os.path.join(base, junk), ignore_errors=True)
    return proj


def run_fnpack(fnpack, proj, key, cert, workdir):
    env = dict(os.environ)
    env["TEMP"] = workdir
    env["TMP"] = workdir
    cmd = [fnpack, "build", "--key", key, "--cert", cert]
    proc = subprocess.run(cmd, cwd=proj, env=env, capture_output=True, text=True)
    out = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        die("fnpack build 失败：\n%s" % out)
    fpk = os.path.join(proj, "fn-wg-web.fpk")
    if not os.path.isfile(fpk):
        die("fnpack 未产出 fn-wg-web.fpk：\n%s" % out)
    return fpk, out


def verify_signed(fpk, want_ver):
    """签名包自检：必须有 META-INF 签名、版本/权限正确、app.tgz 内含运行文件。"""
    problems = []
    with tarfile.open(fpk, "r:*") as t:
        names = {m.name for m in t.getmembers()}
        for must in ("manifest", "app.tgz", "config/privilege", "META-INF/checksums.json",
                     "META-INF/signature.json", "META-INF/developer.crt",
                     "wizard/install", "wizard/upgrade", "wizard/uninstall", "wizard/config",
                     "ICON.PNG", "ICON_256.PNG"):
            if must not in names:
                problems.append("缺少成员 " + must)

        manifest = t.extractfile("manifest").read().decode("utf-8")
        if ("version" in manifest) and (want_ver not in manifest):
            problems.append("manifest 版本不是 " + want_ver)
        for need in ("os_min_version", "desktop_applaunchname", "install_type"):
            if need not in manifest:
                problems.append("manifest 缺字段 " + need)

        priv = json.loads(t.extractfile("config/privilege").read().decode("utf-8"))
        if (priv.get("defaults") or {}).get("run-as") != "package":
            problems.append("privilege 不是 run-as=package（上架要求）")
        if "docker" not in (priv.get("join-groups") or []):
            problems.append("privilege 缺 join-groups: docker（容器模式需要）")

        sig = json.loads(t.extractfile("META-INF/signature.json").read().decode("utf-8"))
        if sig.get("algorithm") != "RSA-SHA256":
            problems.append("签名算法异常: %r" % sig.get("algorithm"))
        sums = json.loads(t.extractfile("META-INF/checksums.json").read().decode("utf-8"))
        if not sums.get("files"):
            problems.append("checksums.json 为空")
        else:
            covered = {f["path"] for f in sums["files"]}
            for need in ("manifest", "app.tgz", "config/privilege"):
                if need not in covered:
                    problems.append("checksums.json 未覆盖 " + need)

        app_bytes = t.extractfile("app.tgz").read()
        with tarfile.open(fileobj=io.BytesIO(app_bytes), mode="r:*") as inner:
            inner_names = {m.name for m in inner.getmembers()}
        for must in ("wg-manager.py", "web/app.js", "web/index.html", "web/style.css", "ui/config",
                     "docker/docker-compose.yaml"):
            if must not in inner_names:
                problems.append("app.tgz 缺 " + must)
        # compose 迁移（0.6.6）：容器由 docker-project 资源声明，resource 必须声明它。
        res = json.loads(t.extractfile("config/resource").read().decode("utf-8"))
        projects = ((res.get("docker-project") or {}).get("projects") or [])
        if not projects or not all(p.get("name") and p.get("path") for p in projects):
            problems.append("config/resource 未声明 docker-project projects（容器将不受 fnOS 管理）")
        if b'signature' not in t.extractfile("META-INF/signature.json").read():
            problems.append("signature.json 内容异常")

    if problems:
        die("签名包自检失败：\n  - " + "\n  - ".join(problems))
    return sig


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser(description="构建并签名 fn-wg-web 生产安装包")
    ap.add_argument("--key", help="开发者私钥路径")
    ap.add_argument("--cert", help="开发者证书路径")
    ap.add_argument("--keep-staging", action="store_true", help="保留临时工程目录，便于排查")
    args = ap.parse_args()

    ver = check_versions()
    fnpack = find_fnpack()
    key, cert = find_certs(args.key, args.cert)

    print("[build_signed] 版本 %s" % ver)
    print("[build_signed] fnpack: %s" % fnpack)
    print("[build_signed] 证书: %s" % cert)

    workdir = tempfile.mkdtemp(prefix="fnwgsign-", dir=DIST_DIR if os.path.isdir(DIST_DIR) else None)
    try:
        proj = stage_project(workdir)
        fpk_src, out = run_fnpack(fnpack, proj, key, cert, workdir)
        sig = verify_signed(fpk_src, ver)

        os.makedirs(DIST_DIR, exist_ok=True)
        dst = os.path.join(DIST_DIR, "fn-wg-web_%s_all.fpk" % ver)
        tmp = dst + ".tmp"
        shutil.copy2(fpk_src, tmp)
        os.replace(tmp, dst)

        size = os.path.getsize(dst)
        digest = sha256_file(dst)
        print("[build_signed] 已签名并校验通过：%s" % dst)
        print("[build_signed] 大小 %d 字节" % size)
        print("[build_signed] SHA256 %s" % digest)
        print("[build_signed] 签名算法 %s，证书指纹 %s" % (sig.get("algorithm"), sig.get("certificate_sha256")))
    finally:
        if args.keep_staging:
            print("[build_signed] 保留临时目录：%s" % workdir)
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    main()
