#!/usr/bin/env python3
"""pigai CLI — 批改网命令行工具（登录 / 作业 / 提交 / 检测）

设计目标：不打开浏览器完成登录（账号密码或微信扫码）、查看作业、提交作文。
接口来自站点 JS 逆向，详见 README.md。
"""
from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import random
import re
import string
import sys
import time
import urllib.parse

# -I 隔离模式下脚本目录不进 sys.path，显式补上以导入同目录模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import requests

try:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import padding
except ImportError:  # pragma: no cover
    serialization = None
    padding = None

BASE = os.environ.get("PIGAI_BASE", "https://www.pigai.org")
CONFIG_DIR = os.environ.get(
    "PIGAI_CONFIG_DIR", os.path.expanduser("~/.config/pigai-cli")
)
COOKIE_FILE = os.path.join(CONFIG_DIR, "cookies.json")
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
# 登录页 2020.js 里的公钥（JSEncrypt / PKCS#1 v1.5）
RSA_PUB = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCYlII16dSwQErDgjIl8BzU4NEL2IzvyWiL"
    "Nxie3mkpw6eseF/iUVb3bisAFH+lzgnrv/mBOKUMkbqtW2+8en/6r0hj6ctvGT+UOtg4P5LF/jxk"
    "bE+cA2fVJK2RaBzeEEbrKOvauVnGkEOvPVl1/NK4NgeN6aSPIK9ECfXcjlEOHwIDAQAB"
)
WX_APPID = "wxbf58f347fef4fe8a"
WX_REDIRECT = BASE + "/d3/weixin/login.php"
WX_STATE = urllib.parse.urlparse(BASE).netloc or "www.pigai.org"


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def ensure_dir() -> None:
    os.makedirs(CONFIG_DIR, mode=0o700, exist_ok=True)


def load_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path: str, data) -> None:
    ensure_dir()
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def die(msg: str, code: int = 1):
    print("错误: " + msg, file=sys.stderr)
    raise SystemExit(code)


def read_text(path: str) -> str:
    """读取 UTF-8 文本；文件缺失或不可读时报错退出，不抛裸异常。"""
    p = os.path.expanduser(path)
    try:
        with open(p, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        die("文件不存在: " + p)
    except IsADirectoryError:
        die("目标不是文件: " + p)
    except UnicodeDecodeError:
        die("文件不是 UTF-8 文本: " + p)
    except OSError as e:
        die(f"读取失败 {p}: {e}")
    raise AssertionError("unreachable")


def rsa_encrypt(plain: str) -> str:
    if serialization is None:
        die("缺少 cryptography，请先 pip install cryptography")
    pem = "-----BEGIN PUBLIC KEY-----\n" + RSA_PUB + "\n-----END PUBLIC KEY-----\n"
    key = serialization.load_pem_public_key(pem.encode())
    cipher = key.encrypt(plain.encode("utf-8"), padding.PKCS1v15())
    return base64.b64encode(cipher).decode()


def new_session(with_cookies: bool = True) -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": BASE + "/",
    })
    if with_cookies:
        jar = load_json(COOKIE_FILE, {})
        if jar:
            s.cookies.update(jar)
    return s


def save_session(s: requests.Session) -> None:
    data = requests.utils.dict_from_cookiejar(s.cookies)
    save_json(COOKIE_FILE, data)
    os.chmod(COOKIE_FILE, 0o600)


def api_get(s: requests.Session, action: str, **params):
    p = {"c": "api", "a": action}
    p.update(params)
    r = s.get(BASE + "/index.php", params=p, timeout=30, allow_redirects=False)
    try:
        return r.json()
    except ValueError:
        return {"_status": r.status_code, "_text": r.text[:300]}


def is_logged_in(s: requests.Session) -> bool:
    # 站点登录后一定会写 _JUKU_USER；c=api&a=userinfo 需要额外参数，不能用来判断
    if s.cookies.get("_JUKU_USER"):
        return True
    r = s.get(BASE + "/index.php?c=write", timeout=30)
    return "请先登录" not in r.text and "使用此功能，请先登录" not in r.text and len(r.content) > 3000


