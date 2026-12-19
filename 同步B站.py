# -*- coding: utf-8 -*-
"""同步 B 站账号已发布视频，按时长与台账自动匹配。

用法：
  python 同步B站.py
  python 同步B站.py --proxy http://127.0.0.1:7892

匹配规则：
  1. 时长误差 <= 2 秒（B 站取整误差一般 0~1 秒）
  2. B 站发布时间不早于 YouTube 原片发布时间
  3. 同时命中多条时按标题相似度消歧，仍不确定的放进“待确认”，不擅自标记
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
    return json.load(open(p, encoding="utf-8"))


def save(name, obj):
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def write_data_js(channels, videos, bili_unmatched):
    with open(os.path.join(DATA, "data.js"), "w", encoding="utf-8") as f:
        f.write("window.CHANNELS = " + json.dumps(channels, ensure_ascii=False) + ";\n")
        f.write("window.VIDEOS = " + json.dumps(videos, ensure_ascii=False) + ";\n")
        f.write("window.BILI_UNMATCHED = " + json.dumps(bili_unmatched, ensure_ascii=False) + ";\n")
        f.write('window.UPDATED_AT = "' + dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") + '";\n')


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
    for i in range(8):
        qs = f"mid={MID}&ps=30&pn={pn}&order=pubdate"
        if i % 3 == 0:
            qs += "&jsonp=jsonp"
        elif i % 3 == 1:
            qs += "&jsonp=jsonp&_=" + str(int(time.time() * 1000))
        else:
            qs += "&order_avoided=true&_" + str(random.randint(1000, 9999))
        url = "https://api.bilibili.com/x/space/arc/search?" + qs
        try:
            with opener.open(urllib.request.Request(url, headers=headers), timeout=20) as r:
                body = r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "ignore")
        except Exception as e:  # noqa: BLE001
            last = str(e)
            time.sleep(2 + random.random() * 2)
            continue
        try:
            d = json.loads(body)
        except Exception:  # noqa: BLE001
            last = body[:100]
            time.sleep(2 + random.random() * 2)
            continue
        if d.get("code") == 0:
            return d["data"]
        last = f"{d.get('code')} {d.get('message')}"
        # 风控/限频：等待后重试
        time.sleep(3 + random.random() * 3)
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
                "link": f"https://www.bilibili.com/video/{v.get('bvid')}",
            }
        )
    return out


def title_score(bili_title, v):
    names = [v.get("中文名") or "", v.get("title") or ""]
    best = 0.0
    bt = bili_title.lower()
    for n in names:
        if not n:
            continue
        nl = n.lower()
        score = difflib.SequenceMatcher(None, bt, nl).ratio()
        # 集数/编号相同加权
        nums_b = re.findall(r"\d+", bt)
        nums_n = re.findall(r"\d+", nl)
        if nums_b and nums_n and set(nums_b) & set(nums_n):
            score += 0.12
        best = max(best, score)
    return best


def match(videos, bili_videos):
    long_vids = [v for v in videos if v.get("状态") != "短片" and v.get("duration")]
    used_bvids = {v.get("B站BV") for v in videos if v.get("B站BV")}
    unmatched = []
    ambiguous = []
    matched = 0

    for b in sorted(bili_videos, key=lambda x: x["created"]):
        if b["length"] is None:
            unmatched.append(b)
            continue
        cands = []
        for v in long_vids:
            if abs(int(v["duration"]) - int(b["length"])) > 2:
                continue
            if v.get("published") and b["published"] and b["published"] < v["published"]:
                continue
            if v.get("状态") == "未处理":
                # 未汉化的原片也有时长接近的可能，但如果已经匹配过别的 B 站视频就跳过
                if v.get("B站BV") and v.get("B站BV") != b["bvid"]:
                    continue
            cands.append((title_score(b["title"], v), v))
        if not cands:
            unmatched.append(b)
            continue
        if len(cands) == 1:
            chosen = cands[0][1]
        else:
            cands.sort(key=lambda x: x[0], reverse=True)
            if cands[0][0] - cands[1][0] >= 0.08 and cands[0][0] >= 0.45:
                chosen = cands[0][1]
            elif cands[0][0] == cands[1][0] == 0:
                # 多个同长度且都没标题信息：如果有且只有一个已有同 BV 的，用它
                same = [c for c in cands if c[1].get("B站BV") == b["bvid"]]
                if len(same) == 1:
                    chosen = same[0][1]
                else:
                    ambiguous.append({"bili": b, "candidates": [{"id": c[1]["id"], "中文名": c[1].get("中文名", ""), "published": c[1].get("published"), "时长": c[1].get("duration")} for c in cands]})
                    continue
            else:
                chosen = None
                ambiguous.append({"bili": b, "candidates": [{"id": c[1]["id"], "中文名": c[1].get("中文名", ""), "published": c[1].get("published"), "时长": c[1].get("duration")} for c in cands]})
        if chosen is None:
            continue
        if chosen.get("B站") == "不搬" or chosen.get("手动匹配"):
            matched += 1
            continue
        chosen["B站"] = "已发布"
        chosen["B站链接"] = b["link"]
        chosen["B站BV"] = b["bvid"]
        chosen["B站标题"] = b["title"]
        chosen["B站播放"] = b["play"]
        chosen["B站发布"] = b["published"]
        used_bvids.add(b["bvid"])
        matched += 1

    return matched, unmatched, ambiguous


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy", default=os.environ.get("YT_PROXY", ""))
    args = ap.parse_args()

    channels = load("channels.json", [])
    videos = load("videos.json", [])
    try:
        bili_videos = fetch_bili(args.proxy)
    except Exception as e:  # noqa: BLE001
        print("BILIBILI SYNC SKIPPED:", e, file=sys.stderr)
        # 失败时不覆盖已有数据，保留上次结果
        old = load("bili.json", {"unmatched": [], "ambiguous": []})
        write_data_js(channels, videos, old.get("unmatched", []) + old.get("ambiguous", []))
        return 0

    matched, unmatched, ambiguous = match(videos, bili_videos)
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
    write_data_js(channels, videos, unmatched + [a["bili"] for a in ambiguous])
    print(f"BILIBILI: total={len(bili_videos)} matched={matched} unmatched={len(unmatched)} ambiguous={len(ambiguous)}")
    for u in unmatched:
        print("  UNMATCHED:", u["bvid"], u["length"], u["published"], u["title"])
    for a in ambiguous:
        print("  AMBIGUOUS:", a["bili"]["bvid"], a["bili"]["title"], "->", [c["id"] for c in a["candidates"]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
