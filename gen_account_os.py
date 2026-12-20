"""Điền form CreateAccount bằng thông điệp chuột/phím gửi thẳng vào cửa sổ Chrome (PostMessage), không dùng Playwright/CDP.

Không chiếm chuột/bàn phím thật của máy; cửa sổ không cần nằm trên cùng (nhưng không được thu nhỏ xuống thanh taskbar).
  python gen_account_os.py            -> điền bước 1 (không gửi)
  python gen_account_os.py --submit   -> điền, gửi, rồi nhập lại mật khẩu ở bước 2 và Enter

Cách làm: tìm cửa sổ fingerprint-chromium (đúng chrome.exe của FP_CHROME, tiêu đề có "Roblox"), lấy cửa sổ con
Chrome_RenderWidgetHostHWND (vùng hiển thị trang), click một chỗ trống để đặt điểm bắt đầu rồi đi bằng phím Tab:
  Month -> Day -> Year -> tên đăng nhập -> mật khẩu -> nút Female -> nút Male -> nút gửi
"""
import ctypes
import ctypes.wintypes as wt
import os
import random
import sys
import threading
import time

from gen_account import random_birthday, random_password, random_username

HERE = os.path.dirname(os.path.abspath(__file__))
FP_EXE = os.path.join(HERE, "fingerprint-chromium-main", "ungoogled-chromium_150.0.7871.186-1.1_windows_x64", "chrome.exe")

user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
user32.SetProcessDPIAware()
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x0200, 0x0201, 0x0202
WM_KEYDOWN, WM_KEYUP, WM_CHAR = 0x0100, 0x0101, 0x0102
VK = {"tab": 0x09, "enter": 0x0D, "back": 0x08, "space": 0x20}
CHAR = {"tab": "\t", "enter": "\r", "back": "\b", "space": " "}