def user_info(s: requests.Session) -> dict:
    """优先用 _JUKU_USER cookie，其次 c=api&a=userinfo。"""
    raw = s.cookies.get("_JUKU_USER")
    if raw:
        try:
            d = json.loads(urllib.parse.unquote(raw))
            d.pop("k", None)
            return d
        except ValueError:
            pass
    return api_get(s, "userinfo")


# --------------------------------------------------------------------------- #
# 登录
# --------------------------------------------------------------------------- #
def cmd_login(args) -> int:
    username = args.username or input("账号（手机号/邮箱/用户名）: ").strip()
    password = args.password or getpass.getpass("密码: ")
    s = new_session(with_cookies=False)

    r = s.get(BASE + "/", timeout=30)
    if r.status_code != 200:
        die(f"首页不可达: HTTP {r.status_code}")

    r = s.post(
        BASE + "/index.php?a=login",
        data={
            "username": username,
            "password": "",
            "password_encrypt": rsa_encrypt(password),
            "remember": "1" if args.remember else "0",
            "checkhash": "",
        },
        headers={"Referer": BASE + "/", "Origin": BASE},
        timeout=30,
        allow_redirects=False,
    )
    loc = r.headers.get("Location", "")
    if "psw_error" in loc:
        die("账号或密码错误")
    if "correct" in r.text or "请在正确的入口登录" in r.text:
        die("入口校验失败：登录请求必须带 Referer: " + BASE + "/")

    # 跟随跳转并验证
    if loc:
        s.get(urllib.parse.urljoin(BASE + "/", loc), timeout=30)
    save_session(s)

    if is_logged_in(s):
        info = user_info(s)
        print("登录成功")
        print("  用户:", info.get("u2") or info.get("nickName") or info.get("u") or username)
        print("  uid :", info.get("i") or info.get("userId") or "?")
        return 0
    die("登录响应异常，未能建立会话")


