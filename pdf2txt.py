# -*- coding: utf-8 -*-
"""PDF 转 TXT —— 哈夫克图片同款深色界面，但这是一个独立、干净、可商用的小工具。

功能：
  * 单个文件 / 批量文件 两种选择模式；
  * 把 PDF 里的「原生文字层」直接扒成 .txt；
  * 如果 PDF 含图片（扫描件 / 图片里的字），可选 OCR 把图片里的字也扒下来；
  * 输出 UTF-8（带 BOM，记事本不乱码）；
  * 额外支持无界面模式：pdf2txt.exe --headless --in a.pdf --out a.txt --mode image
    （方便自动批量 / 脚本调用，也方便自测）。

许可证（全部可商用、可再分发）：
  pypdfium2  -> BSD-3-Clause   （Chrome 同款 PDF 引擎，负责读文字 + 把页面渲染成图）
  RapidOCR   -> Apache-2.0     （负责图片里的字，自带模型，离线可用）
  opencv / pillow / onnxruntime -> 上述 OCR 的配套依赖
"""
from __future__ import annotations

import os
import re
import secrets
import sys
import struct
import math
import time
import threading
import queue
import traceback
import subprocess

import tkinter as tk
from tkinter import font as tkfont, filedialog, messagebox
import tkinter.scrolledtext as scrolledtext

import json
import hashlib
import tarfile
import tempfile

# ==========================================================================
# 离线安全版开关（政府/单位内网用）
# --------------------------------------------------------------------------
# 构建时设环境变量 PDF2TXT_OFFLINE_SECURE=1 再打包，即为「离线安全版」：
#   * 砍掉所有联网：检查更新、反馈发信、崩溃自动上报、激活联网校验、签名清单读取；
#   * 界面隐藏「检查更新 / 反馈 / 激活」按钮；
#   * 启动必须验本机授权文件（机器绑定），无授权 / 换机器一律拒绝运行。
# 默认 False：普通联网版行为完全不变（Windows / 现有 UOS 版照旧）。
# ==========================================================================
OFFLINE_SECURE = os.environ.get("PDF2TXT_OFFLINE_SECURE", "").strip() == "1"

# 联网模块只在普通版导入。离线版连这些模块都不加载，配合打包时 --exclude-module
# 可做到二进制里物理没有 smtplib/urllib 的网络代码（真·断网，不是靠不调用）。
if not OFFLINE_SECURE:
    import urllib.request
    from urllib.parse import urlparse
    import feedback  # 反馈模块：点「反馈」发邮件给作者 + 出错自动记录并询问是否发送
    import signing    # 签名模块：清单/名单验章（防仓库/代理/中间人篡改）
import pypdfium2 as pdfium
from PIL import Image
import numpy as np

# RapidOCR 比较重，用到（用户选了“含图片”）时才导入，纯文字模式启动更快。
RapidOCR = None
_OCR_ENGINE = None
_OCR_FAILED = False


# ==========================================================================
# 版本 & 更新（获取更新能力的核心配置，全在这里）
# ==========================================================================
# 当前版本号（以后发新版，只改这一行就行）。程序拿它和线上清单比对。
APP_VERSION = "1.0.37"

# 更新清单（manifest）地址：一个公开、不需要密码就能访问的 JSON 文件。
# 推荐放在 GitHub 仓库里（见 UPDATE.md 说明）。下面这行是示例占位，
# 你发版前把它换成自己的地址即可，只改这一处。
UPDATE_MANIFEST_URL = "https://raw.githubusercontent.com/wang1357441/pdf2txt-dist/main/manifest.json"

# 清单镜像站（国内拉 raw.githubusercontent 慢，用 jsDelivr 兜底；出错自动退回直连）。
UPDATE_MANIFEST_MIRROR = "https://cdn.jsdelivr.net/gh/wang1357441/pdf2txt-dist@main/manifest.json"

# 是否一打开程序就自动检查更新（默认关，免得每次启动都联网；想开改成 True）。
AUTO_CHECK_ON_START = False

# ==========================================================================
# 商用激活（联网校验：每个激活码仅限激活一次；吊销可经服务端作废）
# ==========================================================================
# 设计（2026-10-07）：
#   云端名单 licenses.json 给每个码记三个状态 —— valid（能用）/ used（已用过）/ revoked（拉黑）。
#   激活时由“云端小后台”把码从 valid 挪到 used，保证“同码不能二次激活”；
#   自己这台电脑再启动时云端返回 used，软件视为已授权（不锁自己）；
#   以后想重发同码，用 gen_keys 工具把它塞回 valid 即可。
#   客户端只读 GitHub 上的公开名单；真正“写 used”的动作由 ACTIVATION_ENDPOINT 指向的小后台完成
#   （密钥只在服务端，软件里只有这个网址）。留空则退化为“只读校验”（激活照常成功，但不强制跨机只能用一次）。
# 激活后端已迁到 GitHub 上的 licenses.json（见下方 LICENSE_REPO / LICENSE_SOURCES），
# 不再依赖国内连不上的 workers.dev。文件里只存激活码的 SHA-256 哈希，不泄露真码。
# 激活码字符表（去掉易混的 0/O/1/I/L 等）。
LICENSE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LICENSE_CODE_LEN = 16   # 4 组 x 4 位


# ==========================================================================
# 首次使用许可协议（商用：第一次打开必须同意，之后不再弹）
# ==========================================================================
EULA_VERSION = 2   # 协议文字改了就 +1，会重新要求用户再看一次并同意
EULA_TITLE = "PDF 转 TXT 软件许可协议（最终用户许可协议 EULA）"
EULA_TITLE_OFFLINE = "PDF 转 TXT 软件许可协议（离线安全版）"

# 下面两份协议正文：离线安全版（不联网、无激活码）和普通版（含激活/反馈）分开写，
# 保证协议与程序真实行为一致。想改文字直接改对应字符串即可（保持三引号包裹）。

# ---------------------------------------------------------------------------
# 离线安全版协议：核心是「离线、不联网、不收集、不上传、不泄露」，无激活码条款。
# ---------------------------------------------------------------------------
EULA_TEXT_OFFLINE = """PDF 转 TXT 软件许可协议（离线安全版）

重要提示：在您使用本软件之前，请仔细阅读本协议的每一条款。一旦您点击「同意并继续使用」，即表示您已阅读、理解并同意受本协议全部条款约束。如果您不同意本协议的任何条款，请勿使用本软件，并关闭本程序。

一、隐私与信息安全（请务必知悉）
1. 本软件是「离线安全版」，所有功能都在您自己的电脑本地完成，不需要联网，也不会联网。
2. 本软件不会收集、上传、传输或存储您的任何文件内容、图片、文字、识别结果或个人信息，也不会向任何服务器、任何第三方发送任何数据。
3. 您导入的 PDF 原文、识别出的文字以及转换生成的 TXT 文件，全部只在您本机、由您指定的位置生成和保存，全程不会离开您的电脑。
4. 本软件不含任何联网回传、数据统计、远程监控、广告推送、云同步或后台自动更新等功能。
5. 软件自身不会泄露您的信息；但请同时注意保管好您的电脑和转换生成的文件，避免因您自己复制、外发或他人使用您的电脑而造成信息外泄。

二、许可授予
本软件著作权归作者所有。在您同意本协议的前提下，作者授予您一项个人的、非独占的、不可转让的、有限的使用许可，允许您在您自有的设备上安装和使用本软件。

三、使用限制
未经作者书面许可，您不得：
（1）对本软件进行反向工程、反编译或反汇编；
（2）出租、出借、出售、转售或再分发本软件；
（3）移除或篡改本软件中的任何著作权、商标或许可声明；
（4）将本软件用于任何违法用途。

四、转换结果与识别准确性
1. 对于扫描件、图片型 PDF，本软件依靠 OCR 光学字符识别技术提取文字，识别结果可能存在错字、漏字或排版偏差。
2. 对于重要、涉密或具有法律效力的文件，请您在转换后自行核对结果。

五、免责声明
1. 本软件按「现状」提供，不提供任何明示或暗示的担保，包括但不限于对准确性、可靠性、适用性或特定用途适用性的担保。
2. 在适用法律允许的最大范围内，作者对因使用或无法使用本软件而造成的任何直接或间接损失（包括但不限于数据丢失、误转换、识别错误、业务中断、利润损失等）不承担任何责任。
3. 建议您在使用前对重要文件做好备份。

六、协议更新
作者可能不时更新本协议。若协议发生重要变更，新版本软件会在首次启动时再次请您确认。

七、终止
若您违反本协议任何条款，本许可自动终止，您应停止使用并删除本软件的所有副本。

如果您尚未达到法定年龄，请在监护人的陪同下阅读并确认本协议。
"""

# ---------------------------------------------------------------------------
# 普通版协议：如实说明联网用途（激活码验证、更新、用户主动反馈），承诺不读取/上传文件内容。
# ---------------------------------------------------------------------------
EULA_TEXT = """PDF 转 TXT 软件许可协议（最终用户许可协议 EULA）

重要提示：在您使用本软件之前，请仔细阅读本协议的每一条款。一旦您点击「同意并继续使用」，即表示您已阅读、理解并同意受本协议全部条款约束。如果您不同意本协议的任何条款，请勿使用本软件，并关闭本程序。

1. 隐私与信息安全
本软件仅在下列情形下联网：进行激活码验证、检查更新，以及您在界面上主动点击「反馈」时发送反馈。除此之外，本软件不会读取、收集或上传您的 PDF 文件内容、识别结果或任何个人信息；您转换生成的文件只保存在您本机指定的位置。

2. 许可授予
本软件著作权归作者所有。在您同意本协议的前提下，作者授予您一项个人的、非独占的、不可转让的、有限的使用许可，允许您在您自有的设备上安装和使用本软件。

3. 使用限制
未经作者书面许可，您不得：
（1）对本软件进行反向工程、反编译或反汇编；
（2）出租、出借、出售、转售或再分发本软件；
（3）移除或篡改本软件中的任何著作权、商标或许可声明；
（4）将本软件用于任何违法用途。

4. 商业使用
本软件为商用软件。如需进行大规模、企业或商业部署，请与作者联系获取相应授权。

5. 激活与验证
本软件（Windows 版）采用激活码机制进行授权验证。您理解并同意：激活码依设备进行核验，作者可依法依规对违规或已泄露的激活码进行吊销。

6. 免责声明
本软件按「现状」提供，不提供任何明示或暗示的担保。在适用法律允许的最大范围内，作者对因使用或无法使用本软件而导致的任何直接或间接损失（包括但不限于数据丢失、误转换、识别错误、业务中断、利润损失等）不承担任何责任。建议您在使用前对重要文件做好备份。

7. 协议更新
作者可能不时更新本协议。若协议发生重要变更，新版本软件会在首次启动时再次请您确认。

8. 终止
若您违反本协议任何条款，本许可自动终止，您应停止使用并删除本软件的所有副本。

如果您尚未达到法定年龄，请在监护人的陪同下阅读并确认本协议。
"""


def _current_eula_title():
    """根据当前构建是否为离线安全版，返回协议标题。"""
    return EULA_TITLE_OFFLINE if OFFLINE_SECURE else EULA_TITLE


def _current_eula_text():
    """根据当前构建是否为离线安全版，返回对应的协议正文。"""
    return EULA_TEXT_OFFLINE if OFFLINE_SECURE else EULA_TEXT


# ==========================================================================
# 主题（配色、圆角、字体，全部集中一处，不抄字面量）
# ==========================================================================
BG_APP = "#101114"
BG_PANEL = "#181a20"
BG_ELEV = "#1e2128"
BG_HOVER = "#24272f"
BG_ACTIVE = "#2d313a"
BG_SUNKEN = "#0d0e11"
STROKE = "#2a2e37"
STROKE_SOFT = "#21242b"

FG_TEXT = "#eceef2"
FG_DIM = "#8b93a1"
FG_MUTED = "#5d6572"
FG_ON_ACCENT = "#ffffff"

ACCENT = "#4c8dff"
ACCENT_HOVER = "#5f9bff"
ACCENT_PRESS = "#3d7ae8"
FG_OK = "#3ddc84"
FG_WARN = "#ffc94d"
FG_BAD = "#ff5f56"

RADIUS_SM = 6
RADIUS_MD = 10
RADIUS_LG = 14
PAD = 12

FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"


def font(size: int, weight: str = "normal") -> tuple:
    return (FONT_UI, size, weight)


def mono(size: int, weight: str = "normal") -> tuple:
    return (FONT_MONO, size, weight)


def resource_path(rel: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def open_path(path: str):
    """跨平台打开文件/文件夹：Windows 用 startfile，Linux（含统信 UOS）用 xdg-open，macOS 用 open。"""
    if not path or not os.path.exists(path):
        return
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)
        elif sys.platform.startswith("darwin"):
            subprocess.run(["open", path], check=False)
        else:  # Linux / 统信 UOS 等
            subprocess.run(["xdg-open", path], check=False)
    except Exception:
        pass


# ==========================================================================
# 版本比较 & 更新检查（纯函数 / 标准库，不依赖任何第三方包）
# ==========================================================================
def _parse_ver(v):
    """把 '1.2.3' 变成 (1, 2, 3)，方便比大小。"""
    parts = re.findall(r"\d+", v or "")
    nums = [int(p) for p in parts[:3]]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums)


def _version_newer(remote, current):
    """remote 版本是不是比 current 新。比不出就当没新（保守）。"""
    try:
        return _parse_ver(remote) > _parse_ver(current)
    except Exception:
        return False


