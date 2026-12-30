#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Altare 每日 Bolts 自动签到

目标页面: https://console.altare.gg/billing/rewards/daily
依赖: Python 3.9+ 和 playwright（见 requirements.txt）

用法见: python altare_checkin.py --help
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
PROFILE_ROOT = BASE_DIR / "profiles"
LOG_PATH = BASE_DIR / "logs" / "altare_checkin.log"
SHOT_DIR = BASE_DIR / "screenshots"

DEFAULT_BASE_URL = "https://console.altare.gg"
DAILY_PATH = "/billing/rewards/daily"
DEFAULT_NOTIFY_URL = "https://notify.waylon.eu.cc/send"

# 页面上的英文文案（已对照 console.altare.gg 当前前端）
CLAIM_TEXT = "Claim daily reward"
CLAIMED_TEXT = "Claimed today"
OWNER_ONLY_TEXT = "Owner can claim"

MAX_CLAIM_RETRIES = 4  # 首次点击之外，最多再重试 4 次
BACKOFF_SECONDS = [3, 6, 12, 24]


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg: str) -> None:
    line = f"[{now_str()}] {msg}"
    print(line, flush=True)
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def restrict_permissions(path: Path) -> None:
    """尽量把含密码的文件权限收紧为仅当前用户可读写。Windows 上 chmod 作用有限，忽略失败。"""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def account_slug(email: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9._-]+", "_", email.strip().lower()).strip("._-") or "account"
    digest = hashlib.sha1(email.strip().lower().encode("utf-8")).hexdigest()[:8]
    return f"{base[:40]}-{digest}"


def mask_email(email: str) -> str:
    email = email.strip()
    if "@" not in email:
        return email[:2] + "***" if len(email) > 2 else "***"
    name, domain = email.split("@", 1)
    shown = name[:2] if len(name) >= 2 else name[:1]
    return f"{shown}***@{domain}"


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

def example_config() -> dict:
    return {
        "notify_url": DEFAULT_NOTIFY_URL,
        "notify_key": "",
        "notify_already_claimed": True,
        "accounts": [
            {
                "name": "主账号",
                "email": "you@example.com",
                "password": "your-password",
            }
        ],
    }


def save_config(cfg: dict, path: Path = CONFIG_PATH) -> None:
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    restrict_permissions(path)


def prompt_accounts() -> list:
    accounts = []
    while True:
        idx = len(accounts) + 1
        print(f"\n--- 第 {idx} 个 Altare 账号 ---")
        email = input("Altare 邮箱或用户名: ").strip()
        while not email:
            email = input("不能为空，请重新输入邮箱或用户名: ").strip()
        password = getpass.getpass("Altare 密码（输入时不显示）: ")
        while len(password) < 8:
            print("Altare 要求密码至少 8 位。")
            password = getpass.getpass("请重新输入密码（输入时不显示）: ")
        name = input("给这个账号起个备注名（可直接回车跳过）: ").strip() or f"账号{idx}"
        accounts.append({"name": name, "email": email, "password": password})
        more = input("还要添加另一个账号吗？(y/N): ").strip().lower()
        if more not in ("y", "yes", "是"):
            break
    return accounts


def interactive_setup(existing: dict | None = None) -> dict:
    print("=" * 56)
    print("Altare 每日签到 - 首次配置")
    print("账号密码只保存在本机 config.json，不会上传。")
    print("=" * 56)
    cfg = existing or example_config()
    cfg["accounts"] = prompt_accounts()
    print("\n可选：签到结果推送到微信（推送加）。")
    print(f"通知地址默认是 {DEFAULT_NOTIFY_URL}")
    key = getpass.getpass("notify.waylon.eu.cc 的访问口令（不用通知就直接回车）: ").strip()
    cfg["notify_url"] = (cfg.get("notify_url") or DEFAULT_NOTIFY_URL).strip() or DEFAULT_NOTIFY_URL
    cfg["notify_key"] = key
    cfg.setdefault("notify_already_claimed", True)
    save_config(cfg)
    print(f"\n已保存配置: {CONFIG_PATH}")
    return cfg


