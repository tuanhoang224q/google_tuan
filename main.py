"""Chạy: py main.py | py main.py US:Miami "US-FL#115" JP | py main.py list [scrape]"""
import asyncio
import os
import sys

import vpn_core
import worker
from vpn_core import master_dir, make_master, read_accounts
from bridge_loader import start_bridge_server, stop_bridge_server

# ---- Cấu hình mặc định: muốn đổi thì sửa tại đây ----
PROFILE_MODE = "copy"  # keep = giữ profile cố định | new = profile mới rồi xóa sau khi chạy | copy = profile mới sao chép đăng nhập từ profile gốc
FILL_MODE = "bridge"   # playwright = gen_account (CDP) | os = gen_account_os (PostMessage) | bridge = gen_account_bridge (chrome-mcp-bridge-v3)
# (có thể ghi đè FILL_MODE cho một lần chạy bằng cờ: py main.py --fill os)


def ask_int(label, default, noninteractive=None):
    """Hỏi số nguyên >= 1; Enter để dùng mặc định. Không phải terminal thì không hỏi, dùng noninteractive nếu có (không thì default)."""
    if noninteractive is not None and not sys.stdin.isatty():
        return noninteractive
    try:
        raw = input(f"Nhập {label} (mặc định {default}): ").strip() if sys.stdin.isatty() else ""
    except EOFError:
        raw = ""
    if not raw:
        return default
    if not raw.isdigit() or int(raw) < 1:
        sys.exit(f"{label.capitalize()} phải là số nguyên >= 1.")
    return int(raw)


def check_accounts(n_threads):
    """Chọn các tài khoản Proton dùng cho n luồng (mỗi tài khoản nhận tối đa số luồng ở cột 3 của proton_acc.txt)."""
    worker.ACCOUNTS = read_accounts()
    capacity = sum(acc[2] for acc in worker.ACCOUNTS)
    if n_threads > capacity:
        sys.exit(f"Cần {n_threads} luồng nhưng proton_acc.txt chỉ cho tối đa {capacity} luồng "
                 f"(cột 3 mỗi tài khoản là số luồng tối đa).")
    used, left = [], n_threads
    for acc in worker.ACCOUNTS:
        if left <= 0:
            break
        used.append(acc)
        left -= acc[2]
    return used


async def run(used):
    if worker.MODE == "copy":  # tài khoản nào chưa có profile gốc thì đăng nhập một lần trước
        for acc in used:
            if not os.path.exists(master_dir(acc[0])):
                print(f"Chưa có profile gốc cho {acc[0]}, đang đăng nhập...")
                if not await make_master(acc):
                    sys.exit(f"Đăng nhập Proton {acc[0]} không thành công, không tạo được profile gốc.")
    await vpn_core.main()


if __name__ == "__main__":
    a = sys.argv[1:]
    if "--stop-at-fill" in a:  # chạy tới trang CreateAccount rồi dừng, không điền form
        a.remove("--stop-at-fill")
        worker.STOP_AT_FILL = True
    fill_arg = FILL_MODE
    if "--fill" in a:
        i = a.index("--fill")
        fill_arg = a[i + 1] if i + 1 < len(a) else None
        del a[i:i + 2]
        if fill_arg not in ("playwright", "os", "bridge"):
            sys.exit("--fill chỉ nhận: playwright (gen_account) | os (gen_account_os) | bridge (gen_account_bridge)")
    repeat_arg = None  # --repeat N: số lần lặp mỗi luồng, khỏi phải nhập tay
    if "--repeat" in a:
        i = a.index("--repeat")
        try:
            repeat_arg = int(a[i + 1])
            assert repeat_arg >= 1
        except (IndexError, ValueError, AssertionError):
            sys.exit("--repeat cần một số nguyên >= 1, ví dụ: py main.py US US --repeat 2")
        del a[i:i + 2]
    if a[:1] != ["list"]:
        if PROFILE_MODE not in ("keep", "new", "copy") or fill_arg not in ("playwright", "os", "bridge"):
            sys.exit("PROFILE_MODE phải là keep|new|copy và FILL_MODE phải là playwright|os|bridge (sửa ở đầu main.py)")
        worker.MODE = PROFILE_MODE
        worker.EPHEMERAL = PROFILE_MODE != "keep"
        worker.FILL = fill_arg
        print(f"[cấu hình] profile={PROFILE_MODE}, cách điền={fill_arg}")
        if not a:
            vpn_core.THREADS = ask_int("số luồng", vpn_core.THREADS)
            if vpn_core.THREADS > 6:
                print("Lưu ý: lưới chỉ có 6 ô, các cửa sổ thừa sẽ chồng lên nhau.")
        # không có terminal và không có --repeat thì chỉ lặp 1 lần (không ngầm chạy 10 lần)
        worker.REPEAT = repeat_arg or ask_int("số lần lặp mỗi luồng", worker.REPEAT, noninteractive=1)
        n_threads = len(a) if a else vpn_core.THREADS  # chọn tay: mỗi tham số là 1 luồng
        used = check_accounts(n_threads)
        if start_bridge_server():
            print("[bridge] chrome-mcp-bridge-v3: server đang chạy (ws 8765, điều khiển 8766)")
        a = ["run"] + a
    else:
        used = None
    sys.argv = ["vpn_core.py"] + a
    try:
        if used is not None:
            asyncio.run(run(used))
        else:
            asyncio.run(vpn_core.main())
    finally:
        stop_bridge_server()  # chỉ tắt server do main.py khởi chạy
