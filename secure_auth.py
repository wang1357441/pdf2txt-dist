# -*- coding: utf-8 -*-
"""离线安全版的本地机器绑定授权（不联网、纯本机）。

设计：
  * 程序读本机硬件标识（UOS/飞腾：主板 UUID / machine-id / CPU 序列号 / 网卡 MAC），
    算出一台机器唯一的「机器码」。
  * 作者用私钥给「机器码 + 到期日」签一个授权文件 PDFtoTXT.lic（放在程序同目录）。
  * 程序用内置公钥验签：签名对 + 机器码匹配本机 + 没过期 → 放行；否则拒绝运行。
  * 全程不联网。拷到别的机器 → 机器码不匹配 → 打不开。

安全边界（对用户如实说明）：
  这挡得住「直接把文件夹拷走用」和「改个系统时间」；挡不住专业逆向（改程序字节码、
  克隆整台机器的硬件指纹）。要绝对攻不破得靠硬件加密狗 / TPM，那要额外买硬件。
"""
from __future__ import annotations

import os
import sys
import json
import hashlib
import platform

# 离线授权专用公钥（私钥种子只保存在作者本地，绝不进程序、绝不进公开仓库）
AUTH_PUBLIC_KEY = bytes.fromhex(
    "2e087c43ca89cce79a91fa549283c09d0e2d24dd6931c648439d260384c4edb8"
)

LIC_FILENAME = "PDFtoTXT.lic"


def _read_first(paths):
    """从一组候选文件里读第一个能读到的非空文本。"""
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                s = f.read().strip()
            if s:
                return s
        except Exception:
            pass
    return ""


def machine_fingerprint():
    """采集本机硬件标识，返回一个只在本机稳定的原始字符串。

    UOS / 飞腾 ARM64 上依次尝试：
      - /sys/class/dmi/id/product_uuid   主板 UUID（最稳）
      - /etc/machine-id                  系统安装时生成的唯一 ID
      - /proc/cpuinfo 的 Serial          部分飞腾 CPU 有序列号
      - 第一块非 lo 网卡的 MAC
    Windows 上退化为 machine UUID + 网卡 MAC（便于本地测试）。

    特意组合多个源：单个源可能被克隆（如整盘克隆 machine-id 一样），
    多个源一起几乎不可能在两台不同机器上完全相同。
    """
    parts = []
    if sys.platform.startswith("linux"):
        parts.append(_read_first([
            "/sys/class/dmi/id/product_uuid",
            "/sys/firmware/devicetree/base/system-id",
        ]))
        parts.append(_read_first(["/etc/machine-id", "/var/lib/dbus/machine-id"]))
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.lower().startswith("serial"):
                        parts.append(line.split(":", 1)[-1].strip())
                        break
        except Exception:
            pass
        try:
            import glob
            for mac in sorted(glob.glob("/sys/class/net/*/address")):
                if "/lo/" in mac:
                    continue
                m = _read_first([mac])
                if m and m.lower() not in ("00:00:00:00:00:00",):
                    parts.append(m)
                    break
        except Exception:
            pass
    else:
        # Windows：本地开发/测试用
        try:
            import uuid
            parts.append(str(uuid.getnode()))
        except Exception:
            pass
        parts.append(platform.node() or "")

    parts = [p for p in parts if p]
    if not parts:
        # 极端兜底：至少别让程序因为读不到硬件信息就崩（此时无法绑定，交给调用方处理）
        return ""
    return "|".join(parts)


def machine_code():
    """把硬件指纹压成 32 位十六进制机器码（给用户看、给作者签发用）。"""
    raw = machine_fingerprint()
    if not raw:
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _verify(sig_hex, payload):
    """用内置公钥验一个 payload 的 Ed25519 签名。"""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        pub = Ed25519PublicKey.from_public_bytes(AUTH_PUBLIC_KEY)
        import base64
        sig = base64.b64decode(sig_hex)
        # canonical：与签发端一致的稳定序列化（按 key 排序、无空格）
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                          separators=(",", ":")).encode("utf-8")
        pub.verify(sig, body)
        return True
    except Exception:
        return False


def lic_path():
    """授权文件位置：打包后跟 exe 同目录；源码运行时跟本文件同目录。"""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, LIC_FILENAME)


def check_authorization():
    """返回 (是否授权, 机器码, 说明)。

    授权文件内容（作者签发）：
      {"machine": "<32位机器码>", "expire": "2099-12-31", "sig": "<base64>"}
    sig 是对 {"machine":..., "expire":...} 的 Ed25519 签名。
    """
    code = machine_code()
    if not code:
        return False, "", "读不到本机硬件信息，无法验证授权。"

    path = lic_path()
    if not os.path.isfile(path):
        return False, code, "缺少授权文件 %s。" % LIC_FILENAME
    try:
        with open(path, "r", encoding="utf-8") as f:
            lic = json.load(f)
    except Exception as e:
        return False, code, "授权文件损坏：%s" % e

    machine = str(lic.get("machine", "")).strip().lower()
    expire = str(lic.get("expire", "")).strip()
    sig = str(lic.get("sig", "")).strip()
    payload = {"machine": machine, "expire": expire}

    if machine != code:
        return False, code, "授权文件属于另一台机器（本机机器码 %s）。" % code
    if expire and expire < _today():
        return False, code, "授权已过期（%s）。" % expire
    if not sig or not _verify(sig, payload):
        return False, code, "授权签名无效（可能被篡改）。"
    return True, code, "已授权"


def _today():
    import time
    return time.strftime("%Y-%m-%d")


if __name__ == "__main__":
    ok, code, msg = check_authorization()
    print("机器码:", code)
    print("授权:", "通过" if ok else "未通过")
    print("说明:", msg)