def load_config(allow_prompt: bool = True) -> dict:
    if not CONFIG_PATH.exists():
        if allow_prompt and sys.stdin.isatty():
            return interactive_setup()
        raise SystemExit(
            f"找不到配置文件 {CONFIG_PATH}。\n"
            "请先在能输入的窗口里运行一次本脚本，按提示填写账号密码；\n"
            "或者把 config.example.json 复制为 config.json 后自行填写。"
        )
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise SystemExit(f"config.json 不是合法 JSON: {e}")
    if not isinstance(cfg, dict):
        raise SystemExit("config.json 顶层必须是对象。")

    # 兼容只写了单个账号的旧格式
    if "accounts" not in cfg and cfg.get("email"):
        cfg["accounts"] = [{
            "name": cfg.get("name") or "账号1",
            "email": cfg.get("email"),
            "password": cfg.get("password") or "",
        }]

    accounts = cfg.get("accounts")
    if not isinstance(accounts, list) or not accounts:
        raise SystemExit("config.json 里没有 accounts 列表，请至少填写一个账号。")

    cleaned = []
    for i, acc in enumerate(accounts, 1):
        if not isinstance(acc, dict):
            raise SystemExit(f"accounts 第 {i} 项格式不对。")
        email = str(acc.get("email") or "").strip()
        password = str(acc.get("password") or "")
        if not email or email == "you@example.com":
            raise SystemExit(f"accounts 第 {i} 项还没有填写真实邮箱。")
        if not password or password == "your-password":
            raise SystemExit(f"accounts 第 {i} 项还没有填写密码。")
        cleaned.append({
            "name": str(acc.get("name") or f"账号{i}").strip(),
            "email": email,
            "password": password,
        })
    cfg["accounts"] = cleaned
    cfg["notify_url"] = str(cfg.get("notify_url") or DEFAULT_NOTIFY_URL).strip() or DEFAULT_NOTIFY_URL
    cfg["notify_key"] = str(cfg.get("notify_key") or "").strip()
    if cfg["notify_key"] in ("你的访问口令", "YOUR_KEY"):
        cfg["notify_key"] = ""
    cfg["notify_already_claimed"] = bool(cfg.get("notify_already_claimed", True))
    return cfg


# ---------------------------------------------------------------------------
# 微信通知
# ---------------------------------------------------------------------------

def send_notify(cfg: dict, title: str, content: str) -> None:
    key = cfg.get("notify_key") or ""
    if not key:
        return
    url = cfg.get("notify_url") or DEFAULT_NOTIFY_URL
    payload = json.dumps(
        {"title": title, "content": content, "template": "txt"},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Webhook-Key": key,
            "User-Agent": "altare-checkin/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            body = resp.read().decode("utf-8", "replace")
            log(f"微信通知已发送（HTTP {resp.status}）: {body[:180]}")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:180]
        log(f"微信通知失败 HTTP {e.code}: {detail}")
    except Exception as e:
        log(f"微信通知失败: {e}")


# ---------------------------------------------------------------------------
# 浏览器操作
# ---------------------------------------------------------------------------

class CheckinError(Exception):
    pass


def page_text(page) -> str:
    try:
        return page.inner_text("body", timeout=5000)
    except Exception:
        return ""


def is_login_url(url: str) -> bool:
    path = url.split("?", 1)[0].lower()
    return "/login" in path or path.rstrip("/").endswith("/auth")


def challenge_visible(page) -> bool:
    text = page_text(page)
    markers = (
        "Two-factor authentication",
        "Check your email",
        "We sent a 6-digit code",
        "Enter the 6-digit code",
        "signing in from a new location",
        "recovery codes",
    )
    return any(m.lower() in text.lower() for m in markers)


def captcha_visible(page) -> bool:
    try:
        if page.locator("cap-widget").count() > 0:
            return True
        if page.locator("iframe[src*='challenges.cloudflare.com'], iframe[src*='turnstile']").count() > 0:
            return True
    except Exception:
        return False
    text = page_text(page).lower()
    return "verify you are human" in text or "checking your browser" in text


def wait_for_manual(page, headed: bool, reason: str, timeout_s: int = 180) -> None:
    if not headed:
        raise CheckinError(
            reason + " 当前是无界面模式，无法手动完成。请先运行: python altare_checkin.py --headed"
        )
    log(reason + f" 请在打开的浏览器窗口里完成，最多等待 {timeout_s} 秒。")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not is_login_url(page.url) and not challenge_visible(page):
            # 离开登录页，或验证码消失且已不在登录流程
            if "console.altare.gg" in page.url or "/billing" in page.url or not is_login_url(page.url):
                if not challenge_visible(page) and not is_login_url(page.url):
                    log("检测到已离开登录/验证页面。")
                    return
        page.wait_for_timeout(1000)
    raise CheckinError(reason + " 等待超时，登录没有完成。")


