# -*- coding: utf-8 -*-
"""抓取 YouTube 频道 RSS，更新 yt-monitor/data/videos.json 与 data/data.js。

用法：
  python 更新监测.py                       # 直接联网（GitHub Actions 用）
  python 更新监测.py --proxy http://127.0.0.1:7892   # 本地走代理
"""
import argparse
import concurrent.futures
import datetime as dt
import html as html_lib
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
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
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
        published_raw = (e.find("a:published", NS).text or "")
        published = published_raw[:10]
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
                "published_at": published_raw,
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


def fetch_page(url, proxy):
    """抓取任意页面 HTML，返回文本。"""
    curl = shutil.which("curl")
    if curl:
        cmd = [curl, "-sL", "--compressed", "--max-time", "30", "-A", UA,
               "-H", "Accept-Language: en-US,en;q=0.9",
               "-b", "CONSENT=YES+cb.20210328-17-p0.en+FX+123", url]
        if proxy:
            cmd[1:1] = ["-x", proxy]
        for attempt in range(3):
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=45)
                if r.returncode == 0 and r.stdout:
                    return r.stdout.decode("utf-8", "ignore")
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.5 + attempt * 1.5)
    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
    with opener.open(req, timeout=30) as r:
        return r.read().decode("utf-8", "ignore")


def parse_channel_meta(html):
    """从频道页 HTML 中提取频道 ID、名称、handle、订阅数与视频总数。"""
    out = {}
    m = (re.search(r'"externalId":"(UC[0-9A-Za-z_-]{22})"', html)
         or re.search(r'"channelId":"(UC[0-9A-Za-z_-]{22})"', html)
         or re.search(r'itemprop="identifier"\s+content="(UC[0-9A-Za-z_-]{22})"', html)
         or re.search(r'youtube\.com/channel/(UC[0-9A-Za-z_-]{22})', html))
    if m:
        out["id"] = m.group(1)
    m = (re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html)
         or re.search(r'<meta\s+content="([^"]+)"\s+property="og:title"', html)
         or re.search(r"<title>([^<]+)</title>", html))
    if m:
        name = html_lib.unescape(m.group(1)).replace(" - YouTube", "").strip()
        if name:
            out["name"] = name
    m = (re.search(r'"vanityChannelUrl":"https://www\.youtube\.com/(@[^"]+)"', html)
         or re.search(r'youtube\.com/(@[A-Za-z0-9._-]+)', html))
    if m:
        out["handle"] = html_lib.unescape(m.group(1))
    sm = (re.search(r'accessibilityLabel":"([^"]*?)\s+subscribers?,\s*([\d,]+)\s+videos"', html)
          or re.search(r'accessibilityLabel":"([^"]*?)\s+subscribers?"', html))
    if sm:
        num = subs_to_number(sm.group(1))
        if num is not None:
            out["subscribers"] = num
            out["subscribers_text"] = sm.group(1).strip()
            if sm.lastindex and sm.lastindex >= 2:
                out["videos_total"] = int(sm.group(2).replace(",", ""))
    return out


def fetch_subscribers(ch, proxy):
    """抓频道页，读取订阅数与视频总数。失败返回 None。"""
    handle = ch.get("handle") or ""
    url = f"https://www.youtube.com/{handle}?hl=en" if handle else f"https://www.youtube.com/channel/{ch['id']}?hl=en"
    try:
        meta = parse_channel_meta(fetch_page(url, proxy))
    except Exception:  # noqa: BLE001
        return None
    if meta.get("subscribers") is None:
        return None
    out = {"subscribers_text": meta["subscribers_text"], "subscribers": meta["subscribers"]}
    if meta.get("videos_total") is not None:
        out["videos_total"] = meta["videos_total"]
    return out


