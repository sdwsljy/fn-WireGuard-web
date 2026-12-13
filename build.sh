#!/bin/bash
# ============================================================
# fn-wg-web 打包脚本（Linux / fnOS）
# 生成 fnOS 可安装的 .fpk 应用包
# ============================================================
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"

echo "==> 生成图标"
python3 "$ROOT/build-tools/make-icons.py"

echo "==> 签名打包 fpk（生产唯一交付物）"
# 需要开发者证书：默认读取 ../证书/developer.{key,crt}，
# 也可用 FNPACK_KEY / FNPACK_CERT 或 --key/--cert 指定。
python3 "$ROOT/build-tools/build_signed.py" "$@"
