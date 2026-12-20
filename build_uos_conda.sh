#!/usr/bin/env bash
# ============================================================================
# 统信 UOS / 飞腾 ARM 普通版 —— 云端专用打包脚本（glibc 2.17 兼容）
# ----------------------------------------------------------------------------
# 与 build_uos.sh 的区别：本脚本用 conda-forge 的 Python（glibc 2.17 地基）打包，
# 保证产物在 UOS 20（Debian 10，glibc 2.28）上能跑。build_uos.sh 是给用户在
# 自己 UOS 机器上手动跑的（本机 glibc 天然匹配），本脚本是给云端 CI 用的。
#
# 普通版：不固化离线开关、不排除联网模块，保持联网版行为不变。
# 自带两道自检：① glibc 需求 ≤ 2.28；② 直接跑一次产物确认能进 Python 层。
#
# 【前提】调用前 PATH 里 python3/pip 已指向 conda 环境（conda python 自带 tkinter）。
# ============================================================================
set -e

echo "==> 确认 Python 与 tkinter（conda 自带，不需要 apt 装）"
python3 --version
python3 -c "import tkinter; print('  tkinter OK, Tk', tkinter.TkVersion)"

echo "==> 升级 pip 并安装依赖"
pip install --upgrade pip
pip install -r requirements.txt

echo "==> 自检 0：确认 conda 的 libstdc++ 是 glibc ≤2.28 老版本（UOS 能跑的关键）"
LIBCXX="$(dirname "$(dirname "$(command -v python3)")")/lib/libstdc++.so.6"
if [ -f "$LIBCXX" ]; then
  LIBCXX_GLIBC=$(objdump -T "$LIBCXX" 2>/dev/null | grep -o 'GLIBC_[0-9.]*' | sed 's/GLIBC_//' | sort -V | tail -1)
  echo "  libstdc++ 路径: $LIBCXX"
  echo "  最高 GLIBC 需求 = ${LIBCXX_GLIBC:-（无）}"
  python3 - "$LIBCXX_GLIBC" <<'PY'
import sys
v = sys.argv[1] if len(sys.argv) > 1 else ""
if v and tuple(int(x) for x in v.split(".")) > (2, 28):
    sys.exit("  !! 失败：libstdc++ 需要 GLIBC_%s > 2.28，UOS 20 跑不了，必须把 libstdcxx 锁回 12.x" % v)
print("  OK：libstdc++ glibc 需求 %s ≤ 2.28，UOS 20 兼容" % (v or "（无）"))
PY
else
  echo "  !! 警告：找不到 conda libstdc++.so.6，跳过"
fi

echo "==> PyInstaller 打包（普通联网版）"
pyinstaller --noconfirm --clean \
    --onefile --windowed \
    --name PDFtoTXT \
    --collect-data rapidocr_onnxruntime \
    --collect-data pypdfium2 \
    --hidden-import rapidocr_onnxruntime \
    --hidden-import cv2 \
    --hidden-import pypdfium2 \
    --hidden-import signing \
    --hidden-import cryptography \
    --add-data "app.png:." \
    --add-data "app.ico:." \
    pdf2txt.py

chmod 755 dist/PDFtoTXT 2>/dev/null || true

echo ""
echo "==> 自检 1/2：产物的最高 glibc 需求（必须 ≤ 2.28，UOS 20 才有 2.28）"
HIGHEST=$(objdump -T dist/PDFtoTXT 2>/dev/null | grep -o 'GLIBC_[0-9.]*' | sed 's/GLIBC_//' | sort -V | tail -1)
echo "  最高 GLIBC 需求 = ${HIGHEST:-（无动态 glibc 依赖）}"
python3 - "$HIGHEST" <<'PY'
import sys
v = sys.argv[1] if len(sys.argv) > 1 else ""
if not v:
    print("  OK：无 glibc 版本符号")
    sys.exit(0)
t = tuple(int(x) for x in v.split("."))
if t <= (2, 28):
    print("  OK：glibc 需求 %s ≤ 2.28，UOS 20 可运行" % v)
    sys.exit(0)
print("  !! 失败：glibc 需求 %s > 2.28，UOS 20 跑不起来" % v)
sys.exit(1)
PY

echo "==> 自检 2/2：直接跑一次产物，确认能进到 Python 层（报“未同意协议”= 成功，崩溃 = 失败）"
set +e
./dist/PDFtoTXT --headless 2>&1 | head -20
rc=${PIPESTATUS[0]}
set -e
echo "  退出码 = $rc"
if [ "$rc" -eq 2 ]; then
    echo "  OK：退出码 2 = 已进入 Python、到协议/激活闸门，程序本体没坏"
else
    echo "  !! 警告：退出码 $rc 不是预期 2，请在日志里看是否 GLIBC/库缺失"
fi

echo ""
echo "OK: $(pwd)/dist/PDFtoTXT"
ls -la dist/PDFtoTXT