def fetch_manifest(url, timeout=10):
    """下载并解析更新清单 JSON。失败一律抛异常，由调用方决定怎么提示。"""
    req = urllib.request.Request(url, headers={"User-Agent": "PDFtoTXT-Updater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    return json.loads(raw)


def _update_dir():
    """更新下载的落地目录（关键修复，2026-10-04）。

    以前 ``dest`` 取 ``os.path.dirname(sys.executable)``；当 exe 在桌面上时，
    那等于桌面 —— 于是 ``.part`` 分片、合并临时文件全甩到桌面上（用户一查更新，
    桌面就多一堆碎片，正是这次要修的毛病）。

    现在统一下到「本地应用数据目录」里的专门文件夹，桌面保持干净。
    安装那段用的是 ``dest`` 的**绝对路径**，所以换到这儿照样能把新 exe 装回桌面。
    """
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA")
    else:
        base = os.environ.get("XDG_CACHE_HOME")
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    d = os.path.join(base, "PDFtoTXT", "updates")
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except Exception:
        # 兜底：本地数据目录建不了，就用系统临时目录
        d = os.path.join(tempfile.gettempdir(), "PDFtoTXT_updates")
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
        return d


def _download_file(url, dest, timeout=60, progress=None, expect_size=0):
    """下载文件到 dest，返回它的 sha256（十六进制小写）。progress(got, total) 可选。

    断点续传（重点）：
    - 先下到 dest + ".part" 临时文件，全部收完、校验通过后才原子替换成 dest。
    - 上次下到一半断了，这次会从上次的位置接着下（发 HTTP Range 请求），而不是从头重来。
      专门对付网络不稳、大文件（100+MB）容易断的情况。
    - 用一个 .part.meta 小文件记住「这个 .part 是哪个 url 下的」，避免不同版本 / 不同源
      的半截文件串味导致损坏（例如 v1.0.8 的半截被误当成 v1.0.9 的续传）。
    - 服务器若不支持 Range（返回 200 整包），自动退回「从头重写」，绝不损坏文件。
    - 中途断了：保留 .part + .meta，下次同一个 url 一来就接着下。
    """
    import time
    tmp = dest + ".part"
    meta = dest + ".part.meta"
    resume_from = 0
    # 看本地有没有「同一个 url」的半截文件可以续
    if os.path.exists(tmp) and os.path.getsize(tmp) > 0:
        same_url = False
        try:
            with open(meta, "r", encoding="utf-8") as fh:
                same_url = fh.read().strip() == url
        except Exception:
            same_url = False
        cur = os.path.getsize(tmp)
        if same_url and (not expect_size or cur < expect_size):
            resume_from = cur
        else:
            # 不是同一个 url，或已经下满却没替换成功 → 当作废，重头来
            try:
                os.remove(tmp)
            except Exception:
                pass
            try:
                os.remove(meta)
            except Exception:
                pass
            resume_from = 0
    # 记下 url，方便下次续传时判断是不是同一个文件
    try:
        with open(meta, "w", encoding="utf-8") as fh:
            fh.write(url)
    except Exception:
        pass
    headers = {"User-Agent": "PDFtoTXT-Updater/1.0"}
    if resume_from > 0:
        headers["Range"] = "bytes=%d-" % resume_from
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        code = resp.getcode()
        if code == 206:                      # 服务器认 Range：接着下
            remaining = int(resp.headers.get("Content-Length", "0") or "0")
            total = resume_from + remaining
            mode = "ab"
        else:                                # 200 整包：从头重写（绝不损坏）
            total = int(resp.headers.get("Content-Length", "0") or "0")
            mode = "wb"
            resume_from = 0
        hasher = hashlib.sha256()
        # 续传时先把已下的部分算进哈希，保证整包顺序一致（校验才对得上）
        if resume_from > 0:
            with open(tmp, "rb") as pf:
                while True:
                    buf = pf.read(1 << 16)
                    if not buf:
                        break
                    hasher.update(buf)
        got = resume_from
        chunk = 1 << 16
        last_t = time.time()
        try:
            with open(tmp, mode) as f:
                while True:
                    buf = resp.read(chunk)
                    if not buf:
                        break
                    f.write(buf)
                    hasher.update(buf)
                    got += len(buf)
                    if progress and total:
                        now = time.time()
                        if now - last_t >= 0.2 or got >= total:   # 节流，别刷爆 UI 线程
                            last_t = now
                            progress(got, total)
            os.replace(tmp, dest)   # 全下完才替换目标；中途失败只删临时文件
        except Exception:
            # 中途失败：保留 .part + meta，下次同一个 url 接着下（不删！）
            raise
    # 成功了：清掉 meta（.part 已被 replace 掉）
    try:
        os.remove(meta)
    except Exception:
        pass
    return hasher.hexdigest()


# ==========================================================================
# 并行分块下载（叠带宽，目标 ≥1MB/s）
# --------------------------------------------------------------------------
# 思路：大文件（100+MB）一个连接经常被限速到几百 KB/s。把它切成 N 段，每段
# 各自开一个连接同时下不同区段，把零散带宽「叠」起来，整体速度就能上 1MB/s。
# 下完按顺序拼成一个整文件，再整体算 sha256 防篡改（和单连接一致）。
# 断点续传保留在「块」粒度：某块下坏只重下那一块，已下好的不动。
# ==========================================================================
CHUNK_TARGET = 4 * 1024 * 1024     # 每块目标大小 4MB（块越多，能叠的带宽越多）
MIN_CHUNKS = 6
MAX_CHUNKS = 16


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _probe_size(url, expect_size=0):
    """探一个下载地址：返回 (total 字节, 是否支持 Range)。

    发一个 Range: bytes=0-0 的小请求，能从 Content-Range 里拿到文件总大小；
    同时验证服务器认不认 Range（认的话才能分块并行下）。
    拿不到 / 返回整包（200）/ 大小明显对不上（多半是镜像回了个错误页）就当
    「不支持 Range」，交给单连接 _download_file 兜底。"""
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "PDFtoTXT-Updater/1.0",
                          "Range": "bytes=0-0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.getcode() != 206:
                return 0, False
            cr = resp.headers.get("Content-Range") or ""
            if "/" not in cr:
                return 0, False
            total = int(cr.rsplit("/", 1)[1])
            if expect_size and total and abs(total - expect_size) > 1024:
                return 0, False
            return total, True
    except Exception:
        return 0, False


def _download_parallel(url, dest, timeout=60, progress=None, expect_size=0):
    """并行分块下载：多连接同时拉不同区段，把零散带宽叠起来，整体更快。

    - 自动探测大小与 Range 支持；不支持就退回 _download_file（单连接，带断点续传）。
    - 按块落盘到 dest.part.N；某块下坏只重下那一块（断点续传在「块」粒度）。
    - 全部块收齐后按顺序拼成整文件，整体算 sha256 防篡改。
    - progress(got, total, speed_bps) 实时上报进度与速度；speed_bps=0 表示「未知」。
    """
    import concurrent.futures

    total, range_ok = _probe_size(url, expect_size)
    if not (range_ok and total):
        # 兜底：单连接 + 断点续传（原来的实现）
        def _fb(g, t):
            if progress:
                progress(g, t, 0)
        return _download_file(url, dest, timeout=timeout, progress=_fb, expect_size=expect_size)

    n = _clamp(total // CHUNK_TARGET, MIN_CHUNKS, MAX_CHUNKS)
    chunk_len = total // n
    chunks = []                       # (start, end) 闭区间
    for i in range(n):
        s = i * chunk_len
        e = total - 1 if i == n - 1 else s + chunk_len - 1
        chunks.append((s, e))

    meta = dest + ".part.meta"
    part_paths = [dest + ".part.%d" % i for i in range(n)]

    # 版本/源校验：meta 记录 url+total，不一致就说明是别的版本或别的源的半截，全清重来
    mismatch = False
    if os.path.exists(meta):
        try:
            with open(meta, "r", encoding="utf-8") as fh:
                rec = fh.read().strip().split("\n")
            if len(rec) != 2 or rec[0] != url or int(rec[1]) != total:
                mismatch = True
        except Exception:
            mismatch = True
    if mismatch:
        for p in part_paths + [meta]:
            try:
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass

    # 记 meta（url + total），便于下次判断是否同一下载
    try:
        with open(meta, "w", encoding="utf-8") as fh:
            fh.write(url + "\n" + str(total))
    except Exception:
        pass

    # 已下完的块直接算进总量；没下完的由工作线程边下边累加
    lock = threading.Lock()
    got = 0
    for i in range(n):
        p = part_paths[i]
        s, e = chunks[i]
        want = e - s + 1
        if os.path.exists(p) and os.path.getsize(p) == want:
            got += want

    def _worker(i):
        nonlocal got
        s, e = chunks[i]
        want = e - s + 1
        p = part_paths[i]
        # 已经下好这一块：直接跳过
        if os.path.exists(p) and os.path.getsize(p) == want:
            return True
        # 半截或不完整的：整块重下（简单可靠，wb 从头写这一块）
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "PDFtoTXT-Updater/1.0",
                              "Range": "bytes=%d-%d" % (s, e)})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.getcode() not in (200, 206):
                    return False
                with open(p, "wb") as f:
                    while True:
                        buf = resp.read(1 << 16)
                        if not buf:
                            break
                        f.write(buf)
                        with lock:
                            got += len(buf)
            # 落盘后核对本块大小，防止镜像截断
            if os.path.getsize(p) != want:
                try:
                    os.remove(p)
                except Exception:
                    pass
                return False
            return True
        except Exception:
            # 失败保留半截文件，下次同一块重下（支持断点续传）
            return False

    # 跑并行下载，同时按 0.2s 节流上报进度 + 速度
    last_t = time.time()
    last_got = got
    ema = 0.0
    if progress:
        progress(got, total, 0)
    with concurrent.futures.ThreadPoolExecutor(max_workers=n) as ex:
        futs = {ex.submit(_worker, i): i for i in range(n)}
        pending = set(futs)
        while pending:
            _done, pending = concurrent.futures.wait(pending, timeout=0.2)
            now = time.time()
            g = got
            dt = now - last_t
            if dt >= 0.2 or not pending:
                inst = (g - last_got) / dt if dt > 0 else 0.0
                ema = inst if ema == 0 else (0.7 * inst + 0.3 * ema)
                if progress:
                    progress(min(g, total), total, ema if ema > 0 else 0)
                last_t = now
                last_got = g
        bad = [i for f, i in futs.items() if not f.result()]
    if bad:
        # 有块没下成：保留已下的块，抛异常让上层重试（或换源）
        raise RuntimeError("分块下载有 %d 块失败，已保留进度将自动重试" % len(bad))

    # 全部块收齐：按顺序拼成一个整文件（先写 .merged 临时文件，再原子替换），整体算 sha256
    merged = dest + ".merged"
    hasher = hashlib.sha256()
    merge_ok = False
    try:
        with open(merged, "wb") as out:
            for i in range(n):
                with open(part_paths[i], "rb") as cf:
                    while True:
                        buf = cf.read(1 << 16)
                        if not buf:
                            break
                        out.write(buf)
                        hasher.update(buf)
        merge_ok = True
    finally:
        if merge_ok:
            try:
                if os.path.exists(dest):
                    os.remove(dest)
            except Exception:
                pass
            os.replace(merged, dest)
            # 清分块 + meta
            for p in part_paths:
                try:
                    if os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass
            try:
                os.remove(meta)
            except Exception:
                pass
        else:
            # 失败：留着分块和 meta 给重试；删掉可能半截的 merged
            try:
                if os.path.exists(merged):
                    os.remove(merged)
            except Exception:
                pass
            raise RuntimeError("分块合并失败，已保留各块进度将自动重试")
    return hasher.hexdigest()


def _manifest_candidates():
    """更新清单候选地址（竞速用，参考哈夫克图片程序）：
    ① ghproxy.net 加速站包 raw（实测最快、不吃 GitHub 限流）
    ② gh-proxy.com 加速站包 raw
    ③ ghfast.top 加速站包 raw
    ④ 直连 raw（权威、无版本滞后，放最后兜底）
    多上几个"直连代理 raw"的活镜像，坏一个不影响；jsDelivr 那种带缓存的
    已移除——2026-10-03 实测它会缓存滞后旧版本，容易让人误判"已是最新"。"""
    base = "https://raw.githubusercontent.com/wang1357441/pdf2txt-dist/main/manifest.json"
    out = [
        "https://ghproxy.net/" + base,                       # ① 加速站包 raw（最快）
        "https://gh-proxy.com/" + base,                      # ② 第二个加速站
        "https://ghfast.top/" + base,                        # ③ 第三个加速站
        base,                                                # ④ 直连 raw（权威兜底）
    ]
    seen = set(); uniq = []
    for u in out:
        if u not in seen:
            seen.add(u); uniq.append(u)
    return uniq


def _human_bytes(n):
    """把字节数变成人话：1.2 MB / 256 KB / 123 字节。"""
    n = int(n or 0)
    if n >= 1048576:
        return "%.1f MB" % (n / 1048576.0)
    if n >= 1024:
        return "%.0f KB" % (n / 1024.0)
    return "%d 字节" % n


def _race_fetch_json(urls, timeout=8.0):
    """并发去拿几个清单地址，收齐（或超时）后**取版本号最高的那份**合法清单。

    不再"谁先返回用谁"——2026-10-03 实测有的镜像（jsDelivr）缓存滞后，会先
    抢答一个旧版本，让用户误判"已是最新"。现在就算某个镜像滞后，它的旧版本
    也会在版本号比拼中落选，绝不上当。全部失败才抛异常，绝不把垃圾当清单。"""
    results = {}
    failures = {}

    def _worker(u):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "PDFtoTXT-Updater/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read().decode("utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict) or not str(data.get("version", "")).strip():
                raise ValueError("清单不是合法对象（缺 version）")
            # 验章：没有有效签名的一律丢弃（防仓库被改 / 代理作恶 / 中间人篡改）
            ok, payload = signing.verify_signed(data)
            if not ok:
                raise ValueError("清单签名无效（可能被篡改）")
            results[u] = payload
        except Exception as e:                       # noqa: BLE001 - 记下所有失败
            failures[u] = e

    threads = [threading.Thread(target=_worker, args=(u,), daemon=True) for u in urls]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 2.0)
    if not results:
        if failures:
            raise next(iter(failures.values()))
        raise TimeoutError("更新清单竞速超时（已试 %d 条）" % len(urls))
    best = None
    for data in results.values():
        if best is None or _version_newer(str(data.get("version", "")).strip(),
                                          str(best.get("version", "")).strip()):
            best = data
    return best


def _fetch_manifest_race(retries=2):
    """竞速拉清单；全部源失败就整体重试几次（应对临时网络抖）。

    仍失败抛带人话的异常，直接交给更新弹窗显示，不让用户看天书。
    """
    last = None
    for attempt in range(retries + 1):
        try:
            return _race_fetch_json(_manifest_candidates())
        except Exception as e:
            last = e
            if attempt < retries:
                time.sleep(1.0)
    raise RuntimeError(_friendly_net_error(last))


# ==========================================================================
# 下载源择优（参考哈夫克图片程序）：先探每个源的真实速度，挑最快的先用
# ==========================================================================
SOURCE_PROBE_TIMEOUT = 8.0
SOURCE_PROBE_SAMPLE = 256 * 1024


def _label_for(url):
    """给下载地址起个中文名，界面上写清楚「从哪个源下」。"""
    try:
        host = urlparse(url).netloc
    except Exception:
        host = url
    if "ghproxy" in host or "gh-proxy" in host:
        return "镜像站（%s）" % host
    if "jsdelivr" in host:
        return "CDN 镜像（jsDelivr）"
    return "官方源（%s）" % host


def _probe_source(url, expect_size=0, timeout=SOURCE_PROBE_TIMEOUT,
                  sample=SOURCE_PROBE_SAMPLE):
    """探一个下载源：返回 (能不能用, 实测速度 字节/秒)。

    判据是「限时读满 sample 字节」，也就是量**吞吐**，不是量首字节——
    首字节快不等于整包拉得动（参考哈夫克图片程序）。"""
    if not url or not url.startswith("https://"):
        return False, 0.0
    t0 = time.time()
    deadline = t0 + timeout
    got = 0
    elapsed = 0.0
    last = t0
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "PDFtoTXT-Updater/1.0",
                          "Range": "bytes=0-%d" % (sample - 1)})
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            total = 0
            cr = resp.headers.get("Content-Range") or ""
            if "/" in cr:
                try:
                    total = int(cr.rsplit("/", 1)[1])
                except (TypeError, ValueError):
                    total = 0
            if not total:
                try:
                    total = int(resp.headers.get("Content-Length") or 0)
                except (TypeError, ValueError):
                    total = 0
            # 大小对不上（多半是镜像回了个错误页）→ 直接判不合格
            if expect_size and total and total != expect_size:
                return False, 0.0
            want = min(sample, total) if total else sample
            while got < want and time.time() < deadline:
                blk = resp.read(min(64 * 1024, want - got))
                if not blk:
                    break
                got += len(blk)
                now = time.time()
                elapsed += now - last
                last = now
    except Exception:
        return False, 0.0
    ok = got >= want
    rate = got / elapsed if elapsed > 0.05 else float(got)
    return ok, rate


def _order_sources(cands, expect_size=0):
    """把候选下载地址按实测速度从快到慢排好（探不通的垫在后面兜底）。
    cands: list of (url, label)。返回 ordered_list。"""
    urls = [u for u, _ in cands]
    label_of = dict(cands)
    measured = {}
    for u in urls:
        try:
            ok, rate = _probe_source(u, expect_size=expect_size)
        except Exception:
            ok, rate = False, 0.0
        measured[u] = (ok, rate)
    usable = [u for u in urls if measured[u][0]]
    usable.sort(key=lambda u: -measured[u][1])      # 快的在前
    unusable = [u for u in urls if not measured[u][0]]
    return [(u, label_of[u]) for u in (usable + unusable)]


def _uos_candidates(dl):
    """把 Linux / 统信 UOS 的下载项（可能含 urls/url/fallback）展开成带镜像的候选列表。

    和 Windows 一样：给 GitHub 官方地址自动加两个国内镜像前缀（ghproxy.net / gh-proxy.com），
    程序再按实测速度挑最快的先用。dl 是清单里的 linux.source 或 linux.binary 那一段。"""
    raw = []
    seen = set()
    for u in (dl.get("urls") or []):
        u = (u or "").strip()
        if u and u not in seen:
            raw.append(u); seen.add(u)
    for key in ("url", "fallback"):
        u = (dl.get(key) or "").strip()
        if u and u not in seen:
            raw.append(u); seen.add(u)
    if not raw:
        return []
    out = []
    for u in raw:
        if u.startswith("https://github.com/"):
            out.append(("https://ghproxy.net/" + u, _label_for("https://ghproxy.net/" + u)))
            out.append(("https://gh-proxy.com/" + u, _label_for("https://gh-proxy.com/" + u)))
        out.append((u, _label_for(u)))
    uniq = []
    s2 = set()
    for u, lbl in out:
        if u not in s2:
            s2.add(u); uniq.append((u, lbl))
    return uniq


def round_rect_points(x1, y1, x2, y2, r, steps=8):
    r = max(0.0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    if r <= 0.5:
        return [x1, y1, x2, y1, x2, y2, x1, y2]
    corners = (
        (x2 - r, y2 - r, 0.0),
        (x1 + r, y2 - r, 90.0),
        (x1 + r, y1 + r, 180.0),
        (x2 - r, y1 + r, 270.0),
    )
    pts = []
    for cx, cy, a0 in corners:
        for i in range(steps + 1):
            a = math.radians(a0 + 90.0 * i / steps)
            pts.append(cx + r * math.cos(a))
            pts.append(cy + r * math.sin(a))
    return pts


def round_rect(canvas, x1, y1, x2, y2, r, **kw):
    return canvas.create_polygon(round_rect_points(x1, y1, x2, y2, r), **kw)


# ==========================================================================
# 自绘控件（圆角按钮 / 分段开关 / 圆角面板）—— 不引第三方 UI 库
# ==========================================================================
class RoundButton(tk.Canvas):
    KINDS = {
        "accent": (ACCENT, ACCENT_HOVER, ACCENT_PRESS, FG_ON_ACCENT),
        "solid": (BG_HOVER, BG_ACTIVE, "#343943", FG_TEXT),
        "ghost": (None, BG_HOVER, BG_ACTIVE, FG_TEXT),
    }

    def __init__(self, parent, text="", command=None, *, kind="accent",
                 height=34, radius=RADIUS_SM, pad_x=14, font_size=11,
                 width=None):
        self._bg = BG_APP
        super().__init__(parent, height=height, highlightthickness=0, bd=0,
                         bg=self._bg, takefocus=0)
        self._text = text
        self._command = command
        self._kind = kind if kind in self.KINDS else "accent"
        self._radius = radius
        self._pad_x = pad_x
        self._font = font(font_size)
        self._state = "normal"
        self._mode = "idle"
        self._fixed_w = width
        self._width = width or self._natural_width()
        self.configure(width=self._width)
        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Return>", lambda _e: self._invoke())
        self.after_idle(self._redraw)

    def _natural_width(self):
        tmp = tkfont.Font(font=self._font)
        return int(tmp.measure(self._text) + self._pad_x * 2)

    def set_text(self, text):
        self._text = text
        if self._fixed_w is None:
            self._width = self._natural_width()
            self.configure(width=self._width)
        self._redraw()

    def set_state(self, state):
        self._state = state
        self.configure(cursor="" if state == "disabled" else "hand2")
        self._redraw()

    def set_command(self, command):
        self._command = command

    def _on_enter(self, _e=None):
        if self._state == "disabled":
            return
        self._mode = "hover"
        self._redraw()

    def _on_leave(self, _e=None):
        self._mode = "idle"
        self._redraw()

    def _on_press(self, _e=None):
        if self._state == "disabled":
            return
        self._mode = "press"
        self._redraw()

    def _on_release(self, event=None):
        if self._state == "disabled":
            return
        # 用事件自带的「相对本控件」坐标判断，避免不同 DPI/缩放下
        # 全局指针坐标与控件坐标空间不一致，导致「永远在按钮外」、点了没反应。
        if event is not None:
            w, h = self.winfo_width(), self.winfo_height()
            inside = (0 <= event.x <= w and 0 <= event.y <= h)
        else:
            inside = True
        self._mode = "hover" if inside else "idle"
        self._redraw()
        if inside:
            self._invoke()

    def _invoke(self):
        if self._state != "disabled" and callable(self._command):
            self._command()

    def _redraw(self):
        try:
            w, h = self.winfo_width(), self.winfo_height()
        except tk.TclError:
            return
        if w <= 1 or h <= 1:
            self.after(16, self._redraw)
            return
        self.delete("all")
        base, hover, press, fg = self.KINDS[self._kind]
        if self._state == "disabled":
            fill = "#2a2d34" if self._kind != "ghost" else BG_HOVER
            fg = FG_MUTED
        elif self._mode == "press":
            fill = press
        elif self._mode == "hover":
            fill = hover
        else:
            fill = base
        if fill is not None:
            round_rect(self, 1, 1, w - 1, h - 1, self._radius, fill=fill, outline="")
        elif self._mode != "idle":
            round_rect(self, 1, 1, w - 1, h - 1, self._radius, fill=hover, outline="")
        if self._text:
            self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)