def render_terminal_qr(png_bytes: bytes) -> None:
    """用 Unicode 半块字符在终端打印二维码；失败则静默跳过。"""
    try:
        import io

        from PIL import Image

        img = Image.open(io.BytesIO(png_bytes)).convert("L")
        # 静区裁剪后放大取样
        w, h = img.size
        img = img.resize((w // 4, h // 4))
        w, h = img.size
        px = img.load()
        for y in range(0, h - 1, 2):
            line = []
            for x in range(w):
                top = px[x, y] < 128
                bot = px[x, y + 1] < 128
                line.append("█" if top and bot else "▀" if top else "▄" if bot else " ")
            print("".join(line))
    except Exception:
        pass


def follow_js_redirect(s: requests.Session, r, max_hops: int = 4):
    """login.php 第一跳是 <script>top.location.href='...'</script>，requests 不会执行。"""
    for _ in range(max_hops):
        m = re.search(r"location\.href\s*=\s*['\"]([^'\"]+)", r.text or "")
        if not m:
            break
        url = urllib.parse.urljoin(BASE + "/", m.group(1))
        r = s.get(url, timeout=30)
    return r


def cmd_wxlogin(args) -> int:
    wx = requests.Session()
    wx.headers["User-Agent"] = UA
    url = (
        "https://open.weixin.qq.com/connect/qrconnect"
        f"?appid={WX_APPID}&scope=snsapi_login"
        f"&redirect_uri={urllib.parse.quote(WX_REDIRECT, safe='')}"
        f"&state={urllib.parse.quote(WX_STATE, safe='')}"
        "&login_type=jssdk&self_redirect=true&style=&href="
    )
    r = wx.get(url, timeout=30)
    m = re.search(r"/connect/qrcode/([A-Za-z0-9_-]{10,})", r.text)
    if not m:
        die("未能从微信页面拿到二维码 uuid")
    uuid = m.group(1)

    q = wx.get("https://open.weixin.qq.com/connect/qrcode/" + uuid, timeout=30)
    png = q.content
    out = args.out or os.path.join(CONFIG_DIR, "wx_qr." + ("png" if png[:4] == b"\x89PNG" else "jpg"))
    ensure_dir()
    with open(out, "wb") as f:
        f.write(png)
    print(f"二维码已保存: {out}")
    if not args.no_terminal_qr:
        render_terminal_qr(png)

    print("请用微信扫码并在手机上确认……", flush=True)
    deadline = time.time() + args.timeout
    code = None
    while time.time() < deadline:
        try:
            pr = wx.get(
                "https://long.open.weixin.qq.com/connect/l/qrconnect",
                params={"uuid": uuid, "_": int(time.time() * 1000)},
                timeout=40,
            )
        except requests.RequestException as e:
            print("轮询出错，重试:", e, file=sys.stderr)
            time.sleep(2)
            continue
        c = re.search(r"wx_code='([^']*)'", pr.text)
        if c and c.group(1):
            code = c.group(1)
            break
        e = re.search(r"wx_errcode=(\d+)", pr.text)
        if e and e.group(1) == "404":
            print("已扫码，请在手机上确认……", flush=True)

    if not code:
        die("二维码超时或未确认，请重试")

    s = new_session(with_cookies=False)
    r = s.get(WX_REDIRECT, params={"code": code, "state": WX_STATE}, timeout=30)
    r = follow_js_redirect(s, r)
    # 兜底：某些情况下第一跳不带 state 的 code-only 地址才是真正处理的那次
    if "错误" in (r.text or "") or "_JUKU_USER" not in s.cookies:
        r2 = s.get(WX_REDIRECT, params={"code": code}, timeout=30)
        if r2.text != (r.text or ""):
            r = follow_js_redirect(s, r2)
    save_session(s)
    if not is_logged_in(s):
        die("微信授权成功，但批改网会话建立失败（code 可能已被使用，请重新扫码）")
    info = user_info(s)
    print("登录成功")
    print("  用户:", info.get("u2") or info.get("nickName") or info.get("u") or "?")
    print("  uid :", info.get("i") or info.get("userId") or "?")
    return 0


def cmd_logout(args) -> int:
    s = new_session()
    try:
        s.get(BASE + "/index.php?a=logout", timeout=30)
    except requests.RequestException:
        pass
    try:
        os.remove(COOKIE_FILE)
    except OSError:
        pass
    print("已退出并清除本地会话")
    return 0


def cmd_whoami(args) -> int:
    s = new_session()
    if not is_logged_in(s):
        die("未登录。先运行: pigai login  或  pigai wxlogin")
    info = user_info(s)
    for k, label in (
        ("u2", "昵称"), ("u", "账号"), ("i", "uid"), ("s", "学校"),
        ("cl", "班级"), ("ts", "身份"), ("iv", "VIP"), ("no", "学号"),
    ):
        if info.get(k):
            print(f"{label}: {info[k]}")
    return 0


# --------------------------------------------------------------------------- #
# 作业 / 作文
# --------------------------------------------------------------------------- #
def fetch_write_page(s: requests.Session) -> str:
    r = s.get(BASE + "/index.php?c=write", timeout=30)
    if "请先登录" in r.text or "使用此功能，请先登录" in r.text:
        die("未登录或会话过期。先运行: pigai login  或  pigai wxlogin")
    return r.text


def cmd_list(args) -> int:
    from bs4 import BeautifulSoup

    s = new_session()
    html = fetch_write_page(s)
    if args.dump:
        with open(args.dump, "w", encoding="utf-8") as f:
            f.write(html)
        print("HTML 已保存:", args.dump)

    soup = BeautifulSoup(html, "lxml")
    seen = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        m = re.search(r"[?&]rid=(\d+)", href)
        if not m:
            continue
        rid = m.group(1)
        text = " ".join(a.get_text(" ", strip=True).split())
        if rid not in seen or (text and len(text) > len(seen[rid])):
            seen[rid] = text
    if not seen:
        print("未解析到作业列表。可加 --dump page.html 查看页面结构。")
        return 0
    for rid, text in seen.items():
        print(f"{rid}\t{text}")
    return 0


def fetch_assignment(s: requests.Session, rid: str) -> tuple[str, dict]:
    """返回 (html, 元信息)。"""
    from bs4 import BeautifulSoup

    url = BASE + "/index.php?c=write&a=writeFrom&rid=" + urllib.parse.quote(rid)
    r = s.get(url, timeout=30)
    if "使用此功能，请先登录" in r.text:
        die("未登录或会话过期")
    soup = BeautifulSoup(r.text, "lxml")

    def text_of(*ids):
        for i in ids:
            el = soup.find(id=i)
            if el:
                t = " ".join(el.get_text(" ", strip=True).split())
                if t:
                    return t
        return ""

    eid_input = soup.find("input", {"name": "eid"})
    title_input = soup.find(id="title")
    html_vars = {
        "eid": (re.search(r"_eid\s*=\s*'([^']*)'", r.text) or [None, ""])[1],
        "from_code": (re.search(r'_fromCode\s*=\s*"([^"]*)"', r.text) or [None, ""])[1],
    }
    meta = {
        "title": text_of("timu", "utTitle"),
        "request": text_of("request_y", "request", "timu_info"),
        "eid": (eid_input.get("value", "") if eid_input else "") or html_vars["eid"],
        "from_code": html_vars["from_code"],
        "title_value": title_input.get("value", "") if title_input else "",
        "classes": [
            (o.get("value", ""), o.get_text(strip=True))
            for o in soup.select("select#stu_class option")
        ],
    }
    return r.text, meta


def cmd_show(args) -> int:
    s = new_session()
    html, meta = fetch_assignment(s, args.rid)
    if args.dump:
        with open(args.dump, "w", encoding="utf-8") as f:
            f.write(html)
        print("HTML 已保存:", args.dump)
    if not meta["title"] and not meta["request"] and not meta["eid"]:
        die(f"作文号 {args.rid} 不存在或无权访问")
    print("作文号:", args.rid)
    print("标题:", meta["title"] or "?")
    if meta["request"]:
        print("要求:", meta["request"])
    if meta["eid"]:
        print("eid:", meta["eid"])
    if meta["classes"]:
        print("班级选项:", ", ".join(f"{v}={t}" for v, t in meta["classes"]))
    return 0


def extract_score(html: str) -> tuple[str, str]:
    """返回 (数字分数, 等级标签)。短文/未出分时只有标签，如「不及格」。"""
    m = re.search(r'id="rescoreTxt"[^>]*>\s*([\d.]+)', html)
    if m:
        return m.group(1), ""
    m = re.search(r'id="stuScore"[^>]*>.*?<b[^>]*>\s*([^<]{1,8}?)\s*</b>', html, re.S)
    if m:
        return "", m.group(1)
    m = re.search(r'circles-integer[^>]*>\s*([\d.]+)', html)
    if m:
        return m.group(1), ""
    return "", ""


def analysis_ready(html: str) -> bool:
    _, label = extract_score(html)
    return bool(label) or "体检报告" in html or "篇章结构" in html


def cmd_submit(args) -> int:
    content = read_text(args.file).strip()
    if not content:
        die("作文内容为空")

    s = new_session()
    html, meta = fetch_assignment(s, args.rid)
    if not meta["eid"] and "自测" not in (meta["title"] or "") and args.rid != "10":
        print("提示: 页面没有预生成 eid，将按新作文提交", file=sys.stderr)

    eid = args.eid or meta["eid"]
    title = args.title or meta["title_value"] or meta["title"] or "未定义"
    # 页面标题形如 “题目： [3367636] 8 The Way to Success”，去掉前缀
    title = re.sub(r"^题目：\s*\[\d+\]\s*", "", title)
    title = title.strip() or "未定义"

    stu_class = ""
    if args.class_name:
        for value, text in meta["classes"]:
            if args.class_name in (value, text) or args.class_name in text:
                stu_class = value
                break
        if not stu_class:
            print("警告: 未匹配到班级，按未选择提交", file=sys.stderr)

    data = {
        "utContent": urllib.parse.quote(content, safe=""),
        "utTitle": urllib.parse.quote(title, safe=""),
        "bzold": "",
        "bz": "",
        "fileName": "",
        "filePath": "",
        "rid": args.rid,
        "eid": eid,
        "type": 0,
        "utype": "",
        "gao": 1,
        "uncheck": "",
        "tiku_id": 0,
        "engine": "",
        "fromCode": meta["from_code"],
        "autoDel": "",
    }
    if stu_class:
        data["stu_class"] = urllib.parse.quote(stu_class, safe="")

    print(f"提交中: rid={args.rid} eid={eid or '(新)'} 标题={title} 词数={len(content.split())}")
    r = s.post(BASE + "/index.php?c=ajax&a=postSave", data=data, timeout=60)
    resp = r.text.strip()
    if resp.startswith("eid="):
        eid = resp[4:].strip()
        print("已保存 eid =", eid)
    elif resp.startswith("msg"):
        die("站点拒绝: " + resp.replace("msg:", ""))
    else:
        die("提交返回异常: " + resp[:300])

    # 新的分析入口：processStartIcomet（页面 spssAnly2015 走的就是它）
    pr = s.post(BASE + "/index.php?c=ajax&a=processStartIcomet",
                data={"eid": eid}, timeout=60)
    print("分析已入队:", pr.text.strip()[:200])

    if not args.wait:
        print("结果页:", BASE + "/index.php?c=v2&a=view&eid=" + eid)
        return 0

    print("等待分析结果……", flush=True)
    deadline = time.time() + args.wait
    last = ""
    while time.time() < deadline:
        vr = s.get(BASE + "/index.php?c=v2&a=view&eid=" + eid, timeout=30)
        score, label = extract_score(vr.text)
        if score or label:
            print("分数:", score or ("等级: " + label))
            print("结果页:", BASE + "/index.php?c=v2&a=view&eid=" + eid)
            return 0
        snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", vr.text))[:120]
        if snippet != last:
            print("  分析中…", snippet)
            last = snippet
        time.sleep(3)
    print("等待超时，稍后用 `pigai result " + eid + "` 查看")
    return 0


def cmd_result(args) -> int:
    from bs4 import BeautifulSoup

    s = new_session()
    r = s.get(BASE + "/index.php?c=v2&a=view&eid=" + urllib.parse.quote(args.eid),
              timeout=30)
    score, label = extract_score(r.text)
    if score:
        print("分数:", score)
    elif label:
        print("等级:", label)
    else:
        soup = BeautifulSoup(r.text, "lxml")
        txt = " ".join(soup.get_text(" ", strip=True).split())
        print(txt[:500])
        if args.dump:
            with open(args.dump, "w", encoding="utf-8") as f:
                f.write(r.text)
            print("HTML 已保存:", args.dump)
        die("未取到分数，作文可能仍在分析或 eid 无效", code=2)
    if args.dump:
        with open(args.dump, "w", encoding="utf-8") as f:
            f.write(r.text)
        print("HTML 已保存:", args.dump)
    return 0


def cmd_checkgpt(args) -> int:
    """AI 检测 /gpt8000/chatgpt/check 的三种用法。

    - whole:    GET ?snt=<整篇>  → 单条综合判定
    - para:     POST JSON 数组（按换行切段）→ 逐段判定（/pl/checkGPT 页面口径）
    - sentence: POST JSON 数组（按句号切句）→ 逐句判定（checkGTP2 原口径）
    必须带 Origin，否则 openresty 403。
    """
    text = read_text(args.file).replace("\r", "").strip()
    if not text:
        die("内容为空")
    if not text.isascii():
        die("仅支持纯英文文本；请求体按 latin-1 编码，含非 ASCII 字符会被接口拒绝（400）")

    s = new_session()
    s.headers.update({"Origin": BASE, "X-Requested-With": "XMLHttpRequest",
                      "Content-Type": "application/json; charset=UTF-8"})

    def call_whole():
        r = s.get(BASE + "/gpt8000/chatgpt/check", params={"snt": text}, timeout=60)
        if r.status_code == 403:
            die("403：可能 IP 被风控")
        try:
            return [r.json()]
        except ValueError:
            die("返回非 JSON: " + r.text[:300])

    def call_batch(items):
        r = s.post(BASE + "/gpt8000/chatgpt/check",
                   data=json.dumps(items, ensure_ascii=False), timeout=60)
        if r.status_code == 403:
            die("403：可能 IP 被风控")
        try:
            data = r.json()
        except ValueError:
            die("返回非 JSON: " + r.text[:300])
        return [x[0] if isinstance(x, list) and x else x for x in data]

    if args.mode == "whole":
        items = ["(整篇)"]
        results = call_whole()
    elif args.mode == "para":
        items = [p.strip() for p in text.split("\n") if p.strip()]
        results = call_batch(items)
    else:
        items = [x.strip() for x in re.split(r"(?<=[.!?])\s+|\n", text) if x.strip()]
        results = call_batch(items)

    if args.json:
        print(json.dumps([{"i": i + 1, "text": t, **r}
                          for i, (t, r) in enumerate(zip(items, results))],
                         ensure_ascii=False, indent=2))
        return 0

    chatgpt_sum = 0.0
    for i, (t, r) in enumerate(zip(items, results), 1):
        label = r.get("label", "?")
        score = float(r.get("score", 0))
        ai_p = score if label == "ChatGPT" else 1 - score
        if label == "ChatGPT":
            chatgpt_sum += score
        if args.verbose:
            print(f"{i:>3}. [{label}] AI概率={ai_p * 100:.1f}%  {t[:60]}")
        elif label == "ChatGPT":
            print(f"{i:>3}. [ChatGPT] 置信度={score * 100:.1f}%  {t[:60]}")

    n = len(results)
    total = chatgpt_sum / n * 100 if n else 0
    print(f"\n行数: {n}  AI 总分(checkGTP2 口径, 0-100): {total:.1f}")
    if args.mode == "whole":
        label = results[0].get("label", "?")
        score = float(results[0].get("score", 0))
        ai_p = score if label == "ChatGPT" else 1 - score
        print(f"整篇判定: {label}  AI 概率: {ai_p * 100:.1f}%")
    return 0


def cmd_grade(args) -> int:
    """免登录批改：pStart 入队，轮询 pEnd 取报告（公开快速体验接口）。"""
    text = read_text(args.file).strip()
    if not text:
        die("作文内容为空")
    if len(text.split()) > 500 and not args.force:
        print("提示: 网页端快速体验建议 ≤500 词；服务端实测可接受更长，继续提交",
              file=sys.stderr)

    s = new_session(with_cookies=False)
    s.get(BASE + "/", timeout=30)
    key = "".join(random.choice(string.ascii_lowercase + "2345678") for _ in range(30))
    r = s.get(
        BASE + "/index.php",
        params={
            "c": "api", "a": "pStart", "key": key,
            "title": args.title,
            "comcontext": urllib.parse.quote(text, safe=""),
            "kpu": "",
        },
        timeout=30,
    )
    if "start" not in r.text:
        die("pStart 失败: " + r.text[:200])

    print(f"已提交批改（key={key}），等待分析……", flush=True)
    report = None
    deadline = time.time() + args.timeout
    while time.time() < deadline:
        pr = s.get(BASE + "/index.php",
                   params={"c": "api", "a": "pEnd", "key": key}, timeout=40)
        body = pr.text.strip()
        m = re.match(r"^\((.*)\)$", body, re.S)
        payload = m.group(1) if m else body
        try:
            data = json.loads(payload)
        except ValueError:
            data = {}
        if data.get("score") is not None:
            report = data
            break
        time.sleep(2)

    if not report:
        die("等待超时，未拿到分析结果")
    print("分数:", report.get("score"))
    info = report.get("info") or {}
    if isinstance(info, str):
        try:
            info = json.loads(info)
        except ValueError:
            info = {}
    cate = info.get("cate_score") if isinstance(info, dict) else None
    if cate:
        names = {"1": "词汇", "2": "语法", "3": "内容", "4": "结构"}
        print("分项:", ", ".join(f"{names.get(k, k)}={v}" for k, v in cate.items()))
    py = info.get("pingyu") if isinstance(info, dict) else None
    if py:
        print("评语:", py)
    if args.sentences_out:
        with open(args.sentences_out, "w", encoding="utf-8") as f:
            f.write(report.get("sentences", ""))
        print("按句点评已保存:", args.sentences_out)
    return 0


def cmd_debug(args) -> int:
    """保存原始响应，便于排查。"""
    s = new_session()
    raw = args.url.strip()
    if re.match(r"^https?://", raw, re.I):
        url = raw
    elif raw.startswith("/"):
        url = BASE.rstrip("/") + raw
    else:
        url = urllib.parse.urljoin(BASE.rstrip("/") + "/", raw)
    try:
        r = s.get(url, timeout=30)
    except requests.RequestException as e:
        die(f"请求失败 {url}: {e.__class__.__name__}: {str(e)[:200]}")
    print("HTTP", r.status_code, r.url, len(r.content))
    if r.history:
        print("重定向:", " → ".join([h.url for h in r.history] + [r.url]))
    with open(args.out, "wb") as f:
        f.write(r.content)
    print("已保存:", args.out)
    if r.status_code >= 400:
        die(f"目标返回 HTTP {r.status_code}，响应已保存供排查")
    return 0


# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pigai", description="批改网命令行工具")
    sub = p.add_subparsers(dest="cmd", required=True)

    lp = sub.add_parser("login", help="账号密码登录")
    lp.add_argument("-u", "--username")
    lp.add_argument("-p", "--password", help="不传则交互输入")
    lp.add_argument("--remember", action="store_true", default=True)
    lp.set_defaults(func=cmd_login)

    wp = sub.add_parser("wxlogin", help="微信扫码登录")
    wp.add_argument("--out", help="二维码保存路径")
    wp.add_argument("--timeout", type=int, default=300)
    wp.add_argument("--no-terminal-qr", action="store_true")
    wp.set_defaults(func=cmd_wxlogin)

    sub.add_parser("logout", help="退出登录").set_defaults(func=cmd_logout)
    sub.add_parser("whoami", help="查看登录用户").set_defaults(func=cmd_whoami)

    ls = sub.add_parser("list", help="列出我的作业")
    ls.add_argument("--dump", help="保存原始 HTML")
    ls.set_defaults(func=cmd_list)

    sh = sub.add_parser("show", help="查看某个作文号的要求")
    sh.add_argument("rid")
    sh.add_argument("--dump")
    sh.set_defaults(func=cmd_show)

    sb = sub.add_parser("submit", help="提交作文")
    sb.add_argument("rid")
    sb.add_argument("-f", "--file", required=True)
    sb.add_argument("-t", "--title")
    sb.add_argument("--eid", help="续写已有草稿的 eid")
    sb.add_argument("--class", dest="class_name")
    sb.add_argument("--wait", type=int, default=120, help="等待分析秒数，0=不等待")
    sb.set_defaults(func=cmd_submit)

    rs = sub.add_parser("result", help="查看作文结果分数")
    rs.add_argument("eid")
    rs.add_argument("--dump")
    rs.set_defaults(func=cmd_result)

    cg = sub.add_parser("checkgpt", help="AI 检测（/gpt8000/chatgpt/check，免登录）")
    cg.add_argument("file")
    cg.add_argument("-m", "--mode", choices=["sentence", "para", "whole"],
                    default="sentence", help="sentence=逐句(默认) para=按段 whole=整篇综合")
    cg.add_argument("-v", "--verbose", action="store_true")
    cg.add_argument("--json", action="store_true")
    cg.set_defaults(func=cmd_checkgpt)

    gr = sub.add_parser("grade", help="免登录批改作文（公开快速体验接口）")
    gr.add_argument("-f", "--file", required=True)
    gr.add_argument("-t", "--title", default="Test")
    gr.add_argument("--timeout", type=int, default=120)
    gr.add_argument("--force", action="store_true", help="超过500词仍提交")
    gr.add_argument("--sentences-out", help="按句点评 HTML 保存路径")
    gr.set_defaults(func=cmd_grade)

    db = sub.add_parser("debug", help="抓取任意页面到文件")
    db.add_argument("url")
    db.add_argument("-o", "--out", default="page.html")
    db.set_defaults(func=cmd_debug)

    # 渗透测试扩展（目标由 PIGAI_BASE 指定）
    try:
        import pentest
        pentest.register(sub, sys.modules[__name__])
    except ImportError as e:  # pragma: no cover
        print("警告: pen 子命令加载失败:", e, file=sys.stderr)
    return p


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
