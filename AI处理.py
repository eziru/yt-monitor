# -*- coding: utf-8 -*-
"""用 DeepSeek API 为新视频生成中文标题和内容摘要。

环境变量：DEEPSEEK_API_KEY（GitHub Actions Secrets 里配置）
配置文件：data/ai_config.json

规则：
  · 中文标题：只给「没有人工中文名、也没有 AI 中文名」的视频生成，生成后缓存到 AI中文名；
             人工填写的 中文名 永远优先。
  · 内容摘要：只对「状态=未处理 且 发布时间在最近 summary_days 天内」的视频生成，
             每次最多 summary_batch 条，结果缓存到 AI摘要；
             只使用标题 + 频道 RSS 提供的视频简介，不抓字幕。
  · 频道备注：根据频道最近视频标题自动生成频道简介 AI备注，生成后缓存；
             页面有手动 note 时优先显示 note，否则显示 AI备注。
  · 已有 AI中文名 / AI摘要 / AI备注 的永不重复调用，控制成本。
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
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


def write_data_js(channels, videos):
    from 数据导出 import write_data_js as _write
    _write(channels, videos)


def call_deepseek(cfg, api_key, system, user, temperature=0.6, max_tokens=800):
    url = cfg.get("api_base", "https://api.deepseek.com").rstrip("/") + "/chat/completions"
    payload = {
        "model": cfg.get("model", "deepseek-chat"),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                url,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {api_key}",
                    "User-Agent": UA,
                },
            )
            with urllib.request.urlopen(req, timeout=int(cfg.get("timeout", 90))) as r:
                d = json.loads(r.read().decode("utf-8", "ignore"))
            text = d["choices"][0]["message"]["content"].strip()
            if text:
                return text
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "ignore")[:200]
            last = f"HTTP {e.code}: {detail}"
            if e.code in (400, 401, 402, 403):
                break
        except Exception as e:  # noqa: BLE001
            last = str(e)
        time.sleep(2 + attempt * 2)
    raise RuntimeError(f"DeepSeek call failed: {last}")


def clean_title(text):
    t = (text or "").strip().splitlines()[0].strip()
    t = re.sub(r"^[\"'“”‘’《》【】\[\]]+|[\"'“”‘’《》【】\[\]]+$", "", t).strip()
    t = re.sub(r"^中文标题[:：]\s*", "", t).strip()
    return t[:60]


def make_title(cfg, api_key, v):
    system = (
        "你是B站视频标题编辑。把用户给出的英文视频标题翻译或改写成简洁、有吸引力但不夸大的中文标题，"
        "15到25个汉字左右，不要引号、不要解释、不要分点，只输出标题本身。"
    )
    user = f"英文标题：{v['title']}\n频道：{v.get('channel', '')}"
    out = call_deepseek(cfg, api_key, system, user, temperature=0.7, max_tokens=120)
    return clean_title(out)


def make_summary(cfg, api_key, v, desc):
    limit = int(cfg.get("summary_max_chars", 4000))
    text = desc.strip()[:limit]
    system = (
        "你是视频内容编辑。根据视频标题和简介，用中文写一段3到5句话的内容梗概，"
        "说明这期视频的主题和主要看点；客观准确，不分点、不编造简介里没有的具体情节，"
        "控制在120到220字左右，只输出正文。"
    )
    user = "视频标题：" + v["title"] + "\n\n视频简介：\n" + text
    return call_deepseek(cfg, api_key, system, user, temperature=0.4, max_tokens=500).strip()


def make_channel_note(cfg, api_key, ch, titles):
    system = (
        "你是频道内容编辑。根据频道名称和最近的视频标题，用中文写一句简短备注（20到45个字），"
        "概括这个频道主要做什么类型的内容、常见题材；客观准确，不编造标题里没有的信息，"
        "不要引号、不要分点、只输出一行备注正文。"
    )
    name = ch.get("name") or ""
    handle = ("（" + ch.get("handle") + "）") if ch.get("handle") else ""
    user = "频道：" + name + handle + "\n最近视频标题：\n" + "\n".join("- " + t for t in titles)
    out = call_deepseek(cfg, api_key, system, user, temperature=0.4, max_tokens=140)
    t = (out or "").strip().splitlines()[0].strip()
    t = re.sub(r"^[\"'“”‘’《》【】\[\]]+|[\"'“”‘’《》【】\[\]]+$", "", t).strip()
    t = re.sub(r"^备注[:：]\s*", "", t).strip()
    return t[:80]


def today_cn():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--titles", type=int, default=None, help="覆盖本次最多生成的标题数")
    ap.add_argument("--summaries", type=int, default=None, help="覆盖本次最多生成的摘要数")
    args = ap.parse_args()

    cfg = load("ai_config.json", {})
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not cfg.get("enabled", True) or not api_key:
        print("AI SKIPPED: DEEPSEEK_API_KEY 未配置或功能未启用")
        return 0

    channels = load("channels.json", [])
    videos = load("videos.json", [])
    changed = False
    today = today_cn().isoformat()

    # 1) 自动中文标题
    if cfg.get("auto_title", True):
        batch = args.titles if args.titles is not None else int(cfg.get("title_batch", 60))
        cands = [v for v in videos if v.get("状态") != "短片" and not v.get("中文名") and not v.get("AI中文名")]
        cands.sort(key=lambda v: (v.get("published") or ""), reverse=True)
        cands = cands[:batch]
        print(f"AI TITLES: {len(cands)} candidates")
        ok = 0
        for v in cands:
            try:
                title = make_title(cfg, api_key, v)
                if title:
                    v["AI中文名"] = title
                    v["AI标题时间"] = today
                    changed = True
                    ok += 1
                    print(f"  {v['id']} -> {title}")
            except Exception as e:  # noqa: BLE001
                print(f"  WARN title {v['id']}: {e}", file=sys.stderr)
                if "HTTP 401" in str(e) or "HTTP 402" in str(e) or "HTTP 403" in str(e):
                    print("  API key 无效或额度不足，停止本次 AI 任务", file=sys.stderr)
                    break
            time.sleep(0.3)
        print(f"AI TITLES: done {ok}/{len(cands)}")

    # 2) 频道 AI 备注（根据最近视频标题）
    changed_ch = False
    if cfg.get("auto_channel_note", True):
        cands_ch = [c for c in channels if not c.get("AI备注")]
        print(f"AI CHANNEL NOTES: {len(cands_ch)} candidates")
        ok_ch = 0
        for ch in cands_ch:
            titles = [
                (v.get("AI中文名") or v.get("title") or "").strip()
                for v in videos
                if v.get("channel_id") == ch.get("id") and v.get("状态") != "短片"
            ]
            titles = [t for t in titles if t][:20]
            if len(titles) < 2:
                print(f"  not enough titles for {ch.get('name')}, skip")
                continue
            try:
                note = make_channel_note(cfg, api_key, ch, titles)
                if note:
                    ch["AI备注"] = note
                    ch["AI备注时间"] = today
                    changed_ch = True
                    ok_ch += 1
                    print(f"  channel {ch.get('name')} -> {note}")
            except Exception as e:  # noqa: BLE001
                print(f"  WARN channel note {ch.get('name')}: {e}", file=sys.stderr)
                if "HTTP 401" in str(e) or "HTTP 402" in str(e) or "HTTP 403" in str(e):
                    break
            time.sleep(0.3)
        print(f"AI CHANNEL NOTES: done {ok_ch}/{len(cands_ch)}")

    # 3) 最近新发布未处理视频摘要
    if cfg.get("auto_summary", True):
        batch = args.summaries if args.summaries is not None else int(cfg.get("summary_batch", 3))
        days = int(cfg.get("summary_days", 14))
        cutoff = (today_cn() - dt.timedelta(days=days)).isoformat()
        cands = [
            v for v in videos
            if v.get("状态") == "未处理"
            and not v.get("AI摘要")
            and (v.get("published") or "") >= cutoff
        ]
        cands.sort(key=lambda v: (v.get("published") or ""), reverse=True)
        cands = cands[:batch]
        print(f"AI SUMMARIES: {len(cands)} candidates (未处理, 近{days}天, 最多{batch}条)")
        ok = 0
        for v in cands:
            desc = (v.get("简介") or "").strip()
            if len(desc) < 60:
                print(f"  no description for {v['id']}, skip")
                continue
            try:
                summary = make_summary(cfg, api_key, v, desc)
                if summary:
                    v["AI摘要"] = summary
                    v["AI摘要来源"] = "简介"
                    v["AI摘要时间"] = today
                    v.pop("AI摘要重试", None)
                    changed = True
                    ok += 1
                    print(f"  summary ok {v['id']} (desc {len(desc)} chars)")
            except Exception as e:  # noqa: BLE001
                print(f"  WARN summary {v['id']}: {e}", file=sys.stderr)
                if "HTTP 401" in str(e) or "HTTP 402" in str(e) or "HTTP 403" in str(e):
                    break
            time.sleep(0.5)
        print(f"AI SUMMARIES: done {ok}/{len(cands)}")

    if changed or changed_ch:
        if changed:
            save("videos.json", videos)
        if changed_ch:
            save("channels.json", channels)
        write_data_js(channels, videos)
        print("saved data.json / data.js")
    else:
        print("no AI changes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