def login_if_needed(page, account: dict, headed: bool, base_url: str) -> None:
    page.wait_for_timeout(1500)
    # SPA 可能稍后再跳转
    for _ in range(20):
        if is_login_url(page.url) or page.locator("#identifier").count() > 0:
            break
        if page.get_by_role("button", name=re.compile(r"Claim daily reward|Claimed today|Owner can claim")).count() > 0:
            return
        if "Daily" in page_text(page) or "Rewards" in page_text(page):
            if not is_login_url(page.url):
                return
        page.wait_for_timeout(500)

    if not (is_login_url(page.url) or page.locator("#identifier").count() > 0):
        return

    log(f"需要登录: {mask_email(account['email'])}")
    ident = page.locator("#identifier")
    pwd = page.locator("#password")
    try:
        ident.wait_for(state="visible", timeout=20000)
        pwd.wait_for(state="visible", timeout=20000)
    except Exception:
        if captcha_visible(page) or challenge_visible(page):
            wait_for_manual(page, headed, "登录页出现了验证或二次确认。")
            return
        raise CheckinError("登录页没有出现邮箱和密码输入框。")

    ident.fill(account["email"])
    pwd.fill(account["password"])

    login_btn = page.locator("button[type=submit]").filter(has_text=re.compile(r"Log in|Sign in|登录"))
    if login_btn.count() == 0:
        login_btn = page.locator("button[type=submit]")

    if captcha_visible(page):
        # Cap 验证目前默认关闭；若以后开启，有界面时留给用户，无界面则等待一小段自动完成
        if headed:
            log("登录页出现验证组件。如按钮不可点，请在窗口中完成验证。")
        else:
            log("登录页出现验证组件，等待其自动完成…")
            page.wait_for_timeout(8000)

    try:
        if login_btn.first.is_disabled():
            if headed:
                wait_for_manual(page, headed, "登录按钮暂时不可点，可能需要先完成验证。")
                return
            page.wait_for_timeout(5000)
        login_btn.first.click(timeout=10000)
    except CheckinError:
        raise
    except Exception as e:
        raise CheckinError(f"点击登录按钮失败: {e}")

    # 等待离开登录页，或出现验证/错误
    deadline = time.time() + 45
    while time.time() < deadline:
        if challenge_visible(page):
            wait_for_manual(
                page,
                headed,
                "Altare 要求邮箱验证码或两步验证。",
            )
            break
        if not is_login_url(page.url) and page.locator("#identifier").count() == 0:
            log("登录成功，会话已保存在本地浏览器配置中。")
            break
        text = page_text(page)
        if "Invalid credentials" in text or "Login failed" in text or "Sign-in failed" in text:
            raise CheckinError("登录失败：邮箱或密码不正确，或登录被拒绝。")
        page.wait_for_timeout(500)
    else:
        if is_login_url(page.url):
            raise CheckinError("登录后仍停留在登录页，请用 --headed 查看页面提示。")

    # 登录后回到每日奖励页
    if DAILY_PATH not in page.url:
        page.goto(base_url.rstrip("/") + DAILY_PATH, wait_until="domcontentloaded", timeout=60000)


def claim_button(page):
    return page.get_by_role("button", name=re.compile(r"Claim daily reward|Claimed today|Owner can claim|领取"))


def wait_daily_ready(page, timeout_s: int = 40) -> str:
    deadline = time.time() + timeout_s
    last = ""
    while time.time() < deadline:
        if is_login_url(page.url):
            return "login"
        btn = claim_button(page)
        try:
            if btn.count() > 0 and btn.first.is_visible():
                label = (btn.first.inner_text() or "").strip()
                return label
        except Exception:
            pass
        text = page_text(page)
        last = text
        if "TRAFFIC_BUSY" in text or "heavy traffic" in text.lower() or "receiving heavy traffic" in text.lower():
            return "busy"
        if "Select a team to access rewards" in text:
            raise CheckinError("当前账号还没有选择团队，无法打开每日奖励。")
        page.wait_for_timeout(500)
    snippet = re.sub(r"\s+", " ", last)[:240]
    raise CheckinError(f"等待每日奖励页面超时。页面内容: {snippet}")


