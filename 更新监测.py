# -*- coding: utf-8 -*-
"""抓取 YouTube 频道 RSS，更新 yt-monitor/data/videos.json 与 data/data.js。

用法：
  python 更新监测.py                       # 直接联网（GitHub Actions 用）
  python 更新监测.py --proxy http://127.0.0.1:7892   # 本地走代理
"""
import argparse
import concurrent.futures
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def load(name, default):
    p = os.path.join(DATA, name)
    if not os.path.exists(p):
        return default
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def save(name, obj):
    p = os.path.join(DATA, name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def fetch_rss(channel, proxy):
    # 优先用 curl：对 TLS 断连的容错比 urllib 好很多
    curl = shutil.which("curl")
    if curl:
        cmd = [curl, "-fsSL", "--retry", "3", "--retry-all-errors", "--max-time", "30", "-A", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"]
        if proxy:
            cmd += ["-x", proxy]
        cmd.append(channel["rss"])
        for attempt in range(3):
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=45)
                if r.returncode == 0 and r.stdout:
                    return r.stdout
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.5 + attempt * 1.5)
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        channel["rss"],
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Connection": "close"},
    )
    last_err = None
    for attempt in range(5):
        try:
            with opener.open(req, timeout=25) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(1.5 + attempt * 1.5)
    raise RuntimeError(f"RSS fetch failed: {last_err}")


def parse_rss(xml_bytes):
    root = ET.fromstring(xml_bytes)
    out = []
    for e in root.findall("a:entry", NS):
        vid = e.find("yt:videoId", NS).text
        title = (e.find("a:title", NS).text or "").strip()
        published = (e.find("a:published", NS).text or "")[:10]
        m = e.find("media:group/media:thumbnail", NS)
        thumb = m.get("url", "") if m is not None else ""
        stats = e.find("media:group/media:community/media:statistics", NS)
        views = int(stats.get("views")) if stats is not None and stats.get("views") else None
        desc_el = e.find("media:group/media:description", NS)
        desc = ((desc_el.text or "").strip() if desc_el is not None else "")[:4000]
        out.append(
            {
                "id": vid,
                "title": title,
                "published": published,
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "views": views,
                "desc": desc,
            }
        )
    return out


def subs_to_number(text):
    if not text:
        return None
    t = str(text).strip().lower().replace(",", "")
    m = re.match(r"([\d.]+)\s*(thousand|million|billion|k|m|b)?", t)
    if not m:
        return None
    n = float(m.group(1))
    unit = m.group(2) or ""
    mult = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "billion": 1e9, "b": 1e9}.get(unit, 1)
    return int(round(n * mult))


def fetch_subscribers(ch, proxy):
    """用 curl 抓频道页，读取订阅数与视频总数。失败返回 None。"""
    curl = shutil.which("curl")
    if not curl or not ch.get("handle"):
        return None
    cmd = [
        curl, "-s", "--compressed", "--max-time", "25", "-A",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "-H", "Accept-Language: en-US,en;q=0.9",
        "-b", "CONSENT=YES+cb.20210328-17-p0.en+FX+123",
        f"https://www.youtube.com/{ch['handle']}?hl=en",
    ]
    if proxy:
        cmd[1:1] = ["-x", proxy]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=40)
        html = r.stdout.decode("utf-8", "ignore")
        m = re.search(r'accessibilityLabel":"([^"]*?)\s+subscribers?,\s*([\d,]+)\s+videos"', html)
        if not m:
            m = re.search(r'accessibilityLabel":"([^"]*?)\s+subscribers?"', html)
        if not m:
            return None
        num = subs_to_number(m.group(1))
        if num is None:
            return None
        out = {"subscribers_text": m.group(1).strip(), "subscribers": num}
        if m.lastindex and m.lastindex >= 2:
            out["videos_total"] = int(m.group(2).replace(",", ""))
        return out
    except Exception:  # noqa: BLE001
        return None


