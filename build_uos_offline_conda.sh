#!/usr/bin/env bash
# ============================================================================
# 统信 UOS / 飞腾 ARM 离线安全版 —— 云端专用打包脚本（glibc 2.17 兼容）
# ----------------------------------------------------------------------------
# 【为什么要有这个脚本，而不是用 build_uos_offline.sh】
#   build_uos_offline.sh 在"系统 Python + venv"里打包，打包机器的 glibc 是多少，
#   产物就要多少。GitHub 的 ubuntu-22.04-arm 是 glibc 2.35，打出来的程序放到
#   UOS 20（Debian 10，glibc 2.28）上会报 "GLIBC_2.29/2.30… not found"，连 Python
#   都进不去，表现为"双击完全没反应"。
#
#   本脚本改用 conda-forge 的 Python：conda-forge 的所有 Linux 包都在 glibc 2.17 的
#   老地基上构建，打出来的程序要求 glibc ≥ 2.17，比 UOS 20 的 2.28 还低，稳跑。
#
#   脚本里自带两道自检：① objdump 看产物的最高 glibc 需求必须 ≤ 2.28；
#   ② 直接跑一次产物，确认能进到 Python 层（报"未授权"= 启动成功，而不是崩溃）。
#
# 【前提】调用前 PATH 里 python3/pip 已指向 conda 环境（conda python 自带 tkinter）。
#         本脚本不建 venv，直接用当前 conda 环境，避免 venv 里找不到 tkinter。
# ============================================================================
set -e

# ===== 关键修复 1：让 PyInstaller 从 conda 的 lib 目录解析共享库依赖 =====
# conda-forge 的 libstdc++/libgcc/openssl 等全是 glibc 2.17 地基；系统 /usr/lib 里的是
# glibc 2.34/2.35。若不设 LD_LIBRARY_PATH，PyInstaller 会去系统路径找依赖，把高 glibc 库
# 打进产物，导致 UOS 20（glibc 2.28）报 "GLIBC_2.33/2.34 not found"。
CONDA_LIB="$(python3 -c 'import sys,os;print(os.path.join(os.path.dirname(os.path.dirname(sys.executable)),"lib"))')"
export LD_LIBRARY_PATH="$CONDA_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
echo "==> LD_LIBRARY_PATH 已指向 conda lib: $CONDA_LIB"

echo "==> 确认 Python 与 tkinter（conda 自带，不需要 apt 装）"
python3 --version
python3 -c "import tkinter; print('  tkinter OK, Tk', tkinter.TkVersion)"

echo "==> 升级 pip 并安装依赖"
pip install --upgrade pip
pip install -r requirements.txt

# ===== 关键修复 2：卸载 rapidocr 连带装的 opencv-python（完整版，含 Qt5）=====
# rapidocr_onnxruntime 依赖 opencv-python（完整版，自带 Qt5），Qt5 会拖进系统 glib/ICE/SM 等
# 高 glibc 库。本项目纯 OCR 只用 cv2 做图像处理、不调用 cv2.imshow，headless 版完全够用。
pip uninstall -y opencv-python || true

echo "==> 修复 libstdc++/libgcc：pip 轮子里可能自带 glibc>2.28 的版本，全部换成 conda 的 glibc 2.17 版"
python3 - <<'PY'
import os, sys, shutil, subprocess

def glibc_max(path):
    try:
        out = subprocess.check_output(["objdump", "-T", path], text=True, stderr=subprocess.DEVNULL)
    except Exception:
        return None
    vers = set()
    for line in out.splitlines():
        for tok in line.split():
            if tok.startswith("GLIBC_") and len(tok) > 6 and tok[6].isdigit():
                vers.add(tok[6:])
    return max(vers, key=lambda s: tuple(int(x) for x in s.split("."))) if vers else None

def newer(a, b):
    return tuple(int(x) for x in a.split(".")) > tuple(int(x) for x in b.split("."))

