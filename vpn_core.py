"""Lõi Proton VPN + trình duyệt (rebrowser-playwright) và bộ chạy nhiều luồng: mỗi luồng 1 profile Chrome + 1 server Proton VPN.

  python vpn_core.py list [scrape]  -> quét server vào data/vpn_servers.txt
  python vpn_core.py run [spec...]  -> chạy; không spec = xoay vòng theo nước
"""
import asyncio
import json
import os
import random
import re
import shutil
import sys
from contextlib import suppress
from datetime import datetime

from rebrowser_playwright.async_api import async_playwright

async def cdp(page, method, **params):
    """Gửi lệnh CDP thô tới trang (mở phiên CDP một lần rồi dùng lại)."""
    sess = getattr(page, "_cdp", None)
    if sess is None:
        sess = page._cdp = await page.context.new_cdp_session(page)
    return await sess.send(method, params)


async def ev(page, js):
    """Chạy JS trong trang, trả về giá trị."""
    return await page.evaluate(js)


HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.join(HERE, "proton_vpn_unpacked")
from bridge_loader import extension_args, prepare_profile  # nạp thêm chrome-mcp-bridge-v3 cùng Proton VPN

POPUP = "chrome-extension://jplgfhpmjnbigmhklmmbgecoobifkmpa/popup.html"
ACC_FILE = os.path.join(HERE, "data", "proton_acc.txt")
SERVERS_FILE = os.path.join(HERE, "data", "vpn_servers.txt")
_pw = None  # một Playwright dùng chung cho mọi luồng
STATE_FILE = os.path.join(HERE, "data", "vpn_state.txt")  # chỉ số vòng xoay kế tiếp
PROFILES = os.path.join(HERE, "profiles")
THREADS = 6
# fingerprint-chromium: mỗi luồng idx dùng seed = FP_SEED_BASE + idx (vân tay riêng, cố định theo luồng)
USE_FINGERPRINT = True
LOCALE_FROM_IP = True  # múi giờ/ngôn ngữ lấy theo IP VPN thật (mở trình duyệt 2 lần); False = dùng bảng COUNTRY_LOCALE
FP_CHROME = os.path.join(HERE, "fingerprint-chromium-main", "ungoogled-chromium_150.0.7871.186-1.1_windows_x64", "chrome.exe")
FP_SEED_BASE = 1000
RANDOM_SEED = True  # True: mỗi lần chạy 1 seed ngẫu nhiên (vân tay mới); False: cố định FP_SEED_BASE + idx


def new_seed(idx):
    return random.randint(1, 2**31 - 1) if RANDOM_SEED else FP_SEED_BASE + idx
FP_TIMEZONE = "Asia/Ho_Chi_Minh"
FP_LANG = "en-US"
RANDOM_SCREEN = False  # mỗi seed 1 độ phân giải màn hình riêng (chọn ngẫu nhiên theo seed trong SCREENS)
SCREENS = [(1920, 1080), (1366, 768), (1536, 864), (1440, 900), (1600, 900), (2560, 1440), (1280, 720)]
HEADLESS_LOCALE = True  # lần mở 1 (đăng nhập + kết nối + tra múi giờ) chạy headless, không hiện cửa sổ
FP_BRAND = "Chrome"  # brand trong userAgentData (mặc định của bản build là Chromium)
# múi giờ + ngôn ngữ theo mã nước VPN (nước không có trong bảng dùng FP_TIMEZONE / FP_LANG)
COUNTRY_LOCALE = {
    "US": ("America/New_York", "en-US"), "CA": ("America/Toronto", "en-CA"), "GB": ("Europe/London", "en-GB"),
    "DE": ("Europe/Berlin", "de-DE"), "FR": ("Europe/Paris", "fr-FR"), "NL": ("Europe/Amsterdam", "nl-NL"),
    "JP": ("Asia/Tokyo", "ja-JP"), "KR": ("Asia/Seoul", "ko-KR"), "SG": ("Asia/Singapore", "en-SG"),
    "AU": ("Australia/Sydney", "en-AU"), "CH": ("Europe/Zurich", "de-CH"), "SE": ("Europe/Stockholm", "sv-SE"),
    "ES": ("Europe/Madrid", "es-ES"), "IT": ("Europe/Rome", "it-IT"), "PL": ("Europe/Warsaw", "pl-PL"),
    "BR": ("America/Sao_Paulo", "pt-BR"), "MX": ("America/Mexico_City", "es-MX"), "IN": ("Asia/Kolkata", "en-IN"),
    "HK": ("Asia/Hong_Kong", "zh-HK"), "RO": ("Europe/Bucharest", "ro-RO"), "NO": ("Europe/Oslo", "nb-NO"),
}
FP_EXTRA = ["--disable-spoofing=canvas"]  # bắt buộc: spoof canvas làm crash popup extension Proton
REPEAT = 10  # số lần lặp (kết nối + công việc) cho mỗi luồng; main.py hỏi người dùng