def resolve_channel(inp, proxy):
    """支持频道链接、@handle、UC 频道 ID、/channel/、/c/、/user/ 以及视频链接。"""
    raw = (inp or "").strip()
    if not raw:
        raise ValueError("输入为空")
    cid = ""
    handle = ""
    page_html = ""
    page_url = ""

    m = re.match(r"^(UC[0-9A-Za-z_-]{22})$", raw)
    if m:
        cid = m.group(1)
    if not cid:
        m = re.search(r"youtube\.com/channel/(UC[0-9A-Za-z_-]{22})", raw)
        if m:
            cid = m.group(1)
    if not cid:
        m = re.search(r"youtube\.com/@([A-Za-z0-9._-]+)", raw) or re.match(r"^@([A-Za-z0-9._-]+)$", raw)
        if m:
            handle = "@" + m.group(1)
        elif re.match(r"^[A-Za-z0-9._-]+$", raw):
            handle = "@" + raw
    if not cid and not handle:
        m = re.search(r"(?:youtu\.be/|youtube\.com/watch\?v=|youtube\.com/shorts/)([A-Za-z0-9_-]{11})", raw)
        if m:
            vid = m.group(1)
            author_url = ""
            try:
                oembed_raw = fetch_page(
                    f"https://www.youtube.com/oembed?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D{vid}&format=json",
                    proxy,
                )
                author_url = (json.loads(oembed_raw).get("author_url") or "").strip()
            except Exception:  # noqa: BLE001
                author_url = ""
            if author_url:
                mh = re.search(r"youtube\.com/channel/(UC[0-9A-Za-z_-]{22})", author_url)
                if mh:
                    cid = mh.group(1)
                else:
                    mhh = re.search(r"youtube\.com/@([A-Za-z0-9._-]+)", author_url)
                    if mhh:
                        handle = "@" + mhh.group(1)
            if not cid and not handle:
                vhtml = fetch_page(f"https://www.youtube.com/watch?v={vid}&hl=en", proxy)
                mm = (re.search(r'"channelId":"(UC[0-9A-Za-z_-]{22})"', vhtml)
                      or re.search(r'"externalId":"(UC[0-9A-Za-z_-]{22})"', vhtml))
                if mm:
                    cid = mm.group(1)
            if not cid and not handle:
                raise ValueError("无法解析该视频所属频道（视频可能不可用），请直接填写频道页链接或 @handle")
        elif re.search(r"youtube\.com/(c|user)/[A-Za-z0-9._-]+", raw):
            page_url = raw if re.match(r"^https?://", raw) else "https://" + raw
        else:
            raise ValueError("无法识别的频道链接/ID，请填频道页链接、@handle 或 UC 开头的频道 ID")

    if page_url and not cid:
        page_html = fetch_page(page_url, proxy)
        meta = parse_channel_meta(page_html)
        cid = meta.get("id") or ""
        if not cid:
            raise ValueError("无法解析该链接对应的频道")

    if not cid and handle:
        page_url = f"https://www.youtube.com/{handle}?hl=en"
        page_html = fetch_page(page_url, proxy)
        meta = parse_channel_meta(page_html)
        cid = meta.get("id") or ""
        if not cid:
            raise ValueError(f"无法解析频道 {handle}，请确认链接是否有效")

    if not page_html:
        page_url = f"https://www.youtube.com/channel/{cid}?hl=en"
        page_html = fetch_page(page_url, proxy)
    meta = parse_channel_meta(page_html)
    meta["id"] = cid
    if not meta.get("name"):
        raise ValueError("无法读取频道名称，请稍后重试")
    if not meta.get("handle"):
        mh = re.search(r"youtube\.com/(@[A-Za-z0-9._-]+)", page_url or "")
        if mh:
            meta["handle"] = mh.group(1)
    return meta


