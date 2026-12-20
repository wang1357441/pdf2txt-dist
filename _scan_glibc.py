#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""扫描 PyInstaller onefile 产物里所有内嵌 ELF(.so) 的最高 glibc 需求，必须全部 <= 阈值。

用法:
    python3 _scan_glibc.py <exe路径> [阈值版本]

说明:
    * 直接用 PyInstaller 自带的 CArchiveReader 读 onefile 归档（PyInstaller 一定已安装），
      不依赖第三方解包工具，也与当前 Python 版本无关（只读归档结构，不做 pyc 反编译）。
    * 目标机 UOS 20 = glibc 2.28，所以默认阈值 2.28，超过即判失败。
    * 退出码：0 = 全部达标；1 = 有库超过阈值（或读归档失败）。
"""
import sys
import os
import re
import tempfile
import subprocess

THRESHOLD = "2.28"


def _glibc_vers_from_bytes(data):
    """兜底：直接从 ELF 字节里抓 GLIBC_x.y[.z] 版本符号（读 .dynstr 字符串，跨平台，无需 objdump）。"""
    vers = set()
    for m in re.finditer(rb'GLIBC_(\d+\.\d+(?:\.\d+)?)', data):
        vers.add(m.group(1).decode())
    return vers


def glibc_max(path):
    """读一个 ELF 的最高 GLIBC_ 版本需求；优先 objdump，失败则回退到字节扫描。"""
    try:
        out = subprocess.check_output(["objdump", "-T", path], text=True, stderr=subprocess.DEVNULL)
        vers = set()
        for line in out.splitlines():
            for tok in line.split():
                if tok.startswith("GLIBC_") and len(tok) > 6 and tok[6].isdigit():
                    vers.add(tok[6:])
        if vers:
            return max(vers, key=lambda s: tuple(int(x) for x in s.split(".")))
    except Exception:
        pass
    # 回退：直接扫字节里的 GLIBC 版本符号
    with open(path, "rb") as f:
        data = f.read()
    vers = _glibc_vers_from_bytes(data)
    return max(vers, key=lambda s: tuple(int(x) for x in s.split("."))) if vers else None


def newer(a, b):
    return tuple(int(x) for x in a.split(".")) > tuple(int(x) for x in b.split("."))


def main():
    if len(sys.argv) < 2:
        print("用法: python3 _scan_glibc.py <exe路径> [阈值版本]")
        sys.exit(2)
    exe = sys.argv[1]
    threshold = sys.argv[2] if len(sys.argv) > 2 else THRESHOLD

    from PyInstaller.archive.readers import CArchiveReader

    arch = CArchiveReader(exe)

    tmp = tempfile.mkdtemp(prefix="scan_glibc_")
    bad, count, maxall = [], 0, "0.0"
    try:
        for name in list(arch.toc.keys()):
            data = arch.extract(name)
            if not data or data[:4] != b"\x7fELF":
                continue
            safe = name.replace("/", "__").replace("\\", "__")
            p = os.path.join(tmp, safe)
            with open(p, "wb") as f:
                f.write(data)
            g = glibc_max(p)
            if g is None:
                continue
            count += 1
            if newer(g, threshold):
                bad.append((name, g))
                print("  !! glibc-%s > %s : %s" % (g, threshold, name))
            if newer(g, maxall):
                maxall = g
    finally:
        for fn in os.listdir(tmp):
            try:
                os.remove(os.path.join(tmp, fn))
            except OSError:
                pass
        try:
            os.rmdir(tmp)
        except OSError:
            pass

    print("  共扫描 %d 个内嵌 ELF，全局最高 GLIBC 需求 = %s" % (count, maxall))
    if bad:
        print("  !! 失败：%d 个内嵌库 glibc > %s，目标机跑不起来" % (len(bad), threshold))
        sys.exit(1)
    print("  OK：所有内嵌库 glibc <= %s" % threshold)


if __name__ == "__main__":
    main()
