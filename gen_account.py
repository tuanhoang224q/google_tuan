import asyncio
import contextlib
import random
import string
import sys
from datetime import date, timedelta


sys.stdout.reconfigure(encoding="utf-8")

WORDS = [
    "sun", "moon", "star", "river", "ocean", "forest", "mountain", "silver",
    "golden", "dragon", "tiger", "falcon", "maple", "cedar", "crystal", "thunder",
    "shadow", "winter", "summer", "spring", "autumn", "rainbow", "pixel", "rocket",
    "planet", "comet", "galaxy", "harbor", "meadow", "breeze", "ember", "frost",
    "lotus", "orchid", "panda", "phoenix", "quartz", "raven", "saffron", "velvet",
    "willow", "zephyr", "anchor", "bamboo", "canyon", "dolphin", "glacier", "hazel",
    "iris", "jasmine", "kingdom", "legend", "marble", "nebula", "onyx", "pearl",
    "ruby", "sapphire", "tulip", "unicorn", "valley", "wizard", "amber", "coral",
]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

USER_SEL = "#signup-username"
PW_SEL = "#signup-password, #signup-v2-password"
COOKIE_BTN = "Decline All"  # đổi thành "Accept All" nếu muốn chấp nhận cookie


_UI = asyncio.Lock()  # PostMessage chỉ đúng khi cửa sổ đang active -> các luồng thay phiên nhau thao tác


def _win(tab):
    """Cửa sổ Chrome của tab này (gen_account_os.Win, gửi chuột/phím bằng PostMessageW). Tìm theo vị trí ô lưới tab._pos nếu có."""
    w = getattr(tab, "_w", None)
    if w is None:
        import gen_account_os as g
        top = g.find_window(getattr(tab, "_pos", None))
        if not top:
            raise RuntimeError("Không thấy cửa sổ fingerprint-chromium có tiêu đề 'Roblox'")
        rw = g.find_render_widget(top)
        if not rw:
            raise RuntimeError("Không thấy vùng hiển thị trang (Chrome_RenderWidgetHostHWND)")
        w = tab._w = g.Win(top, rw)
    return w


@contextlib.asynccontextmanager
async def _ui(tab):
    """Giữ khóa chung + đưa cửa sổ của tab lên active; trong khối này mới gửi phím/chuột."""
    import gen_account_os as g
    w = _win(tab)
    async with _UI:
        await asyncio.to_thread(g.bring_front, w.rw)
        await asyncio.sleep(random.uniform(0.15, 0.4))
        yield w


async def human_click(tab, locator, held=None):
    """Tìm vị trí phần tử bằng Playwright, rồi click bằng PostMessageW (đường cong, rung nhẹ). held: Win đang giữ khóa."""
    await locator.scroll_into_view_if_needed(timeout=3000)
    box = await locator.bounding_box()
    if not box:
        raise RuntimeError("phần tử không có vị trí")
    tx = box["x"] + box["width"] * random.uniform(0.3, 0.7)
    ty = box["y"] + box["height"] * random.uniform(0.3, 0.7)
    if held:
        await asyncio.to_thread(held.click, tx, ty)
    else:
        async with _ui(tab) as w:
            await asyncio.to_thread(w.click, tx, ty)


async def wander(tab, secs=(1.5, 4)):
    """Rê chuột lung tung như người đang đọc trang (thông điệp chuột, không cần giữ khóa)."""
    w = _win(tab)
    end = asyncio.get_event_loop().time() + random.uniform(*secs)
    x, y = w.pos
    while asyncio.get_event_loop().time() < end:
        x = min(max(x + random.uniform(-90, 90), 20), 600)
        y = min(max(y + random.uniform(-60, 60), 120), 400)
        await asyncio.to_thread(w.move, x, y)
        await asyncio.sleep(random.uniform(0.2, 0.7))


async def pause(a=0.3, b=1):
    await asyncio.sleep(random.uniform(a, b))  # nghỉ ngẫu nhiên giữa các bước điền


async def pick_date(tab, bd):
    """Click chỗ trống đầu trang rồi Tab sang Month -> Day -> Year, gõ nhãn để chọn (PostMessageW)."""
    if not await tab.locator("select[name=birthdayMonth]").count():
        return
    async with _ui(tab) as w:
        await asyncio.to_thread(w.click, random.uniform(12, 30), random.uniform(95, 115))
        await asyncio.sleep(random.uniform(0.6, 1.2))
        for label in (bd.strftime("%B"), f"{bd.day:02d}", str(bd.year)):
            await asyncio.to_thread(w.tap, "tab")
            await asyncio.sleep(random.uniform(0.3, 0.7))
            await asyncio.to_thread(w.type, label, False, True)
            await asyncio.sleep(random.uniform(0.4, 1.0))


