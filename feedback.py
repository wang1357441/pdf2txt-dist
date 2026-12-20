# -*- coding: utf-8 -*-
"""PDFtoTXT 的反馈模块（干净、安全、可商用）。

反馈怎么送到作者：
  * 用户在弹窗里写一句话（弹窗只有留言框，不用填邮箱，也不弹任何第三方软件）。
  * 程序用 SMTP 把留言、系统信息、可选的错误记录，直接发到作者的 QQ邮箱。
  * 发件账号（QQ邮箱 + 授权码）优先从你电脑系统（注册表 HKCU\\Environment 的
    PDF2TXT_FEEDBACK_EMAIL / PDF2TXT_FEEDBACK_AUTH）读取；都不在时回退到**写进程序里的
    默认值**——这样你发给别人的程序也能发反馈。这个账号只用来「寄信」。
  * 反馈**寄到哪**由 `feedback.py` 的 `FEEDBACK_DESTINATION` 决定（作者的 WorkBuddy 邮箱，
    agent.qq.com 域名，在 WorkBuddy 里收看）。那是收件地址、不是密码，可公开，
    想改收件箱改这一行（或设环境变量 PDF2TXT_FEEDBACK_TO）即可。

安全规矩（和主程序一致）：
  * 不读你的 PDF 内容，只可能记文件「路径」（方便复现问题），绝不读内容。
  * 出错信息只存在你自己电脑的临时文件里，随反馈内容发，绝不会自动外传。
  * 不发任何与你无关的东西。
"""
from __future__ import annotations

import os
import sys
import time
import threading
import tempfile
import traceback
import smtplib
import ssl
import re
from email.mime.text import MIMEText

# QQ邮箱 SMTP（SSL 465）
SMTP_SERVER = "smtp.qq.com"
SMTP_PORT = 465

# 发件账号（用来登录 SMTP 把信寄出去的 QQ邮箱 + 授权码）。写进程序作兜底，让分发版也能发。
# 这两个值只用于「寄信」，泄露也只影响这一个邮箱；可换成专用收反馈小QQ邮箱后重打包。
DEFAULT_FEEDBACK_EMAIL = "xxsfcb@qq.com"
DEFAULT_FEEDBACK_AUTH = "bssbzrfxtsdzebaf"

# 反馈寄到哪：作者的 WorkBuddy 邮箱（agent.qq.com 域名，在 WorkBuddy 里收看）。
# 这是收件地址，不是密码，可以公开。想改收件箱就改这一行（或设环境变量 PDF2TXT_FEEDBACK_TO）。
FEEDBACK_DESTINATION = "nhgn0763@agent.qq.com"

# 收件人就是发件人自己（作者邮箱），由系统里的环境变量/注册表提供，不写死在这里。
_ERROR_LOG = os.path.join(tempfile.gettempdir(), "pdf2txt_errors.log")
_lock = threading.Lock()
_recent = []          # 内存里的近期错误（最多留 5 条）
_APP_VERSION = ""     # 由 install_error_capture / send_feedback 写入

# 由主程序注册：出错且用户同意后，用来打开「反馈」弹窗并预填报错内容。
# 这样用户能在弹窗里填自己的邮箱，作者才能回复（后台直发带不上邮箱）。
_dialog_opener = None


def set_dialog_opener(fn):
    global _dialog_opener
    _dialog_opener = fn


def set_version(v):
    global _APP_VERSION
    _APP_VERSION = v or ""


def _clip(text, n):
    """只留最后 n 个字符，避免正文过长。"""
    text = text or ""
    return text if len(text) <= n else text[-n:]


# 只用标准邮箱字符（字母/数字/少数符号），顺手挡掉 < > " , ; 等可能用于邮件头注入的字符
_RE_EMAIL = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z0-9.\-]+$")