class Segmented(tk.Canvas):
    PAD_X = 12

    def __init__(self, parent, options, *, value=None, command=None,
                 height=32, font_size=10, radius=RADIUS_SM):
        self._bg = BG_APP
        self._segs = [(str(k), str(v)) for k, v in options]
        self._cmd = command
        self._font = font(font_size)
        self._radius = radius
        self._hover = None
        tmp = tkfont.Font(font=self._font)
        seg = max(tmp.measure(lab) for _k, lab in self._segs) + self.PAD_X * 2
        self._seg = float(max(40, seg))
        w = int(self._seg * len(self._segs)) + 4
        super().__init__(parent, width=w, height=height, highlightthickness=0,
                         bd=0, bg=self._bg, takefocus=0)
        self._value = self._segs[0][0] if value is None else str(value)
        self.bind("<Button-1>", self._on_click)
        self.bind("<Motion>", self._on_motion)
        self.bind("<Leave>", lambda _e: self._set_hover(None))
        self.after_idle(self._redraw)

    def get(self):
        return self._value

    def set(self, key, notify=False):
        key = str(key)
        if key not in [k for k, _ in self._segs] or key == self._value:
            return
        self._value = key
        self._redraw()
        if notify and callable(self._cmd):
            self._cmd(key)

    def _index_at(self, x):
        i = int((x - 2) // self._seg)
        return max(0, min(len(self._segs) - 1, i))

    def _on_click(self, event):
        self.set(self._segs[self._index_at(event.x)][0], notify=True)

    def _on_motion(self, event):
        self._set_hover(self._index_at(event.x))

    def _set_hover(self, idx):
        if idx == self._hover:
            return
        self._hover = idx
        self._redraw()

    def _redraw(self):
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1 or h <= 1:
            self.after(16, self._redraw)
            return
        self.delete("all")
        round_rect(self, 1, 1, w - 1, h - 1, self._radius,
                   fill=BG_SUNKEN, outline=STROKE)
        for i, (key, label) in enumerate(self._segs):
            x0 = 2 + i * self._seg
            x1 = x0 + self._seg
            sel = key == self._value
            if sel:
                round_rect(self, x0 + 1, 3, x1 - 1, h - 3,
                           max(2, self._radius - 2), fill=ACCENT, outline="")
                fg = FG_ON_ACCENT
            elif i == self._hover:
                round_rect(self, x0 + 1, 3, x1 - 1, h - 3,
                           max(2, self._radius - 2), fill=BG_HOVER, outline="")
                fg = FG_TEXT
            else:
                fg = FG_DIM
            self.create_text((x0 + x1) / 2, h / 2, text=label, fill=fg, font=self._font)


class RoundedPanel(tk.Canvas):
    """圆角面板：画一个圆角矩形当底，内容 Frame 内缩一个圆角半径，
    于是四个角露出底色、看起来就是圆角的。"""

    def __init__(self, parent, bg=BG_ELEV, radius=RADIUS_MD, border=True):
        super().__init__(parent, bg=parent["bg"], highlightthickness=0, bd=0)
        self._bg = bg
        self._radius = radius
        self._border = border
        self.bind("<Configure>", lambda _e: self._redraw())
        self.after_idle(self._redraw)

    def _redraw(self):
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1 or h <= 1:
            self.after(16, self._redraw)
            return
        self.delete("all")
        round_rect(self, 1, 1, w - 1, h - 1, self._radius,
                   fill=self._bg, outline=STROKE if self._border else "")

    def content(self):
        f = tk.Frame(self, bg=self._bg)
        r = self._radius
        f.place(x=r, y=r, relwidth=1, width=-2 * r, relheight=1, height=-2 * r)
        return f


class RoundedProgress(tk.Canvas):
    """圆角进度条：轨道 + 填充都用圆角多边形，和整体深色风格一致。
    支持确定进度 set_fraction(0~1)，以及在不知道总量时的跑马灯态 start_indeterminate()。"""

    def __init__(self, parent, height=12, radius=6, track=STROKE, fill=ACCENT, **kw):
        super().__init__(parent, height=height, bg=parent["bg"], highlightthickness=0, bd=0, **kw)
        self._radius = radius
        self._track = track
        self._fill = fill
        self._frac = 0.0
        self._indeterminate = False
        self._ind = 0.0
        self.bind("<Configure>", lambda _e: self._redraw())
        self.after_idle(self._redraw)

    def set_fraction(self, frac):
        self._indeterminate = False
        self._frac = max(0.0, min(1.0, float(frac)))
        self._redraw()

    def start_indeterminate(self):
        if self._indeterminate:
            return
        self._indeterminate = True
        self._ind = 0.0
        self._anim()

    def stop(self):
        self._indeterminate = False
        self._redraw()

    def _anim(self):
        if not self._indeterminate:
            return
        self._ind = (self._ind + 0.03) % 1.0
        self._redraw()
        self.after(40, self._anim)

    def _redraw(self):
        try:
            w, h = self.winfo_width(), self.winfo_height()
        except tk.TclError:
            return
        if w <= 2 or h <= 2:
            self.after(16, self._redraw)
            return
        self.delete("all")
        round_rect(self, 1, 1, w - 1, h - 1, self._radius, fill=self._track, outline="")
        if self._indeterminate:
            seg = max(24.0, w * 0.28)
            x0 = self._ind * (w + seg) - seg
            x1 = x0 + seg
            x0 = max(1.0, x0)
            x1 = min(w - 1, x1)
            if x1 - x0 > 2:
                round_rect(self, x0, 1, x1, h - 1, self._radius, fill=self._fill, outline="")
        elif self._frac > 0.001:
            fw = (w - 2) * self._frac
            round_rect(self, 1, 1, 1 + fw, h - 1, self._radius, fill=self._fill, outline="")


def _update_spawn_env():
    """给「更新助手」（cmd/bash）准备一份干净环境：删掉 PyInstaller 运行期专用的
    _PYI* / _MEIPASS* 变量再启动助手。

    这些变量是打包器给「自己人」内部传话用的。若原样传给助手，助手重启的新程序
    会误以为自己是别的程序带起来的子进程，触发打包器 6.22+ 的父进程安全校验，
    弹「Security validation failure: parent process has different executable!」
    导致更新替换成功、重启却被拦。哈夫克图片项目的 spawn_detached 同款教训。"""
    env = dict(os.environ)
    for k in [k for k in env if k.startswith("_PYI") or k.startswith("_MEI")]:
        del env[k]
    return env


def _current_exe_is_32bit():
    """当前运行的 exe 是不是 32 位（x86）。
    读 PE 头的 Machine 字段判断（冻结 onefile 下 sys.executable 就是 bootloader，
    读它即可）。0x14C = i386（32 位），0x8664 = AMD64（64 位）。
    更新逻辑据此决定下载 32 位还是 64 位包，避免“32 位程序更新后变 64 位”。"""
    try:
        with open(sys.executable, "rb") as f:
            head = f.read(4096)
        if len(head) < 0x40:
            return False
        e_lfanew = struct.unpack_from("<I", head, 0x3C)[0]
        if e_lfanew + 6 > len(head):
            return False
        machine = struct.unpack_from("<H", head, e_lfanew + 4)[0]
        return machine == 0x14C
    except Exception:
        return False


class UpdateDialog(tk.Toplevel):
    """深色风格的检查更新弹窗（模态）。网络操作在外部线程跑，这里只负责显示。"""

    def __init__(self, parent, current_version):
        super().__init__(parent)
        self.title("检查更新")
        self.configure(bg=BG_APP)
        self.resizable(False, False)
        self._current = current_version
        self._info = None
        self._dest = None
        self._update_mode = "win"   # 安装方式：win / linux_bin / linux_src（手动点「安装并更新」时用）
        self._dl_source = ""   # 当前正在用的下载源（镜像站 / 官方源），只在下载时显示
        self._build()
        self.grab_set()
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        self.geometry("%dx%d+%d+%d" % (
            w, h,
            max(0, parent.winfo_rootx() + (parent.winfo_width() - w) // 2),
            max(0, parent.winfo_rooty() + (parent.winfo_height() - h) // 3)))

    def _build(self):
        pad = PAD
        tk.Label(self, text="检查更新", bg=BG_APP, fg=FG_TEXT,
                 font=font(15, "bold")).pack(anchor="w", padx=pad, pady=(pad, 4))
        tk.Label(self, text="当前版本：%s" % self._current, bg=BG_APP, fg=FG_DIM,
                 font=font(10)).pack(anchor="w", padx=pad)

        panel = RoundedPanel(self, bg=BG_ELEV, radius=RADIUS_MD)
        panel.pack(fill="x", padx=pad, pady=(8, 8))
        pf = panel.content()
        self.lbl_status = tk.Label(pf, text="正在检查更新…", bg=BG_ELEV, fg=FG_TEXT,
                                   font=font(11), anchor="w", wraplength=360, justify="left")
        self.lbl_status.pack(fill="x", padx=12, pady=12)

        self.pbar = RoundedProgress(pf, height=12)
        self.pbar.pack_forget()

        self.frm_notes = tk.Frame(pf, bg=BG_ELEV)
        self.frm_notes.pack(fill="x", padx=12, pady=(0, 12))
        self.frm_notes.pack_forget()

        self.lbl_progress = tk.Label(pf, text="", bg=BG_ELEV, fg=FG_DIM, font=font(9))
        self.lbl_progress.pack(fill="x", padx=12, pady=(0, 12))
        self.lbl_progress.pack_forget()

        btn_row = tk.Frame(self, bg=BG_APP)
        btn_row.pack(fill="x", padx=pad, pady=(0, pad))
        self.btn_secondary = RoundButton(btn_row, "关闭", command=self.destroy,
                                         kind="ghost", height=32)
        self.btn_secondary.pack(side="right")
        self.btn_primary = RoundButton(btn_row, "确定", command=self.destroy,
                                       kind="accent", height=32)
        self.btn_primary.pack(side="right", padx=(8, 0))

    def show_checking(self):
        self._set_buttons(primary=("确定", self.destroy), secondary=None)
        self.lbl_status.configure(text="正在检查更新…", fg=FG_TEXT)
        self._hide(self.frm_notes)
        self._hide(self.lbl_progress)
        self.pbar.set_fraction(0.0)
        self.pbar.start_indeterminate()
        self.pbar.pack(fill="x", padx=12, pady=(4, 2))

    def show_uptodate(self):
        self._set_buttons(primary=("好的", self.destroy), secondary=None)
        self.lbl_status.configure(text="已经是最新版本了，无需更新。", fg=FG_OK)
        self._hide(self.frm_notes)
        self._hide(self.lbl_progress)
        self.pbar.stop()
        self.pbar.pack_forget()

    def show_update(self, info):
        self._info = info
        notes = (info.get("notes") or "（没有写更新说明）").strip()
        self._hide(self.lbl_progress)
        self.pbar.stop()
        self.pbar.pack_forget()
        self.lbl_status.configure(text="发现新版本：%s" % info.get("version", "?"), fg=FG_WARN)
        for w in list(self.frm_notes.children.values()):
            w.destroy()
        tk.Label(self.frm_notes, text="更新内容：", bg=BG_ELEV, fg=FG_DIM,
                 font=font(10)).pack(anchor="w")
        tk.Label(self.frm_notes, text=notes, bg=BG_ELEV, fg=FG_TEXT,
                 font=font(10), anchor="w", wraplength=360, justify="left").pack(anchor="w")
        self.frm_notes.pack(fill="x")
        self._set_buttons(primary=("下载新版", self._on_download),
                          secondary=("稍后", self.destroy))

    def set_downloading_source(self, label):
        """外部线程在开始每个候选地址前调用，记录“当前从哪个源下”，仅用于显示。"""
        self._dl_source = label or ""

    def show_sourcing(self):
        """探测阶段：写清「正在挑选最快的下载源」，进度条跑马灯。"""
        self._set_buttons(primary=None, secondary=("关闭", self.destroy))
        self.lbl_status.configure(text="正在挑选最快的下载源…", fg=FG_TEXT)
        self._hide(self.frm_notes)
        self._hide(self.lbl_progress)
        self.pbar.stop()
        self.pbar.set_fraction(0.0)
        self.pbar.start_indeterminate()
        self.pbar.pack(fill="x", padx=12, pady=(4, 2))

    def start_source(self, label, idx, total):
        """开始从某个源下载时调用：界面写明“正在从哪个源下（第几个源）”，避免跳来跳去。"""
        self._dl_source = label or ""
        self._set_buttons(primary=None, secondary=("关闭", self.destroy))
        self._hide(self.frm_notes)
        self.lbl_status.configure(
            text="正在从 %s 下载新版本（第 %d/%d 个源）…" % (label, idx, total),
            fg=FG_TEXT)
        self._hide(self.lbl_progress)
        # 进度条：先跑无确定总量的跑马灯，拿到总量后再变确定进度
        self.pbar.stop()
        self.pbar.set_fraction(0.0)
        self.pbar.start_indeterminate()
        self.pbar.pack(fill="x", padx=12, pady=(4, 2))

    def note_retry(self):
        """某个源连接失败时调用：提示正在重试，而不是把界面清空。"""
        self.lbl_status.configure(
            text="连接 %s 失败，正在重试…" % (self._dl_source or "源"), fg=FG_WARN)

    def set_downloading(self, got, total, source=None, speed_bps=None):
        if source:
            self._dl_source = source
        self._set_buttons(primary=None, secondary=("关闭", self.destroy))
        src = ("（来源：%s）" % self._dl_source) if self._dl_source else ""
        self.lbl_status.configure(text="正在下载新版本…" + src, fg=FG_TEXT)
        if total:
            # 有总量：进度条变成确定进度
            self.pbar.stop()
            self.pbar.set_fraction(got / total)
            self.pbar.pack(fill="x", padx=12, pady=(4, 2))
            pct = got * 100 // total
            speed_txt = ""
            if speed_bps and speed_bps > 0:
                speed_txt = "  %s/s" % _human_bytes(speed_bps)
            self.lbl_progress.configure(
                text="%d%%  （%s / %s）%s" % (pct, _human_bytes(got), _human_bytes(total), speed_txt))
        else:
            # 不知道总量：继续跑马灯
            self.pbar.stop()
            self.pbar.start_indeterminate()
            self.pbar.pack(fill="x", padx=12, pady=(4, 2))
            self.lbl_progress.configure(text="下载中…")
        self._show(self.lbl_progress)

    def show_downloaded(self, dest):
        """下载并校验通过：给出“安装并更新”按钮，由程序自己关掉、替换、重启。"""
        self._dest = dest
        self._hide(self.lbl_progress)
        self.pbar.stop()
        self.pbar.pack_forget()
        self.lbl_status.configure(
            text="新版本已下载并校验通过！\n"
                 "点「安装并更新」会自动关闭本程序、替换成新版本并重新打开。\n"
                 "（不会卡死，因为替换动作由隐藏助手在你退出后再做。）",
            fg=FG_OK)
        self._set_buttons(primary=("安装并更新", self._on_install),
                          secondary=("稍后", self.destroy))

    def _on_install(self):
        owner = self.master
        if callable(getattr(owner, "_install_update", None)):
            owner._install_update(self._dest, self._update_mode,
                                  getattr(self, "_expected_sha", ""))

    def show_extracting(self):
        """源码更新：下载完在解压替换阶段，先提示一下，避免以为卡住了。"""
        self._set_buttons(primary=None, secondary=("关闭", self.destroy))
        self.lbl_status.configure(text="下载完成，正在解压并替换文件…", fg=FG_TEXT)
        self._hide(self.frm_notes)
        self._hide(self.lbl_progress)
        self.pbar.stop()
        self.pbar.set_fraction(0.0)
        self.pbar.start_indeterminate()
        self.pbar.pack(fill="x", padx=12, pady=(4, 2))

    def show_opened_page(self):
        self._hide(self.lbl_progress)
        self.pbar.stop()
        self.pbar.pack_forget()
        self.lbl_status.configure(text="已为你打开下载页面，去拿最新版即可。", fg=FG_OK)
        self._set_buttons(primary=("好的", self.destroy), secondary=None)

    def show_error(self, msg):
        self._hide(self.lbl_progress)
        self.pbar.stop()
        self.pbar.pack_forget()
        self.lbl_status.configure(text="检查更新失败：%s" % msg, fg=FG_BAD)
        self._set_buttons(primary=("重试", self._on_retry),
                          secondary=("关闭", self.destroy))

    def _on_download(self):
        if self._info is not None and callable(getattr(self.master, "_begin_update", None)):
            self.master._begin_update(self._info, self)

    def _on_retry(self):
        owner = self.master
        self.destroy()
        if callable(getattr(owner, "_on_check_update", None)):
            owner._on_check_update()

    @staticmethod
    def _hide(w):
        try:
            w.pack_forget()
        except Exception:
            pass

    @staticmethod
    def _show(w):
        try:
            w.pack(fill="x")
        except Exception:
            pass

    def _set_buttons(self, primary, secondary):
        if primary:
            self.btn_primary.set_text(primary[0])
            self.btn_primary.set_command(primary[1])
            self.btn_primary.set_state("normal")
            self.btn_primary.pack(side="right", padx=(8, 0))
        else:
            self.btn_primary.pack_forget()
        if secondary:
            self.btn_secondary.set_text(secondary[0])
            self.btn_secondary.set_command(secondary[1])
            self.btn_secondary.set_state("normal")
            self.btn_secondary.pack(side="right")
        else:
            self.btn_secondary.pack_forget()


class FeedbackDialog(tk.Toplevel):
    """深色风格的反馈弹窗：用户写一句话，点发送就后台直发到作者邮箱（不弹任何软件）。"""

    def __init__(self, parent, version, prefill=None):
        super().__init__(parent)
        self.title("反馈 / 联系作者")
        self.configure(bg=BG_APP)
        self.resizable(False, False)
        self._version = version
        self._prefill = (prefill or "").strip()
        self._build()
        self.grab_set()
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        self.geometry("%dx%d+%d+%d" % (
            w, h,
            max(0, parent.winfo_rootx() + (parent.winfo_width() - w) // 2),
            max(0, parent.winfo_rooty() + (parent.winfo_height() - h) // 3)))

    def _build(self):
        pad = PAD
        tk.Label(self, text="反馈 / 联系作者", bg=BG_APP, fg=FG_TEXT,
                 font=font(15, "bold")).pack(anchor="w", padx=pad, pady=(pad, 4))
        tk.Label(self, text="把你遇到的问题、建议写下来，点「发送」会直接发到作者邮箱——"
                            "不用打开任何软件。想收到作者回复，就填上你的邮箱。",
                 bg=BG_APP, fg=FG_DIM, font=font(10), anchor="w",
                 wraplength=420, justify="left").pack(anchor="w", padx=pad, pady=(0, 8))

        panel = RoundedPanel(self, bg=BG_ELEV, radius=RADIUS_MD)
        panel.pack(fill="x", padx=pad, pady=(0, 8))
        pf = panel.content()

        self.txt = tk.Text(pf, bg=BG_SUNKEN, fg=FG_TEXT, font=font(11),
                           relief="flat", highlightthickness=0, padx=10, pady=8,
                           height=8, width=52, wrap="word", insertbackground=FG_TEXT)
        self.txt.pack(fill="x", padx=12, pady=12)
        if self._prefill:
            self.txt.insert("1.0", self._prefill)
        self.txt.focus_set()

        # 回复邮箱（选填）：填了作者才能回信给你
        mail_row = tk.Frame(pf, bg=BG_ELEV)
        mail_row.pack(fill="x", padx=12, pady=(0, 10))
        tk.Label(mail_row, text="你的邮箱（选填，填了作者才能回复你）：",
                 bg=BG_ELEV, fg=FG_DIM, font=font(9), anchor="w").pack(anchor="w")
        self.email_var = tk.StringVar()
        tk.Entry(mail_row, textvariable=self.email_var, bg=BG_SUNKEN, fg=FG_TEXT,
                 font=font(11), relief="flat", highlightthickness=0,
                 insertbackground=FG_TEXT).pack(fill="x", pady=(3, 0))

        self.var_err = tk.BooleanVar(value=True)
        tk.Checkbutton(pf, text="附上近期错误记录（有助于排查，不含 PDF 内容）",
                       variable=self.var_err, bg=BG_ELEV, fg=FG_DIM,
                       font=font(9), anchor="w", selectcolor=BG_SUNKEN,
                       activebackground=BG_ELEV, activeforeground=FG_DIM,
                       relief="flat", borderwidth=0).pack(anchor="w", padx=12, pady=(0, 12))

        btn_row = tk.Frame(self, bg=BG_APP)
        btn_row.pack(fill="x", padx=pad, pady=(0, pad))
        RoundButton(btn_row, "取消", command=self.destroy,
                    kind="ghost", height=32).pack(side="right")
        self._send_btn = RoundButton(btn_row, "发送", command=self._on_send,
                                     kind="accent", height=32)
        self._send_btn.pack(side="right", padx=(8, 0))

        self._status = tk.Label(self, text="", bg=BG_APP, fg=FG_DIM, font=font(9))
        self._status.pack(anchor="w", padx=pad, pady=(0, pad))

    def _on_send(self):
        text = self.txt.get("1.0", "end").strip()
        email = self.email_var.get().strip()
        if email:
            ok_valid, why = feedback.is_valid_reply_email(email)
            if not ok_valid:
                messagebox.showwarning("邮箱填写有误",
                                       "你填的邮箱：%s\n请检查后重试。" % why)
                return
        self._send_btn.set_state("disabled")
        self._status.configure(text="发送中…")
        def worker():
            ok, msg = feedback.send_feedback(text, version=self._version,
                                            include_errors=self.var_err.get(),
                                            reply_to=(email or None))
            self.after(0, self._finish_send, ok, msg)
        threading.Thread(target=worker, daemon=True).start()

    def _finish_send(self, ok, msg):
        self._send_btn.set_state("normal")
        if ok:
            self._status.configure(text="")
            messagebox.showinfo("已发送", "反馈已经发到作者邮箱，谢谢！")
            self.destroy()
        else:
            self._status.configure(text="发送失败，可重试")
            messagebox.showwarning("发送失败",
                                   "发送失败了：%s\n请检查网络后重试。" % msg)


# ==========================================================================
# 转换核心（GUI 与无界面模式共用；不碰任何 Tk 对象）
# ==========================================================================
def _page_has_images(page) -> bool:
    try:
        for obj in page.get_objects():
            if getattr(obj, "type", "") == "image":
                return True
    except Exception:
        pass
    return False


# 整页 OCR 的触发门槛：原生文字少于这么多字符，才认为“这一页基本是图片/扫描件”，
# 才值得整页 OCR。文字层已经很全的页（里面的图片多半是图表），OCR 只会添乱，跳过。
OCR_SPARSE_THRESHOLD = 30


def _keep_ocr_line(line: str) -> bool:
    """OCR 出来的行要不要保留：过滤掉图表里的纯数字/刻度、装饰字符等噪声。"""
    s = line.strip()
    if len(s) < 2:
        return False
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", s))
    has_alpha = bool(re.search(r"[A-Za-z]", s))
    if not has_cjk and not has_alpha:        # 纯数字/符号，像 “36850”“224” → 丢弃
        return False
    if not has_cjk and len(s) < 4:           # 短拉丁噪声，像 “Qi”“Qir” → 丢弃
        return False
    return True


def _load_ocr(log):
    global RapidOCR, _OCR_ENGINE, _OCR_FAILED
    if RapidOCR is None:
        try:
            from rapidocr_onnxruntime import RapidOCR as _R
            RapidOCR = _R
        except Exception as e:
            log("bad", "OCR 组件加载失败：" + str(e))
            _OCR_FAILED = True
            return None
    if _OCR_ENGINE is None and not _OCR_FAILED:
        try:
            log("info", "正在加载图片识别引擎（首次稍慢）…")
            _OCR_ENGINE = RapidOCR()
        except Exception as e:
            log("bad", "OCR 引擎初始化失败：" + str(e))
            _OCR_FAILED = True
            return None
    return _OCR_ENGINE


def _ocr_page(page, log) -> str:
    engine = _load_ocr(log)
    if engine is None:
        return ""
    try:
        bitmap = page.render(scale=2.0)
        pil = bitmap.to_pil()
        arr = np.array(pil)
        if arr.ndim == 3:
            import cv2
            arr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        result, _ = engine(arr)
        if not result:
            return ""
        texts = [ln[1] for ln in result if ln and len(ln) > 1 and ln[1]]
        return "\n".join(t.strip() for t in texts if t and t.strip())
    except Exception as e:
        log("warn", "某一页 OCR 失败，跳过：" + str(e))
        return ""


# 常见“表单字段标签”后缀。导出时，如果某行以这些词结尾却没有冒号，就补一个「：」。
# （用户要的：姓名/人名/寄语 这类标签后面统一加上冒号）
_LABEL_SUFFIXES = (
    "姓名", "人名", "名字", "性别", "年龄", "民族", "籍贯", "身份证", "学号", "班级",
    "学校", "年级", "地址", "住址", "电话", "手机", "邮箱", "寄语", "赠言", "留言",
    "签字", "签名", "日期", "时间", "编号", "序号", "备注", "说明", "标题", "主题",
    "内容", "单位", "职务", "职业", "部门", "公司", "成绩", "科目", "结论", "意见",
    "评价", "金额", "单价", "数量", "合计", "总价", "邮编", "省份", "城市", "所在地",
    "监护人", "毕业小学", "毕业学校", "联系电话", "电子邮箱", "出生日期", "校验码",
    "验证码", "密码", "二维码", "条形码",
)


def ensure_label_colons(text: str) -> str:
    """给像“姓名 / 寄语”这类字段标签的行尾补上「：」（已有时不动）。"""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s or s.endswith("：") or s.endswith(":"):
            out.append(line)
            continue
        # 去掉行尾可能的标点/引号再判断，避免误伤正文
        core = s.rstrip("。，、；;,.）)】]〞\"' ")
        if len(core) > 16:          # 太长的句子不当作标签
            out.append(line)
            continue
        hit = any(core == kw or core.endswith(kw) for kw in _LABEL_SUFFIXES)
        out.append(line.rstrip() + "：" if hit else line)
    return "\n".join(out)


def convert_file(pdf: str, out: str, mode: str, log) -> int:
    """转换单个 PDF。log(kind, msg) 用于回传进度。返回页数；出错抛异常。"""
    doc = pdfium.PdfDocument(pdf)
    total = len(doc)
    if mode == "image":
        log("info", "「含图片」模式：原生文字 + 图片 OCR 双管齐下。")
    else:
        log("info", "「纯文字」模式：只取原生文字层。")

    blocks = []
    for i in range(total):
        page = doc[i]
        tp = page.get_textpage()
        native = (tp.get_text_range() or "").strip()
        page_lines = []
        if mode == "image":
            # 只有“原生文字很少”的页（扫描件 / 封面图 / 分隔页）才整页 OCR；
            # 文字层已经很全的页，里面的图片多半是图表，OCR 只会添乱，跳过。
            if len(native) < OCR_SPARSE_THRESHOLD:
                ocr_text = _ocr_page(page, log)
                if ocr_text:
                    for line in ocr_text.splitlines():
                        ls = line.strip()
                        if ls and ls not in native and _keep_ocr_line(ls):
                            page_lines.append(ls)
            log("ok" if page_lines else "info",
                "第 %d 页：原生 %d 字%s"
                % (i + 1, len(native),
                   ("，图片补充 %d 行" % len(page_lines)) if page_lines else "（原生已齐全，不 OCR）"))
        else:
            log("info", "第 %d 页：原生 %d 字" % (i + 1, len(native)))

        combined = native
        if page_lines:
            combined = (native + "\n" if native else "") + "\n".join(page_lines)
        if combined.strip():
            combined = ensure_label_colons(combined)
        blocks.append(combined if combined.strip() else "（本页无可识别文字）")
        page.close()
    doc.close()

    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8-sig") as f:
        for idx, b in enumerate(blocks, 1):
            f.write("\n===== 第 %d 页 / 共 %d 页 =====\n" % (idx, total))
            f.write(b + "\n")
    return total


# ==========================================================================
# 主程序（GUI）
# ==========================================================================
# ==========================================================================
# 商用激活逻辑：联网校验码是否有效 + 本机记录「已用码」保证「只能激活一次」
# （解除激活也不清，故不能重复激活）；服务端还可吊销。
# ==========================================================================
def activation_required():
    """是否强制激活码：Windows 版要（商用授权）；UOS / Linux 版不要（作者约定免激活）。

    集中成一处开关，GUI 启动、点转换、无界面模式都看它，避免漏改某个口子。
    """
    return sys.platform.startswith("win")


def normalize_license_code(c):
    """只保留字母数字并转大写，去掉空格 / 连字符等。"""
    return re.sub(r"[^A-Za-z0-9]", "", (c or "").upper())


def validate_license_format(c):
    """校验格式：16 位、且全是字母数字。

    ⚠ 只检查“长度 + 是否字母数字”，【不再】限制必须属于 LICENSE_ALPHABET。
    原因：老版本生成器可能发出过含 L/0/1/I 这类“易混字符”的码（例如 CH3L-…），
    顾客拿到的是这种码。若在这里卡字母表，已发售的码会永远被判定“格式不对”而激活失败。
    字母表限制只应留在“生成端”避免新码歧义，激活端必须对顾客输入的任意已发售码宽容。
    """
    c = normalize_license_code(c)
    if len(c) != LICENSE_CODE_LEN:
        return False
    for ch in c:
        if not ch.isalnum():
            return False
    return True


def _friendly_net_error(e):
    """把 urllib / socket 异常翻成人话，别给用户看 WinError 10060 这种天书。"""
    if e is None:
        return "未知网络错误"
    s = str(e)
    low = s.lower()
    if "10060" in s or "timed out" in low or "timeout" in low:
        return ("连接超时：连不上服务器。\n"
                "可能是你的网络暂时不通，或服务器在海外被墙。\n"
                "请检查网络后重试，或稍后再试。")
    if "10061" in s or "connection refused" in low:
        return "服务器拒绝连接（服务可能暂时下线），请稍后重试。"
    if "getaddrinfo" in low or "name or service not known" in low \
            or "nodename nor servname" in low:
        return ("连不上这个网址（域名解析失败）。\n"
                "可能是网络/DNS 问题，或该域名对你当前网络不可达。")
    if "10013" in s or "permission" in low:
        return "网络被系统/防火墙拦了，请检查防火墙或换个网络。"
    if "403" in s or "401" in s:
        return "服务器拒绝了请求（可能密钥/权限不对）。"
    if "404" in s:
        return "找不到对应资源（404），可能地址已变，请检查更新源。"
    if "ssl" in low or "certificate" in low:
        return "SSL/证书错误，可能无法安全连接该服务器。"
    if "urlopen error" in low:
        return "网络请求失败：" + s.replace("urlopen error: ", "")
    return "网络出错了：" + s


# --------------------------------------------------------------------------
# 激活后端：GitHub 上公开、但只存「激活码哈希」的 licenses.json
# （raw + jsDelivr 双源，和“检查更新”同一条能连的通道；workers.dev 在国内连不上）
# 只存哈希 → 任何人能看到这份文件也推不出真码（SHA-256 反推不了）。
# --------------------------------------------------------------------------
LICENSE_REPO = "wang1357441/pdf2txt-dist"
LICENSE_PATH = "licenses.json"
# 第一优先：GitHub 官方 API（与生成器发布同源、秒级一致，几乎无传播延迟）。
# 兜底：raw（GitHub 自家 CDN，通常 1 分钟内）与 jsDelivr（可能滞后更久）。
# 每一项为 (来源类型, 网址)；api 类型返回 base64 包裹的内容，需解码后解析。
LICENSE_SOURCES = [
    ("api", "https://api.github.com/repos/%s/contents/%s" % (LICENSE_REPO, LICENSE_PATH)),
    ("raw", "https://raw.githubusercontent.com/%s/main/%s" % (LICENSE_REPO, LICENSE_PATH)),
    ("raw", "https://cdn.jsdelivr.net/gh/%s@main/%s" % (LICENSE_REPO, LICENSE_PATH)),
]

# 云端“小后台”网址：激活时由它把码从 valid 挪到 used（持有 GitHub 令牌，密钥只在服务端）。
# 留空 "" → 退化为只读校验（激活仍成功，但不强制“同码不能二次激活”）。
# 部署好后台后把这行改成它的真实网址（例如 https://你的空间.hf.space/activate ）即可生效。
ACTIVATION_ENDPOINT = "https://pdf-to-text-ozqumtemqo.cn-hangzhou.fcapp.run/activate"


def _license_hash(code):
    """激活码归一化后取 SHA-256，用于和 licenses.json 里的哈希比对（不泄露真码）。"""
    return hashlib.sha256(normalize_license_code(code).encode("utf-8")).hexdigest()


def _license_fetch(retries=0, timeout=10.0):
    """拉 licenses.json：多个源【并行】尝试，把成功源的【有效/吊销哈希取并集】返回。

    速度优化（2026-10-04）：主源改读 GitHub 官方 API。生成器也是走 API 把码推上去的，
    所以 API 里的数据和“刚发布”是秒级一致的——之前读 raw/jsDelivr 这类 CDN，
    新码要等几十秒甚至更久才传播到，就会出现“刚发布立即查显示无效 / 像码变了”。
    现在主源用 API，正常 1~3 秒就能查到刚发的码，整体控制在 5 秒上下。

    兜底逻辑不变：
    1) 并行：三个源同时拉，避免单个源慢/被墙把整次校验拖死。
    2) 并集：只要任一源里有这串码的哈希就算有效，杜绝“某个镜像缓存滞后导致刚买的码
       被误判无效”。主源（API）成功就直接采用，不等慢源；主源失败时再并集兜底。
    全源失败才抛异常（交由上层显示“联网失败”，绝不误判成“无效”）。"""
    import base64
    last = None
    for attempt in range(retries + 1):
        merged_valid, merged_revoked, merged_used = set(), set(), set()
        results, errs = {}, {}
        ok_any = False

        def _worker(kind, u):
            try:
                req = urllib.request.Request(
                    u, headers={"User-Agent": "PDFtoTXT/1.0",
                                "Accept": "application/vnd.github+json"})
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    text = r.read().decode("utf-8")
                if kind == "api":
                    obj = json.loads(text)
                    content = obj.get("content", "")
                    data = json.loads(base64.b64decode(content).decode("utf-8"))
                else:
                    data = json.loads(text)
                # 验章：名单没有有效签名一律丢弃（防仓库/代理/中间人篡改、防伪造激活码）
                ok, payload = signing.verify_signed(data)
                if not ok:
                    raise ValueError("名单签名无效（可能被篡改）")
                if isinstance(payload, dict):
                    results[u] = (set(payload.get("valid", [])),
                                  set(payload.get("revoked", [])),
                                  set(payload.get("used", [])))
            except Exception as e:                # noqa: BLE001 - 记下失败继续
                errs[u] = e

        threads = [threading.Thread(target=_worker, args=(k, u), daemon=True)
                   for k, u in LICENSE_SOURCES]
        for t in threads:
            t.start()
        # 主源（API，索引 0）成功就直接采用，不必等慢源 → 校验通常 1~3 秒完成
        primary_url = LICENSE_SOURCES[0][1]
        threads[0].join(timeout + 1.0)
        if primary_url in results:
            v, rv, u = results[primary_url]
            return {"version": 1, "valid": sorted(v),
                    "revoked": sorted(rv), "used": sorted(u)}
        # 主源没成，等其余源并集兜底
        for t in threads[1:]:
            t.join(timeout + 1.0)
        for v, rv, u in results.values():
            merged_valid |= v
            merged_revoked |= rv
            merged_used |= u
            ok_any = True
        last = next(iter(errs.values()), last) if errs else last
        if ok_any:
            return {"version": 1, "valid": sorted(merged_valid),
                    "revoked": sorted(merged_revoked), "used": sorted(merged_used)}
        if attempt < retries:
            time.sleep(1.0)
    raise RuntimeError(_friendly_net_error(last))


def _check_code_status(code):
    """返回 'ok' / 'used' / 'revoked' / 'invalid'。联网失败会抛异常，交给上层决定离线信任。"""
    data = _license_fetch()
    hh = _license_hash(code)
    revoked = set(data.get("revoked", []))
    valid = set(data.get("valid", []))
    used = set(data.get("used", []))
    if hh in revoked:
        return "revoked"
    if hh in valid:
        return "ok"
    if hh in used:
        return "used"
    return "invalid"


def _activate_via_backend(code):
    """调云端小后台：由它把码从 valid 挪到 used，并返回最终状态。
    后端不可达 / 出错 / 返回非预期状态时抛异常，由调用方退化为只读校验。"""
    import json as _json
    req = urllib.request.Request(
        ACTIVATION_ENDPOINT,
        data=_json.dumps({"code": code}).encode("utf-8"),
        headers={"User-Agent": "PDFtoTXT/1.0",
                 "Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=15) as r:
        if r.status != 200:
            raise RuntimeError("activation backend HTTP %s" % r.status)
        obj = _json.loads(r.read().decode("utf-8"))
    st = obj.get("status")
    if st not in ("ok", "used", "revoked", "invalid"):
        raise RuntimeError("activation backend bad status: %r" % st)
    return {"status": st}


def activate_license_online(code):
    """激活（联网消费，强制「同码只能激活一次」）。

    只有配置并成功调用云端小后台、由它把码从 valid 挪到 used，才算激活成功。
    小后台连不上 / 出错 / 返回异常 → 一律抛异常，交由上层明确报错并【拒绝激活】，
    绝不像旧版那样「连不上就偷偷降级成只读校验、永远返回能用」——
    那样会让「用过即作废」完全失效（用户报的「解除后再激活还能用」就是它引起的）。

    只有 ACTIVATION_ENDPOINT 完全为空时，才退化为只读校验
    （此时明确放弃跨机强制，仅校验码本身在名单里）。
    """
    if not ACTIVATION_ENDPOINT:
        return {"status": _check_code_status(code)}
    # 已配置后端：必须把「消费」动作交给云端；失败即失败，不降级放行。
    try:
        return _activate_via_backend(code)
    except Exception as e:
        # 把底层异常翻成一句人话，避免把 urlopen 内部错误直接甩给用户
        raise RuntimeError(
            "激活服务器暂时连不上或返回异常（%s）。\n"
            "请检查网络后重试；若持续失败，可能是激活服务不可用。" % e)


def verify_license_online(code):
    return {"status": _check_code_status(code)}


def _license_dirs():
    """激活码存档目录（可能多个，互相备份）。
    关键：这些目录都【在 exe 之外、跟着 Windows 用户账号走】，
    所以“更新软件 / 覆盖 exe / 重装程序”都不会丢激活。
    Windows 同时写本地(LOCALAPPDATA)和漫游(APPDATA)两份，任一被清也能从另一份恢复。
    只有两个环境变量都缺失（极少见）才退到用户主目录。
    """
    dirs = []
    if sys.platform.startswith("win"):
        have_env = False
        for env in ("LOCALAPPDATA", "APPDATA"):
            base = os.environ.get(env)
            if base:
                dirs.append(os.path.join(base, "pdf2txt"))
                have_env = True
        if not have_env:
            dirs.append(os.path.join(os.path.expanduser("~"), "pdf2txt"))
    else:
        dirs.append(os.path.expanduser("~/.pdf2txt"))
    # 去重、保顺序
    seen, out = set(), []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    for d in out:
        try:
            os.makedirs(d, exist_ok=True)
        except Exception:
            pass
    return out


def _license_paths():
    return [os.path.join(d, "license.json") for d in _license_dirs()]


# ---- 首次使用协议（EULA）的本地标记：和激活码缓存同目录，更新/重装都不丢 ----
def _eula_flag_paths():
    return [os.path.join(d, "eula_accepted.json") for d in _license_dirs()]


def _eula_is_accepted():
    """用户是否已经同意过当前版本的协议。任一备份位置有记录即算同意。"""
    try:
        for p in _eula_flag_paths():
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if bool(data.get("accepted")) and data.get("version") == EULA_VERSION:
                    return True
    except Exception:
        pass
    return False


def _eula_save_accepted():
    """把「已同意」写进所有备份位置；只要有一份写成功就算成功。"""
    saved = False
    for p in _eula_flag_paths():
        try:
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"accepted": True, "version": EULA_VERSION,
                           "accepted_at": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
            saved = True
        except Exception:
            pass
    return saved


def load_cached_license():
    """从所有备份位置读取激活码，任一有效即返回（更新/重装后依然能认出来）。"""
    for p in _license_paths():
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data and validate_license_format(data.get("code", "")):
                return data
        except Exception:
            continue
    return None


def save_cached_license(code):
    """把激活码写到所有备份位置；只要有一份写成功就算成功。"""
    ok = False
    norm = normalize_license_code(code)
    for p in _license_paths():
        try:
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"code": norm}, f)
            ok = True
        except Exception:
            pass
    return ok


# ---- 本机「已用激活码」永久记录（解除激活也不会清掉，保证「只能激活一次」） ----
def _consumed_paths():
    """已用激活码哈希的存档位置：和激活缓存同目录、多份互备。"""
    return [os.path.join(d, "used_codes.json") for d in _license_dirs()]


def load_consumed_codes():
    """返回本机曾经成功激活过的所有激活码哈希集合（解除激活也不清除）。"""
    s = set()
    for p in _consumed_paths():
        try:
            with open(p, "r", encoding="utf-8") as f:
                s |= set(json.load(f).get("hashes", []))
        except Exception:
            pass
    return s


def mark_code_consumed(code):
    """把一个激活码标记为「本机已使用」（写入所有备份位置）。"""
    h = _license_hash(code)
    for p in _consumed_paths():
        cur = set()
        try:
            with open(p, "r", encoding="utf-8") as f:
                cur = set(json.load(f).get("hashes", []))
        except Exception:
            pass
        if h in cur:
            continue
        cur.add(h)
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"hashes": sorted(cur)}, f)
        except Exception:
            pass


def ensure_licensed(app):
    """检查 / 要求激活。返回 True 表示已授权，False 表示用户拒绝激活（应退出）。"""
    cached = load_cached_license()
    if cached and validate_license_format(cached.get("code", "")):
        try:
            res = verify_license_online(cached["code"])
            st = res.get("status")
            # 'ok'（在 valid）或 'used'（已在本机激活过，云端已挪到 used）都视为已授权，
            # 这样“自己这台电脑再启动”不会被锁死。
            if st in ("ok", "used"):
                return True
            if st == "revoked":
                messagebox.showwarning(
                    "激活码已被吊销",
                    "你这台设备的激活码已被作者吊销，\n请重新输入一个新的激活码。")
            # invalid / notactivated → 落到下面重新激活
        except Exception:
            # 联网失败：离线状态下信任本地缓存，允许继续使用（联网后下次会自动复核）
            messagebox.showwarning(
                "未能联网复核",
                "暂时连不上激活服务器，已使用本地缓存离线运行。\n"
                "网络恢复后，下次启动会自动联网复核激活状态。")
            return True
    # 需要激活（首次 / 被吊销 / 本地无记录）
    while True:
        dlg = ActivationDialog(app)
        app.wait_window(dlg)
        if dlg.result == "quit":
            return False
        if dlg.result == "ok":
            save_cached_license(dlg.code)
            mark_code_consumed(dlg.code)
            return True


class ActivationDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("激活 PDF 转 TXT")
        self.configure(bg=BG_APP)
        self.resizable(False, False)
        self.result = None      # "ok" | "quit"
        self.code = ""
        self._build()
        self.grab_set()
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.update_idletasks()
        w, h = self.winfo_width(), self.winfo_height()
        self.geometry("%dx%d+%d+%d" % (
            w, h,
            max(0, parent.winfo_rootx() + (parent.winfo_width() - w) // 2),
            max(0, parent.winfo_rooty() + (parent.winfo_height() - h) // 2)))
        self.entry.focus_set()

    def _build(self):
        pad = PAD
        tk.Label(self, text="激活 PDF 转 TXT", bg=BG_APP, fg=FG_TEXT,
                 font=font(15, "bold")).pack(anchor="w", padx=pad, pady=(pad, 4))
        tk.Label(self, text="请输入激活码以解锁转换功能。\n"
                            "每个激活码仅限激活一次（用过即作废，不可转移、不可重复激活）。\n"
                            "未激活也可以使用程序、检查更新与反馈，但转换 PDF 必须先激活。",
                 bg=BG_APP, fg=FG_DIM, font=font(10), anchor="w",
                 wraplength=400, justify="left").pack(anchor="w", padx=pad, pady=(0, 10))

        panel = RoundedPanel(self, bg=BG_ELEV, radius=RADIUS_MD)
        panel.pack(fill="x", padx=pad, pady=(0, 8))
        pf = panel.content()
        tk.Label(pf, text="激活码", bg=BG_ELEV, fg=FG_DIM, font=font(10)).pack(
            anchor="w", padx=12, pady=(12, 4))
        self.entry = tk.Entry(pf, bg=BG_SUNKEN, fg=FG_TEXT, font=mono(13),
                              relief="flat", highlightthickness=1,
                              highlightcolor=ACCENT, insertbackground=FG_TEXT,
                              width=28)
        self.entry.pack(fill="x", padx=12, pady=(0, 12))
        self.entry.bind("<Return>", lambda e: self._on_activate())

        self.status = tk.Label(self, text="", bg=BG_APP, fg=FG_DIM, font=font(9),
                               anchor="w", wraplength=400, justify="left")
        self.status.pack(anchor="w", padx=pad, pady=(0, 6))

        btn_row = tk.Frame(self, bg=BG_APP)
        btn_row.pack(fill="x", padx=pad, pady=(0, pad))
        RoundButton(btn_row, "取消", command=self._on_later,
                    kind="ghost", height=34).pack(side="right")
        RoundButton(btn_row, "激活", command=self._on_activate,
                    kind="accent", height=34).pack(side="right", padx=(8, 0))

    def _set_status(self, msg, kind="info"):
        color = {"info": FG_DIM, "ok": FG_OK, "bad": FG_BAD,
                 "warn": FG_WARN}.get(kind, FG_DIM)
        self.status.configure(text=msg, fg=color)

    def _on_activate(self):
        raw = self.entry.get().strip()
        code = normalize_license_code(raw)
        if not validate_license_format(code):
            self._set_status("激活码格式不对（形如 ABCD-1234-EFGH-5678，共 16 位）。", "bad")
            return
        # 「只能激活一次」：本机曾经成功激活过的码，解除后再输也拒绝
        if _license_hash(code) in load_consumed_codes():
            self._set_status(
                "该激活码已在本机使用过（每个激活码仅限激活一次，用过即作废）。", "bad")
            return
        self._set_status("正在联网校验…", "info")
        self.update_idletasks()
        last_err = None
        for attempt in range(3):
            try:
                res = activate_license_online(code)
                break
            except Exception as e:
                last_err = e
                if attempt < 2:
                    self._set_status("连接失败，正在重试（%d/3）…" % (attempt + 2), "info")
                    self.update_idletasks()
                    time.sleep(1.2)
        else:
            # activate_license_online 失败时已把错误翻成人话
            self._set_status(str(last_err), "bad")
            return
        st = res.get("status")
        if st == "ok":
            self.code = code
            self.result = "ok"
            self.destroy()
        elif st == "invalid":
            self._set_status("该激活码无效（未发售或已失效）。", "bad")
        elif st == "used":
            self._set_status("该激活码已被使用（每个码限一台设备，用过即作废）。", "bad")
        elif st == "revoked":
            self._set_status("该激活码已被吊销。", "bad")
        else:
            self._set_status("未知返回：" + str(st), "bad")

    def _on_later(self):
        self.result = "later"
        self.destroy()

    def _on_close(self):
        self.result = "later"
        self.destroy()


class EulaDialog(tk.Tk):
    """首次使用协议弹窗（独立根窗口，单独跑 mainloop）。

    规则：必须勾选「我已阅读并同意」才能点亮「同意并继续使用」按钮；
    点「不同意并退出」或点右上角 X（关闭窗口）= 不同意，程序直接退出。
    同意过一次后把标记写进本地数据目录，以后不再弹。
    """

    def __init__(self):
        super().__init__()
        self.title(_current_eula_title())
        self.configure(bg=BG_APP)
        self.result = "cancel"          # "ok" / "cancel"
        self._build()
        # 窗口尺寸适配屏幕：绝不超过屏幕可用高度（留 100px 给任务栏），
        # 也绝不超过可用宽度，避免在小屏 / 高缩放下底部按钮被挤出屏幕看不到。
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w = min(680, max(480, sw - 40))
        h = min(560, max(380, sh - 100))
        self.minsize(min(460, max(360, int(sw * 0.5))),
                     min(360, max(300, int(sh * 0.55))))
        self.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 2)))
        self.protocol("WM_DELETE_WINDOW", self._on_decline)   # 点 X = 不同意

    def _build(self):
        tk.Label(self, text=_current_eula_title(), bg=BG_APP, fg=FG_TEXT,
                 font=font(15, "bold"), wraplength=620, justify="left").pack(
            padx=PAD, pady=(PAD, 6), anchor="w")

        # 底部固定区：勾选框 + 按钮。用 side="bottom" 钉在窗口最底下，
        # 无论窗口多小都始终可见，不会被中间的文字区域挤掉。
        bottom = tk.Frame(self, bg=BG_APP)
        bottom.pack(side="bottom", fill="x", padx=PAD, pady=(0, PAD))

        self._agree_var = tk.BooleanVar(value=False)
        chk = tk.Checkbutton(bottom, text="我已阅读并同意上述《软件许可协议》",
                             variable=self._agree_var, bg=BG_APP, fg=FG_DIM,
                             font=font(11), selectcolor=BG_ELEV,
                             activebackground=BG_APP, activeforeground=FG_TEXT,
                             relief="flat", borderwidth=0,
                             command=self._on_check)
        chk.pack(anchor="w", pady=(0, 8))

        # 按钮行（用标准 tk.Button，点击最稳，关键商用门禁不能有失手）
        row = tk.Frame(bottom, bg=BG_APP)
        row.pack(fill="x")
        self._agree_btn = tk.Button(row, text="同意并继续使用",
                                    command=self._on_agree,
                                    bg=ACCENT, fg=FG_ON_ACCENT,
                                    font=font(11, "bold"),
                                    relief="flat", borderwidth=0,
                                    padx=18, pady=9, state="disabled")
        self._agree_btn.pack(side="right", padx=(8, 0))
        tk.Button(row, text="不同意并退出",
                  command=self._on_decline,
                  bg=BG_ELEV, fg=FG_TEXT,
                  font=font(11), relief="flat", borderwidth=0,
                  padx=18, pady=9).pack(side="right")

        # 协议正文（只读、可滚动）：占满中间的剩余空间，窗口小时靠滚动看完整。
        box = tk.Frame(self, bg=BG_PANEL, relief="flat")
        box.pack(fill="both", expand=True, padx=PAD, pady=(0, 8))
        st = scrolledtext.ScrolledText(box, bg=BG_PANEL, fg=FG_DIM,
                                       font=font(11), wrap="word",
                                       relief="flat", borderwidth=0,
                                       insertbackground=FG_TEXT, padx=10, pady=8)
        st.pack(fill="both", expand=True)
        st.insert("1.0", _current_eula_text())
        st.configure(state="disabled")

    def _on_check(self):
        self._agree_btn.configure(
            state="normal" if self._agree_var.get() else "disabled")

    def _on_agree(self):
        if not self._agree_var.get():
            return
        self.result = "ok"
        self.destroy()

    def _on_decline(self):
        self.result = "cancel"
        self.destroy()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PDF 转 TXT")
        self.configure(bg=BG_APP)
        self.minsize(760, 600)

        self.sel_mode = tk.StringVar(value="single")
        self.ocr_mode = tk.StringVar(value="image")
        self.save_dir = tk.StringVar(value="")
        self.pdf_list = []
        self.input_kind = "files"   # "files" = 选多个文件；"folder" = 选整个文件夹
        self.src_folder = ""        # 文件夹模式下的源文件夹
        self.out_root = ""          # 文件夹模式下的输出根目录（<源文件夹名> TXT 版）
        self._running = False
        self._last_outs = []
        self._queue = queue.Queue()

        # 图标：Windows 用 .ico；Linux / 统信 UOS / macOS 用 PNG（iconphoto）
        try:
            if sys.platform.startswith("win"):
                self.iconbitmap(resource_path("app.ico"))
            else:
                png = resource_path("app.png")
                if os.path.exists(png):
                    # 必须保留引用，否则 PNG 图标会被垃圾回收导致窗口图标消失
                    self._icon_img = tk.PhotoImage(file=png)
                    self.iconphoto(True, self._icon_img)
        except Exception:
            pass

        self._build_ui()
        self._poll_queue()
        self.update_idletasks()
        if AUTO_CHECK_ON_START and not OFFLINE_SECURE:
            self.after(1500, self._autocheck)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = self.winfo_width(), self.winfo_height()
        self.geometry("%dx%d+%d+%d" % (w, h, max(0, (sw - w) // 2), max(0, (sh - h) // 3)))

        # ---- 商用激活：仅 Windows 要求（UOS / Linux 免激活）----
        # Windows：不卡启动，但转换必须激活；没缓存则点「开始转换」时要求激活。
        # UOS / Linux：按作者约定不需要激活码，进来即视为已授权，不弹框、不联网复核。
        if not activation_required():
            self.licensed = True
        else:
            _cached = load_cached_license()
            self.licensed = bool(
                _cached and validate_license_format(_cached.get("code", ""))
            )
            if self.licensed:
                threading.Thread(target=self._bg_verify_license,
                                 args=(_cached["code"],), daemon=True).start()
        self._refresh_license_ui()

    def _bg_verify_license(self, code):
        """后台联网复核缓存的激活码：ok 保持授权；被吊销/失效则收回授权。"""
        try:
            res = verify_license_online(code)
            st = res.get("status")
        except Exception:
            return  # 离线：继续信任本地缓存，不弹窗、不卡
        if st == "ok":
            self.after(0, lambda: self._set_licensed(True, None))
        elif st in ("revoked", "invalid", "notactivated"):
            self.after(0, lambda: self._set_licensed(False, st))

    def _set_licensed(self, ok, st):
        if self.licensed == ok and ok:
            return
        self.licensed = ok
        self._refresh_license_ui()
        if st == "revoked":
            messagebox.showwarning(
                "激活码已被吊销",
                "你这台设备的激活码已被作者吊销，转换功能已锁定。\n"
                "点「开始转换」可重新输入激活码；检查更新/反馈不受影响。")

    def _refresh_license_ui(self):
        """未激活时把按钮文案改成提示；已激活则正常。UOS/Linux 免激活，恒为「开始转换」。"""
        try:
            if not activation_required():
                if getattr(self, "btn_run", None) is not None:
                    self.btn_run.set_text("开始转换")
                return
            if getattr(self, "btn_run", None) is not None:
                if self.licensed:
                    self.btn_run.set_text("开始转换")
                else:
                    self.btn_run.set_text("开始转换（需先激活）")
            if getattr(self, "btn_activate", None) is not None:
                if self.licensed:
                    self.btn_activate.set_text("已激活 ✓")
                    self.btn_activate.set_state("disabled")
                else:
                    self.btn_activate.set_text("激活")
                    self.btn_activate.set_state("normal")
        except Exception:
            pass

    def _require_activation(self):
        """弹激活框；成功则存档并解锁，失败/稍后则继续用壳子（更新可用）。"""
        dlg = ActivationDialog(self)
        self.wait_window(dlg)
        if dlg.result == "ok":
            save_cached_license(dlg.code)
            mark_code_consumed(dlg.code)   # 和启动时激活保持一致：记一笔「本机已用」
            self._set_licensed(True, None)

    def _build_ui(self):
        head = tk.Frame(self, bg=BG_APP)
        head.pack(fill="x", padx=PAD, pady=(PAD, 6))
        self._header_icon(head)
        tk.Label(head, text="PDF 转 TXT", bg=BG_APP, fg=FG_TEXT,
                 font=font(17, "bold")).pack(side="left")
        tk.Label(head, text="把 PDF 里的文字（含图片里的字）导出成 .txt",
                 bg=BG_APP, fg=FG_DIM, font=font(10)).pack(side="left", padx=(10, 0))
        self.btn_feedback = RoundButton(head, "反馈", command=self._on_feedback,
                                        kind="ghost", height=30, font_size=10)
        self.btn_check_update = RoundButton(head, "检查更新", command=self._on_check_update,
                                            kind="ghost", height=30, font_size=10)
        self.btn_activate = RoundButton(head, "激活", command=self._require_activation,
                                       kind="ghost", height=30, font_size=10)
        if OFFLINE_SECURE:
            # 离线安全版：三个联网按钮全不显示，界面上没有任何会联网的入口
            pass
        else:
            self.btn_feedback.pack(side="right", padx=(0, 8))
            self.btn_check_update.pack(side="right")
            # UOS / Linux 免激活：不显示「激活」按钮，界面上不出现激活码这回事
            if activation_required():
                self.btn_activate.pack(side="right", padx=(0, 8))

        card = RoundedPanel(self, bg=BG_ELEV, radius=RADIUS_MD)
        card.pack(fill="x", padx=PAD, pady=6)
        body = card.content()
        body.columnconfigure(2, weight=1)

        tk.Label(body, text="文件模式", bg=BG_ELEV, fg=FG_DIM, font=font(10),
                 width=10, anchor="w").grid(row=0, column=0, sticky="w", padx=12, pady=(12, 8))
        self.seg_sel = Segmented(body, [("single", "单个文件"), ("batch", "批量文件")],
                                 value=self.sel_mode.get(),
                                 command=lambda v: self._on_sel_mode(v))
        self.seg_sel.grid(row=0, column=1, sticky="w", padx=(0, 10), pady=(12, 8))
        self.lbl_sel_hint = tk.Label(body, text="一次挑一个 PDF", bg=BG_ELEV,
                                     fg=FG_MUTED, font=font(9), anchor="w")
        self.lbl_sel_hint.grid(row=0, column=2, sticky="w", padx=(0, 12), pady=(12, 8))

        tk.Label(body, text="选择 PDF", bg=BG_ELEV, fg=FG_DIM, font=font(10),
                 width=10, anchor="w").grid(row=1, column=0, sticky="w", padx=12, pady=8)
        self.pick_frame = tk.Frame(body, bg=BG_ELEV)
        self.pick_frame.grid(row=1, column=1, sticky="w", padx=(0, 10), pady=8)
        self.btn_pick = RoundButton(self.pick_frame, "选择 PDF", command=self._pick, kind="accent")
        self.btn_pick.pack(side="left")
        self.btn_pick_folder = RoundButton(self.pick_frame, "选择文件夹", command=self._pick_folder, kind="solid")
        self.btn_pick_folder.pack(side="left", padx=(8, 0))
        self.lbl_pdf = tk.Label(body, text="（还没选文件）", bg=BG_ELEV, fg=FG_MUTED,
                                font=font(10), anchor="w")
        self.lbl_pdf.grid(row=1, column=2, sticky="ew", padx=(0, 12), pady=8)

        tk.Label(body, text="PDF 类型", bg=BG_ELEV, fg=FG_DIM, font=font(10),
                 width=10, anchor="w").grid(row=2, column=0, sticky="w", padx=12, pady=8)
        self.seg_ocr = Segmented(body, [("text", "纯文字（不开 OCR）"),
                                        ("image", "含图片（识别图里字）")],
                                 value=self.ocr_mode.get(),
                                 command=lambda v: self._on_ocr_mode(v))
        self.seg_ocr.grid(row=2, column=1, sticky="w", padx=(0, 10), pady=8)
        self.lbl_ocr_hint = tk.Label(body, text="", bg=BG_ELEV, fg=FG_MUTED, font=font(9))
        self.lbl_ocr_hint.grid(row=2, column=2, sticky="w", padx=(0, 12), pady=8)
        self._update_ocr_hint()
        self._sync_pick_ui()

        tk.Label(body, text="保存为", bg=BG_ELEV, fg=FG_DIM, font=font(10),
                 width=10, anchor="w").grid(row=3, column=0, sticky="w", padx=12, pady=(8, 12))
        self.btn_save = RoundButton(body, "更改位置", command=self._pick_save, kind="solid")
        self.btn_save.grid(row=3, column=1, sticky="w", padx=(0, 10), pady=(8, 12))
        self.lbl_out = tk.Label(body, text="（与各 PDF 同目录，同名 .txt）", bg=BG_ELEV,
                                fg=FG_MUTED, font=font(10), anchor="w")
        self.lbl_out.grid(row=3, column=2, sticky="ew", padx=(0, 12), pady=(8, 12))

        self.btn_run = RoundButton(self, "开始转换", command=self._start, kind="accent",
                                   height=40, font_size=12)
        self.btn_run.pack(padx=PAD, pady=(2, 8))

        log_card = RoundedPanel(self, bg=BG_SUNKEN, radius=RADIUS_MD)
        log_card.pack(fill="both", expand=True, padx=PAD, pady=(0, PAD))
        lf = log_card.content()
        self.log = scrolledtext.ScrolledText(lf, bg=BG_SUNKEN, fg=FG_TEXT,
                                             font=mono(10), relief="flat",
                                             highlightthickness=0, padx=10, pady=8,
                                             insertbackground=FG_TEXT)
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")
        self.log.tag_config("info", foreground=FG_DIM)
        self.log.tag_config("ok", foreground=FG_OK)
        self.log.tag_config("warn", foreground=FG_WARN)
        self.log.tag_config("bad", foreground=FG_BAD)
        self._welcome()

        foot = tk.Frame(self, bg=BG_APP)
        foot.pack(fill="x", padx=PAD, pady=(0, PAD))
        self.btn_open_txt = RoundButton(foot, "打开 TXT", command=self._open_txt, kind="solid")
        self.btn_open_txt.set_state("disabled")
        self.btn_open_txt.pack(side="right", padx=(8, 0))
        self.btn_open_dir = RoundButton(foot, "打开文件夹", command=self._open_dir, kind="solid")
        self.btn_open_dir.set_state("disabled")
        self.btn_open_dir.pack(side="right")
        self.lbl_status = tk.Label(foot, text="就绪", bg=BG_APP, fg=FG_DIM, font=font(10))
        self.lbl_status.pack(side="left")

    def _header_icon(self, parent):
        c = tk.Canvas(parent, width=26, height=26, bg=BG_APP, highlightthickness=0)
        c.pack(side="left", padx=(0, 8))
        round_rect(c, 2, 2, 22, 24, 4, fill=ACCENT, outline="")
        c.create_line(8, 9, 16, 9, fill="#ffffff", width=1.6)
        c.create_line(8, 13, 16, 13, fill="#ffffff", width=1.6)
        c.create_line(8, 17, 13, 17, fill="#ffffff", width=1.6)
        c.create_line(20, 17, 24, 21, fill=FG_OK, width=1.6)
        c.create_line(24, 21, 21, 21, fill=FG_OK, width=1.6)
        c.create_line(24, 21, 24, 18, fill=FG_OK, width=1.6)

    def _sync_pick_ui(self):
        # 单个文件模式只显示「选择 PDF」；批量模式再显示「选择文件夹」。
        if self.sel_mode.get() == "single":
            self.btn_pick.set_text("选择 PDF")
            self.btn_pick_folder.pack_forget()
        else:
            self.btn_pick.set_text("选择多个 PDF")
            self.btn_pick_folder.pack(side="left", padx=(8, 0))

    def _on_sel_mode(self, v):
        self.sel_mode.set(v)
        self.pdf_list = []
        self.input_kind = "files"
        self.src_folder = ""
        self.out_root = ""
        self.lbl_pdf.configure(text="（还没选文件）", fg=FG_MUTED)
        self.lbl_out.configure(text="（与各 PDF 同目录，同名 .txt）", fg=FG_MUTED)
        self._sync_pick_ui()
        if v == "single":
            self.lbl_sel_hint.configure(text="一次挑一个 PDF")
        else:
            self.lbl_sel_hint.configure(text="可多选文件，也可直接选一个装 PDF 的文件夹")
        self._log("info", "已切换到：" + ("单个文件" if v == "single" else "批量文件") + " 模式。")

    def _on_ocr_mode(self, v):
        self.ocr_mode.set(v)
        self._update_ocr_hint()

    def _update_ocr_hint(self):
        if self.ocr_mode.get() == "image":
            self.lbl_ocr_hint.configure(text="先取原生文字，再从图片里补字（默认开）")
        else:
            self.lbl_ocr_hint.configure(text="只取本来就有的文字，最快")

    def _pick(self):
        if self._running:
            return
        self.input_kind = "files"
        self.src_folder = ""
        self.out_root = ""
        if self.sel_mode.get() == "single":
            path = filedialog.askopenfilename(
                title="选择一个 PDF", filetypes=[("PDF 文件", "*.pdf"), ("所有文件", "*.*")])
            if path:
                self.pdf_list = [path]
                self.lbl_pdf.configure(text=self._shorten(path), fg=FG_TEXT)
                self._log("info", "已选择：" + path)
        else:
            paths = filedialog.askopenfilenames(
                title="选择多个 PDF（可框选 / Ctrl 多选）",
                filetypes=[("PDF 文件", "*.pdf"), ("所有文件", "*.*")])
            pdfs = [p for p in paths if p.lower().endswith(".pdf")]
            if pdfs:
                self.pdf_list = list(pdfs)
                self.lbl_pdf.configure(
                    text="已选 %d 个 PDF（首个：%s）" % (len(pdfs), self._shorten(pdfs[0])),
                    fg=FG_TEXT)
                self._log("info", "已选择 %d 个 PDF。" % len(pdfs))
        self._refresh_out_label()

    def _pick_save(self):
        if self._running:
            return
        d = filedialog.askdirectory(title="选择 .txt 保存位置（所有输出都放这）")
        if d:
            self.save_dir.set(d)
            self._log("info", "保存位置改为：" + d)
        self._refresh_out_label()

    @staticmethod
    def _collect_folder_pdfs(folder: str):
        """递归收集文件夹里所有的 .pdf（含子文件夹），按路径排序。"""
        out = []
        for root, _dirs, files in os.walk(folder):
            for f in files:
                if f.lower().endswith(".pdf"):
                    out.append(os.path.join(root, f))
        out.sort()
        return out

    def _pick_folder(self):
        if self._running:
            return
        if self.sel_mode.get() != "batch":
            return
        d = filedialog.askdirectory(title="选择一个装满了 PDF 的文件夹")
        if not d:
            return
        self.input_kind = "folder"
        self.src_folder = d
        pdfs = self._collect_folder_pdfs(d)
        self.pdf_list = pdfs
        # 输出文件夹：默认放在源文件夹旁边，叫「<源文件夹名> TXT 版」；
        # 如果点过「更改位置」，就放在那个位置里。
        name = os.path.basename(d.rstrip(os.sep)) + " TXT 版"
        if self.save_dir.get():
            self.out_root = os.path.join(self.save_dir.get(), name)
        else:
            self.out_root = os.path.join(os.path.dirname(d), name)
        if not pdfs:
            self.lbl_pdf.configure(text="（这个文件夹里没有 PDF）", fg=FG_WARN)
            self._log("warn", "文件夹里没找到 PDF：" + d)
        else:
            self.lbl_pdf.configure(
                text="文件夹：%s（%d 个 PDF）" % (self._shorten(d), len(pdfs)), fg=FG_TEXT)
            self._log("info", "已选择文件夹：%s，共 %d 个 PDF。" % (d, len(pdfs)))
            self._log("info", "输出文件夹将是：%s" % self.out_root)
        self._refresh_out_label()

    def _out_for(self, pdf: str) -> str:
        if self.input_kind == "folder" and self.src_folder and self.out_root:
            # 文件夹模式：保持原来的目录结构，落到「<源文件夹名> TXT 版」里
            rel_dir = os.path.relpath(os.path.dirname(pdf), self.src_folder)
            if rel_dir == ".":
                rel_dir = ""
            stem = os.path.splitext(os.path.basename(pdf))[0]
            return os.path.join(self.out_root, rel_dir, stem + ".txt")
        stem = os.path.splitext(os.path.basename(pdf))[0]
        d = self.save_dir.get() or os.path.dirname(pdf)
        return os.path.join(d, stem + ".txt")

    def _refresh_out_label(self):
        if self.input_kind == "folder" and self.out_root:
            self.lbl_out.configure(
                text="输出文件夹：%s（%d 个 .txt）" % (self._shorten(self.out_root), len(self.pdf_list)),
                fg=FG_DIM)
            return
        if not self.pdf_list:
            self.lbl_out.configure(text="（与各 PDF 同目录，同名 .txt）", fg=FG_MUTED)
            return
        if self.save_dir.get():
            self.lbl_out.configure(
                text="全部保存到：" + self._shorten(self.save_dir.get()), fg=FG_DIM)
        elif len(self.pdf_list) == 1:
            self.lbl_out.configure(text=self._shorten(self._out_for(self.pdf_list[0])), fg=FG_DIM)
        else:
            self.lbl_out.configure(
                text="将生成 %d 个 .txt（与各 PDF 同目录）" % len(self.pdf_list), fg=FG_DIM)

    @staticmethod
    def _shorten(p: str, n=66) -> str:
        if not p or len(p) <= n:
            return p
        return p[: n // 2] + "…" + p[-(n // 2):]

    def _welcome(self):
        self._log("info", "欢迎使用 PDF 转 TXT。")
        self._log("info", "① 选「单个/批量」挑 PDF   ② 选「含图片/纯文字」   ③ 点「开始转换」。")
        self._log("info", "批量模式还能直接选一个「装满了 PDF 的文件夹」→ 输出一个同名 +「 TXT 版」的文件夹。")

    def _log(self, kind, msg):
        try:
            self.log.configure(state="normal")
            self.log.insert("end", msg + "\n", kind)
            self.log.configure(state="disabled")
            self.log.see("end")
        except tk.TclError:
            pass

    def _poll_queue(self):
        try:
            while True:
                item = self._queue.get_nowait()
                if item[0] == "log":
                    self._log(item[1], item[2])
                elif item[0] == "status":
                    self.lbl_status.configure(text=item[1])
                elif item[0] == "done":
                    self._on_done(item[1], item[2])
        except queue.Empty:
            pass
        self.after(80, self._poll_queue)

    def _start(self):
        # UOS / Linux 免激活：不进激活拦截，直接转换
        if activation_required() and not self.licensed:
            self._require_activation()
            if not self.licensed:
                return
        if self._running:
            return
        if not self.pdf_list:
            messagebox.showwarning("还没选 PDF", "请先点「选择 PDF」挑文件（批量可多选）。")
            return
        self._running = True
        self.btn_run.set_state("disabled")
        self.btn_pick.set_state("disabled")
        self.btn_save.set_state("disabled")
        self.btn_open_txt.set_state("disabled")
        self.btn_open_dir.set_state("disabled")
        self._log("info", "── 开始转换（%d 个文件）──" % len(self.pdf_list))
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        total_files = len(self.pdf_list)
        ok_count = 0
        outs = []
        for fi, pdf in enumerate(self.pdf_list, 1):
            out = self._out_for(pdf)
            self._queue.put(("log", "info",
                             "[%d/%d] %s" % (fi, total_files, os.path.basename(pdf))))
            try:
                n = convert_file(pdf, out, self.ocr_mode.get(),
                                 lambda k, m: self._queue.put(("log", k, m)))
                ok_count += 1
                outs.append(out)
                self._queue.put(("log", "ok", "  ↳ 完成，%d 页 → %s" % (n, out)))
            except Exception as e:
                self._queue.put(("log", "bad", "  ↳ 失败：" + str(e)))
                self._queue.put(("log", "bad", "     " + (traceback.format_exc().splitlines()[-1] if traceback.format_exc() else "")))
        self._last_outs = outs
        self._queue.put(("status", "完成 %d/%d 个文件" % (ok_count, total_files)))
        self._queue.put(("done", ok_count > 0, outs))

    def _on_done(self, ok, outs):
        self._running = False
        self.btn_run.set_state("normal")
        self.btn_pick.set_state("normal")
        self.btn_save.set_state("normal")
        if ok and outs:
            self._log("ok", "全部完成，成功 %d 个文件。" % len(outs))
            self.btn_open_txt.set_state("normal")
            self.btn_open_dir.set_state("normal")
        else:
            self._log("bad", "没有文件转换成功，请检查上面的红色信息。")
            self.lbl_status.configure(text="失败")

    def _open_txt(self):
        if self._last_outs:
            open_path(self._last_outs[0])

    def _open_dir(self):
        if self.input_kind == "folder" and self.out_root and os.path.isdir(self.out_root):
            d = self.out_root
        elif self._last_outs:
            d = os.path.dirname(self._last_outs[0])
        elif self.save_dir.get():
            d = self.save_dir.get()
        elif self.pdf_list:
            d = os.path.dirname(self.pdf_list[0])
        else:
            return
        if d and os.path.isdir(d):
            open_path(d)

    # ------------------------------------------------------------------
    # 检查更新 / 下载更新
    # ------------------------------------------------------------------
    def _on_check_update(self):
        """点『检查更新』时调用；若弹窗已开就把它提到前面重新检查。"""
        dlg = getattr(self, "_upd_dlg", None)
        if dlg and dlg.winfo_exists():
            dlg.lift()
            dlg.show_checking()
            threading.Thread(target=self._check_thread, args=(dlg,), daemon=True).start()
            return
        dlg = UpdateDialog(self, APP_VERSION)
        self._upd_dlg = dlg
        dlg.show_checking()
        threading.Thread(target=self._check_thread, args=(dlg,), daemon=True).start()

    def _on_feedback(self):
        """点『反馈』时调用，弹出反馈弹窗。"""
        FeedbackDialog(self, APP_VERSION)

    def _check_thread(self, dlg):
        try:
            info = _fetch_manifest_race()
            remote = info.get("version", "")
            if not _version_newer(remote, APP_VERSION):
                dlg.after_idle(lambda: _safe(lambda: dlg.show_uptodate()))
                return
            dlg.after_idle(lambda: _safe(lambda: dlg.show_update(info)))
        except Exception as e:
            dlg.after_idle(lambda: _safe(lambda: dlg.show_error(str(e))))

    def _begin_update(self, info, dlg):
        if getattr(self, "_updating", False):
            return
        self._updating = True
        threading.Thread(target=self._update_thread, args=(info, dlg), daemon=True).start()

    def _update_thread(self, info, dlg):
        try:
            if getattr(sys, "frozen", False) and sys.platform.startswith("win"):
                # 架构自适应：当前 exe 是 32 位就下 32 位的包（windows_x86），
                # 否则下 64 位（windows）。避免“32 位程序更新后变成 64 位”（1.0.28 修复）。
                _blk = info.get("windows_x86") if _current_exe_is_32bit() else None
                w = (_blk or info.get("windows") or {})
                expected = (w.get("sha256") or "").strip().lower()
                expect_size = int(w.get("size") or 0)
                # 候选下载地址：urls（多个镜像，程序挑最快）+ url（兼容老清单）+ fallback（官方兜底）
                raw_cands = []
                seen = set()
                for u in (w.get("urls") or []):
                    u = (u or "").strip()
                    if u and u not in seen:
                        raw_cands.append(u); seen.add(u)
                for key in ("url", "fallback"):
                    u = (w.get(key) or "").strip()
                    if u and u not in seen:
                        raw_cands.append(u); seen.add(u)
                if not raw_cands:
                    raise RuntimeError("清单里没有 Windows 下载地址（windows.url / urls / fallback）")
                cands = [(u, _label_for(u)) for u in raw_cands]

                # 1) 先探每个源的真实速度，挑最快的先用（参考哈夫克图片程序）
                dlg.after_idle(lambda: _safe(dlg.show_sourcing))
                try:
                    cands = _order_sources(cands, expect_size=expect_size)
                except Exception:
                    pass   # 探测失败就按原顺序试，不阻断下载
                # 下载落地到本地应用数据目录（绝不落桌面；见 _update_dir 说明）
                dest = os.path.join(_update_dir(), "PDFtoTXT_new.exe")
                got = None
                last_err = None
                for idx, (u, label) in enumerate(cands, 1):
                    # 开始这个源：界面写清楚“正在从哪个源下（第几个源）”
                    dlg._dl_source = label          # 先直接记下来，避免首帧进度条错位
                    dlg.after_idle(lambda lb=label, n=idx, tot=len(cands): _safe(
                        lambda: dlg.start_source(lb, n, tot)))
                    # 同一个源最多试 3 次（应对网络抖掉），每次都从临时文件重新下
                    for attempt in range(3):
                        try:
                            got = _download_parallel(
                                u, dest,
                                expect_size=expect_size,
                                progress=lambda g, t, sp, lb=label: dlg.after_idle(
                                    lambda: _safe(lambda: dlg.set_downloading(g, t, lb, sp))))
                            if expected and got.lower() != expected:
                                try:
                                    os.remove(dest)
                                except Exception:
                                    pass
                                raise RuntimeError("下载文件校验失败（sha256 不一致），已删除，可能被篡改")
                            break   # 这个源成功
                        except Exception as e:
                            last_err = e
                            if attempt < 2:
                                dlg.after_idle(lambda: _safe(lambda: dlg.note_retry()))
                            continue
                    if got is not None:
                        break
                if got is None:
                    raise RuntimeError("所有下载地址都失败了：" + str(last_err))
                # 1.0.36：把清单里的期望 sha256 记到对话框上，安装时带给更新助手（%6）做二次校验
                try:
                    dlg._expected_sha = expected
                except Exception:
                    pass
                dlg.after_idle(lambda: _safe(lambda: dlg.show_downloaded(dest)))
            else:
                # 统信 UOS / 其它 Linux：分两种情况
                #  ① 打包成单个文件（./dist/PDFtoTXT）：下载预编译的 Linux 二进制替换自己
                #  ② 直接跑源码（python3 pdf2txt.py）：下载源码包，解压替换后重启
                # 两种都是「手动点『安装并更新』」，不会偷偷动你文件。
                if sys.platform.startswith("linux"):
                    lnx = info.get("linux") or {}
                    if getattr(sys, "frozen", False):
                        b = lnx.get("binary") or {}
                        if b.get("url"):
                            self._download_and_install_linux(b, dlg, is_binary=True)
                            return
                    else:
                        s = lnx.get("source") or {}
                        if s.get("url"):
                            self._download_and_install_linux(s, dlg, is_binary=False)
                            return
                # 清单里没有对应 Linux 地址，或不是 Linux：打开发布页让你自己拿
                target = info.get("url") or UPDATE_MANIFEST_URL
                open_path(target)
                dlg.after_idle(lambda: _safe(dlg.show_opened_page))
        except Exception as e:
            dlg.after_idle(lambda: _safe(lambda: dlg.show_error(str(e))))
        finally:
            self._updating = False

    def _build_install_bat(self, cur, new, backup, bat, lock):
        """生成 Windows「更新助手」.bat 内容（抽出来方便单测）。

        商用安全设计（核心：绝不让用户落到“没程序可用”的状态）：
          * 把当前 exe 移到【系统临时目录 %TEMP% 里的一个备份文件】上当备份，桌面上看不见、也不会被误删；
          * 再把下载好的新 exe 移过来，并比对文件大小，防复制截断；
          * 复制/校验失败 -> 进入 rollback，把备份移回原位，保证用户【有能用的旧程序】；
          * 1.0.36 新增两道保险：
             ① 复制成功后【再核一遍 sha256】（%6=期望哈希，可空）挡住“下载校验漏掉的损坏”；
             ② 启动新版本后【等它写“启动成功标记”文件】（%7=标记路径，可空），最多约 67 秒；
                标记出现=新版本真的跑过了 PyInstaller 自解压、进了 Python（例：zlib -3 解压失败
                根本到不了 main）；超时没出现=启动失败，自动回滚到旧版本并以 INSTALL_BOOT_FAILED 上报；
          * 只有“复制成功 + sha 对 + 新版本确实启动成功”后才删备份、启动新程序；
          * 回滚后用旧程序以 --report-install-error 启动，自动把错误邮件发给作者。

        1.0.27 简化（按用户要求“不建文件夹”）：
          * 更新助手【不创建任何文件夹】——旧版备份和助手脚本本身都是 %TEMP% 里的单个文件
            （带随机后缀，互不覆盖），更新完只删这两个文件，绝不 mkdir / rmdir；
          * 另一个更新助手正在更新（共享锁文件存在）时，先等它更新完（最多约 3 分钟），
            避免 32 位 / 64 位同时更新抢同一个临时文件导致复制失败、回滚；
          * bat 不能在自己还活着时删自己，所以清理 bat 用“延后启动的子进程”来做。"""
        # 兼容性关键（1.0.33）：路径【不】写进 .bat 文件内容，而是改由 Python 调用
        # cmd 时以「命令行参数」传入（%1=当前exe %2=新exe %3=备份 %4=本bat %5=锁文件
        # %6=期望sha256(可空) %7=启动成功标记路径(可空)）。
        # 参数走系统内部的 UTF-16，不会因中文/空格/桌面在非系统盘/32-64 位差异被 cmd 的
        # 文本编码读歪。这样任何电脑（含你这台路径特殊的中文电脑、以及别人的电脑）都能正常更新。
        tmpl = (
            '@echo off\r\n'
            'chcp 65001 >nul\r\n'
            'set _PYI_ARCHIVE_FILE=\r\n'
            'set _PYI_PARENT_PROCESS_LEVEL=\r\n'
            'set _MEIPASS2=\r\n'
            ':: 参数：%1=CUR %2=NEW %3=BACKUP %4=BAT %5=LOCK %6=EXPECTED_SHA(可空) %7=BOOT_MARKER(可空)\r\n'
            'set "WAITN=0"\r\n'
            ':wait_lock\r\n'
            'if not exist "%~5" goto got_lock\r\n'
            'ping -n 3 127.0.0.1 >nul\r\n'
            'set /a WAITN+=1\r\n'
            'if %WAITN% LSS 90 goto wait_lock\r\n'
            ':got_lock\r\n'
            'echo %~1 > "%~5" 2>nul\r\n'
            'attrib +h "%~3" >nul 2>&1\r\n'
            'ping -n 2 127.0.0.1 >nul\r\n'
            ':rename_old\r\n'
            'move "%~1" "%~3" >nul 2>&1\r\n'
            'if not exist "%~3" (\r\n'
            '    ping -n 2 127.0.0.1 >nul\r\n'
            '    goto rename_old\r\n'
            ')\r\n'
            'for %%I in ("%~2") do set "NEWSZ=%%~zI"\r\n'
            'set TRYN=0\r\n'
            ':try_copy\r\n'
            'move /Y "%~2" "%~1" >nul 2>&1\r\n'
            'if exist "%~1" goto check_sz\r\n'
            'goto retry_copy\r\n'
            ':check_sz\r\n'
            'for %%I in ("%~1") do set "CURSZ=%%~zI"\r\n'
            'if "%NEWSZ%"=="%CURSZ%" goto check_sha\r\n'
            ':retry_copy\r\n'
            'set /a TRYN+=1\r\n'
            'if %TRYN% LSS 15 ping -n 2 127.0.0.1 >nul & goto try_copy\r\n'
            'goto rollback\r\n'
            ':check_sha\r\n'
            ':: 1.0.36：复制成功后，再核一遍 sha256（挡住下载校验漏掉的损坏）。%6 为空则跳过。\r\n'
            'if "%~6"=="" goto verify_sha_skip\r\n'
            'set "RAW="\r\n'
            "for /f \"skip=1 tokens=*\" %%L in ('certutil -hashfile \"%~1\" SHA256') do if not defined RAW set \"RAW=%%L\"\r\n"
            'set "CURHASH=%RAW: =%"\r\n'
            'if /i "%CURHASH%"=="%~6" goto verify_sha_ok\r\n'
            'echo PDF2TXT_SHA_MISMATCH > "%TEMP%\\PDFtoTXT_update_failed.txt"\r\n'
            'goto rollback\r\n'
            ':verify_sha_ok\r\n'
            ':verify_sha_skip\r\n'
            ':: 1.0.36：启动新版本，并等它的“启动成功标记”出现（证明真的跑起来了）\r\n'
            'if "%~7"=="" (\r\n'
            '    start "" "%~1"\r\n'
            '    goto boot_ok\r\n'
            ')\r\n'
            'if exist "%~7" del /f /q "%~7" >nul 2>&1\r\n'
            'start "" "%~1" --boot-marker "%~7"\r\n'
            'set "BOOTN=0"\r\n'
            ':wait_boot\r\n'
            'if exist "%~7" goto boot_ok\r\n'
            'ping -n 2 127.0.0.1 >nul\r\n'
            'set /a BOOTN+=1\r\n'
            'if %BOOTN% LSS 45 goto wait_boot\r\n'
            'goto rollback_boot\r\n'
            ':boot_ok\r\n'
            'attrib -h "%~3" >nul 2>&1\r\n'
            'del /f /q "%~3"\r\n'
            'if exist "%~7" del /f /q "%~7" >nul 2>&1\r\n'
            'if exist "%~5" del /f /q "%~5" >nul 2>&1\r\n'
            'start "" /B cmd /c "ping -n 2 127.0.0.1 >nul & del /f /q ""%~4"" >nul 2>&1"\r\n'
            'exit /b 0\r\n'
            ':rollback_boot\r\n'
            ':: 新版本启动失败（超时没写启动标记）→ 回滚到上一版本\r\n'
            'attrib -h "%~3" >nul 2>&1\r\n'
            'move /Y "%~3" "%~1" >nul 2>&1\r\n'
            'if exist "%~1" (\r\n'
            '    if exist "%~7" del /f /q "%~7" >nul 2>&1\r\n'
            '    start "" "%~1" --report-install-error INSTALL_BOOT_FAILED\r\n'
            '    goto done\r\n'
            ')\r\n'
            'echo PDF2TXT_INSTALL_FAILED_NO_BACKUP > "%TEMP%\\PDFtoTXT_update_failed.txt"\r\n'
            'goto done\r\n'
            ':rollback\r\n'
            'attrib -h "%~3" >nul 2>&1\r\n'
            'move /Y "%~3" "%~1" >nul 2>&1\r\n'
            'if exist "%~1" (\r\n'
            '    start "" "%~1" --report-install-error INSTALL_COPY_FAILED\r\n'
            '    goto done\r\n'
            ')\r\n'
            'echo PDF2TXT_INSTALL_FAILED_NO_BACKUP > "%TEMP%\\PDFtoTXT_update_failed.txt"\r\n'
            ':done\r\n'
            'if exist "%~5" del /f /q "%~5" >nul 2>&1\r\n'
            'start "" /B cmd /c "ping -n 2 127.0.0.1 >nul & del /f /q ""%~4"" >nul 2>&1"\r\n'
            'exit /b 0\r\n'
        )
        return tmpl

    def _install_update_windows(self, new_exe, expected_sha="", marker_path=""):
        """下载完成后：写个助手脚本，关掉自己，由助手在程序完全退出（释放文件锁）后，
        把新 exe 替换上来并重启新版本。助手窗口隐藏，不会闪；路径全用绝对路径，
        不依赖工作目录。助手相关的临时文件都放在【系统临时目录 %TEMP%】里、且都是单个文件
        （不建任何文件夹）：旧版备份 + 助手脚本本身各带随机后缀，桌面上看不见、互不覆盖，
        更新完只删这两个文件，绝不 mkdir / rmdir。若替换失败，助手会自动回滚到旧版本并邮件通知作者。

        1.0.36：额外把「期望 sha256」和「启动成功标记路径」也作为参数传给助手（%6/%7），
        助手会先复核 sha256、再等新版本启动并写标记，超时则自动回滚。"""
        cur = os.path.abspath(sys.executable)
        new = os.path.abspath(new_exe)
        d = os.path.dirname(cur)
        # 所有临时文件都放在 %TEMP%，都是单个文件、带随机后缀，不创建任何文件夹：
        suffix = secrets.token_hex(4)
        backup = os.path.join(tempfile.gettempdir(), "PDFtoTXT旧版本备份_" + suffix + ".exe")
        bat = os.path.join(tempfile.gettempdir(), "PDFtoTXT更新助手_" + suffix + ".bat")
        # 共享锁文件放在系统临时目录：另一个助手正在更新时，本助手会在 bat 开头等它更新
        # 完，自己用完再删除，避免两个助手同时改动桌面上程序。
        lock = os.path.join(tempfile.gettempdir(), "PDFtoTXT更新锁.lock")
        # 1.0.36：启动成功标记（新版本 main 启动成功后写这个文件，助手靠它判断“真的跑起来了”）
        if not marker_path:
            marker_path = os.path.join(tempfile.gettempdir(), "PDFtoTXT启动标记_" + suffix + ".tmp")
        try:
            # 纯 ASCII 内容，用无 BOM 的 utf-8 写入，避免 BOM 让首行 @echo off 失效
            with open(bat, "w", encoding="utf-8") as f:
                f.write(self._build_install_bat(cur, new, backup, bat, lock))
            si = subprocess.STARTUPINFO()
            si.dwFlags = subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 0   # 隐藏助手的控制台窗口
            # 用新进程组 + 关闭继承的句柄，保证助手不随本程序一起死
            # 1.0.33：把 5 个路径作为命令行参数传给 bat（%1~%5），避免中文/特殊路径
            # 写进 bat 文件内容被不同电脑的 cmd 编码读歪。参数走系统 UTF-16，全平台兼容。
            # 1.0.36：再加 %6=期望 sha256、%7=启动成功标记路径。
            subprocess.Popen(["cmd.exe", "/c", bat, cur, new, backup, bat, lock,
                              expected_sha, marker_path],
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
                            startupinfo=si, close_fds=True,
                            env=_update_spawn_env())
        except Exception:
            try:
                open_path(d)
            except Exception:
                pass
            return
        self.quit()
        sys.exit(0)

    # ------------------------------------------------------------------
    # 统信 UOS / Linux 的手动点击更新
    # ------------------------------------------------------------------
    def _install_update(self, new_path, mode="win", expected_sha="", marker_path=""):
        """「安装并更新」按钮总入口：按平台分派。"""
        if mode == "linux_bin":
            self._install_update_linux_binary(new_path)
        elif mode == "linux_src":
            self._install_update_linux_source(new_path)
        else:
            self._install_update_windows(new_path, expected_sha, marker_path)

    def _download_and_install_linux(self, dl, dlg, is_binary):
        """Linux / UOS 专用：挑最快源下载（带 sha256 校验），下载完交给对话框等用户点安装。

        is_binary=True  → 下载预编译的 Linux 单文件，安装时整包替换自己；
        is_binary=False → 下载源码包，安装时解压覆盖当前目录后重启。"""
        expected = (dl.get("sha256") or "").strip().lower()
        expect_size = int(dl.get("size") or 0)
        if is_binary:
            dest = os.path.join(_update_dir(), "PDFtoTXT_new")
        else:
            dest = os.path.join(tempfile.gettempdir(), "pdf2txt_source.tar.gz")
        got = self._linux_download(dl, dlg, expect_size, dest)
        if expected and got.lower() != expected:
            try:
                os.remove(dest)
            except Exception:
                pass
            raise RuntimeError("下载文件校验失败（sha256 不一致），已删除，可能被篡改")
        if is_binary:
            dlg._update_mode = "linux_bin"
            dlg.after_idle(lambda: _safe(lambda: dlg.show_downloaded(dest)))
        else:
            # 解压源码包覆盖当前目录（同目录里的 .py 等）
            dlg.after_idle(lambda: _safe(dlg.show_extracting))
            here = os.path.dirname(os.path.abspath(__file__))
            with tarfile.open(dest, "r:gz") as tf:
                for m in tf.getmembers():
                    if not m.isfile():
                        continue
                    name = m.name
                    if "/" in name:
                        parts = name.split("/")
                        name = "/".join(parts[1:]) if len(parts) > 1 else parts[0]
                    if not name:
                        continue
                    target = os.path.normpath(os.path.join(here, name))
                    base = os.path.normpath(here)
                    if target != base and not target.startswith(base + os.sep):
                        continue   # 防目录穿越：只许解到程序目录内
                    f = tf.extractfile(m)
                    if not f:
                        continue
                    with open(target, "wb") as out:
                        out.write(f.read())
            try:
                os.remove(dest)
            except Exception:
                pass
            dlg._update_mode = "linux_src"
            dlg.after_idle(lambda: _safe(lambda: dlg.show_downloaded(here)))

    def _linux_download(self, dl, dlg, expect_size, dest):
        """Linux / UOS 专用：挑最快源、每源重试 3 次，返回下载文件的 sha256。"""
        cands = _uos_candidates(dl)
        if not cands:
            raise RuntimeError("清单里没有 Linux 下载地址（linux.source / linux.binary）")
        dlg.after_idle(lambda: _safe(dlg.show_sourcing))
        try:
            cands = _order_sources(cands, expect_size=expect_size)
        except Exception:
            pass
        got = None
        last_err = None
        for idx, (u, label) in enumerate(cands, 1):
            dlg._dl_source = label
            dlg.after_idle(lambda lb=label, n=idx, tot=len(cands): _safe(
                lambda: dlg.start_source(lb, n, tot)))
            for attempt in range(3):
                try:
                    got = _download_file(
                        u, dest,
                        expect_size=expect_size,
                        progress=lambda g, t: dlg.after_idle(
                            lambda: _safe(lambda: dlg.set_downloading(g, t, label))))
                    break
                except Exception as e:
                    last_err = e
                    if attempt < 2:
                        dlg.after_idle(lambda: _safe(lambda: dlg.note_retry()))
                    continue
            if got is not None:
                break
        if got is None:
            raise RuntimeError("所有下载地址都失败了：" + str(last_err))
        return got

    def _install_update_linux_binary(self, new_path):
        """打包单文件：写个隐藏助手脚本，关掉自己，由助手替换并重启（避免文件锁卡死）。"""
        cur = os.path.abspath(sys.executable)
        d = os.path.dirname(cur)
        helper = os.path.join(d, "_pdf2txt_update.sh")
        new = os.path.abspath(new_path)
        try:
            with open(helper, "w", encoding="utf-8") as f:
                f.write("#!/usr/bin/env bash\n")
                f.write("sleep 1\n")                       # 等本程序退出、释放文件锁
                f.write('mv -f "%s" "%s"\n' % (new, cur))  # 新版本顶上来
                f.write('chmod +x "%s"\n' % cur)
                f.write('exec "%s"\n' % cur)               # 重启新版本
            os.chmod(helper, 0o755)
            subprocess.Popen(["bash", helper], start_new_session=True,
                             env=_update_spawn_env())
        except Exception:
            open_path(d)
            return
        self.quit()
        sys.exit(0)

    def _install_update_linux_source(self, new_path):
        """源码模式：写个隐藏助手脚本，关掉自己，由助手用原来的方式重启（python3 pdf2txt.py）。"""
        cur = os.path.abspath(sys.executable)        # 多半是 venv 里的 python3，自带依赖
        script = os.path.abspath(__file__)
        d = os.path.dirname(script)
        helper = os.path.join(d, "_pdf2txt_restart.sh")
        try:
            with open(helper, "w", encoding="utf-8") as f:
                f.write("#!/usr/bin/env bash\n")
                f.write("sleep 1\n")                       # 等本程序退出
                f.write('cd "%s"\n' % d)
                f.write('exec "%s" "%s"\n' % (cur, script))  # 以原方式重启
            os.chmod(helper, 0o755)
            subprocess.Popen(["bash", helper], start_new_session=True,
                             env=_update_spawn_env())
        except Exception:
            open_path(d)
            return
        self.quit()
        sys.exit(0)

    def _autocheck(self):
        """静默检查：只有发现新版本才弹窗。"""
        threading.Thread(target=self._autocheck_thread, daemon=True).start()

    def _autocheck_thread(self):
        try:
            info = _fetch_manifest_race()
            if _version_newer(info.get("version", ""), APP_VERSION):
                self.after_idle(self._on_check_update)
        except Exception:
            pass


def _safe(fn):
    """在主线程外更新 UI 时，弹窗可能已关；包一层避免崩。"""
    try:
        fn()
    except Exception:
        pass


def _run_headless(argv):
    """无界面模式：pdf2txt.exe --headless --in a.pdf [--out a.txt] [--mode image|text] [--code 激活码]"""
    args = {"in": None, "out": None, "mode": "image", "code": None}
    it = iter(argv[1:])
    for a in it:
        if a in ("--in", "--out", "--mode", "--code"):
            try:
                args[a.lstrip("-")] = next(it)
            except StopIteration:
                pass
        elif a == "--headless":
            continue
    # 商用激活（UOS / Linux 免激活；Windows 无界面模式同样需要授权）
    if activation_required():
        cached = load_cached_license()
        if cached and validate_license_format(cached.get("code", "")):
            try:
                r = verify_license_online(cached["code"])
                if r.get("status") == "revoked":
                    print("该激活码已被吊销，无法使用。")
                    return 1
                # 'ok' 或 'used'（已激活过、云端已挪到 used）都算授权，不锁自己这台机器
                if r.get("status") not in ("ok", "used"):
                    print("本地激活状态异常，请重新激活（--code <码>）。")
                    return 1
            except Exception:
                pass  # 联网失败：离线信任本地缓存
        else:
            code = args.get("code")
            if code:
                try:
                    r = activate_license_online(code)
                except Exception as e:
                    print("联网激活失败：", e)
                    return 1
                if r.get("status") == "ok":
                    save_cached_license(code)
                    print("激活成功。")
                else:
                    print("激活失败：", r.get("status"))
                    return 1
            else:
                print("未激活。请先激活：--code <你的激活码>")
                return 1
    if not args["in"]:
        print("用法: pdf2txt --headless --in 文件.pdf [--out 输出.txt] [--mode image|text]")
        return 2
    if not args["in"].lower().endswith(".pdf") or not os.path.isfile(args["in"]):
        print("找不到 PDF：", args["in"])
        return 2
    if not args["out"]:
        args["out"] = os.path.splitext(args["in"])[0] + ".txt"
    print("转换:", args["in"], "->", args["out"], "模式:", args["mode"])
    try:
        n = convert_file(args["in"], args["out"], args["mode"],
                         lambda k, m: print(("[" + k + "] " if k != "info" else "") + m))
        print("完成，共 %d 页。" % n)
        return 0
    except Exception as e:
        print("失败：", e)
        traceback.print_exc()
        return 1


def _warn_stale_copy():
    """如果你打开的是上一次更新时被改名留下的旧副本（PDFtoTXT_old.exe），
    它可能不是最新版、更新功能也会不正常。弹个窗提醒一下，免得稀里糊涂用着旧程序。"""
    try:
        if sys.platform.startswith("win") and \
           os.path.basename(sys.executable).lower() == "pdftotxt_old.exe":
            import tkinter as tk
            from tkinter import messagebox
            root = tk.Tk()
            root.withdraw()
            messagebox.showwarning(
                "你打开的是旧副本",
                "你正在运行的这个程序，文件名是 PDFtoTXT_old.exe，\n"
                "是上一次更新时留下的旧副本。它可能已不是最新版，更新功能也可能不正常。\n\n"
                "建议：关掉这个窗口，去桌面双击打开 PDFtoTXT.exe（没有 _old 的那个）。")
            root.destroy()
    except Exception:
        pass


def _run_install_error_report(argv):
    """安装更新失败、回滚后，由更新助手用【旧程序】启动本模式：
    自动把错误邮件发给作者，并弹窗安抚用户（已恢复、可正常使用、已反馈）。"""
    token = ""
    if "--report-install-error" in argv:
        try:
            i = argv.index("--report-install-error")
            if i + 1 < len(argv):
                token = argv[i + 1]
        except Exception:
            pass
    reasons = {
        "INSTALL_COPY_FAILED": "更新时复制或校验新程序文件失败，已自动回滚到上一版本。",
        "INSTALL_BOOT_FAILED": "更新后新版本启动失败，已自动回滚到上一版本。",
        "INSTALL_NO_BACKUP": "更新失败且无法恢复旧版本，请重新下载安装。",
    }
    reason = reasons.get(token, "更新到新版本时出现未知严重错误，已尝试回滚。")
    # 先把错误自动邮件给作者（不弹任何第三方软件，不含用户文件）
    try:
        import feedback
        feedback.send_feedback(
            "【PDFtoTXT 安装更新失败】\n原因：%s\n"
            "（用户程序已自动回滚到上一可用版本；本邮件不含任何用户文件内容）" % reason,
            version=APP_VERSION, include_errors=True,
            subject="PDFtoTXT 安装更新失败告警（v%s）" % (APP_VERSION or "未知"))
    except Exception:
        pass
    # 给用户一个圆滑、安心的说明，而不是吓人的报错
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            "更新遇到问题，已自动恢复",
            "更新到新版本时遇到了一点小问题。\n\n"
            "我们已经自动帮你把程序恢复到了上一个可用的版本，现在可以照常使用，"
            "你的激活状态和文件都不会受影响。\n\n"
            "相关情况已经自动反馈给开发者，我们会尽快处理。\n"
            "你可以稍后重新点「检查更新」再试一次，或者直接到官网下载最新版。")
        root.destroy()
    except Exception:
        pass
    return 0


def _write_boot_marker(argv):
    """1.0.36：更新助手用「启动成功标记」确认新版本真的跑起来了。

    PyInstaller 自解压失败（例如 zlib -3）会卡在引导阶段、根本到不了 main()，
    所以只要本函数被调到（说明已进入 Python、解包成功）就等于“新版本启动成功”。
    仅当本次启动带了 --boot-marker <path>（只有更新助手会带这个参数）时才写文件。"""
    try:
        if "--boot-marker" in argv:
            i = argv.index("--boot-marker")
            if i + 1 < len(argv):
                p = argv[i + 1]
                if p:
                    with open(p, "w", encoding="utf-8") as f:
                        f.write("ok")
    except Exception:
        pass


def main():
    if "--headless" in sys.argv:
        # 无界面模式同样需要先同意过协议（商用要求）
        if not _eula_is_accepted():
            sys.stderr.write(
                "请先以图形界面运行一次本软件，并同意《软件许可协议》后，再使用 --headless 模式。\n")
            sys.exit(2)
        sys.exit(_run_headless(sys.argv))
    if "--report-install-error" in sys.argv:
        # 离线版根本没有更新助手，这条路径不生效；仍保留给普通版
        if OFFLINE_SECURE:
            sys.exit(0)
        sys.exit(_run_install_error_report(sys.argv))
    # 1.0.36：若是更新助手启动的新版本，先写“启动成功标记”（证明已越过 PyInstaller 解压、进了 Python）
    _write_boot_marker(sys.argv)
    if OFFLINE_SECURE:
        # 离线版：不装崩溃自动发邮件、不注册反馈弹窗——程序永远不会主动联网
        pass
    else:
        feedback.install_error_capture(APP_VERSION)   # 出错自动记录并询问是否发邮件

        # 出错且用户同意后，打开「反馈」弹窗并预填报错内容（可在弹窗里留邮箱让作者回复）
        def _open_feedback_dialog(crash):
            root = getattr(tk, "_default_root", None)
            if root is None:
                feedback.send_feedback_bg("", crash=crash)  # 程序还没起来，退而求其次后台发
                return
            FeedbackDialog(root, APP_VERSION, prefill=crash)
        feedback.set_dialog_opener(_open_feedback_dialog)
    _warn_stale_copy()

    # ---- 首次使用协议（商用）：没同意过就弹，不同意直接退出 ----
    if not _eula_is_accepted():
        dlg = EulaDialog()
        dlg.mainloop()
        if dlg.result != "ok":
            sys.exit(0)
        _eula_save_accepted()

    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