def extract_details(page, extra: str = "") -> dict:
    text = page_text(page)
    blob = extra + "\n" + text
    details = {"reward": "", "streak": "", "balance": ""}

    m = re.search(r"([\d,.]+)\s*bolts earned", blob, re.I)
    if not m:
        m = re.search(r"([\d,.]+)\s*bolts added", blob, re.I)
    if m:
        details["reward"] = m.group(1)

    m = re.search(r"Current streak\s*([\d,]+)\s*days?", blob, re.I)
    if not m:
        m = re.search(r"([\d,]+)\s*-\s*day streak", blob, re.I)
    if m:
        details["streak"] = m.group(1)

    # 余额不一定显示在每日奖励页；能找到再记录
    m = re.search(r"(?:balance|余额)[^\d]{0,12}([\d,.]+)", blob, re.I)
    if m:
        details["balance"] = m.group(1)
    return details


def format_details(details: dict) -> str:
    parts = []
    if details.get("reward"):
        parts.append(f"本次领取 {details['reward']} Bolts")
    if details.get("streak"):
        parts.append(f"连续签到 {details['streak']} 天")
    if details.get("balance"):
        parts.append(f"余额 {details['balance']} Bolts")
    return "，".join(parts)


def looks_busy(status: int | None, body: str) -> bool:
    if status == 429:
        return True
    low = (body or "").lower()
    return "traffic_busy" in low or "heavy traffic" in low or "rate limit" in low


def claim_daily(page) -> tuple[str, dict]:
    """返回 (状态, 详情)。状态: claimed / already / error 由调用方处理异常。"""
    label = wait_daily_ready(page)
    busy_rounds = 0
    while label in ("busy", "login") and busy_rounds < MAX_CLAIM_RETRIES:
        if label == "login":
            raise CheckinError("打开每日奖励页时又回到了登录页，登录状态可能已失效。")
        wait = BACKOFF_SECONDS[min(busy_rounds, len(BACKOFF_SECONDS) - 1)]
        log(f"页面提示流量繁忙，{wait} 秒后重试（{busy_rounds + 1}/{MAX_CLAIM_RETRIES}）")
        page.wait_for_timeout(wait * 1000)
        page.reload(wait_until="domcontentloaded", timeout=60000)
        label = wait_daily_ready(page)
        busy_rounds += 1

    if label == "busy":
        raise CheckinError("Altare 持续返回繁忙（429 / TRAFFIC_BUSY），本次未能签到。")

    if CLAIMED_TEXT.lower() in label.lower():
        details = extract_details(page)
        return "already", details

    if OWNER_ONLY_TEXT.lower() in label.lower():
        raise CheckinError("当前团队不是该账号拥有的团队，只有团队所有者可以领取每日奖励。请在网页上切换到自己拥有的团队后再试。")

    if CLAIM_TEXT.lower() not in label.lower() and "claim" not in label.lower():
        raise CheckinError(f"没有找到可点击的签到按钮，当前按钮文字: {label or '空'}")

    btn = claim_button(page).first
    if btn.is_disabled():
        # 按钮存在但不可点，且不是 Claimed today
        details = extract_details(page)
        text = page_text(page)
        if CLAIMED_TEXT.lower() in text.lower():
            return "already", details
        raise CheckinError("签到按钮当前不可点击。")

    responses = []

    def on_response(resp):
        try:
            url = resp.url
            if "/rewards/claim" in url or "/rewards" in url:
                body = ""
                try:
                    body = resp.text()
                except Exception:
                    body = ""
                responses.append((resp.status, url, body[:500]))
        except Exception:
            pass

    page.on("response", on_response)

    attempts = 1 + MAX_CLAIM_RETRIES
    last_error = ""
    for attempt in range(attempts):
        responses.clear()
        log(f"点击签到按钮（第 {attempt + 1}/{attempts} 次）")
        try:
            btn = claim_button(page).first
            current = (btn.inner_text() or "").strip()
            if CLAIMED_TEXT.lower() in current.lower():
                return "already" if attempt == 0 else "claimed", extract_details(page)
            btn.click(timeout=10000)
        except Exception as e:
            last_error = f"点击失败: {e}"
            log(last_error)

        # 等待结果
        outcome = ""
        toast = ""
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                current = (claim_button(page).first.inner_text() or "").strip()
            except Exception:
                current = ""
            text = page_text(page)
            toast = text
            if "Claimed!" in text or "bolts earned" in text or "bolts added to your team" in text:
                outcome = "success"
                break
            if CLAIMED_TEXT.lower() in current.lower():
                outcome = "success"
                break
            busy = any(looks_busy(st, body) for st, _, body in responses)
            if busy or "heavy traffic" in text.lower() or "TRAFFIC_BUSY" in text:
                outcome = "busy"
                break
            if "Claim failed" in text:
                outcome = "failed"
                break
            page.wait_for_timeout(400)

        if outcome == "success":
            page.wait_for_timeout(800)
            details = extract_details(page, toast)
            return "claimed", details

        if outcome == "busy" and attempt < attempts - 1:
            wait = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
            log(f"签到遇到临时繁忙/限流，{wait} 秒后重试")
            page.wait_for_timeout(wait * 1000)
            # 刷新后再判断是否其实已经领到
            try:
                page.reload(wait_until="domcontentloaded", timeout=60000)
            except Exception:
                pass
            label = wait_daily_ready(page)
            if CLAIMED_TEXT.lower() in label.lower():
                return "claimed", extract_details(page)
            continue

        if outcome == "failed":
            text = page_text(page)
            # 失败后如果按钮已变成已领取，按成功处理
            try:
                current = (claim_button(page).first.inner_text() or "").strip()
            except Exception:
                current = ""
            if CLAIMED_TEXT.lower() in current.lower():
                return "already", extract_details(page, text)
            last_error = "页面提示 Claim failed"
            if attempt < attempts - 1 and ("traffic" in text.lower() or "try again" in text.lower()):
                wait = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
                log(f"签到失败，{wait} 秒后重试")
                page.wait_for_timeout(wait * 1000)
                continue
            raise CheckinError(last_error + "。 " + re.sub(r"\s+", " ", text)[:180])

        if outcome == "busy":
            raise CheckinError("多次重试后仍遇到 Altare 繁忙（429 / TRAFFIC_BUSY）。")

        # 没有明确结果，再看按钮状态
        try:
            current = (claim_button(page).first.inner_text() or "").strip()
        except Exception:
            current = ""
        if CLAIMED_TEXT.lower() in current.lower():
            return "claimed", extract_details(page)
        last_error = last_error or "点击后没有看到签到成功或已领取的提示"
        if attempt < attempts - 1:
            wait = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
            log(f"{last_error}，{wait} 秒后重试")
            page.wait_for_timeout(wait * 1000)
            continue

    raise CheckinError(last_error or "签到未完成")