class Win:
    """Một cửa sổ Chrome: gửi chuột/phím vào vùng trang của nó."""

    def __init__(self, top, rw):
        self.rw = top  # thông điệp gửi vào cửa sổ ngoài cùng (Chrome nhận input ở đây, click mới chuyển focus vào trang)
        pt = wt.POINT(0, 0)
        user32.MapWindowPoints(rw, top, ctypes.byref(pt), 1)
        self.ox, self.oy = pt.x, pt.y  # góc trái-trên vùng trang trong hệ tọa độ client của cửa sổ ngoài cùng
        self.pos = (random.randint(40, 200), random.randint(40, 200))  # vị trí chuột ảo trong trang

    # ---- chuột ----
    def _m(self, msg, x, y, flags=0):
        x, y = int(x + self.ox), int(y + self.oy)  # x, y: tọa độ trong trang
        user32.PostMessageW(self.rw, msg, flags, (y << 16) | (x & 0xFFFF))

    def move(self, tx, ty):
        """Đường cong có rung nhẹ, chậm đầu - nhanh giữa - chậm cuối."""
        sx, sy = self.pos
        n = random.randint(25, 45)
        bend = random.uniform(-80, 80)
        for k in range(1, n + 1):
            t = k / n
            e = t * t * (3 - 2 * t)
            off = bend * (1 - abs(2 * e - 1)) * 0.5
            self._m(WM_MOUSEMOVE, sx + (tx - sx) * e + off + random.uniform(-1.2, 1.2) * (1 - t),
                    sy + (ty - sy) * e + off * 0.6 + random.uniform(-1.2, 1.2) * (1 - t))
            time.sleep(random.uniform(0.008, 0.025))
        self._m(WM_MOUSEMOVE, tx, ty)
        self.pos = (tx, ty)

    def click(self, x, y):
        self.move(x, y)
        time.sleep(random.uniform(0.08, 0.25))
        self._m(WM_LBUTTONDOWN, x, y, 0x0001)
        time.sleep(random.uniform(0.05, 0.13))
        self._m(WM_LBUTTONUP, x, y)

    # ---- phím ----
    def _k(self, msg, vk, up=False, repeat=1):
        sc = user32.MapVirtualKeyW(vk, 0)
        lp = repeat | (sc << 16) | ((1 << 30) | (1 << 31) if up else 0)
        user32.PostMessageW(self.rw, msg, vk, lp)

    def tap(self, name):
        vk = VK[name]
        self._k(WM_KEYDOWN, vk)  # Chrome tự sinh WM_CHAR từ WM_KEYDOWN, không gửi thêm (sẽ bị gõ đôi)
        time.sleep(random.uniform(0.04, 0.11))
        self._k(WM_KEYUP, vk, up=True)

    def char(self, ch):
        vk = user32.VkKeyScanW(ord(ch)) & 0xFF
        if ch.islower() or ch.isdigit():  # chữ thường/số: phím xuống-lên, Chrome tự ra ký tự
            self._k(WM_KEYDOWN, vk)
            time.sleep(random.uniform(0.03, 0.08))
            self._k(WM_KEYUP, vk, up=True)
        else:  # chữ hoa/ký hiệu: trạng thái Shift không giả được qua thông điệp nên gửi thẳng ký tự
            user32.PostMessageW(self.rw, WM_CHAR, ord(ch), 1 | (user32.MapVirtualKeyW(vk, 0) << 16))
            time.sleep(random.uniform(0.03, 0.08))

    NEAR = {"a": "sq", "e": "wr", "i": "uo", "o": "ip", "n": "bm", "t": "ry", "s": "ad", "r": "et", "l": "k", "u": "yi"}

    def type(self, text, typo=True, fast=False):
        """Gõ từng phím, nhịp không đều; thỉnh thoảng gõ nhầm phím kề bên rồi xóa. fast: nhịp đủ nhanh cho gõ-tìm trong <select>."""
        speed = random.uniform(0.6, 1.4)
        for i, ch in enumerate(text):
            if typo and not fast and i > 1 and ch.lower() in self.NEAR and random.random() < 0.04:
                self.char(random.choice(self.NEAR[ch.lower()]))
                time.sleep(random.uniform(0.15, 0.4) * speed)
                self.tap("back")
                time.sleep(random.uniform(0.08, 0.25) * speed)
            self.char(ch)
            if fast:
                time.sleep(random.uniform(0.08, 0.2))
            else:
                d = random.gauss(0.11, 0.04) * speed + (random.uniform(0.2, 0.6) if random.random() < 0.08 else 0)
                time.sleep(max(0.03, d))


SHOTS = None  # thư mục lưu ảnh chụp từng bước để gỡ lỗi (None = không chụp); đặt gen_account_os.SHOTS = "đường dẫn"


def shot(top, label):
    """Chụp vùng cửa sổ trình duyệt vào SHOTS/<giờ>_<vị trí cửa sổ>_<bước>.png (chỉ để gỡ lỗi)."""
    if not SHOTS:
        return
    try:
        import mss
        import mss.tools
        rc = wt.RECT()
        user32.GetWindowRect(top, ctypes.byref(rc))
        os.makedirs(SHOTS, exist_ok=True)
        with mss.mss() as m:
            im = m.grab({"left": rc.left, "top": rc.top, "width": rc.right - rc.left, "height": rc.bottom - rc.top})
            mss.tools.to_png(im.rgb, im.size, output=os.path.join(SHOTS, f"{time.strftime('%H%M%S')}_x{rc.left}y{rc.top}_{label}.png"))
    except Exception as e:
        print("[shot] lỗi:", e)


_LOCK = threading.Lock()  # chỉ một cửa sổ được fill tại một thời điểm (chỉ cửa sổ đang active mới nhận focus trang đúng)


