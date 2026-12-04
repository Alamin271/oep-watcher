"""
OEP Training - নতুন ব্যাচ মনিটর (v2: একবার লগইন, প্রতি ~৬০ সেকেন্ডে সার্চ)

Environment Variables:
  OEP_EMAIL      (বাধ্যতামূলক)  লগইন ইমেইল
  OEP_PASSWORD   (বাধ্যতামূলক)  লগইন পাসওয়ার্ড
  TG_BOT_TOKEN   (বাধ্যতামূলক)  Telegram bot token
  TG_CHAT_ID     (বাধ্যতামূলক)  Telegram chat id
  CHECK_EVERY_SECONDS  (ঐচ্ছিক, ডিফল্ট 60)
  HEADLESS       (ঐচ্ছিক, ডিফল্ট 1; পিসিতে দেখতে চাইলে 0)
  RUN_ONCE       (ঐচ্ছিক; 1 দিলে একবার চালিয়ে থামবে)
"""
import os
import json
import sys
import time
import random
from datetime import datetime
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

LOGIN_URL = "https://training.oep.gov.bd/user-login"
EMAIL = os.environ["OEP_EMAIL"]
PASSWORD = os.environ["OEP_PASSWORD"]

DIVISION = "Dhaka"
DISTRICT = "Tangail"
TTC = "Technical Training Center, Kalihati"

TG_TOKEN = os.environ["TG_BOT_TOKEN"]
TG_CHAT = os.environ["TG_CHAT_ID"]

CHECK_EVERY = int(os.environ.get("CHECK_EVERY_SECONDS", "60"))
HEADLESS = os.environ.get("HEADLESS", "1") == "1"
RUN_ONCE = os.environ.get("RUN_ONCE") == "1"
RELOGIN_EVERY = 30 * 60  # ৩০ মিনিটে একবার নতুন করে লগইন
STATE_FILE = Path(os.environ.get("STATE_FILE", "seen_batches.json"))

CARDS = "#scrollable-content .courses"


def log(*args):
    print(datetime.now().strftime("%H:%M:%S"), *args, flush=True)


def notify(text: str) -> bool:
    for _ in range(3):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                data={"chat_id": TG_CHAT, "text": text},
                timeout=20,
            )
            if r.status_code == 200:
                return True
            log("Telegram error:", r.status_code, r.text[:120])
        except Exception as e:
            log("Telegram exception:", e)
        time.sleep(3)
    return False


def pick_select2(page, container_sel: str, text: str) -> None:
    page.click(container_sel)
    search = page.locator(".select2-search__field")
    if search.count() and search.first.is_visible():
        search.first.fill(text)
    option = page.locator(
        ".select2-results__option[role='option']", has_text=text
    ).first
    option.wait_for(state="visible", timeout=15000)
    option.click()


def setup(page) -> None:
    """লগইন করে সার্চ পেজে গিয়ে তিনটি ড্রপডাউন পূরণ করে।"""
    page.goto(LOGIN_URL, wait_until="domcontentloaded")
    page.fill("#email", EMAIL)
    page.fill("#password", PASSWORD)
    page.click("#login-submit")
    page.wait_for_load_state("networkidle")

    page.click(
        "body > main > section:nth-of-type(2) > div > div > "
        "div:nth-of-type(1) > div > ul > li:nth-of-type(3) > a"
    )
    page.click("#trainingDropdown > li:nth-of-type(1) > a")
    page.wait_for_load_state("networkidle")

    pick_select2(page, "#select2-division-id-container", DIVISION)
    page.wait_for_timeout(1500)
    pick_select2(page, "#select2-district-id-container", DISTRICT)
    page.wait_for_timeout(1500)
    pick_select2(page, "#select2-ttc-id-container", TTC)


def search_and_read(page) -> dict:
    """সার্চ বাটন চেপে ব্যাচ কার্ডগুলো পড়ে। {লিংক: টেক্সট}"""
    page.click("#btn-search")
    page.wait_for_load_state("networkidle")
    page.wait_for_timeout(1000)

    cards = page.locator(CARDS)
    out = {}
    for i in range(cards.count()):
        c = cards.nth(i)
        text = " | ".join(c.inner_text().split())
        link = c.locator("a")
        key = link.first.evaluate("e => e.href") if link.count() else text
        out[key] = text
    return out


def load_seen():
    if STATE_FILE.exists():
        return set(json.loads(STATE_FILE.read_text(encoding="utf-8")))
    return None


def save_seen(ids) -> None:
    STATE_FILE.write_text(json.dumps(sorted(ids)), encoding="utf-8")


def handle(current: dict, seen):
    if seen is None:  # প্রথম রান: বর্তমানগুলো পুরোনো ধরা হবে
        seen = set(current)
        save_seen(seen)
        notify(f"মনিটর চালু হয়েছে। এখন {len(current)}টি ব্যাচ আছে।")
        return seen

    new_keys = [k for k in current if k not in seen]
    if not new_keys:
        log(f"নতুন ব্যাচ নেই (মোট {len(current)}টি)")
        return seen

    parts = []
    for k in new_keys:
        link = f"\n{k}" if k.startswith("http") else ""
        parts.append(current[k] + link)
    msg = "🆕 নতুন ব্যাচ পাওয়া গেছে!\n\n" + "\n\n".join(parts)
    if notify(msg):
        seen = seen | set(new_keys)
        save_seen(seen)
        log("নতুন ব্যাচের মেসেজ পাঠানো হয়েছে")
    return seen


def close_quietly(page) -> None:
    try:
        page.context.close()
    except Exception:
        pass


def main() -> None:
    seen = load_seen()
    fails = 0
    alerted = False
    page = None
    logged_at = 0.0

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=HEADLESS)
        while True:
            try:
                if page is None or time.time() - logged_at > RELOGIN_EVERY:
                    if page is not None:
                        close_quietly(page)
                    page = browser.new_context().new_page()
                    page.set_default_timeout(20000)
                    setup(page)
                    logged_at = time.time()
                    log("লগইন ও ফিল্টার সেট হয়েছে")

                current = search_and_read(page)
                seen = handle(current, seen)
                fails = 0
                alerted = False
            except Exception as e:
                fails += 1
                log(f"ত্রুটি ({fails}):", repr(e)[:300])
                if page is not None:
                    close_quietly(page)
                page = None  # পরের বার নতুন করে লগইন
                if fails >= 5 and not alerted:
                    notify("⚠️ মনিটর বারবার ব্যর্থ হচ্ছে, দেখুন।")
                    alerted = True

            if RUN_ONCE:
                if fails:
                    sys.exit(1)
                break
            time.sleep(CHECK_EVERY + random.uniform(0, 5))


if __name__ == "__main__":
    main()