def screenshot(page, slug: str, tag: str) -> None:
    try:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        path = SHOT_DIR / f"{slug}-{tag}.png"
        page.screenshot(path=str(path), full_page=True)
        log(f"已保存截图: {path}")
    except Exception:
        pass


def run_account(playwright, account: dict, headed: bool, base_url: str) -> dict:
    slug = account_slug(account["email"])
    profile = PROFILE_ROOT / slug
    profile.mkdir(parents=True, exist_ok=True)
    label = account.get("name") or mask_email(account["email"])
    log(f"开始处理 {label} ({mask_email(account['email'])})")

    context = playwright.chromium.launch_persistent_context(
        user_data_dir=str(profile),
        headless=not headed,
        locale="en-US",
        viewport={"width": 1280, "height": 900},
        args=["--disable-blink-features=AutomationControlled"],
    )
    page = context.pages[0] if context.pages else context.new_page()
    result = {"name": label, "email": mask_email(account["email"]), "status": "error", "message": ""}
    try:
        page.goto(base_url.rstrip("/") + DAILY_PATH, wait_until="domcontentloaded", timeout=60000)
        login_if_needed(page, account, headed, base_url)
        if DAILY_PATH not in page.url:
            page.goto(base_url.rstrip("/") + DAILY_PATH, wait_until="domcontentloaded", timeout=60000)
            login_if_needed(page, account, headed, base_url)

        status, details = claim_daily(page)
        detail_text = format_details(details)
        if status == "already":
            msg = "今天已经签到过了"
            if detail_text:
                msg += "。" + detail_text
            result.update(status="already", message=msg)
            log(f"{label}: {msg}")
        else:
            msg = "签到成功"
            if detail_text:
                msg += "。" + detail_text
            result.update(status="claimed", message=msg)
            log(f"{label}: {msg}")
        if headed:
            page.wait_for_timeout(1500)
    except Exception as e:
        result.update(status="error", message=str(e))
        log(f"{label}: 失败 - {e}")
        screenshot(page, slug, "error")
    finally:
        context.close()
    return result