STATE_JS = ("(() => { const d = id => { const e = document.getElementById(id); return e && getComputedStyle(e).display !== 'none'; };"
            " return d('logged-view') ? 'in' : (d('sign-in-view') ? 'out' : 'wait'); })()")
DISMISS_JS = """(() => { for (const b of document.querySelectorAll('button')) {
    if (['Not now', 'No thanks', 'Maybe later', 'Close', 'Got it'].includes((b.innerText || '').trim())) b.click(); } })()"""
COUNTRIES_JS = ("JSON.stringify([...document.querySelectorAll('button.expand-button[data-exitcountry]:not([data-subgroup])')]"
                ".map(e => { const b = e.closest('.country-block'); return [e.dataset.exitcountry,"
                " b.querySelector('.country-name').innerText.trim(), e.dataset.upgradeneeded === '1' ? 'plus' : 'free']; }))")
BACK_JS = ("(() => { const b = document.querySelector('.back-button, button[class*=back], [aria-label=Back]');"
           " if (b) { b.click(); return true; } return false; })()")
HAS_COUNTRY_JS = "!!document.querySelector('button.expand-button[data-exitcountry]:not([data-subgroup])')"
SUB_JS = """(async () => {
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const out = [];
  const cityBtns = () => [...document.querySelectorAll('button.expand-button[data-subgroup]')];
  const names = cityBtns().map(e => e.dataset.subgroupname || e.dataset.subgroup);
  const subs = cityBtns().map(e => e.dataset.subgroup);
  const back = () => { const b = [...document.querySelectorAll('button.back-button')].find(x => x.offsetParent); if (b) b.click(); return !!b; };
  for (let i = 0; i < subs.length; i++) {
    out.push(['CITY', names[i], names[i]]);
    const e = cityBtns().find(x => x.dataset.subgroup === subs[i]);
    if (!e) break;
    e.scrollIntoView(); e.click(); await sleep(450);
    const lines = document.body.innerText.split('\\n').map(x => x.replace(/\\u00a0/g, ' ').trim()).filter(Boolean);
    const k = lines.indexOf('Servers');
    if (k >= 0) for (const l of lines.slice(k + 1)) if (/#\\d+/.test(l)) out.push(['SERVER:' + names[i], l, l]);
    back(); await sleep(350);
    if (!cityBtns().length) break;
  }
  return JSON.stringify(out);
})()"""


def screen_size():
    """Vùng làm việc của màn hình (trừ taskbar)."""
    try:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
        return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        return 0, 0, 1920, 1040


