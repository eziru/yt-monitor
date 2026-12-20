# -*- coding: utf-8 -*-
"""统一生成 data/data.js（供静态仪表盘直接加载）。"""
import datetime as dt
import json
import os
import re

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _load(name, default):
    p = os.path.join(DATA, name)
    if not os.path.exists(p):
        return default
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def load_overrides():
    o = _load("overrides.json", {})
    return o if isinstance(o, dict) else {}


def write_data_js(channels, videos):
    bili = _load("bili.json", {})
    unm = list(bili.get("unmatched") or []) + list(bili.get("ambiguous") or [])
    status = _load("status.json", {})
    overrides = load_overrides()

    # 人工标记优先级最高：合并到导出的视频数据里
    eff = [dict(v, **(overrides.get(v.get("id")) or {})) for v in videos]

    # 已发布 B 站视频列表，补上对应的原视频信息
    match_by_bv = {v.get("B站BV"): v for v in eff if v.get("B站BV")}
    matched_yt = set()
    published = []
    for b in (bili.get("videos") or []):
        item = dict(b)
        v = match_by_bv.get(b.get("bvid"))
        if v:
            matched_yt.add(v.get("id"))
            if v.get("B站") and v.get("B站") != "已发布":
                continue
            item["youtube_id"] = v.get("id")
            item["中文名"] = v.get("中文名") or v.get("AI中文名") or v.get("title") or ""
            item["原片标题"] = v.get("title") or ""
            item["原片发布"] = v.get("published") or ""
            item["thumbnail"] = v.get("thumbnail") or ""
            if v.get("B站链接"):
                item["link"] = v.get("B站链接")
        published.append(item)

    # 人工标记为已发布、但 B 站同步列表里还没有的视频也补进已发布列表
    for v in eff:
        if v.get("B站") != "已发布" or v.get("id") in matched_yt:
            continue
        link = v.get("B站链接") or ""
        m = re.search(r"BV[0-9A-Za-z]{10}", link) or re.search(r"BV[0-9A-Za-z]{10}", v.get("B站BV") or "")
        bvid = v.get("B站BV") or (m.group(0) if m else "")
        if not link and not bvid:
            continue
        published.append(
            {
                "bvid": bvid,
                "title": v.get("B站标题") or v.get("中文名") or v.get("AI中文名") or v.get("title") or "",
                "published": v.get("B站发布") or "",
                "length": int(v["duration"]) if v.get("duration") else None,
                "play": v.get("B站播放"),
                "link": link or ("https://www.bilibili.com/video/" + bvid),
                "pic": "",
                "youtube_id": v.get("id"),
                "中文名": v.get("中文名") or v.get("AI中文名") or "",
                "原片标题": v.get("title") or "",
                "thumbnail": v.get("thumbnail") or "",
            }
        )
    published.sort(key=lambda x: (x.get("published") or "", x.get("created") or 0), reverse=True)

    updated_at = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    with open(os.path.join(DATA, "data.js"), "w", encoding="utf-8") as f:
        f.write("window.CHANNELS = " + json.dumps(channels, ensure_ascii=False) + ";\n")
        f.write("window.VIDEOS = " + json.dumps(eff, ensure_ascii=False) + ";\n")
        f.write("window.OVERRIDES = " + json.dumps(overrides, ensure_ascii=False) + ";\n")
        f.write("window.BILI_VIDEOS = " + json.dumps(published, ensure_ascii=False) + ";\n")
        f.write("window.BILI_UNMATCHED = " + json.dumps(unm, ensure_ascii=False) + ";\n")
        f.write("window.STATUS = " + json.dumps(status, ensure_ascii=False) + ";\n")
        f.write('window.UPDATED_AT = "' + updated_at + '";\n')
    # 供页面自动同步直接按 JSON 读取，不依赖浏览器动态执行 JS
    with open(os.path.join(DATA, "data.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "CHANNELS": channels,
                "VIDEOS": eff,
                "OVERRIDES": overrides,
                "BILI_VIDEOS": published,
                "BILI_UNMATCHED": unm,
                "STATUS": status,
                "UPDATED_AT": updated_at,
            },
            f,
            ensure_ascii=False,
        )
        f.write("\n")