def fetch_channel(ch, proxy):
    try:
        entries = parse_rss(fetch_rss(ch, proxy))
        meta = fetch_subscribers(ch, proxy)
        return ch, entries, None, meta
    except Exception as e:  # noqa: BLE001
        return ch, [], str(e), None


def write_data_js(channels, videos):
    bili = load("bili.json", {})
    unm = list(bili.get("unmatched") or []) + list(bili.get("ambiguous") or [])
    status = load("status.json", {})
    with open(os.path.join(DATA, "data.js"), "w", encoding="utf-8") as f:
        f.write("window.CHANNELS = " + json.dumps(channels, ensure_ascii=False) + ";\n")
        f.write("window.VIDEOS = " + json.dumps(videos, ensure_ascii=False) + ";\n")
        f.write("window.BILI_UNMATCHED = " + json.dumps(unm, ensure_ascii=False) + ";\n")
        f.write("window.STATUS = " + json.dumps(status, ensure_ascii=False) + ";\n")
        f.write('window.UPDATED_AT = "' + dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") + '";\n')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy", default=os.environ.get("YT_PROXY", ""))
    args = ap.parse_args()

    channels = load("channels.json", [])
    videos = load("videos.json", [])
    by_id = {v["id"]: v for v in videos}
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    status = {"updated_at": now, "channels": []}
    new_ids = []

    # 多频道并行抓取（50+ 频道也不会串行超时），单频道失败不影响其它频道
    workers = min(6, max(1, len(channels)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = []
        for idx, ch in enumerate(channels):
            if idx:
                time.sleep(0.4)  # 稍微错开并发请求，降低被对端直接断连的概率
            futs.append(ex.submit(fetch_channel, ch, args.proxy))
        results = [f.result() for f in futs]

    for ch, entries, err, meta in results:
        if err:
            print(f"ERROR {ch['name']}: {err}", file=sys.stderr)
            status["channels"].append({"id": ch["id"], "name": ch["name"], "count": 0, "error": err})
            continue
        if meta:
            ch["subscribers"] = meta["subscribers"]
            ch["subscribers_text"] = meta["subscribers_text"]
            ch["subscribers_updated"] = now
            if meta.get("videos_total") is not None:
                ch["videos_total"] = meta["videos_total"]
        status["channels"].append({"id": ch["id"], "name": ch["name"], "count": len(entries), "error": None})
        for ent in entries:
            v = by_id.get(ent["id"])
            if v is None:
                v = {
                    "id": ent["id"],
                    "channel_id": ch["id"],
                    "channel": ch["name"],
                    "title": ent["title"],
                    "published": ent["published"],
                    "duration": None,
                    "views": ent["views"],
                    "thumbnail": ent["thumbnail"],
                    "简介": ent.get("desc", ""),
                    "中文名": "",
                    "本地目录": "",
                    "状态": "短片" if "#" in ent["title"] else "未处理",
                    "B站": "未发布",
                    "B站链接": "",
                    "备注": "",
                }
                by_id[ent["id"]] = v
                videos.append(v)
                new_ids.append(ent["id"])
            else:
                # 只更新易变字段，保留人工维护的中文名 / 状态 / B站信息
                v["title"] = ent["title"] or v.get("title", "")
                if ent.get("desc"):
                    v["简介"] = ent["desc"]
                if ent["published"]:
                    v["published"] = ent["published"]
                if ent["views"] is not None:
                    v["views"] = ent["views"]
                v.setdefault("thumbnail", ent["thumbnail"])
                v.setdefault("channel_id", ch["id"])
                v.setdefault("channel", ch["name"])
        print(f"{ch['name']}: {len(entries)} entries")

    videos.sort(key=lambda v: (v.get("published") or "", v.get("id") or ""), reverse=True)
    save("videos.json", videos)
    save("channels.json", channels)
    save("status.json", status)
    write_data_js(channels, videos)

    print(f"total videos: {len(videos)}")
    if new_ids:
        print("NEW:")
        for vid in new_ids:
            v = by_id[vid]
            print(f"  [{v['published']}] {v['channel']} | {v['id']} | {v['title']}")
    else:
        print("no new videos")


if __name__ == "__main__":
    main()