def is_valid_reply_email(email):
    """校验用户填的「回复邮箱」：先 strip，再拒内部空白/控制字符（防邮件头注入）。

    返回 (是否合法, 原因)。外层空白会被 strip，不算攻击；只拒内部空白/控制字符。
    """
    if not email:
        return False, "邮箱为空"
    e = email.strip()
    if not e:
        return False, "邮箱为空"
    if any(c.isspace() or ord(c) < 32 for c in e):
        return False, "邮箱含有非法空白或控制字符"
    if not _RE_EMAIL.match(e):
        return False, "格式不对（应形如 name@example.com）"
    return True, ""


def record_error(text):
    """把一段错误文本同时记到内存和本地日志文件。"""
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), text)
    with _lock:
        _recent.append(line)
        if len(_recent) > 5:
            _recent.pop(0)
    try:
        with open(_ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        # 控制日志体积，避免长期运行无限增长（只留最近 200 行）
        try:
            if os.path.getsize(_ERROR_LOG) > 51200:
                with open(_ERROR_LOG, "r", encoding="utf-8", errors="replace") as g:
                    kept = g.readlines()[-200:]
                with open(_ERROR_LOG, "w", encoding="utf-8") as g:
                    g.writelines(kept)
        except Exception:
            pass
    except Exception:
        pass


def recent_errors():
    with _lock:
        mem = list(_recent)
    try:
        with open(_ERROR_LOG, "r", encoding="utf-8", errors="replace") as f:
            file_txt = f.read().strip()
    except Exception:
        file_txt = ""
    return mem, file_txt


def gather_system_info():
    info = []
    info.append("版本：%s" % (_APP_VERSION or "未知"))
    info.append("系统：%s / Python %s" % (sys.platform, sys.version.split()[0]))
    info.append("是否打包为 exe：%s" % bool(getattr(sys, "frozen", False)))
    if getattr(sys, "frozen", False):
        info.append("程序路径：%s" % sys.executable)
    return "\n".join(info)


def build_body(user_text, crash=None, include_errors=True, reply_to=None):
    parts = []
    parts.append("【用户留言】")
    parts.append((user_text or "").strip() or "（用户没写额外内容）")
    if reply_to:
        parts.append("")
        parts.append("【回复邮箱】%s" % reply_to)
    parts.append("")
    parts.append("【系统信息】")
    parts.append(gather_system_info())
    if crash:
        parts.append("")
        parts.append("【本次错误】")
        parts.append(_clip(crash, 4000))
    elif include_errors:
        mem, file_txt = recent_errors()
        err = "\n".join(mem) if mem else file_txt
        if err.strip():
            parts.append("")
            parts.append("【近期错误记录】")
            parts.append(_clip(err, 3000))
    parts.append("")
    parts.append("（本邮件由 PDFtoTXT 反馈功能生成，不会包含你的 PDF 文件内容。）")
    return "\n".join(parts)


def _load_credentials():
    """读反馈邮箱与授权码：环境变量 → 注册表 → 程序内置默认值（兜底，让分发版也能发）。"""
    email = (os.environ.get("PDF2TXT_FEEDBACK_EMAIL") or "").strip()
    auth = (os.environ.get("PDF2TXT_FEEDBACK_AUTH") or "").strip()
    if not email or not auth:
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment")
            if not email:
                try:
                    email = str(winreg.QueryValueEx(key, "PDF2TXT_FEEDBACK_EMAIL")[0]).strip()
                except Exception:
                    pass
            if not auth:
                try:
                    auth = str(winreg.QueryValueEx(key, "PDF2TXT_FEEDBACK_AUTH")[0]).strip()
                except Exception:
                    pass
        except Exception:
            pass
    # 兜底：写进程序里的默认值（别人电脑上没有注册表/环境变量时用）
    if not email:
        email = DEFAULT_FEEDBACK_EMAIL
    if not auth:
        auth = DEFAULT_FEEDBACK_AUTH
    return email, auth


def _send_once(email, auth, body, subject, to=FEEDBACK_DESTINATION, reply_to=None):
    """真正发一封邮件（同步；超时 25 秒）。发件=email，收件=to（默认作者的 WorkBuddy 邮箱）。

    reply_to 不为空时设为 Reply-To 头，作者在自己的邮箱里点「回复」就能直接回给用户。
    """
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = email
    msg["To"] = to
    if reply_to:
        msg["Reply-To"] = reply_to
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, timeout=25, context=ctx) as srv:
        srv.login(email, auth)
        srv.sendmail(email, [to], msg.as_string())


