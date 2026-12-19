# -*- coding: utf-8 -*-
"""同步 B 站账号已发布视频，并与台账自动匹配。

匹配采用多信号打分（不再只看标题或单一严格时长）：
  时长 62% + 标题/简介相似度 28% + 发布时间窗口 10%
  · 时长误差 <=2s 为满分；<=5s / <=15s / <=12% 依次递减（可容忍剪掉片头广告等小改动）
  · 标题改过也没关系：会同时和「中文名 / 原英文标题 / 本地目录」做相似度，并检查集数编号
  · B 站发布时间必须不早于 YouTube 原片发布时间
  · 一对一贪心分配；分数不够或撞车时放进“待确认”，给出候选建议，不擅自标记

人工兜底：
  data/manual_match.json  {"BV1xxxxxxxxx": "YouTube视频ID"}  强制指定匹配，优先级最高
"""
import argparse
import datetime as dt
import difflib
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
MID = "44005846"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def load(name, default):
    p = os.path.join(DATA, name)
    if not os.path.exists(p):
        return default
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def save(name, obj):
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def write_data_js(channels, videos, bili_unmatched=None):
    from 数据导出 import write_data_js as _write
    _write(channels, videos)


def fetch_page(pn, proxy):
    """尝试多种参数组合请求 B 站空间视频列表，遇到风控/限频换参数重试。"""
    headers = {
        "User-Agent": UA,
        "Referer": f"https://space.bilibili.com/{MID}/video",
        "Origin": "https://space.bilibili.com",
        "Accept": "application/json, text/plain, */*",
    }
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    last = "unknown"
    for i in range(3):
        qs = f"mid={MID}&ps=50&pn={pn}&order=pubdate"
        if i == 0:
            qs += "&jsonp=jsonp"
        else:
            qs += "&jsonp=jsonp&_=" + str(int(time.time() * 1000))
        url = "https://api.bilibili.com/x/space/arc/search?" + qs
        try:
            with opener.open(urllib.request.Request(url, headers=headers), timeout=20) as r:
                body = r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
        except Exception as e:  # noqa: BLE001
            last = str(e)
            time.sleep(4 + random.random() * 2)
            continue
        try:
            d = json.loads(body)
        except Exception:  # noqa: BLE001
            last = body[:100]
            time.sleep(4 + random.random() * 2)
            continue
        if d.get("code") == 0:
            return d["data"]
        last = f"{d.get('code')} {d.get('message')}"
        if d.get("code") in (-412, -799):
            # 已被风控/限频：立刻停止，不再连续重试，避免把冷却时间越拖越长
            raise RuntimeError(last)
        time.sleep(4 + random.random() * 3)
    raise RuntimeError(f"Bilibili API failed: {last}")


def parse_length(s):
    if isinstance(s, (int, float)):
        return int(s)
    s = str(s).strip()
    if ":" in s:
        parts = [int(x) for x in s.split(":")]
        total = 0
        for p in parts:
            total = total * 60 + p
        return total
    try:
        return int(s)
    except Exception:  # noqa: BLE001
        return None


def fetch_bili(proxy):
    first = fetch_page(1, proxy)
    page = first["page"]
    total = int(page.get("count") or 0)
    vlist = list((first.get("list") or {}).get("vlist") or [])
    pn = 2
    while len(vlist) < total and pn <= 10:
        time.sleep(1.5)
        try:
            d = fetch_page(pn, proxy)
        except Exception as e:  # noqa: BLE001
            print("WARN page", pn, e, file=sys.stderr)
            break
        got = (d.get("list") or {}).get("vlist") or []
        if not got:
            break
        vlist.extend(got)
        pn += 1
    out = []
    for v in vlist:
        created = int(v.get("created") or 0)
        out.append(
            {
                "bvid": v.get("bvid"),
                "title": (v.get("title") or "").strip(),
                "length": parse_length(v.get("length")),
                "created": created,
                "published": time.strftime("%Y-%m-%d", time.localtime(created)) if created else "",
                "play": v.get("play"),
                "comment": v.get("comment"),
                "desc": (v.get("description") or "")[:200],
                "pic": v.get("pic") or "",
                "link": f"https://www.bilibili.com/video/{v.get('bvid')}",
            }
        )
    return out


