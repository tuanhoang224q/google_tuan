import shutil
import uuid
from datetime import datetime
from urllib.parse import urlparse

from gen_account import fill_tab
from gen_account_os import fill_tab_os
from gen_account_bridge import fill_tab_bridge
from save_account import save_account
from press_hold import press_and_hold, wait_press_and_hold
from vpn_core import *

WAIT = 300  # giây chờ bạn giải captcha
EPHEMERAL = False  # True: mỗi luồng dùng profile mới, chạy xong xóa (main.py đặt giá trị này)
FILL = "playwright"  # cách điền form: playwright = gen_account.fill_tab (qua CDP) | os = gen_account_os (PostMessage vào cửa sổ, không CDP) | bridge = gen_account_bridge.fill_tab_bridge (chrome-mcp-bridge-v3; main.py đặt giá trị này)
STOP_AT_FILL = False  # True (main.py --stop-at-fill): dừng ở trang CreateAccount, KHÔNG điền form, giữ cửa sổ để test tay
MODE = "keep"  # keep: profile cố định | new: profile mới, chạy xong xóa | copy: profile mới sao chép từ profile gốc đã đăng nhập
ACCOUNTS = []  # tài khoản Proton [user, pass, số luồng tối đa] (main.py nạp từ proton_acc.txt)


def account_for(idx):
    """Tài khoản của luồng idx: lấp đầy từng tài khoản theo số luồng tối đa của nó."""
    if not ACCOUNTS:
        return None
    left = idx
    for acc in ACCOUNTS:
        if left <= acc[2]:
            return acc
        left -= acc[2]
    raise RuntimeError(f"Không đủ tài khoản Proton cho luồng {idx}")
BLOCKED_HOST = "roblox.cn"  # Roblox chuyển trang sang đây = IP (và cả nước đó) bị chặn
WEB_ORIGINS = [  # dữ liệu web các trang đăng ký (không đụng tới Proton)
    "https://www.roblox.com", "https://roblox.com", "https://www.roblox.cn", "https://roblox.cn",
    "https://api.ipify.org", "https://accounts.google.com", "https://www.google.com",
]


def tile_pos(idx):
    """Góc trái-trên (x, y) của cửa sổ luồng idx trên lưới (theo tile_args của vpn_core)."""
    x, y = tile_args(idx)[0].split("=")[1].split(",")
    return int(x), int(y)


async def clear_web_data(browser):
    """Xóa dữ liệu duyệt web (cache, cookie, localStorage, IndexedDB...) của các trang đăng ký qua CDP."""
    # dùng tab trắng riêng: pages[0] có thể là tab popup Proton vừa đóng nên CDP lỗi (trước đây lỗi bị nuốt im lặng)
    page = await browser.new_page()
    calls = [("Network.clearBrowserCache", {}), ("Network.clearBrowserCookies", {})]
    calls += [("Storage.clearDataForOrigin", dict(origin=o, storageTypes="all")) for o in WEB_ORIGINS]
    for method, params in calls:
        try:
            await cdp(page, method, **params)
        except Exception as e:
            print(f"[clear_web_data] {method} {params.get('origin', '')} lỗi: {e!r}"[:200])
    try:
        await browser.clear_cookies()  # chắc chắn xóa cookie dù CDP lỗi
    except Exception as e:
        print(f"[clear_web_data] clear_cookies lỗi: {e!r}"[:200])
    left = await browser.cookies()
    if left:
        print(f"[clear_web_data] cảnh báo: còn {len(left)} cookie: {sorted({c['domain'] for c in left})}")
    if len(browser.pages) > 1:  # đóng tab trắng; nếu là tab duy nhất thì giữ lại để cửa sổ không tắt
        await page.close()


def clear_history(prof):
    """CDP không xóa được lịch sử duyệt web: xóa file lịch sử khi trình duyệt của profile chưa mở."""
    for name in ("History", "History-journal", "Visited Links"):
        with suppress(OSError):
            os.remove(os.path.join(prof, "Default", name))


def banned_ips():
    if not os.path.exists(BANNED_FILE):
        return set()
    return {l.split("|")[2].strip() for l in open(BANNED_FILE, encoding="utf-8") if l.count("|") >= 3}


def stop_if_blocked(page, tag, code, ip, i):
    """Nếu trang đã bị chuyển sang roblox.cn: ghi IP vào danh sách cấm, trả về True để luồng dừng."""
    host = urlparse(page.url).hostname or ""
    if host != BLOCKED_HOST and not host.endswith("." + BLOCKED_HOST):
        return False
    with open(BANNED_FILE, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%d/%m/%Y %H:%M:%S}|{code}|{ip}|chuyển sang {host}\n")
    print(f"[{tag}] lần {i}: bị chuyển sang {host} -> cấm IP {ip}, dừng luồng")
    return True