def run_once(args) -> int:
    cfg = load_config(allow_prompt=not args.no_prompt)
    accounts = cfg["accounts"]
    if args.account:
        wanted = args.account.strip().lower()
        accounts = [
            a for a in accounts
            if a["email"].lower() == wanted or a.get("name", "").lower() == wanted
        ]
        if not accounts:
            raise SystemExit(f"没有找到账号: {args.account}")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SystemExit("还没有安装 playwright。请先执行: python -m pip install -r requirements.txt && python -m playwright install chromium")

    headed = bool(args.headed)
    results = []
    with sync_playwright() as p:
        for acc in accounts:
            results.append(run_account(p, acc, headed, args.base_url))

    lines = []
    failed = False
    claimed_any = False
    already_all = True
    for r in results:
        mark = {"claimed": "成功", "already": "已签到", "error": "失败"}.get(r["status"], r["status"])
        lines.append(f"{r['name']} ({r['email']}): {mark}。{r['message']}")
        if r["status"] == "error":
            failed = True
            already_all = False
        elif r["status"] == "claimed":
            claimed_any = True
            already_all = False
        elif r["status"] != "already":
            already_all = False

    summary = "\n".join(lines)
    log("本次结果:\n" + summary)

    should_notify = True
    if not failed and already_all and not cfg.get("notify_already_claimed", True):
        should_notify = False
    if should_notify:
        if failed:
            title = "Altare 签到失败"
        elif claimed_any:
            title = "Altare 签到成功"
        else:
            title = "Altare 今日已签到"
        send_notify(cfg, title, summary)

    return 1 if failed else 0


def parse_hhmm(value: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip())
    if not m:
        raise argparse.ArgumentTypeError("时间格式应为 HH:MM，例如 09:00")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise argparse.ArgumentTypeError("时间超出范围")
    return hour, minute


def seconds_until(hour: int, minute: int) -> float:
    now = datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def schedule_loop(args) -> int:
    hour, minute = args.schedule
    log(f"定时模式已启动：每天 {hour:02d}:{minute:02d} 运行（按这台电脑的本地时间）。启动时会先立即执行一次。")
    code = 0
    while True:
        try:
            code = run_once(args)
        except SystemExit:
            raise
        except Exception:
            code = 1
            log("本轮运行出现异常:\n" + traceback.format_exc())
        wait = seconds_until(hour, minute)
        nxt = datetime.now() + timedelta(seconds=wait)
        log(f"下次运行时间: {nxt.strftime('%Y-%m-%d %H:%M:%S')}，等待约 {int(wait // 60)} 分钟")
        # 分段睡眠，便于 Ctrl+C 退出
        end = time.time() + wait
        try:
            while time.time() < end:
                time.sleep(min(30, max(1, end - time.time())))
        except KeyboardInterrupt:
            log("已停止定时签到。")
            return code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Altare 每日 Bolts 自动签到。首次运行若没有 config.json，会提示输入账号和密码。",
    )
    parser.add_argument("--headed", action="store_true", help="显示浏览器窗口。首次登录如遇验证码或邮箱验证码时使用。")
    parser.add_argument("--schedule", type=parse_hhmm, metavar="HH:MM", help="保持运行，每天在指定本地时间签到。启动时先立即执行一次。")
    parser.add_argument("--setup", action="store_true", help="重新输入账号密码和通知口令，并覆盖保存 config.json。")
    parser.add_argument("--account", help="只运行指定账号（匹配邮箱或备注名）。")
    parser.add_argument("--no-prompt", action="store_true", help="没有配置文件时不要交互询问，直接报错。适合计划任务。")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help=argparse.SUPPRESS)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.setup:
        if not sys.stdin.isatty():
            raise SystemExit("--setup 需要在可以输入的窗口中运行。")
        interactive_setup()
        if not args.schedule and not args.headed:
            print("配置已更新。接下来可以直接运行签到。")
            return 0
    if args.schedule:
        return schedule_loop(args)
    return run_once(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已取消。")
        sys.exit(130)