# ---------------- 匹配打分 ----------------

def norm(s):
    s = (s or "").lower()
    return re.sub(r"[\s\-_—–:：,，.。!！?？|/\\()（）\[\]【】\"'“”‘’·~]+", "", s)


def ep_nums(s):
    nums = set()
    for m in re.finditer(r"(?:第\s*(\d+)\s*[集期话])|(?:ep?\.?\s*(\d+))|(?:\d{1,3})", s or "", re.I):
        for g in m.groups():
            if g and int(g) <= 500:
                nums.add(int(g))
    return nums


def text_score(bili_title, v):
    names = [v.get("中文名"), v.get("title"), v.get("本地目录")]
    a = norm(bili_title)
    if not a:
        return 0.0
    best = 0.0
    for n in names:
        b = norm(n)
        if not b:
            continue
        r = difflib.SequenceMatcher(None, a, b).ratio()
        if b in a or a in b:
            r = max(r, 0.85)
        na, nb = ep_nums(bili_title), ep_nums(n)
        if na and nb:
            if na & nb:
                r = min(1.0, r + 0.12)
            else:
                r = max(0.0, r - 0.10)
        best = max(best, r)
    return best


def dur_score(dur_yt, dur_bili):
    diff = abs(int(dur_yt) - int(dur_bili))
    if diff <= 2:
        return 1.0, diff
    if diff <= 5:
        return 0.85, diff
    if diff <= 15:
        return 0.55, diff
    ratio = diff / max(int(dur_yt), 1)
    if ratio <= 0.12:
        return 0.35, diff
    return None, diff


def date_gap_days(yt_date, bili_date):
    try:
        a = dt.date.fromisoformat((yt_date or "")[:10])
        b = dt.date.fromisoformat((bili_date or "")[:10])
    except Exception:  # noqa: BLE001
        return None
    return (b - a).days


def score_pair(b, v):
    ds, diff = dur_score(v.get("duration"), b.get("length"))
    if ds is None:
        return None
    gap = date_gap_days(v.get("published"), b.get("published"))
    if gap is not None and gap < 0:
        return None  # B 站发布时间不可能早于原片
    if gap is None:
        ts = 0.5
    elif gap <= 14:
        ts = 1.0
    elif gap <= 60:
        ts = 0.75
    elif gap <= 180:
        ts = 0.5
    else:
        ts = 0.25
    xs = text_score(b["title"], v)
    total = 0.62 * ds + 0.28 * xs + 0.10 * ts
    return round(total, 4), ds, xs, diff, gap


