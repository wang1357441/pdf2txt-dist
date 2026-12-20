# -*- coding: utf-8 -*-
"""PDFtoTXT 签名模块（基于 cryptography 库的 Ed25519，正确性由库保证）。

作用：给「更新清单 manifest.json」和「激活名单 licenses.json」盖章。
  * 客户端（pdf2txt.exe / pdf2txt.py）只做【验章】：用写死在下面的 PUBLIC_KEY 验。
  * 开发者/服务端只做【盖章】：用私钥（本地 pdf2txt_sign_key.json，绝不进 exe）签。

为什么用 Ed25519（非对称）：
  私钥只在你（开发者 + 阿里云 FC 后端）手里，exe 里只有公钥。
  哪怕有人改了 GitHub 仓库 / 代理镜像 / 中间人，只要他没有私钥，就盖不出能通过
  验章的章 —— 这才能挡住“仓库被改就随便发恶意更新 / 随便造激活码”。

注意：本文件被冻结进 exe 时，只用到 PUBLIC_KEY 和 verify 相关函数；
      sign / sign_payload 只在开发者本机或 FC 后端调用（那里有私钥），不会把私钥带进 exe。
"""
from __future__ import annotations

import base64
import json
import os

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

# 客户端内嵌的公钥（部署时由 generate_keypair() 写入这里；只有公钥，没有私钥）。
# 下面这是占位，发布前会被真实公钥替换。
PUBLIC_KEY = bytes.fromhex(
    "f4f9cb6ccf0e810610beca6a18ac59ec21cbde2e8e42c66c03017123f6280fea"
)

KEY_ID = "default"

# 私钥文件路径（仅开发者本机 / FC 后端用）。exe 里不要带这个文件。
_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pdf2txt_sign_key.json")


def _pub():
    return Ed25519PublicKey.from_public_bytes(PUBLIC_KEY)


def canonicalize(d):
    """把方块数据变成“确定性的字符串”，签名/验章两边都用它，保证字节级一致。"""
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def verify_signed(obj):
    """验一个可能带 signature 的方块。

    返回 (ok, payload)：
      ok=True  -> payload 是去掉 signature/key_id 后的原始数据，可信任；
      ok=False -> 没章 / 章不对 / 损坏，应当丢弃这一份。
    旧版清单/名单没有 signature 字段时返回 (False, None)（向后兼容：旧客户端忽略该字段）。
    """
    if not isinstance(obj, dict):
        return False, None
    sig = obj.get("signature")
    if not isinstance(sig, str) or not sig:
        return False, None
    payload = {k: v for k, v in obj.items() if k not in ("signature", "key_id")}
    try:
        sig_bytes = base64.b64decode(sig)
        _pub().verify(sig_bytes, canonicalize(payload).encode("utf-8"))
    except Exception:
        return False, None
    return True, payload


def load_seed():
    """读取私钥种子（32 字节）。只在开发者本机/FC 后端调用。

    读取顺序：
      1) 环境变量 PDF2TXT_SIGN_SEED —— 阿里云 FC 等云端部署用，避免把私钥落盘；
      2) 本地私钥文件 _KEY_FILE —— 开发者本机用（绝不进 exe / 绝不进 git）。
    两种来源都用同一把种子（hex 64 位），保证盖出来的章能被客户端验过。
    """
    env_seed = os.environ.get("PDF2TXT_SIGN_SEED", "").strip()
    if env_seed:
        if len(env_seed) != 64:
            raise RuntimeError("环境变量 PDF2TXT_SIGN_SEED 格式不对（应为 64 位 hex）")
        return bytes.fromhex(env_seed)
    if not os.path.isfile(_KEY_FILE):
        raise RuntimeError("找不到私钥：请设置环境变量 PDF2TXT_SIGN_SEED 或放好 %s" % _KEY_FILE)
    with open(_KEY_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    seed_hex = (data.get("seed") or "").strip()
    if len(seed_hex) != 64:
        raise RuntimeError("私钥 seed 格式不对")
    return bytes.fromhex(seed_hex)


def sign_payload(d, seed=None):
    """给一份方块数据盖章，返回「原数据 + signature + key_id」的新 dict（不改动入参）。

    签名覆盖 canonicalize(去掉章字段后的数据)，所以验章时客户端用同一规则重建字符串，
    字节级一致即可通过。
    """
    if seed is None:
        seed = load_seed()
    if len(seed) != 32:
        raise ValueError("seed 必须 32 字节")
    payload = {k: v for k, v in d.items() if k not in ("signature", "key_id")}
    sig = Ed25519PrivateKey.from_private_bytes(seed).sign(
        canonicalize(payload).encode("utf-8")
    )
    out = dict(payload)
    out["signature"] = base64.b64encode(sig).decode("ascii")
    out["key_id"] = KEY_ID
    return out


def generate_keypair(path=None):
    """生成密钥对，私钥写本地文件，公钥打印出来（开发者手动贴进 PUBLIC_KEY）。"""
    sk = Ed25519PrivateKey.generate()
    seed = sk.private_bytes_raw()          # 32 字节种子
    pub = sk.public_key().public_bytes_raw()  # 32 字节公钥
    path = path or _KEY_FILE
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"seed": seed.hex(), "public": pub.hex()}, f, indent=2)
    return seed, pub


if __name__ == "__main__":
    s, p = generate_keypair()
    print("已生成密钥对 ->", _KEY_FILE)
    print("公钥(hex, 贴进 signing.py 的 PUBLIC_KEY):")
    print(p.hex())
