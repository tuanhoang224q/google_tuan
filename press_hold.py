import asyncio
import json
import random
from pathlib import Path

from vpn_core import cdp

OUT_FILE = Path(__file__).with_name("positions.json")
TARGET_TEXT = "press and hold"
KEYWORDS = ("press", "hold", "open", "verify", "continue")
SKIP_TAGS = ("#document", "#text", "HTML", "BODY")


async def collect_elements(tab):
    r = await cdp(tab, "DOMSnapshot.captureSnapshot", computedStyles=[], includeDOMRects=True)
    docs, strings = r["documents"], r["strings"]
    S = lambda i: strings[i] if i is not None and i >= 0 else ""

    parent_of = {}
    for di, d in enumerate(docs):
        cdi = d["nodes"].get("contentDocumentIndex")
        if cdi:
            for ni, child in zip(cdi["index"], cdi["value"]):
                parent_of[child] = (di, ni)
    bounds = [{ni: list(d["layout"]["bounds"][li]) for li, ni in enumerate(d["layout"]["nodeIndex"])} for d in docs]

    offsets = {}

    def origin(di):
        """Toạ độ gốc của frame di trong viewport; None nếu frame không có layout."""
        if di in offsets:
            return offsets[di]
        d = docs[di]
        ox, oy = 0.0, 0.0
        if di in parent_of:
            pd, pn = parent_of[di]
            po, b = origin(pd), bounds[pd].get(pn)
            if po is None or b is None:
                offsets[di] = None
                return None
            ox, oy = po[0] + b[0], po[1] + b[1]
        offsets[di] = (ox - (d.get("scrollOffsetX") or 0), oy - (d.get("scrollOffsetY") or 0))
        return offsets[di]

    elements, frames = [], []
    for di, d in enumerate(docs):
        org = origin(di)
        frames.append({"doc": di, "url": S(d.get("documentURL"))[:100], "frame_id": S(d.get("frameId")),
                       "origin": list(org) if org else None, "rendered": org is not None})
        if org is None:
            continue
        n = d["nodes"]
        names = [S(x) for x in n["nodeName"]]

        # chữ trực tiếp (own) và toàn bộ chữ con cháu (deep, tối đa 12 bậc) của từng node
        own, deep = {}, {}
        for ni, name in enumerate(names):
            t = " ".join(S(n["nodeValue"][ni]).split()) if name == "#text" else ""
            if not t:
                continue
            p = n["parentIndex"][ni]
            own[p] = (own.get(p, "") + " " + t).strip()
            a, hops = p, 0
            while a is not None and a >= 0 and hops < 12:
                deep[a] = (deep.get(a, "") + " " + t).strip()
                a, hops = n["parentIndex"][a], hops + 1

        for ni, name in enumerate(names):
            b = bounds[di].get(ni)
            if b is None or name in SKIP_TAGS:
                continue
            at = n["attributes"][ni] if n.get("attributes") else []
            a = {S(at[i]): S(at[i + 1]) for i in range(0, len(at) - 1, 2)}
            btn = (name in ("BUTTON", "A")
                   or (name == "INPUT" and a.get("type", "").lower() in ("button", "submit", "reset"))
                   or "button" in a.get("role", "").lower()
                   or ("tabindex" in a and a["tabindex"] != "-1"))
            txt = own.get(ni, "")
            if not (btn or (txt and any(k in txt.lower() for k in KEYWORDS))):
                continue
            x, y = org[0] + b[0], org[1] + b[1]
            elements.append({"doc": di, "tag": name, "id": a.get("id", ""), "role": a.get("role", ""),
                             "aria_label": a.get("aria-label", ""), "text": txt[:80],
                             "text_all": deep.get(ni, "")[:80], "button_like": btn,
                             "x": x + b[2] / 2, "y": y + b[3] / 2, "left": x, "top": y,
                             "w": b[2], "h": b[3], "visible": b[2] > 0 and b[3] > 0})
    return elements, frames


async def dump_positions(tab):
    """Lưu toàn bộ vị trí nút ra positions.json và trả về dữ liệu."""
    elements, frames = await collect_elements(tab)
    vp = (await cdp(tab, "Page.getLayoutMetrics"))["cssLayoutViewport"]
    data = {"url": tab.url, "viewport": [vp["clientWidth"], vp["clientHeight"]],
            "frames": frames, "elements": elements}
    OUT_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


async def find_open_center(tab, text=TARGET_TEXT):
    """Tâm (x, y) của nút có chữ `text` theo toạ độ viewport; None nếu không thấy."""
    data = await dump_positions(tab)
    els = data["elements"]
    print(f"[debug] đã lưu {len(els)} phần tử, {sum(f['rendered'] for f in data['frames'])}/"
          f"{len(data['frames'])} frame có layout -> {OUT_FILE}")
    for e in els:
        if e["button_like"] and e["visible"]:
            print(f"  doc{e['doc']:<2} <{e['tag']:<6}> role={e['role']!r:<10} "
                  f"text={(e['text_all'] or e['aria_label'])[:28]!r:<32} "
                  f"center=({e['x']:.0f},{e['y']:.0f}) size={e['w']:.0f}x{e['h']:.0f}")

    # ưu tiên nút (button-like) rồi tới phần tử nhỏ nhất chứa chữ
    cands = sorted((e for e in els if text.lower() in e["text_all"].lower() and e["visible"]),
                   key=lambda e: (not e["button_like"], e["w"] * e["h"]))
    for e in cands:
        print(f"[debug] khớp '{text}': <{e['tag']}> role={e['role']!r} doc{e['doc']} "
              f"center=({e['x']:.0f},{e['y']:.0f}) size={e['w']:.0f}x{e['h']:.0f} button_like={e['button_like']}")
    return (cands[0]["x"], cands[0]["y"]) if cands else None


async def press_and_hold(tab, cx, cy, radius=15):
    """Giữ chuột trái 10.5–13 giây, rung nhẹ trong lúc giữ, rồi click thêm một lần."""
    m = tab.mouse
    await m.move(cx, cy)
    await asyncio.sleep(random.uniform(0.15, 0.4))
    await m.down()

    t, hold = 0, random.randint(10500, 13000)
    while t < hold:
        s = min(random.randint(120, 480), hold - t)
        await asyncio.sleep(s / 1000)
        t += s
        await m.move(cx + random.uniform(-radius, radius), cy + random.uniform(-radius, radius))

    await m.up()
    await m.click(cx, cy)
    await m.move(cx + random.uniform(-radius, radius), cy + random.uniform(-radius, radius))
    await asyncio.sleep(3)


async def wait_press_and_hold(tab, text=TARGET_TEXT, timeout=600, every=2):
    """Chờ nút "Press and hold" hiện ra. Không bấm, chỉ trả về tâm (x, y); None nếu hết `timeout` giây."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        els, _ = await collect_elements(tab)
        cands = sorted((e for e in els if text.lower() in e["text_all"].lower() and e["visible"]),
                       key=lambda e: (not e["button_like"], e["w"] * e["h"]))
        if cands:
            e = cands[0]
            print(f"[debug] thấy nút '{text}': <{e['tag']}> center=({e['x']:.0f},{e['y']:.0f}) -> chờ bạn nhấn")
            return e["x"], e["y"]
        await asyncio.sleep(every)
    return None