def tile_args(idx, cols=3, rows=2):
    x0, y0, w, h = screen_size()
    cw, ch = w // cols, h // rows
    c, r = (idx - 1) % cols, ((idx - 1) // cols) % rows
    return [f"--window-position={x0 + c * cw},{y0 + r * ch}", f"--window-size={cw},{ch}"]


def read_accounts():
    """Mọi tài khoản trong proton_acc.txt, mỗi dòng user|pass|số luồng tối đa (thiếu thì mặc định 6) -> [user, pass, max]."""
    out = []
    with open(ACC_FILE, encoding="utf-8") as f:
        for l in f:
            p = [x.strip() for x in l.strip().split("|")]
            if len(p) < 2 or not p[0]:
                continue
            out.append([p[0], p[1], int(p[2]) if len(p) > 2 and p[2].isdigit() else 6])
    return out


def read_account():
    return read_accounts()[0][:2]


SESSIONS_FILE = os.path.join(HERE, "data", "proton_sessions.txt")  # ngày|tài khoản|profile gốc đã đăng nhập
COPY_SKIP = ["Cache", "Code Cache", "GPUCache", "DawnCache", "Service Worker", "blob_storage", "Crashpad", "Singleton*", "lockfile"]


def master_dir(user):
    """Profile gốc đã đăng nhập Proton của tài khoản `user`."""
    return os.path.join(PROFILES, "acc_" + re.sub(r"[^A-Za-z0-9_.-]", "_", user))


def copy_master(src, dst):
    """Sao chép profile gốc sang profile mới (bỏ cache). Profile gốc phải đang đóng."""
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns(*COPY_SKIP), dirs_exist_ok=True)
    shutil.copy2(os.path.join(src, "Local State"), os.path.join(dst, "Local State"))  # khóa giải mã cookie


async def make_master(acc):
    """Đăng nhập Proton một lần trong profile gốc của tài khoản; ghi vào proton_sessions.txt khi thành công."""
    prof = master_dir(acc[0])
    browser = await start_browser(1, prof)
    try:
        ok = await ensure_login(browser, f"gốc {acc[0]}", acc)
    finally:
        await browser.close()
    if ok:
        with open(SESSIONS_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%d/%m/%Y %H:%M:%S}|{acc[0]}|{prof}\n")
    return ok


BANNED_FILE = os.path.join(HERE, "data", "banned_ips.txt")  # ngày|nước|ip|lý do


def banned_codes():
    """Mã nước đã bị cấm (ghi khi có IP của nước đó bị chuyển sang roblox.cn)."""
    if not os.path.exists(BANNED_FILE):
        return set()
    return {l.split("|")[1].strip() for l in open(BANNED_FILE, encoding="utf-8") if l.count("|") >= 3}


def take_servers(n):
    """n nước liên tiếp từ vị trí đã lưu (bỏ qua nước bị cấm), rồi dịch con trỏ đi n."""
    banned = banned_codes()
    rows = [l.strip().split("|") for l in open(SERVERS_FILE, encoding="utf-8") if l.strip()]
    rows = [(p[0], p[1]) for p in rows if p[3] == "COUNTRY" and p[0] not in banned]
    if not rows:
        raise RuntimeError("Mọi nước đều đã bị cấm")
    start = int(open(STATE_FILE).read()) if os.path.exists(STATE_FILE) else 0
    picked = [rows[(start + i) % len(rows)] for i in range(n)]
    open(STATE_FILE, "w").write(str((start + n) % len(rows)))
    return picked


async def find_tab(browser, needle, tries=20):
    for _ in range(tries):
        for t in browser.pages:
            if needle in t.url:
                return t
        await asyncio.sleep(1)


async def new_tab(browser, url=None):
    tab = await browser.new_page()
    for t in list(browser.pages):  # tab about:blank mặc định lúc mở trình duyệt: đóng đi (đã có tab mới nên cửa sổ không tắt)
        if t is not tab and t.url == "about:blank":
            await close_tab(t)
    if url:
        await tab.goto(url)
    return tab


async def close_tab(tab):
    with suppress(Exception):
        if len(tab.context.pages) <= 1:  # tab cuối: đóng thì cả cửa sổ tắt -> chỉ chuyển về about:blank, new_tab sẽ dọn sau
            await tab.goto("about:blank")
        else:
            await tab.close()


async def dismiss(popup):
    """Tắt hộp thoại 'Enjoying Proton VPN?' và thông báo tương tự."""
    with suppress(Exception):
        await ev(popup, DISMISS_JS)


