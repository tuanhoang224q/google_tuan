import os
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))


def acc_file():
    """File của ngày hôm nay: roblox_accounts_DD-MM-YYYY.txt."""
    return os.path.join(HERE, "output", f"roblox_accounts_{date.today():%d-%m-%Y}.txt")


def save_account(username, password, path=None, cookie=None):
    """Ghi `username|password`; có cookie thì ghi/cập nhật thành `username|password|cookie` (cùng một dòng)."""
    path = path or acc_file()
    line = f"{username}|{password}" + (f"|{cookie}" if cookie else "")
    old = open(path, encoding="utf-8").read() if os.path.exists(path) else ""
    lines = old.splitlines()
    if line in (l.strip() for l in lines):
        return False
    if cookie:  # nối cookie vào dòng của tài khoản này nếu đã có
        for i, l in enumerate(lines):
            if l.startswith(f"{username}|{password}"):
                lines[i] = line
                open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
                return True
    prefix = "\n" if old and not old.endswith(("\n", "\r")) else ""
    with open(path, "a", encoding="utf-8") as f:
        f.write(prefix + line + "\n")
    return True


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) == 3:
        print("Đã ghi" if save_account(sys.argv[1], sys.argv[2]) else "Đã có sẵn, bỏ qua")
    else:
        print("Dùng: py save_account.py <username> <password>")
