"""Nạp extension chrome-mcp-bridge-v3 cùng lúc với Proton VPN khi main mở trình duyệt.

    from bridge_loader import extension_args, start_bridge_server
    args = extension_args(proton_ext_dir)   # -> ["--disable-extensions-except=...", "--load-extension=..."]
    start_bridge_server()                   # (tuỳ chọn) chạy `bridge.py serve` nền để extension có chỗ kết nối
"""
import os
import socket
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BRIDGE_DIR = os.path.join(HERE, "chrome-mcp-bridge-v3")
BRIDGE_EXT = os.path.join(BRIDGE_DIR, "extension")
LOAD_BRIDGE = True  # False = không nạp bridge
WS_PORT = int(os.environ.get("BRIDGE_PORT", "8765"))

_server = None
_job = None


def _kill_on_exit_job():
    """Job Object của Windows: khi tiến trình cha chết (kể cả bị kill cưỡng bức) Windows tự tắt mọi tiến trình con trong job."""
    global _job
    if _job is not None or os.name != "nt":
        return _job
    import ctypes
    from ctypes import wintypes as wt

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f")]

    class EXT(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wt.HANDLE
    k32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    k32.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
    job = k32.CreateJobObjectW(None, None)
    info = EXT()
    info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not job or not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        return None
    _job = (k32, job)  # giữ handle sống đến khi tiến trình thoát
    return _job


def sync_extension_version():
    """Chrome giữ bản service worker cũ của extension giải nén nếu manifest không đổi. Hàm này đặt `version` trong
    manifest.json theo hash nội dung extension: file nào đổi thì version đổi -> Chrome nạp bản mới. Trả về version."""
    import hashlib
    import re
    mf = os.path.join(BRIDGE_EXT, "manifest.json")
    text = open(mf, encoding="utf-8").read()
    h = hashlib.sha256()
    h.update(re.sub(r'"version"\s*:\s*"[^"]*"', "", text).encode())
    for name in sorted(os.listdir(BRIDGE_EXT)):
        path = os.path.join(BRIDGE_EXT, name)
        if name != "manifest.json" and os.path.isfile(path):
            h.update(name.encode())
            h.update(open(path, "rb").read())
    d = h.hexdigest()
    version = f"3.{int(d[:4], 16)}.{int(d[4:8], 16)}"  # mỗi phần <= 65535 theo luật version của Chrome
    new = re.sub(r'("version"\s*:\s*")[^"]*(")', lambda m: m.group(1) + version + m.group(2), text, count=1)
    if new != text:
        open(mf, "w", encoding="utf-8").write(new)
    return version


def prepare_profile(prof):
    """Gọi trước khi mở Chrome với profile `prof`. Chrome lưu service worker của extension trong profile (Default/Service Worker)
    và dùng lại bản cũ dù file background.js đã đổi. Nếu extension khác lần trước (version khác) thì xóa bản lưu đó để Chrome
    nạp bản mới; extension không đổi thì giữ nguyên, không làm gì. Chỉ xóa cache service worker, không đụng đăng nhập/cookie."""
    if not (LOAD_BRIDGE and bridge_available()):
        return False
    import shutil
    version = sync_extension_version()
    marker = os.path.join(prof, ".bridge_version")
    try:
        old = open(marker, encoding="utf-8").read().strip()
    except OSError:
        old = ""
    if old == version:
        return False
    shutil.rmtree(os.path.join(prof, "Default", "Service Worker"), ignore_errors=True)
    os.makedirs(prof, exist_ok=True)
    open(marker, "w", encoding="utf-8").write(version)
    return True


def bridge_available():
    return os.path.isfile(os.path.join(BRIDGE_EXT, "manifest.json"))


def extension_args(*other_exts):
    """Cờ Chrome nạp các extension khác (vd Proton VPN) và, nếu LOAD_BRIDGE, cả chrome-mcp-bridge-v3."""
    exts = [e for e in other_exts if e]
    if LOAD_BRIDGE and bridge_available():
        sync_extension_version()  # luôn nạp bản mới nhất của extension
        exts.append(BRIDGE_EXT)
    joined = ",".join(exts)
    return [f"--disable-extensions-except={joined}", f"--load-extension={joined}"]


def _port_open(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def start_bridge_server():
    """Chạy `bridge.py serve` ở nền nếu chưa có (cổng 8765 WebSocket, 8766 điều khiển). Trả về True nếu đang chạy."""
    global _server
    if not (LOAD_BRIDGE and bridge_available()):
        return False
    if _port_open(WS_PORT):
        return True
    py = os.path.join(BRIDGE_DIR, ".venv", "Scripts", "python.exe")
    if not os.path.isfile(py):
        py = sys.executable
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    _server = subprocess.Popen([py, "bridge.py", "serve"], cwd=BRIDGE_DIR, creationflags=flags,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:  # gắn server vào job: main.py chết đột ngột thì server cũng bị Windows tắt theo
        j = _kill_on_exit_job()
        if j:
            j[0].AssignProcessToJobObject(j[1], int(_server._handle))
    except Exception:
        pass
    return True


def stop_bridge_server():
    """Chỉ tắt server do chính file này khởi chạy."""
    global _server
    if _server is not None and _server.poll() is None:
        _server.terminate()
    _server = None
