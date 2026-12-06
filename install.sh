#!/usr/bin/env bash
# 幂等安装：把 pigai 软链到 ~/.local/bin
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${HOME}/.local/bin"
mkdir -p "$BIN"
chmod +x "$HERE/pigai"
ln -sfn "$HERE/pigai" "$BIN/pigai"
echo "已安装: $BIN/pigai -> $HERE/pigai"
echo "检查依赖: python3 -c 'import requests, cryptography, bs4, lxml'"
python3 -c 'import requests, cryptography, bs4, lxml; print("依赖 OK")'
command -v pigai >/dev/null 2>&1 || echo "提示: $BIN 不在 PATH 中，请加入 PATH"
