# -*- coding: utf-8 -*-
"""统一生成 data/data.js（供静态仪表盘直接加载）。"""
import datetime as dt
import json
import os

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _load(name, default):
    p = os.path.join(DATA, name)
    if not os.path.exists(p):
        return default
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def write_data_js(channels, videos):
    bili = _load("bili.json", {})
    unm = list(bili.get("unmatched") or []) + list(bili.get("ambiguous") or [])
    status = _load("status.json", {})

    # 已发布 B 站视频列表，补上对应的原视频信息
    match_by_bv = {v.get("B站BV"): v for v in videos if v.get("B站BV")}
    published = []
    for b in (bili.get("videos") or []):
        item = dict(b)
        v = match_by_bv.get(b.get("bvid"))
        if v:
            item["youtube_id"] = v.get("id")
            item["中文名"] = v.get("中文名") or v.get("AI中文名") or v.get("title") or ""
            item["原片标题"] = v.get("title") or ""
            item["原片发布"] = v.get("published") or ""
            item["thumbnail"] = v.get("thumbnail") or ""
        published.append(item)
    published.sort(key=lambda x: (x.get("published") or "", x.get("created") or 0), reverse=True)

    with open(os.path.join(DATA, "data.js"), "w", encoding="utf-8") as f:
        f.write("window.CHANNELS = " + json.dumps(channels, ensure_ascii=False) + ";\n")
        f.write("window.VIDEOS = " + json.dumps(videos, ensure_ascii=False) + ";\n")
        f.write("window.BILI_VIDEOS = " + json.dumps(published, ensure_ascii=False) + ";\n")
        f.write("window.BILI_UNMATCHED = " + json.dumps(unm, ensure_ascii=False) + ";\n")
        f.write("window.STATUS = " + json.dumps(status, ensure_ascii=False) + ";\n")
        f.write('window.UPDATED_AT = "' + dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") + '";\n')
