# -*- coding: utf-8 -*-
"""抓取 YouTube 频道 RSS，更新 yt-monitor/data/videos.json 与 data/data.js。

用法：
  python 更新监测.py                       # 直接联网（GitHub Actions 用）
  python 更新监测.py --proxy http://127.0.0.1:7892   # 本地走代理
  python 更新监测.py --update-details      # 用 yt-dlp 补全新条目的时长（需要本机装 yt-dlp）
"""
import argparse
import datetime as dt
import json
import os
import sys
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
    return json.load(open(p, encoding="utf-8"))


def save(name, obj):
    p = os.path.join(DATA, name)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def fetch_rss(channel, proxy):
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(
        channel["rss"],
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
    )
    last_err = None
    for _ in range(3):
        try:
            with opener.open(req, timeout=25) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last_err = e
    raise RuntimeError(f"RSS fetch failed for {channel['name']}: {last_err}")


def parse_rss(xml_bytes):
    root = ET.fromstring(xml_bytes)
    out = []
    for e in root.findall("a:entry", NS):
        vid = e.find("yt:videoId", NS).text
        title = e.find("a:title", NS).text or ""
        published = (e.find("a:published", NS).text or "")[:10]
        thumb = ""
        m = e.find("media:group/media:thumbnail", NS)
        if m is not None:
            thumb = m.get("url", "")
        stats = e.find("media:group/media:community/media:statistics", NS)
        views = int(stats.get("views")) if stats is not None and stats.get("views") else None
        out.append(
            {
                "id": vid,
                "title": title.strip(),
                "published": published,
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "views": views,
            }
        )
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy", default=os.environ.get("YT_PROXY", ""))
    ap.add_argument("--update-details", action="store_true")
    args = ap.parse_args()

    channels = load("channels.json", [])
    videos = load("videos.json", [])
    by_id = {v["id"]: v for v in videos}

    new_ids = []
    for ch in channels:
        try:
            entries = parse_rss(fetch_rss(ch, args.proxy))
        except Exception as e:  # noqa: BLE001
            print("ERROR", e, file=sys.stderr)
            continue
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
                if ent["published"]:
                    v["published"] = ent["published"]
                if ent["views"] is not None:
                    v["views"] = ent["views"]
                v.setdefault("thumbnail", ent["thumbnail"])
                v.setdefault("channel_id", ch["id"])
                v.setdefault("channel", ch["name"])
        print(f"{ch['name']}: {len(entries)} entries")

    # 按发布时间倒序
    videos.sort(key=lambda v: (v.get("published") or "", v.get("id") or ""), reverse=True)
    save("videos.json", videos)
    bili = load("bili.json", {})
    unm = (bili.get("unmatched") or []) + [a["bili"] for a in (bili.get("ambiguous") or [])]
    with open(os.path.join(DATA, "data.js"), "w", encoding="utf-8") as f:
        f.write("window.CHANNELS = " + json.dumps(channels, ensure_ascii=False) + ";\n")
        f.write("window.VIDEOS = " + json.dumps(videos, ensure_ascii=False) + ";\n")
        f.write("window.BILI_UNMATCHED = " + json.dumps(unm, ensure_ascii=False) + ";\n")
        f.write('window.UPDATED_AT = "' + dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") + '";\n')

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