async def start_browser(idx, prof=None, code=None, locale=None, seed=None, headless=False):
    prof = prof or os.path.join(PROFILES, f"p{idx}")
    prepare_profile(prof)  # extension bridge đổi thì xóa cache service worker cũ trong profile
    pf = os.path.join(prof, "Default", "Preferences")  # tắt bong bóng "Save password?" của Chrome
    os.makedirs(os.path.dirname(pf), exist_ok=True)
    try: prefs = json.load(open(pf, encoding="utf-8"))
    except Exception: prefs = {}
    prefs["credentials_enable_service"] = False
    prefs.setdefault("profile", {})["password_manager_enabled"] = False
    json.dump(prefs, open(pf, "w", encoding="utf-8"))
    global _pw
    _pw = _pw or await async_playwright().start()
    tz, lang = locale or COUNTRY_LOCALE.get((code or "").upper(), (FP_TIMEZONE, FP_LANG))  # locale = (tz, lang) tra từ IP VPN
    seed = seed or new_seed(idx)  # worker truyền cùng 1 seed cho cả 2 lần mở (tra múi giờ + chạy thật)
    if USE_FINGERPRINT:
        print(f"[start_browser] luồng {idx}: seed vân tay {seed}")
    fp_args = [f"--fingerprint={seed}", "--fingerprint-platform=windows", f"--fingerprint-brand={FP_BRAND}",
               f"--timezone={tz}", f"--lang={lang}", f"--accept-lang={lang},{lang.split('-')[0]}"] if USE_FINGERPRINT else []
    vp = {"no_viewport": True}
    if USE_FINGERPRINT and RANDOM_SCREEN:  # giả lập screen.width/height (Playwright chỉ áp dụng khi có viewport cố định)
        sw, sh = random.Random(seed).choice(SCREENS)
        _, _, aw, ah = screen_size()
        vp = {"viewport": {"width": aw // 3 - 16, "height": ah // 2 - 125}, "screen": {"width": sw, "height": sh}}
        print(f"[start_browser] luồng {idx}: màn hình giả lập {sw}x{sh}")
    browser = await _pw.chromium.launch_persistent_context(
        prof, headless=headless, ignore_default_args=["--disable-extensions", "--enable-automation"],
        executable_path=FP_CHROME if USE_FINGERPRINT else None, **vp,
        args=[*extension_args(EXT), "--disable-session-crashed-bubble", "--hide-crash-restore-bubble", "--no-first-run",
              "--no-default-browser-check", "--disable-infobars", "--noerrdialogs", *fp_args, *(FP_EXTRA if USE_FINGERPRINT else []), *tile_args(idx)])
    await asyncio.sleep(3)
    for t in list(browser.pages):  # đóng tab onboarding tự mở
        if "onboarding.html" in t.url:
            await close_tab(t)
    return browser


async def detect_locale(browser, tag, acc, code, city=None, server=None):
    """Đăng nhập Proton, kết nối VPN theo nước/thành phố/server rồi tra múi giờ + ngôn ngữ theo IP VPN.
    Trả về (timezone, lang) hoặc None nếu lỗi (khi đó dùng bảng COUNTRY_LOCALE)."""
    try:
        if not await ensure_login(browser, tag, acc) or not await connect_target(browser, code, city, server):
            return None
        page = await new_tab(browser, "https://ipwho.is/")
        info = json.loads(await ev(page, "document.body.innerText"))
        await close_tab(page)
        tz, cc = (info.get("timezone") or {}).get("id"), (info.get("country_code") or "").upper()
        if not tz:
            return None
        lang = COUNTRY_LOCALE.get(cc, (None, FP_LANG))[1]
        print(f"[{tag}] IP {info.get('ip')} ({cc}, {info.get('city')}) -> timezone {tz}, lang {lang}")
        return tz, lang
    except Exception as e:
        print(f"[{tag}] tra múi giờ theo IP lỗi: {e!r}"[:200])
        return None


async def ensure_login(browser, tag, acc=None):
    popup = await new_tab(browser, POPUP)
    st = "wait"
    for _ in range(15):  # chờ popup nạp xong
        await asyncio.sleep(1)
        st = await ev(popup, STATE_JS)
        if st != "wait":
            break
    if st == "in":
        await close_tab(popup)
        return True
    user, pwd = acc[:2] if acc else read_account()
    await popup.click("button.sign-in-button", timeout=15000)
    tab = await find_tab(browser, "account.proton.me")
    if not tab:
        print(f"[{tag}] không thấy tab đăng nhập")
        await close_tab(popup)
        return False
    await tab.fill("#username", user, timeout=30000)
    await tab.click("button[type=submit]", timeout=10000)
    try:
        await tab.wait_for_selector("#password", timeout=20000)
    except Exception:
        print(f"[{tag}] không thấy ô mật khẩu (có thể bị captcha)")
        await close_tab(tab)
        await close_tab(popup)
        return False
    await tab.fill("#password", pwd)
    await tab.click("button[type=submit]", timeout=10000)
    await asyncio.sleep(10)
    await close_tab(tab)
    await close_tab(popup)
    return True


async def scrape_all(browser):
    """Duyệt nước -> thành phố -> server. Trả về [CC, nước, tier, loại, tên]; loại = COUNTRY | CITY | SERVER:<thành phố>."""
    popup = await new_tab(browser, POPUP)
    await asyncio.sleep(5)
    await dismiss(popup)
    countries = json.loads(await ev(popup, COUNTRIES_JS))
    rows = []
    for n, (code, name, tier) in enumerate(countries, 1):
        rows.append([code, name, tier, "COUNTRY", name])
        try:
            await ev(popup, 
                f"(() => {{ const e = document.querySelector('button.expand-button[data-exitcountry=\"{code}\"]:not([data-subgroup])');"
                " e.scrollIntoView(); e.click(); })()")
            await asyncio.sleep(0.8)
            for kind, label, _ in json.loads(await ev(popup, SUB_JS)):
                rows.append([code, name, tier, kind, label])
        except Exception as ex:
            print(f"  lỗi {code}: {ex}")
        back = await ev(popup, BACK_JS)  # quay lại danh sách nước; không được thì nạp lại popup
        await asyncio.sleep(0.5)
        if not (back and await ev(popup, HAS_COUNTRY_JS)):
            await popup.goto(POPUP)
            await asyncio.sleep(2.5)
            await dismiss(popup)
        if n % 10 == 0:
            print(f"  đã quét {n}/{len(countries)} nước")
    await close_tab(popup)
    return rows


def resolve(spec):
    """'US' -> nước; 'US:Miami' -> thành phố; 'US-FL#115' -> server. Trả về (mã nước, thành phố, server)."""
    rows = [l.strip().split("|") for l in open(SERVERS_FILE, encoding="utf-8") if l.strip()]
    spec = spec.strip()
    if spec.upper() in banned_codes():
        raise ValueError(f"Nước {spec} đã bị cấm")
    if "#" in spec:
        for code, name, tier, kind, label in rows:
            if kind.startswith("SERVER:") and label.lower() == spec.lower():
                return code, kind.split(":", 1)[1], label
        raise ValueError(f"Không thấy server {spec} trong vpn_servers.txt")
    if ":" in spec:
        c, city = [x.strip() for x in spec.split(":", 1)]
        for code, name, tier, kind, label in rows:
            if kind == "CITY" and c.lower() in (code.lower(), name.lower()) and label.lower() == city.lower():
                return code, label, None
        raise ValueError(f"Không thấy thành phố {spec}")
    for code, name, tier, kind, label in rows:
        if kind == "COUNTRY" and spec.lower() in (code.lower(), name.lower()):
            return code, None, None
    raise ValueError(f"Không thấy nước {spec}")


async def is_connected(browser):
    """Mở lại popup Proton (load mới) và xem có đang Protected không."""
    popup = await new_tab(browser, POPUP)
    ok = False
    for _ in range(10):
        await asyncio.sleep(1)
        txt = await ev(popup, "document.body.innerText")
        if txt.startswith("Protected") or "\nProtected\n" in txt:
            ok = True
            break
    await close_tab(popup)
    return ok


async def connect_target(browser, code, city=None, server=None):
    """Kết nối theo nước / thành phố / server. True nếu popup báo Protected."""
    popup = await new_tab(browser, POPUP)
    await asyncio.sleep(4)
    await dismiss(popup)
    if not city:
        clicked = await ev(popup, 
            f"""(() => {{ const b = document.querySelector('button[data-exitcountry="{code}"].connect-option');
                if (!b) return false; b.scrollIntoView(); b.click(); return true; }})()""")
    else:
        await ev(popup,   # vào nước -> thành phố
            "(() => { const e = document.querySelector('button.expand-button[data-exitcountry=" + json.dumps(code)
            + "]:not([data-subgroup])'); if (e) { e.scrollIntoView(); e.click(); } })()")
        await asyncio.sleep(1.2)
        if server:  # vào thành phố -> bấm đúng server
            await ev(popup, 
                "(() => { const e = [...document.querySelectorAll('button.expand-button[data-subgroup]')]"
                ".find(x => x.dataset.subgroup === " + json.dumps(city) + "); if (e) { e.scrollIntoView(); e.click(); } })()")
            await asyncio.sleep(1.2)
            clicked = await ev(popup, 
                "(() => { const n = [...document.querySelectorAll('span.server-name')].find(x => x.innerText.trim() === "
                + json.dumps(server) + "); if (!n) return false;"
                " const box = n.closest('.server') || n.closest('.connection-button-container') || n;"
                " (box.querySelector('button') || box).click(); return true; })()")
        else:  # bấm Connect của thành phố
            clicked = await ev(popup, 
                "(() => { const b = [...document.querySelectorAll('button.connect-option[data-subgroup]')]"
                ".find(x => x.dataset.subgroup === " + json.dumps(city) + ");"
                " if (!b) return false; b.scrollIntoView(); b.click(); return true; })()")
    ok = False
    if clicked:
        for _ in range(30):
            await asyncio.sleep(1)
            txt = await ev(popup, "document.body.innerText")
            if txt.startswith("Protected") or "\nProtected\n" in txt:
                ok = True
                break
    await close_tab(popup)
    return ok


async def main():
    from worker import worker  # nạp muộn: worker import ngược lại vpn_core
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"
    os.makedirs(PROFILES, exist_ok=True)
    if mode == "list":
        rows = None
        for i in range(1, 2 if sys.argv[2:3] == ["scrape"] else THREADS + 1):  # đăng nhập từng profile, lưu vĩnh viễn
            browser = await start_browser(i)
            try:
                if not await ensure_login(browser, f"profile {i}"):
                    print(f"Profile {i}: đăng nhập thất bại")
                    continue
                print(f"Profile {i}: đã đăng nhập")
                if i == 1:
                    rows = await scrape_all(browser)
            finally:
                await browser.close()
            await asyncio.sleep(2)
        if rows:
            with open(SERVERS_FILE, "w", encoding="utf-8") as f:
                f.write("\n".join("|".join(r) for r in rows) + "\n")
            print(f"Đã lưu {len(rows)} dòng ({len({r[0] for r in rows})} nước) vào vpn_servers.txt")
        return
    if not os.path.exists(SERVERS_FILE):
        print("Chưa có vpn_servers.txt, chạy: python vpn_core.py list")
        return
    specs = sys.argv[2:]
    if specs:  # chọn tay: mỗi tham số 1 luồng
        targets = [(c, c, city, srv) for c, city, srv in map(resolve, specs)]
    else:      # xoay vòng theo nước
        targets = [(c, n, None, None) for c, n in take_servers(THREADS)]
    print("Lượt này:", ", ".join(c + (f"/{city}" if city else "") + (f"/{srv}" if srv else "")
                                 for c, _, city, srv in targets))
    tasks = []
    for i, (code, name, city, srv) in enumerate(targets, 1):
        tasks.append(asyncio.create_task(worker(i, code, name, city, srv)))
        await asyncio.sleep(4)  # so le để Proton không chặn đăng nhập dồn dập
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
