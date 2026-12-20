"""Điền bước 1 của form CreateAccount (form B) qua chrome-mcp-bridge-v3.

  python gen_account_bridge.py            -> điền tab đang kết nối với bridge (không bấm gì thêm)

Bridge phải đang chạy (`main.py` tự bật, hoặc `python chrome-mcp-bridge-v3/bridge.py serve`) và extension đã nối với tab CreateAccount.
Giới hạn của bridge (đặt trong extension, không sửa ở đây):
  - nhiều cửa sổ nối cùng lúc được; chọn cửa sổ theo vị trí (pos), xem find_client
  - sự kiện giả (isTrusted=false)
  - nút type=submit chỉ bấm được khi lệnh truyền allow_submit:true (fill_bridge tự truyền)
"""
import asyncio
import json
import os
import random
import sys
import time
import urllib.request

from gen_account import random_birthday, random_password, random_username

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE_DIR = os.path.join(HERE, "chrome-mcp-bridge-v3")
CTL_PORT = int(os.environ.get("BRIDGE_CTL_PORT", "8766"))
USER_SEL = "#signup-username"
GENDER_SEL = "[aria-labelledby=signup-v2-gender-label] button:nth-of-type({n})"  # 1 = Female, 2 = Male


class BridgeError(RuntimeError):
    pass


def _token():
    token = os.environ.get("BRIDGE_TOKEN")
    if not token:
        with open(os.path.join(BRIDGE_DIR, ".token"), encoding="utf-8") as f:
            token = f.read().strip()
    return token


def call(op, client=None, **args):
    """Gửi một lệnh tới cổng điều khiển của bridge; trả về result, lỗi thì ném BridgeError.
    client: id cửa sổ (xem find_client); bỏ trống khi chỉ có một cửa sổ kết nối."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{CTL_PORT}/", method="POST",
        data=json.dumps({"op": op, "args": args, "client": client}).encode("utf-8"),
        headers={"X-Bridge-Token": _token(), "Content-Type": "application/json"})
    try:
        out = json.loads(urllib.request.urlopen(req, timeout=25).read())
    except OSError as e:
        raise BridgeError(f"Không nối được cổng điều khiển bridge 127.0.0.1:{CTL_PORT} ({e})") from e
    if not out.get("ok"):
        raise BridgeError(f"{op}: {out.get('error')}")
    return out.get("result")


def find_client(pos=None, wait=30):
    """Id client (cửa sổ Chrome) có góc trái-trên gần pos=(x, y) nhất (sai số 16px, như find_window của gen_account_os).
    pos=None: dùng client duy nhất đang kết nối. Chờ tối đa `wait` giây cho extension kết nối."""
    end = time.time() + wait
    while True:
        clients = call("status").get("clients", [])
        if pos is None:
            if len(clients) == 1:
                return clients[0]["id"]
        else:
            for c in clients:
                w = c.get("window") or {}
                if abs(w.get("left", 10**6) - pos[0]) <= 16 and abs(w.get("top", 10**6) - pos[1]) <= 16:
                    return c["id"]
        if time.time() >= end:
            raise BridgeError(f"Không thấy cửa sổ bridge tại {pos} (đang có: {[c.get('window') for c in clients]})")
        time.sleep(1)


def _pause(a=0.4, b=1.2):
    time.sleep(random.uniform(a, b))


def _errors(client=None):
    """Số thông báo lỗi (role=alert) đang hiện trên form."""
    res = call("query_elements", client, selector='[role="alert"]', limit=10) or {}
    return sum(1 for e in res.get("elements", []) if e.get("visible"))


def click_continue(client=None):
    """Bấm nút Continue (type=submit) ở bước 1; cần extension đã nạp bản có hỗ trợ allow_submit."""
    # selector phải khớp đúng 1 phần tử: trang còn nút "Add password" (type=submit, đang ẩn) nên phải lọc theo aria-label
    return call("click", client, selector='button[type=submit][aria-label="Continue"]', allow_submit=True)


PW_SEL = "#signup-password, #signup-v2-password"


def fill_password(pw, client=None):
    """Điền ô mật khẩu. Trả về True nếu ô nhận đúng giá trị, False nếu ô chưa có/đang ẩn."""
    try:
        res = call("fill_form", client, fields={PW_SEL: pw})
    except BridgeError:
        return False
    return bool(res and res["fields"] and res["fields"][0].get("accepted"))


def _need(res, what):
    """Lỗi từ trang (selector không khớp đúng 1 phần tử, phần tử bị chặn...) được extension trả về dưới dạng null."""
    if res is None:
        raise BridgeError(f"Trang/extension từ chối lệnh: {what}")
    return res


def _is_form_a(cl):
    """Form A (cũ): <select id=MonthDropdown> nằm ngay trên trang, mật khẩu ở bước 1. Form B (mới): select nằm trong #MonthDropdown."""
    return bool(call("query_elements", cl, selector="select#MonthDropdown", limit=1)["count"])


def _visible(cl, selector):
    els = call("query_elements", cl, selector=selector, limit=5)["elements"]
    return any(e["visible"] for e in els)