conda_libdir = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "lib")
targets = {
    "libstdc++.so.6": os.path.join(conda_libdir, "libstdc++.so.6"),
    "libgcc_s.so.1": os.path.join(conda_libdir, "libgcc_s.so.1"),
}
sp = subprocess.check_output([sys.executable, "-c",
    "import site;print(site.getsitepackages()[0])"], text=True).strip()
replaced = 0
for root, dirs, files in os.walk(sp):
    for f in files:
        for name, src in targets.items():
            if f == name or f.startswith(name + "."):
                if os.path.isfile(src):
                    p = os.path.join(root, f)
                    g = glibc_max(p)
                    if g and newer(g, "2.28"):
                        shutil.copy2(src, p)
                        print("  替换 glibc-%s 的 %s <- conda(2.17): %s" % (g, f, p))
                        replaced += 1
print("共替换 %d 个库（0 个=轮子里没有 glibc>2.28 的库，无需处理）" % replaced)
PY

echo "==> 构建期固化离线开关（OFFLINE_SECURE = True）+ 排除联网模块"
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
chmod 755 dist/PDFtoTXT_Secure 2>/dev/null || true

echo ""
echo "==> 自检 1/2：解包产物，扫描所有内嵌 .so 的最高 glibc 需求（必须全部 ≤ 2.28）"
rm -rf dist/PDFtoTXT_Secure_extracted
python3 pyinstxtractor.py dist/PDFtoTXT_Secure > /tmp/pyinstxtractor.log 2>&1 || {
  echo "  !! 解包失败（见 /tmp/pyinstxtractor.log）"; exit 1; }
EXDIR="dist/PDFtoTXT_Secure_extracted"
python3 - "$EXDIR" <<'PY'
import sys, os, subprocess
exdir = sys.argv[1]
def glibc_max(path):
    try:
        out = subprocess.check_output(["objdump", "-T", path], text=True, stderr=subprocess.DEVNULL)
    except Exception:
        return None
    vers = set()
    for line in out.splitlines():
        for tok in line.split():
            if tok.startswith("GLIBC_") and len(tok) > 6 and tok[6].isdigit():
                vers.add(tok[6:])
    return max(vers, key=lambda s: tuple(int(x) for x in s.split("."))) if vers else None
def newer(a, b):
    return tuple(int(x) for x in a.split(".")) > tuple(int(x) for x in b.split("."))
bad, count, maxall = [], 0, "0.0"
for root, dirs, files in os.walk(exdir):
    for fn in files:
        p = os.path.join(root, fn)
        with open(p, "rb") as f:
            if f.read(4) != b"\x7fELF":
                continue
        g = glibc_max(p)
        if g is None:
            continue
        count += 1
        rel = os.path.relpath(p, exdir)
        if newer(g, "2.28"):
            bad.append((rel, g))
            print("  !! glibc-%s > 2.28 : %s" % (g, rel))
        if newer(g, maxall):
            maxall = g
print("  共扫描 %d 个 ELF，全局最高 GLIBC 需求 = %s" % (count, maxall))
if bad:
    print("  !! 失败：%d 个内嵌库 glibc 需求 > 2.28，UOS 20 跑不起来" % len(bad))
    sys.exit(1)
print("  OK：所有内嵌库 glibc ≤ 2.28，UOS 20 可运行")
PY

echo "==> 自检 2/2：直接跑一次产物，确认能进到 Python 层（报“未授权”= 成功，崩溃 = 失败）"
set +e
./dist/PDFtoTXT_Secure --headless 2>&1 | head -20
rc=${PIPESTATUS[0]}
set -e
echo "  退出码 = $rc"
if [ "$rc" -eq 3 ]; then
    echo "  OK：退出码 3 = 已进入 Python、到达授权闸门（无授权正常拒绝），程序本体没坏"
else
    echo "  !! 警告：退出码 $rc 不是预期 3，请在日志里看是否 GLIBC/库缺失"
fi

echo ""
echo "OK: $(pwd)/dist/PDFtoTXT_Secure"
ls -la dist/PDFtoTXT_Secure
