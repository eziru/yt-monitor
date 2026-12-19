# -*- coding: utf-8 -*-
"""用 DeepSeek API 为新视频生成中文标题和内容摘要。

环境变量：DEEPSEEK_API_KEY（GitHub Actions Secrets 里配置）
配置文件：data/ai_config.json

规则：
  · 中文标题：只给「没有人工中文名、也没有 AI 中文名」的视频生成，生成后缓存到 AI中文名；
             人工填写的 中文名 永远优先。
  · 内容摘要：只对「状态=未处理 且 发布时间在最近 summary_days 天内」的视频生成，
             每次最多 summary_batch 条，结果缓存到 AI摘要；
             需要先抓英文字幕（yt-dlp），无字幕会自动重试，多次失败后标记。
  · 已有 AI中文名 / AI摘要 的永不重复调用，控制成本。
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
    bili = load("bili.json", {})
    unm = list(bili.get("unmatched") or []) + list(bili.get("ambiguous") or [])
    status = load("status.json", {})
    with open(os.path.join(DATA, "data.js"), "w", encoding="utf-8") as f:
        f.write("window.CHANNELS = " + json.dumps(channels, ensure_ascii=False) + ";\n")
        f.write("window.VIDEOS = " + json.dumps(videos, ensure_ascii=False) + ";\n")
        f.write("window.BILI_UNMATCHED = " + json.dumps(unm, ensure_ascii=False) + ";\n")
        f.write("window.STATUS = " + json.dumps(status, ensure_ascii=False) + ";\n")
        f.write('window.UPDATED_AT = "' + dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M") + '";\n')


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


def parse_json3(text):
    try:
        d = json.loads(text)
        parts = []
        for e in d.get("events", []):
            segs = e.get("segs")
            if not segs:
                continue
            s = "".join(x.get("utf8", "") for x in segs)
            s = s.replace("\n", " ").strip()
            if s:
                parts.append(s)
        return " ".join(parts)
    except Exception:  # noqa: BLE001
        return ""


def parse_srt(text):
    lines = []
    for line in text.splitlines():
        l = line.strip()
        if not l or l.isdigit() or "-->" in l:
            continue
        lines.append(re.sub(r"<[^>]+>", "", l))
    return " ".join(lines)


def fetch_transcript(vid, proxy=""):
    """用 yt-dlp 抓英文自动字幕，返回去除时间戳的纯文本。"""
    exe = shutil.which("yt-dlp")
    if not exe:
        return ""
    tmp = tempfile.mkdtemp(prefix="ytsub_")
    try:
        cmd = [
            exe, "--skip-download", "--no-warnings",
            "--write-auto-subs", "--write-subs",
            "--sub-langs", "en.*,en", "--sub-format", "json3/srt",
            "-o", os.path.join(tmp, "%(id)s"), f"https://www.youtube.com/watch?v={vid}",
        ]
        if proxy:
            cmd[1:1] = ["--proxy", proxy]
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        files = os.listdir(tmp)
        for fn in sorted(files):
            p = os.path.join(tmp, fn)
            raw = open(p, encoding="utf-8", errors="ignore").read()
            if fn.endswith(".json3"):
                txt = parse_json3(raw)
                if txt:
                    return txt
        for fn in sorted(files):
            if fn.endswith(".srt"):
                p = os.path.join(tmp, fn)
                txt = parse_srt(open(p, encoding="utf-8", errors="ignore").read())
                if txt:
                    return txt
        return ""
    except Exception as e:  # noqa: BLE001
        print("  transcript error:", type(e).__name__, str(e)[:120], file=sys.stderr)
        return ""
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def fetch_transcript_curl(vid):
    """备用：用 curl 抓 watch 页，解析 captionTracks 后取 json3 字幕。"""
    curl = shutil.which("curl")
    if not curl:
        return ""
    tmp = tempfile.mktemp(suffix=".html")
    try:
        r = subprocess.run(
            [curl, "-s", "--compressed", "--max-time", "25", "-A", UA,
             "-H", "Accept-Language: en-US,en;q=0.9",
             "-b", "CONSENT=YES+cb.20210328-17-p0.en+FX+123",
             f"https://www.youtube.com/watch?v={vid}&hl=en", "-o", tmp],
            capture_output=True, timeout=35,
        )
        if r.returncode != 0 or not os.path.exists(tmp):
            return ""
        html = open(tmp, encoding="utf-8", errors="ignore").read()
        m = re.search(r'"captionTracks":(\[.*?\])', html)
        if not m:
            return ""
        tracks = json.loads(m.group(1).replace("\\u0026", "&"))
        en = [t for t in tracks if (t.get("languageCode") or "").startswith("en")]
        if not en:
            return ""
        url = en[0].get("baseUrl", "")
        if not url:
            return ""
        r2 = subprocess.run([curl, "-s", "--max-time", "25", "-A", UA, url + "&fmt=json3"], capture_output=True, timeout=35)
        if r2.returncode == 0 and r2.stdout:
            txt = parse_json3(r2.stdout.decode("utf-8", "ignore"))
            if txt:
                return txt
        return ""
    except Exception:  # noqa: BLE001
        return ""
    finally:
        try:
            os.remove(tmp)
        except Exception:  # noqa: BLE001
            pass


def make_summary(cfg, api_key, v, transcript, source="字幕"):
    limit = int(cfg.get("summary_max_chars", 20000))
    text = transcript.strip()
    if len(text) > limit:
        tail = int(limit * 0.15)
        text = text[: limit - tail] + "\n...\n" + text[-tail:]
    if source == "字幕":
        system = (
            "你是视频内容编辑。根据给出的英文字幕，用中文写一段3到5句话的内容摘要，"
            "说清这期视频具体讲了什么、关键事件或转折；客观准确，不分点、不添加字幕里没有的信息，"
            "控制在150到250字左右，只输出摘要正文。"
        )
        user = f"视频标题：{v['title']}\n\n字幕内容：\n{text}"
    else:
        system = (
            "你是视频内容编辑。根据视频标题和简介，用中文写一段3到5句话的内容梗概，"
            "说明这期视频的主题和主要看点；客观准确，不分点、不编造简介里没有的具体情节，"
            "控制在120到220字左右，只输出正文。"
        )
        user = f"视频标题：{v['title']}\n\n视频简介：\n{text}"
    return call_deepseek(cfg, api_key, system, user, temperature=0.4, max_tokens=500).strip()


def today_cn():
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy", default=os.environ.get("YT_PROXY", ""))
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

    # 2) 最近新发布未处理视频摘要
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
            print(f"  fetching transcript {v['id']} ...")
            tr = fetch_transcript(v["id"], args.proxy)
            source = "字幕"
            if len(tr) < 80:
                tr = fetch_transcript_curl(v["id"])
            if len(tr) < 80:
                tr = (v.get("简介") or "").strip()
                source = "简介"
            if len(tr) < 80:
                v["AI摘要重试"] = int(v.get("AI摘要重试") or 0) + 1
                if v["AI摘要重试"] >= 3:
                    v["AI摘要"] = "（该视频暂无可用字幕和简介，无法生成摘要）"
                    v["AI摘要来源"] = "无"
                    v["AI摘要时间"] = today
                changed = True
                print(f"  no transcript/desc for {v['id']} (retry {v['AI摘要重试']})")
                continue
            try:
                summary = make_summary(cfg, api_key, v, tr, source)
                if summary:
                    v["AI摘要"] = summary
                    v["AI摘要来源"] = source
                    v["AI摘要时间"] = today
                    v.pop("AI摘要重试", None)
                    changed = True
                    ok += 1
                    print(f"  summary ok {v['id']} (source={source}, {len(tr)} chars)")
            except Exception as e:  # noqa: BLE001
                print(f"  WARN summary {v['id']}: {e}", file=sys.stderr)
                if "HTTP 401" in str(e) or "HTTP 402" in str(e) or "HTTP 403" in str(e):
                    break
            time.sleep(0.5)
        print(f"AI SUMMARIES: done {ok}/{len(cands)}")

    if changed:
        save("videos.json", videos)
        write_data_js(channels, videos)
        print("saved videos.json / data.js")
    else:
        print("no AI changes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