def process_pending(channels, proxy, now):
    """处理页面提交的待添加频道，返回 (results, processed_keys)。"""
    raw = load("pending_channels.json", [])
    if isinstance(raw, dict):
        raw = raw.get("requests") or []
    if not isinstance(raw, list) or not raw:
        return [], set()
    results = []
    processed = set()
    for item in raw:
        if isinstance(item, str):
            item = {"input": item}
        if not isinstance(item, dict):
            continue
        inp = (item.get("input") or "").strip()
        key = (inp, str(item.get("added_at") or ""))
        processed.add(key)
        if not inp:
            results.append({"input": "", "ok": False, "error": "输入为空", "added_at": item.get("added_at")})
            continue
        try:
            meta = resolve_channel(inp, proxy)
            existing = next((c for c in channels if c.get("id") == meta["id"]), None)
            if existing:
                results.append({
                    "input": inp, "ok": True, "id": existing["id"],
                    "name": existing.get("name") or meta.get("name"),
                    "message": "频道已在监测列表中", "added_at": item.get("added_at"),
                })
                continue
            ch = {
                "id": meta["id"],
                "name": meta.get("name") or meta["id"],
                "handle": meta.get("handle") or "",
                "note": (item.get("note") or "").strip(),
                "rss": f"https://www.youtube.com/feeds/videos.xml?channel_id={meta['id']}",
            }
            if meta.get("subscribers") is not None:
                ch["subscribers"] = meta["subscribers"]
                ch["subscribers_text"] = meta.get("subscribers_text") or ""
                ch["subscribers_updated"] = now
            if meta.get("videos_total") is not None:
                ch["videos_total"] = meta["videos_total"]
            channels.append(ch)
            print(f"ADDED channel {ch['name']} ({ch['id']}) from {inp}")
            results.append({
                "input": inp, "ok": True, "id": ch["id"], "name": ch["name"],
                "added_at": item.get("added_at"), "video_count": None,
            })
        except Exception as e:  # noqa: BLE001
            print(f"ERROR add channel {inp}: {e}", file=sys.stderr)
            results.append({"input": inp, "ok": False, "error": str(e), "added_at": item.get("added_at")})
    return results, processed


def fetch_channel(ch, proxy, fetch_subs=True):
    try:
        entries = parse_rss(fetch_rss(ch, proxy))
        meta = fetch_subscribers(ch, proxy) if fetch_subs else None
        return ch, entries, None, meta
    except Exception as e:  # noqa: BLE001
        return ch, [], str(e), None


def write_data_js(channels, videos):
    from 数据导出 import write_data_js as _write
    _write(channels, videos)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy", default=os.environ.get("YT_PROXY", ""))
    ap.add_argument("--no-subs", action="store_true", help="跳过频道页订阅数抓取（高频检查时用）")
    args = ap.parse_args()

    channels = load("channels.json", [])
    videos = load("videos.json", [])
    by_id = {v["id"]: v for v in videos}
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    # 处理页面提交的待添加频道（可能新增到 channels）
    add_results, processed_keys = process_pending(channels, args.proxy, now)
    status = {"updated_at": now, "channels": []}
    new_ids = []

    # 多频道并行抓取（50+ 频道也不会串行超时），单频道失败不影响其它频道
    workers = min(6, max(1, len(channels)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = []
        for idx, ch in enumerate(channels):
            if idx:
                time.sleep(0.4)  # 稍微错开并发请求，降低被对端直接断连的概率
            futs.append(ex.submit(fetch_channel, ch, args.proxy, not args.no_subs))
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
                    "published_at": ent.get("published_at") or ent["published"],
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
                if ent.get("published_at"):
                    v["published_at"] = ent["published_at"]
                if ent["views"] is not None:
                    v["views"] = ent["views"]
                v.setdefault("thumbnail", ent["thumbnail"])
                v.setdefault("channel_id", ch["id"])
                v.setdefault("channel", ch["name"])
        print(f"{ch['name']}: {len(entries)} entries")

    videos.sort(key=lambda v: (v.get("published_at") or v.get("published") or "", v.get("id") or ""), reverse=True)
    save("videos.json", videos)
    save("channels.json", channels)
    save("status.json", status)

    if add_results:
        count_by_cid = {c["id"]: c["count"] for c in status["channels"]}
        for r in add_results:
            if r.get("ok"):
                r["video_count"] = count_by_cid.get(r.get("id"))
        save("channel_add_result.json", {
            "updated_at": dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S"),
            "results": add_results,
        })
        # 只移除本次已处理的条目，保留处理期间页面新提交的
        cur = load("pending_channels.json", [])
        if isinstance(cur, dict):
            cur = cur.get("requests") or []
        if isinstance(cur, list):
            rest = []
            for item in cur:
                if isinstance(item, str):
                    k = (item.strip(), "")
                elif isinstance(item, dict):
                    k = ((item.get("input") or "").strip(), str(item.get("added_at") or ""))
                else:
                    continue
                if k not in processed_keys:
                    rest.append(item)
            save("pending_channels.json", rest)
        for r in add_results:
            if r.get("ok"):
                print(f"CHANNEL_ADD ok: {r.get('name')} ({r.get('id')}) videos={r.get('video_count')}")
            else:
                print(f"CHANNEL_ADD fail: {r.get('input')} | {r.get('error')}")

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