def submit_final(cl, form_a, pw):
    """Bấm nút gửi cuối: form A = Sign Up (#signup-button), form B = Add password. Form A xong có thể còn trang
    "Add password" (nhập lại mật khẩu) thì xử lý luôn. Trả về True nếu đã bấm."""
    add = 'button[type=submit][aria-label="Add password"]'
    if form_a:
        for _ in range(10):  # Sign Up mờ cho tới khi Roblox kiểm tra xong tên + đã chọn giới tính
            res = call("click", cl, selector="#signup-button")
            if res:
                break
            time.sleep(1)
        else:
            return False
        time.sleep(4)
        if _visible(cl, add):  # form cũ: sau Sign Up còn sang trang mật khẩu
            fill_password(pw, cl)
            _pause()
            call("click", cl, selector=add, allow_submit=True)
        return True
    for _ in range(10):
        res = call("click", cl, selector=add, allow_submit=True)
        if res:
            return True
        time.sleep(1)
    return False


def fill_bridge(birthday=None, gender=None, tries=3, pos=None, submit=True):
    """Điền form CreateAccount (cả form A và B) qua bridge; submit=True thì bấm luôn nút gửi cuối (Sign Up / Add password).
    - Form B: ngày sinh, username, giới tính -> Continue -> mật khẩu ở bước 2 -> Add password.
    - Form A: ngày sinh, username, mật khẩu, giới tính -> Sign Up.
    Trả về dict {name, password, password_filled, birthday, gender, form}."""
    cl = find_client(pos)  # pos=(x, y) góc trái-trên cửa sổ của luồng; None nếu chỉ có một cửa sổ
    info = call("page_info", cl)
    if "CreateAccount" not in info.get("path", ""):
        raise BridgeError(f"Tab đang ở {info.get('origin')}{info.get('path')}, không phải CreateAccount")
    form_a = _is_form_a(cl)
    pw = random_password()
    pw_ok = False

    bd = birthday or random_birthday()
    for key, val in (("Month", bd.strftime("%B")), ("Day", f"{bd.day:02d}"), ("Year", str(bd.year))):
        sel = f"select#{key}Dropdown" if form_a else f"#{key}Dropdown select"
        res = _need(call("select_option", cl, selector=sel, value=val), f"chọn {key} = {val} ({sel})")
        if not res.get("selected"):
            raise BridgeError(f"Không chọn được {key} = {val}")
        _pause()

    name = None
    for attempt in range(1, tries + 1):  # có chữ đỏ (tên không hợp lệ) thì sinh tên khác
        name = random_username()
        res = _need(call("fill_form", cl, fields={USER_SEL: name}), f"điền {USER_SEL}")
        if not res["fields"] or not res["fields"][0].get("accepted"):
            raise BridgeError(f"Không điền được {USER_SEL}")
        time.sleep(2)  # chờ Roblox kiểm tra tên
        n_err = _errors(cl)
        if not n_err:
            break
        print(f"Lỗi đỏ (lần {attempt}): {n_err} thông báo")
    else:
        raise BridgeError("Roblox vẫn báo lỗi sau %d lần đổi tên" % tries)

    if form_a:  # form A có ô mật khẩu ngay bước 1
        _pause()
        pw_ok = fill_password(pw, cl)
        if not pw_ok:
            raise BridgeError("Không điền được mật khẩu ở form A (extension đã nạp bản mới chưa?)")

    gender = gender or random.choice(["Female", "Male"])
    _pause()
    gsel = f"#{gender}Button" if form_a else GENDER_SEL.format(n=1 if gender == "Female" else 2)
    _need(call("click", cl, selector=gsel), f"chọn giới tính ({gsel})")

    if not form_a:  # form B: Continue -> bước 2 -> điền mật khẩu
        _pause(1, 2)
        _need(click_continue(cl), "bấm Continue")
        for _ in range(15):  # chờ ô mật khẩu của bước 2 hiện ra
            time.sleep(1)
            if fill_password(pw, cl):
                pw_ok = True
                break
    print("Form:", "A" if form_a else "B")
    print("Tên:", name)
    print("Ngày sinh:", bd.strftime("%d/%m/%Y"))
    print("Giới tính:", gender)
    print("Mật khẩu:", pw, "(đã điền)" if pw_ok else "(KHÔNG điền được)")
    sent = False
    if submit:
        if not pw_ok:  # chưa điền đủ mật khẩu thì KHÔNG bấm gửi (tránh rơi vào passkey)
            raise BridgeError("Chưa điền được mật khẩu, không bấm nút gửi")
        _pause(1, 2)
        sent = submit_final(cl, form_a, pw)
        print("Bấm nút gửi cuối:", sent)
        if not sent:
            raise BridgeError("Không bấm được Sign Up / Add password")
    return {"submitted": sent, "name": name, "password": pw, "password_filled": pw_ok, "birthday": bd, "gender": gender,
            "form": "A" if form_a else "B"}


async def fill_tab_bridge(birthday=None, gender=None, pos=None, submit=True):
    """Bản async cho worker (hàm trên chặn nên chạy trong thread). pos: góc trái-trên cửa sổ của luồng."""
    return await asyncio.to_thread(fill_bridge, birthday, gender, 3, pos, submit)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        fill_bridge()
    except BridgeError as e:
        sys.exit(str(e))
