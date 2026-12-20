#!/usr/bin/env bash
# ============================================================================
# 统信 UOS / 飞腾 ARM 离线安全版 打包脚本（云端 ARM 机器用）
# ----------------------------------------------------------------------------
# 在 build_uos.sh 基础上做两件涉密版专属的事：
#   1. 构建期把 pdf2txt.py 的 OFFLINE_SECURE 开关固化为常量 True（不依赖运行时环境变量）；
#   2. PyInstaller 打包时物理排除 feedback / smtplib / signing 等联网模块。
# 产物名 PDFtoTXT_Secure（区别于普通版 PDFtoTXT），交给 workflow 作为 artifact 上传，
# 绝不进公开 Release、绝不改更新清单。
# ============================================================================
set -e

if command -v sudo >/dev/null 2>&1 && [ "$(id -u)" -ne 0 ]; then
  SUDO="sudo"
else
  SUDO=""
fi

echo "==> 系统组件"
if ! python3 -c "import tkinter" 2>/dev/null || ! python3 -m venv --help >/dev/null 2>&1; then
  $SUDO apt update
  $SUDO apt install -y python3-tk python3-venv python3-pip
fi

echo "==> 虚拟环境"
if [ ! -d "venv_uos_offline" ]; then
  python3 -m venv venv_uos_offline
fi
# shellcheck disable=SC1091
source venv_uos_offline/bin/activate

echo "==> 依赖"
pip install --upgrade pip
pip install -r requirements.txt

echo "==> 构建期固化离线开关 + 排除联网模块"
python3 - <<'PY'
src = open('pdf2txt.py', encoding='utf-8').read()
old = 'OFFLINE_SECURE = os.environ.get("PDF2TXT_OFFLINE_SECURE", "").strip() == "1"'
new = 'OFFLINE_SECURE = True  # 构建期固化：离线安全版'
assert old in src, '找不到 OFFLINE_SECURE 开关行，拒绝构建'
open('_pdf2txt_offline_build.py', 'w', encoding='utf-8').write(src.replace(old, new, 1))
print('已生成临时离线源码，开关固化为 True')
PY

echo "==> PyInstaller 打包（离线安全版）"
pyinstaller --noconfirm --clean \
    --onefile --windowed \
    --name PDFtoTXT_Secure \
    --collect-data rapidocr_onnxruntime \
    --collect-data pypdfium2 \
    --hidden-import rapidocr_onnxruntime \
    --hidden-import cv2 \
    --hidden-import pypdfium2 \
    --hidden-import secure_auth \
    --hidden-import cryptography \
    --exclude-module feedback \
    --exclude-module smtplib \
    --exclude-module signing \
    --add-data "app.png:." \
    --add-data "app.ico:." \
    _pdf2txt_offline_build.py

rm -f _pdf2txt_offline_build.py
chmod -R a+rX dist venv_uos_offline 2>/dev/null || true
chmod 755 dist/PDFtoTXT_Secure 2>/dev/null || true

echo ""
echo "OK: $(pwd)/dist/PDFtoTXT_Secure"
ls -la dist/PDFtoTXT_Secure