async def worker(idx, code, name, city=None, server=None):
    tag = f"luồng {idx} {code}-{name}" + (f"/{city}" if city else "") + (f"/{server}" if server else "")
    if code in banned_codes():  # nước đã bị cấm -> không kết nối
        print(f"[{tag}] nước {code} đã bị cấm, bỏ qua")
        return
    pacc = account_for(idx)  # tài khoản Proton của luồng này
    prof = os.path.join(PROFILES, f"tmp_{uuid.uuid4().hex[:8]}" if EPHEMERAL else f"p{idx}")
    if MODE == "copy":  # sao chép profile gốc đã đăng nhập -> không cần đăng nhập lại
        copy_master(master_dir(pacc[0]), prof)
    clear_history(prof)  # trước khi mở trình duyệt (sau khi copy profile gốc nếu là mode copy)
    locale, seed = None, new_seed(idx)  # 1 seed cho cả lần chạy của luồng
    if USE_FINGERPRINT and LOCALE_FROM_IP:  # lần 1: đăng nhập + kết nối VPN để biết IP -> múi giờ; lần 2: mở lại với đúng múi giờ
        b0 = await start_browser(idx, prof, code, seed=seed, headless=HEADLESS_LOCALE)
        try:
            locale = await detect_locale(b0, tag, pacc, code, city, server)
        finally:
            await b0.close()
    browser = await start_browser(idx, prof, code, locale, seed)
    try:
        await clear_web_data(browser)  # mỗi lần chạy bắt đầu với trình duyệt sạch
        if not await ensure_login(browser, tag, pacc):
            return
        for i in range(1, REPEAT + 1):
            page = hold = None
            try:
                if not await ensure_login(browser, tag, pacc):  # chưa đăng nhập Proton (hoặc phiên đã hết) thì đăng nhập lại
                    print(f"[{tag}] lần {i}: đăng nhập Proton lỗi, bỏ qua")
                    continue
                if not await connect_target(browser, code, city, server):
                    print(f"[{tag}] lần {i}: kết nối VPN không thành công")
                    continue
                if not await is_connected(browser):  # load lại popup Proton xem còn Protected không
                    print(f"[{tag}] lần {i}: load lại popup thì không còn Protected, bỏ qua")
                    continue
                await clear_web_data(browser)  # xóa dữ liệu web còn sót (lần trước bị dừng giữa chừng) để không lưu nhầm cookie cũ
                page = await new_tab(browser, "https://api.ipify.org")
                await asyncio.sleep(2)
                ip = (await ev(page, "document.body.innerText")).strip()
                print(f"[{tag}] lần {i} IP:", ip)
                if ip in banned_ips():  # IP đã bị cấm từ trước -> dừng luồng
                    print(f"[{tag}] lần {i}: IP {ip} đã bị cấm, dừng luồng")
                    return
                await page.goto("https://www.roblox.com/CreateAccount")
                await asyncio.sleep(3)
                if stop_if_blocked(page, tag, code, ip, i):
                    return
                print(f"[{tag}] lần {i} Google:", await ev(page, "document.title"))
                if STOP_AT_FILL:
                    print(f"[{tag}] lần {i}: DỪNG trước bước fill (--stop-at-fill), giữ cửa sổ để test. Ctrl+C để thoát")
                    await asyncio.Event().wait()
                # ---- công việc của luồng viết ở đây ----
                if FILL == "os":  # gửi chuột/phím vào cửa sổ (PostMessage), không qua CDP; cửa sổ nhận diện theo vị trí ô lưới của luồng
                    acc = await fill_tab_os(tile_pos(idx), submit=True)
                elif FILL == "bridge":  # chrome-mcp-bridge-v3: điền form (A hoặc B) + mật khẩu rồi bấm Sign Up / Add password
                    res = await fill_tab_bridge(pos=tile_pos(idx), submit=True)
                    acc = (res["name"], res["password"])
                    print(f"[{tag}] lần {i}: bridge đã điền form {res['form']} (mật khẩu {res['password']}, {'đã điền' if res['password_filled'] else 'CHƯA điền'}); đã bấm gửi: {res['submitted']}")
                else:
                    acc = await fill_tab(page, submit=True, pos=tile_pos(idx))
                if stop_if_blocked(page, tag, code, ip, i):
                    return
                print(f"[{tag}] lần {i}: giữ cửa sổ, giải captcha đi (tối đa {WAIT}s)")
                
                
                
                await asyncio.sleep(5)
                with suppress(Exception):  # [chẩn đoán] trạng thái trang sau khi điền: đang ở bước nào (không cần chụp màn hình)
                    print(f"[{tag}] lần {i} [diag] {page.url} | " + (await ev(page, "document.body.innerText.slice(0, 110).replace(/\\s+/g, ' ')")))
                    print(f"[{tag}] lần {i} [diag] ô nhập: " + (await ev(page, "JSON.stringify([...document.querySelectorAll('input,select')].map(e => e.type === 'password' ? 'pw' + e.value.length : e.value)) + ' focus=' + (document.activeElement ? document.activeElement.tagName + '#' + document.activeElement.id : '-')")))
                # chờ nút "press and hold" chạy song song, không chặn việc đọc cookie (có tài khoản vào home luôn, không có nút)
                hold = asyncio.create_task(wait_press_and_hold(page, timeout=WAIT))  # chỉ chờ nút hiện, không bấm
                announced, seen, presses = False, 0, 0  # presses: số lần đã bấm press and hold (tối đa 3)






                for _ in range(WAIT // 2):  # chờ đăng ký xong -> có cookie .ROBLOSECURITY
                    if stop_if_blocked(page, tag, code, ip, i):
                        return
                    if hold.done() and not announced:
                        announced = True
                        with suppress(Exception):  # task chờ nút lỗi (trang đang điều hướng...) thì bỏ qua, vẫn đọc cookie
                            pos = hold.result()
                            if pos is None:
                                print(f"[{tag}] lần {i}: hết {WAIT}s mà không thấy nút 'press and hold'")
                            else:
                                print(f"[{tag}] lần {i}: nút 'press and hold' đã hiện tại {pos}")
                                if presses < 3:
                                    presses += 1
                                    print(f"[{tag}] lần {i}: bấm press and hold lần {presses}/3")
                                    with suppress(Exception):  # đưa cửa sổ lên trước để chuột/bàn phím tới đúng trang
                                        await page.bring_to_front()
                                    with suppress(Exception):  # [chẩn đoán] phần tử ở tọa độ bấm trên trang chính + đếm sự kiện chuột
                                        print("[debug] tại", pos, "trang chính có:", await ev(page,
                                            f"(() => {{ if (!window.__pe_on) {{ window.__pe_on = 1; window.__pe = [];"
                                            " ['mousedown','mouseup','click'].forEach(t => document.addEventListener(t, e => window.__pe.push(t + '@' + Math.round(e.clientX) + ',' + Math.round(e.clientY)), true)); }"
                                            f" const e = document.elementFromPoint({pos[0]}, {pos[1]}); return e ? (e.tagName + (e.tagName === 'IFRAME' ? ' (iframe)' : '') + ' ' + (e.innerText || '').slice(0, 30)) : 'null'; }})()"))
                                    await press_and_hold(page, *pos)
                                    with suppress(Exception):
                                        print("[debug] sự kiện chuột trang chính nhận được:", await ev(page, "(window.__pe || []).join(' | ') || 'không có'"))  # giữ chuột trái 10.5–13 giây, rung nhẹ, rồi click thêm một lần
                                    announced = False  # tìm lại nút: nếu còn hiện thì bấm tiếp (tối đa 3 lần)
                                    hold = asyncio.create_task(wait_press_and_hold(page, timeout=WAIT))
                                    await asyncio.sleep(5)
                                else:  # đã bấm đủ 3 lần mà nút vẫn còn -> kết thúc lần này, xóa cookie (finally)
                                    print(f"[{tag}] lần {i}: bấm 3 lần vẫn còn nút 'press and hold', kết thúc và xóa cookie")
                                    break
                    try:  # lấy cookie qua chính tab đăng ký (tab đầu của browser có thể đã đóng)
                        sec = next((c["value"] for c in await browser.cookies() if c["name"] == ".ROBLOSECURITY"), None)
                    except Exception as e:
                        sec = None
                        print(f"[{tag}] lỗi đọc cookie:", e)
                    home = False
                    with suppress(Exception):  # chỉ lưu khi trang đã tải xong https://www.roblox.com/home
                        home = await ev(page, "location.hostname.endsWith('roblox.com') && location.pathname.startsWith('/home') && document.readyState === 'complete'")
                    seen += bool(sec)  # đã có cookie mà ~30s (15 lần) vẫn chưa tới /home thì lưu luôn
                    if sec and (home or seen >= 15):
                        hold.cancel()
                        print(f"[{tag}] lần {i} cookie:", "Đã ghi" if save_account(*acc, cookie=sec) else "Đã có sẵn")  # user|pass|cookie
                        break
                    err = ""
                    with suppress(Exception):  # Roblox từ chối đăng ký ("Sorry! An unknown error occurred...") -> lưu lại, tính xong 1 lần
                        err = await ev(page, r"(document.body.innerText.match(/Sorry![^\n]*/) || [''])[0]")
                    if err:
                        open(os.path.join(HERE, "output", "roblox_errors.txt"), "a", encoding="utf-8").write(
                            f"{datetime.now():%d/%m/%Y %H:%M:%S}|{code}|{ip}|{acc[0]}|{err}\n")
                        print(f"[{tag}] lần {i} lỗi:", err)
                        break
                    await asyncio.sleep(2)
                else:
                    print(f"[{tag}] lần {i}: hết giờ, chưa có cookie")
            except Exception as e:  # lỗi 1 lần không làm chết luồng/các luồng khác
                print(f"[{tag}] lần {i} lỗi:", repr(e))
            finally:
                with suppress(Exception):
                    hold.cancel()
                with suppress(Exception):
                    await close_tab(page)
                with suppress(Exception):
                    await browser.clear_cookies()  # xóa hết cookie sau mỗi lần lặp
    finally:
        await browser.close()
        clear_history(prof)  # xóa luôn lịch sử của lần chạy này (trình duyệt đã đóng nên file không bị khóa)
        if EPHEMERAL:  # profile tạm: xóa sau khi trình duyệt đã đóng
            shutil.rmtree(prof, ignore_errors=True)