async def set_birthday_selects(tab, month, day, year):
    """Chọn thẳng giá trị vào 3 select đầu tiên (tháng, ngày, năm); khớp theo value của option (có thử bản đệm số 0)."""
    ok = {}
    for i, (key, want) in enumerate((("month", month), ("day", day), ("year", year))):
        sel = tab.locator("select").nth(i)
        if not await sel.count():
            ok[key] = False
            continue
        values = [await o.get_attribute("value") for o in await sel.locator("option").all()]
        cand = next((v for v in values if v in (want, want.zfill(2))), None)
        if cand is None:
            ok[key] = False
            continue
        if await sel.input_value() != cand:  # pick_date đã chọn đúng bằng bàn phím thì không đặt lại bằng script
            await sel.select_option(value=cand)
        ok[key] = True
    return ok


async def type_into(tab, selector, text):
    """Click ô (xóa chữ cũ bằng End + Backspace) rồi gõ từng phím bằng PostMessageW; trả về độ dài chữ trong ô (0 nếu ô ẩn/không có)."""
    el = tab.locator(selector).first
    if not await el.is_visible():
        return 0
    async with _ui(tab) as w:
        try:
            await human_click(tab, el, w)
        except Exception:
            await el.focus()
        await asyncio.sleep(random.uniform(0.2, 0.6))
        old = len(await el.input_value())
        if old:
            await asyncio.to_thread(w._k, 0x0100, 0x23)  # phím End
            await asyncio.to_thread(w._k, 0x0101, 0x23, True)
            for _ in range(old):
                await asyncio.to_thread(w.tap, "back")
        await asyncio.to_thread(w.type, text, False)  # typo=False: không gõ nhầm rồi xóa
    return len(await el.input_value())


ERROR_SEL = '[role="alert"], [class*="error" i]'  # thông báo lỗi: role=alert hoặc class có chữ "error"


async def error_texts(tab):
    """Lấy nội dung các thông báo lỗi đang hiện (role=alert hoặc class chứa 'error')."""
    texts = []
    items = tab.locator(ERROR_SEL)
    for i in range(await items.count()):
        el = items.nth(i)
        if await el.is_visible():
            t = (await el.inner_text()).strip()
            if t and t not in texts:
                texts.append(t)
    return texts


def random_name(length=15):
    """Ghép các từ có nghĩa cho đủ đúng `length` chữ cái."""
    while True:
        parts, remaining = [], length
        for w in random.sample(WORDS, len(WORDS)):
            if len(w) <= remaining:
                parts.append(w)
                remaining -= len(w)
                if remaining == 0:
                    return "".join(parts).capitalize()


def random_username():
    return random_name(15) + "".join(random.choices("0123456789", k=5))


def random_password(length=10):
    """Chữ hoa + chữ thường + số, luôn đủ cả ba loại."""
    chars = string.ascii_letters + string.digits
    while True:
        pw = "".join(random.choices(chars, k=length))
        if all(any(f(c) for c in pw) for f in (str.isupper, str.islower, str.isdigit)):
            return pw


def random_birthday(min_age=18, max_age=40):
    """Ngày sinh ngẫu nhiên, tuổi trong [min_age, max_age]."""
    today = date.today()
    def back(years):  # 29/2 lùi về năm không nhuận -> dùng 28/2
        try:
            return today.replace(year=today.year - years)
        except ValueError:
            return today.replace(year=today.year - years, day=28)
    latest, earliest = back(min_age), back(max_age)
    return earliest + timedelta(days=random.randint(0, (latest - earliest).days))


async def click_button(tab, label):
    """Bấm nút có tên (aria-label / title / chữ) đúng `label`; trả về True nếu bấm được."""
    btn = tab.get_by_role("button", name=label, exact=True).first
    try:
        try:
            await human_click(tab, btn)
        except Exception:
            await btn.click(timeout=3000)
        return True
    except Exception:
        return False


async def dismiss_cookies(tab, tries=5):
    """Bấm nút banner cookie tới khi banner mất hẳn."""
    btn = tab.get_by_role("button", name=COOKIE_BTN, exact=True).first
    for _ in range(tries):
        if not await btn.is_visible():
            return
        await click_button(tab, COOKIE_BTN)
        await asyncio.sleep(1.5)