def bring_front(hwnd):
    """Đưa cửa sổ lên trên cùng và active (nhấn Alt để Windows cho phép đổi cửa sổ nền)."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)
    for _ in range(10):
        if user32.GetForegroundWindow() == hwnd:
            return True
        time.sleep(0.1)
    return False


def is_form_a(rw):
    """Roblox trả về 2 biến thể form: A ("SIGN UP AND START HAVING FUN!", có nút trắng "Log In" ở góc phải trên, ô mật khẩu ngay bước 1)
    và B ("Create account", không có nút đó, mật khẩu ở bước 2). Nhận biết bằng màu pixel vùng nút Log In (cửa sổ phải đang hiện, không bị che)."""
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(rw, ctypes.byref(pt))
    gdi32 = ctypes.windll.gdi32
    gdi32.GetPixel.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    hdc = user32.GetDC(0)
    white = total = 0
    for x in range(455, 582, 9):
        for y in range(26, 47, 5):
            c = gdi32.GetPixel(hdc, pt.x + x, pt.y + y) & 0xFFFFFF
            total += 1
            white += (c & 255) > 225 and ((c >> 8) & 255) > 225 and ((c >> 16) & 255) > 225
    user32.ReleaseDC(0, hdc)
    return white / total > 0.6


def pause(a=0.4, b=1.2):
    time.sleep(random.uniform(a, b))


# ---------- tìm cửa sổ ----------
def exe_of(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    buf, n = ctypes.create_unicode_buffer(1024), wt.DWORD(1024)
    kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
    kernel32.CloseHandle(h)
    return buf.value


def title_of(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def find_window(pos=None):
    """Cửa sổ fingerprint-chromium có tiêu đề 'Roblox'; pos=(x, y) thì chỉ lấy cửa sổ có góc trái-trên đúng vị trí đó (phân biệt các luồng)."""
    found = []
    rc = wt.RECT()

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) and "roblox" in title_of(hwnd).lower() \
                and os.path.normcase(exe_of(hwnd)) == os.path.normcase(FP_EXE):
            user32.GetWindowRect(hwnd, ctypes.byref(rc))
            if pos is None or (abs(rc.left - pos[0]) <= 8 and abs(rc.top - pos[1]) <= 8):
                found.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else None


def find_render_widget(top):
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        if buf.value == "Chrome_RenderWidgetHostHWND":
            found.append(hwnd)
        return True

    user32.EnumChildWindows(top, cb, 0)
    return found[0] if found else None


def fill_window(pos=None, submit=True):
    """Điền form CreateAccount (bước 1, gửi, bước 2) cho cửa sổ trình duyệt; trả về (tên, mật khẩu). Hàm chạy chặn (time.sleep) nên gọi qua asyncio.to_thread."""
    top = find_window(pos)
    if not top:
        raise RuntimeError("Không thấy cửa sổ fingerprint-chromium có tiêu đề 'Roblox' (mở trang CreateAccount trước).")
    with _LOCK:
        if not bring_front(top):
            print("Cảnh báo: không đưa được cửa sổ lên trên cùng, vẫn thử điền")
        pause(0.4, 0.9)
        return _fill_locked(top, submit)


def _fill_locked(top, submit):
    shot(top, "00_truoc")
    rw = find_render_widget(top)
    if not rw:
        raise RuntimeError("Không thấy vùng hiển thị trang (Chrome_RenderWidgetHostHWND).")
    w = Win(top, rw)
    name, pw, bd = random_username(), random_password(), random_birthday()
    print("Tên:", name, "| Mật khẩu:", pw, "| Ngày sinh:", bd.strftime("%d/%m/%Y"))

    # cửa sổ không phải cửa sổ đang active thì click giả không chuyển focus vào trang (phím sẽ rơi vào thanh địa chỉ) -> báo cho Chrome biết cửa sổ đã được kích hoạt
    for msg, wp in ((0x0086, 1), (0x0006, 1), (0x0007, 0)):  # WM_NCACTIVATE, WM_ACTIVATE(WA_ACTIVE), WM_SETFOCUS
        user32.PostMessageW(top, msg, wp, 0)
        time.sleep(0.15)
    # đặt điểm bắt đầu Tab: click chỗ trống bên trái trang, dưới thanh đầu trang -> Tab kế tiếp là ô Month
    w.click(random.uniform(12, 30), random.uniform(95, 115))
    pause(0.6, 1.4)
    for _ in range(random.randint(1, 2)):  # đọc trang một lúc
        w.move(random.uniform(150, 450), random.uniform(120, 300))
        pause(0.4, 1.0)

    shot(top, "01_sau_click")
    w.tap("tab"); pause(0.3, 0.7)
    form_a = is_form_a(rw)
    print("Biến thể form:", "A (có mật khẩu ở bước 1)" if form_a else "B (mật khẩu ở bước 2)")
    def pick(label):
        """A: <select> thường, gõ nhãn là chọn. B: dropdown tùy biến (radix): Enter mở danh sách, gõ nhãn để nhảy tới mục, Enter chốt."""
        if form_a:
            w.type(label, fast=True)
        else:
            w.tap("enter"); pause(0.5, 0.9)
            w.type(label, fast=True); pause(0.3, 0.6)
            w.tap("enter"); pause(0.4, 0.8)
        pause()

    pick(bd.strftime("%B"))                                 # Month
    shot(top, "02_month")
    w.tap("tab"); pause(0.3, 0.7)
    pick(f"{bd.day:02d}")                                   # Day
    w.tap("tab"); pause(0.3, 0.7)
    pick(str(bd.year))                                      # Year
    shot(top, "03_ngay_sinh")
    w.tap("tab"); pause(0.3, 0.8)
    w.type(name); pause(0.8, 1.6)                           # tên đăng nhập
    shot(top, "04_username")
    if form_a:
        w.tap("tab"); pause(0.3, 0.8)
        w.type(pw); pause(0.8, 1.6)                         # mật khẩu
        shot(top, "05_password")
    if form_a:
        # form A chỉ cho bấm Sign Up khi đã chọn giới tính; nút Sign Up nằm sau Female, Male, Terms, Privacy trong thứ tự Tab
        # (bị bỏ qua khi còn mờ do Roblox đang kiểm tra tên -> chờ vài giây cho nó sáng lên)
        gender = random.choice(["Female", "Male"])
        w.tap("tab"); pause(0.3, 0.7)                       # nút Female
        if gender == "Male":
            w.tap("tab"); pause(0.3, 0.7)                   # nút Male
        w.tap("enter")
        time.sleep(0.15)
        user32.PostMessageW(w.rw, WM_CHAR, 13, 1 | (user32.MapVirtualKeyW(VK["enter"], 0) << 16))  # keypress Enter -> kích hoạt nút
        pause(3.5, 5)
        shot(top, "06_gender")
        if submit:
            for _ in range(3 if gender == "Male" else 4):   # (Male) -> Terms -> Privacy -> Sign Up
                w.tap("tab"); pause(0.3, 0.6)
            shot(top, "06b_truoc_signup")
    # form B: giới tính là tùy chọn, Enter trong ô username = gửi form
    if submit:
        shot(top, "07_truoc_gui")
        w.tap("enter")
        print("Đã gửi bước 1, chờ bước 2...")
    else:
        print("Đã điền bước 1.")
        return name, pw
    pause(5, 7)
    shot(top, "08_buoc2")
    # bước 2 ("Hi <tên> / Choose how you sign in"): click thẳng vào ô mật khẩu (không phụ thuộc thứ tự Tab)
    w.click(random.uniform(170, 330), random.uniform(262, 276))
    pause(0.4, 0.9)
    w.type(pw); pause(0.8, 1.6)                             # nhập mật khẩu
    shot(top, "09_pw2")
    w.tap("enter")                                          # Enter trong ô mật khẩu = Add password
    pause(2, 3)
    shot(top, "10_sau_add")
    print("Đã nhập mật khẩu bước 2 và Enter.")
    return name, pw


async def fill_tab_os(pos=None, submit=True):
    """Bản async cho worker (không chặn vòng lặp sự kiện)."""
    import asyncio
    return await asyncio.to_thread(fill_window, pos, submit)


def main():
    try:
        fill_window(submit="--submit" in sys.argv)
    except RuntimeError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