def match(videos, bili_videos, manual):
    long_vids = [v for v in videos if v.get("状态") != "短片" and v.get("duration")]
    by_id = {v["id"]: v for v in videos}
    bili_by_bv = {b["bvid"]: b for b in bili_videos}
    assigned_v = set()   # youtube video ids already paired
    pairs = []

    overrides = load("overrides.json", {})

    def apply_pair(b, v):
        if b["bvid"] in assigned_b or v["id"] in assigned_v:
            return False
        # 页面人工标记优先级最高，自动匹配不覆盖
        ov = overrides.get(v["id"]) if isinstance(overrides, dict) else None
        if ov and "B站" in ov:
            return False
        # 人工特殊状态不覆盖
        if v.get("B站") == "不搬":
            return False
        v["B站"] = "已发布"
        v["B站链接"] = b["link"]
        v["B站BV"] = b["bvid"]
        v["B站标题"] = b["title"]
        v["B站播放"] = b["play"]
        v["B站发布"] = b["published"]
        v.pop("B站待确认", None)
        assigned_b.add(b["bvid"])
        assigned_v.add(v["id"])
        pairs.append((b["bvid"], v["id"]))
        return True

    assigned_b = set()

    # 1) 人工强制映射（最高优先级）
    for bvid, vid in (manual or {}).items():
        if bvid in bili_by_bv and vid in by_id:
            apply_pair(bili_by_bv[bvid], by_id[vid])

    # 2) 上一次已确认的 BV 映射作为锚点，避免每日波动
    for b in sorted(bili_videos, key=lambda x: x["created"]):
        if b["bvid"] in assigned_b:
            continue
        for v in long_vids:
            if v.get("B站BV") == b["bvid"] and v["id"] not in assigned_v:
                if apply_pair(b, v):
                    break

    # 3) 多信号打分 + 全局贪心
    scored = []
    for b in bili_videos:
        if b["bvid"] in assigned_b:
            continue
        for v in long_vids:
            if v["id"] in assigned_v:
                continue
            sc = score_pair(b, v)
            if sc is None:
                continue
            total, ds, xs, diff, gap = sc
            scored.append((total, ds, b["bvid"], v["id"]))
    scored.sort(key=lambda x: x[0], reverse=True)

    # 先记录每个 bvid 的候选分数，供待确认时展示
    cand_map = {}
    for total, ds, bvid, vid in scored:
        cand_map.setdefault(bvid, []).append((total, vid))

    for total, ds, bvid, vid in scored:
        if bvid in assigned_b or vid in assigned_v:
            continue
        # 检查该 b 是否还有其它强竞争候选，避免抢错
        rivals = [c for c in cand_map.get(bvid, []) if c[1] not in assigned_v and c[1] != vid]
        best_rival = rivals[0][0] if rivals else 0
        confident = total >= 0.74 and (total - best_rival >= 0.06 or ds >= 1.0 and total >= 0.78)
        if not confident:
            continue
        apply_pair(bili_by_bv[bvid], by_id[vid])

    # 4) 未匹配 / 待确认
    unmatched = []
    ambiguous = []
    for b in bili_videos:
        if b["bvid"] in assigned_b:
            continue
        sug = sorted([c for c in cand_map.get(b["bvid"], []) if c[1] not in assigned_v], key=lambda x: x[0], reverse=True)
        suggestions = []
        for total, vid in sug[:3]:
            v = by_id[vid]
            suggestions.append(
                {
                    "id": vid,
                    "中文名": v.get("中文名") or v.get("title"),
                    "published": v.get("published"),
                    "时长": v.get("duration"),
                    "score": round(total * 100),
                }
            )
        item = dict(b)
        item["suggestions"] = suggestions
        if suggestions:
            ambiguous.append(item)
        else:
            unmatched.append(item)

    manual_bvs = set()
    if isinstance(overrides, dict):
        for ov in overrides.values():
            if isinstance(ov, dict) and ov.get("B站") == "已发布" and ov.get("B站BV"):
                manual_bvs.add(ov["B站BV"])
    if manual_bvs:
        unmatched = [u for u in unmatched if u["bvid"] not in manual_bvs]
        ambiguous = [a for a in ambiguous if a["bvid"] not in manual_bvs]
    return len(pairs), unmatched, ambiguous


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy", default=os.environ.get("YT_PROXY", ""))
    args = ap.parse_args()

    channels = load("channels.json", [])
    videos = load("videos.json", [])
    manual = load("manual_match.json", {})
    try:
        bili_videos = fetch_bili(args.proxy)
    except Exception as e:  # noqa: BLE001
        print("BILIBILI SYNC SKIPPED:", e, file=sys.stderr)
        old = load("bili.json", {"unmatched": [], "ambiguous": []})
        write_data_js(channels, videos, old.get("unmatched", []) + old.get("ambiguous", []))
        return 0

    matched, unmatched, ambiguous = match(videos, bili_videos, manual)
    save("videos.json", videos)
    save(
        "bili.json",
        {
            "mid": MID,
            "space_url": f"https://space.bilibili.com/{MID}",
            "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
            "videos": bili_videos,
            "unmatched": unmatched,
            "ambiguous": ambiguous,
        },
    )
    write_data_js(channels, videos, unmatched + ambiguous)
    print(f"BILIBILI: total={len(bili_videos)} matched={matched} unmatched={len(unmatched)} ambiguous={len(ambiguous)}")
    for u in unmatched + ambiguous:
        sug = ", ".join(f"{s['中文名']}({s['score']}%)" for s in u.get("suggestions", []))
        print(f"  PENDING: {u['bvid']} {u['length']}s {u['published']} {u['title']} | 建议: {sug or '无'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