def send_feedback(user_text, version=None, crash=None, include_errors=True, subject=None, reply_to=None):
    """通过 SMTP 把反馈直接发到作者的 WorkBuddy 邮箱（不弹任何软件）。返回 (成功, 信息)。

    reply_to：用户填的回复邮箱（选填）。非空时校验格式并设为 Reply-To，让作者能回复。
    """
    if version:
        set_version(version)
    if reply_to:
        ok, why = is_valid_reply_email(reply_to)
        if not ok:
            return False, "邮箱格式不正确：%s" % why
        reply_to = reply_to.strip()
    email, auth = _load_credentials()
    if not email or not auth:
        return False, "未配置发件邮箱（系统里缺少 PDF2TXT_FEEDBACK_EMAIL / PDF2TXT_FEEDBACK_AUTH）"
    to = (os.environ.get("PDF2TXT_FEEDBACK_TO") or "").strip() or FEEDBACK_DESTINATION
    body = build_body(user_text, crash=crash, include_errors=include_errors, reply_to=reply_to)
    subject = subject or ("PDFtoTXT 反馈（v%s）" % (_APP_VERSION or "未知"))
    try:
        _send_once(email, auth, body, subject, to=to, reply_to=reply_to)
        return True, ""
    except Exception as e:  # noqa: BLE001 - 反馈失败要给用户明确原因
        return False, "%s: %s" % (type(e).__name__, e)


def send_feedback_bg(user_text, version=None, crash=None, include_errors=True, subject=None):
    """后台线程发送（用于崩溃自动上报，不阻塞界面）。"""
    def worker():
        try:
            send_feedback(user_text, version=version, crash=crash,
                         include_errors=include_errors, subject=subject)
        except Exception:
            pass
    threading.Thread(target=worker, daemon=True).start()


def install_error_capture(version=""):
    """装好全局错误捕获：Tk 回调异常 + 其它未捕获异常，都会记录并询问是否发邮件。"""
    set_version(version)

    def _first_lines(tb, n=8):
        lines = tb.strip().splitlines()
        return "\n".join(lines[-n:]) if lines else tb

    def _tk_err(self, exc, val, tb):
        tb_text = "".join(traceback.format_exception(exc, val, tb))
        record_error(tb_text)
        try:
            from tkinter import messagebox
            ok = messagebox.askyesno(
                "程序出错了",
                "运行时出现一个错误：\n%s\n\n要把这个错误发邮件给作者帮忙修吗？\n"
                "（不会自动发送，要你亲自点发送；可在弹窗里留邮箱让作者回复）" % _first_lines(tb_text))
            if ok:
                if _dialog_opener is not None:
                    try:
                        _dialog_opener(tb_text)
                    except Exception:
                        send_feedback_bg("", crash=tb_text)
                else:
                    send_feedback_bg("", crash=tb_text)
        except Exception:
            pass

    try:
        import tkinter as tk
        tk.Tk.report_callback_exception = _tk_err
    except Exception:
        pass

    def _hook(exc_type, exc_value, exc_tb):
        tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        record_error(tb_text)
        try:
            import tkinter as tk
            from tkinter import messagebox
            if getattr(tk, "_default_root", None) is not None:
                ok = messagebox.askyesno(
                    "程序出错了",
                    "运行时出现一个错误，要把这个错误发邮件给作者帮忙修吗？\n"
                    "（不会自动发送，要你亲自点发送；可在弹窗里留邮箱让作者回复）")
                if ok:
                    if _dialog_opener is not None:
                        try:
                            _dialog_opener(tb_text)
                        except Exception:
                            send_feedback_bg("", crash=tb_text)
                    else:
                        send_feedback_bg("", crash=tb_text)
        except Exception:
            pass

    sys.excepthook = _hook