async def fill_form(port=9222, birthday=None, submit=True):
    """Điền form CreateAccount đang mở ở cổng debug; nếu submit thì bấm Continue và Add password."""
    from rebrowser_playwright.async_api import async_playwright

    async with async_playwright() as p:
        b = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        tab = next(t for c in b.contexts for t in c.pages if "CreateAccount" in t.url)
        return await fill_tab(tab, birthday, submit)


async def fill_tab(tab, birthday=None, submit=True, pos=None):
    """Điền form CreateAccount trong tab đã có (worker dùng). pos=(x, y): góc trái-trên cửa sổ của luồng, để tìm đúng cửa sổ khi chạy nhiều luồng."""
    tab._pos = pos
    for _ in range(20):  # chờ form nạp xong
        if await tab.locator(USER_SEL).count():
            break
        await asyncio.sleep(1)
    await wander(tab, (2.5, 6))  # người thật nhìn trang một lúc rồi mới điền
    await dismiss_cookies(tab)
    for attempt in range(1, 4):  # có chữ đỏ (tên không hợp lệ, ngày sinh...) thì sinh lại và điền lại
        name, pw = random_username(), random_password()
        bd = birthday or random_birthday()
        await pick_date(tab, bd)
        result = await set_birthday_selects(tab, MONTHS[bd.month - 1], str(bd.day), str(bd.year))
        await pause()
        await type_into(tab, USER_SEL, name)
        await pause()
        pw_len = await type_into(tab, PW_SEL, pw)  # form cũ có ô mật khẩu ngay bước 1; form mới thì 0
        await asyncio.sleep(2)  # chờ Roblox kiểm tra
        errs = await error_texts(tab)
        if not errs:
            break
        print(f"Lỗi đỏ (lần {attempt}):", errs)
    gender = random.choice(["Male", "Female"])
    await pause()
    gender_ok = await click_button(tab, gender)
    if not pw_len and not errs:  # form mới: bước 1 chưa có ô mật khẩu -> Continue sang bước 2
        await pause()
        await dismiss_cookies(tab)
        print("Bấm Continue:", await click_button(tab, "Continue"))
        for _ in range(15):  # chờ ô mật khẩu của bước 2 hiện ra (tối đa ~15s)
            pw_len = await type_into(tab, PW_SEL, pw)
            if pw_len:
                break
            await asyncio.sleep(1)
    print("Tên:", name)
    print("Ngày sinh:", bd.strftime("%d/%m/%Y"))
    print("Mật khẩu:", pw, "(đã điền)" if pw_len else "(KHÔNG điền được)")
    print("Giới tính:", gender, "(đã chọn)" if gender_ok else "(không tìm thấy nút)")
    print("Kết quả:", result)
    await dismiss_cookies(tab)  # banner có thể hiện lại sau khi điền form
    if submit:
        if not pw_len or pw_len != len(pw):  # chưa điền đủ mật khẩu thì KHÔNG bấm gì (tránh rơi vào passkey)
            raise RuntimeError("Chưa điền được mật khẩu, không bấm Add password")
        await wander(tab, (1, 3))
        ok = await click_button(tab, "Add password") or await click_button(tab, "Sign Up")  # form mới: Add password; form cũ: Sign Up (không bấm "Create a passkey")
        print("Bấm submit:", ok)
        if not ok:
            raise RuntimeError("Không thấy nút 'Add password' / 'Sign Up'")
        await asyncio.sleep(4)
        try:  # form cũ: Sign Up xong còn sang trang mật khẩu (trang đang chuyển thì đếm có thể lỗi -> coi như không có)
            more = await tab.get_by_role("button", name="Add password", exact=True).count() > 0
        except Exception:
            more = False
        if more:
            await type_into(tab, PW_SEL, pw)
            print("Bấm Add password (sau Sign Up):", await click_button(tab, "Add password"))
            await asyncio.sleep(4)
    return name, pw


if __name__ == "__main__":
    if "--fill" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 9222
        asyncio.run(fill_form(port=port, submit="--no-submit" not in sys.argv))
    else:
        print("Tên:", random_username())
        b = random_birthday()
        today = date.today()
        age = today.year - b.year - ((today.month, today.day) < (b.month, b.day))
        print("Ngày sinh:", b.strftime("%d/%m/%Y"), f"(tuổi {age})")
