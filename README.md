# 海外频道搬运监测台

跟踪关注的 YouTube 频道发布动态、本地下载 / 汉化 / B 站发布状态。

## 目录结构

- `index.html`：仪表盘页面（纯静态，无外部依赖）
- `data/channels.json`：要监测的频道列表
- `data/videos.json`：全部视频总表（脚本会自动更新标题/播放量/发布时间，人工字段会保留）
- `data/data.js`：由脚本生成，供 `index.html` 直接读取（双击本地打开也能看）
- `更新监测.py`：并行抓取各频道 YouTube RSS 并更新数据（单频道失败不影响其它频道，错误记录在 `data/status.json`）
- `同步B站.py`：抓取 B 站账号（UID 44005846）已发布视频，多信号打分自动匹配并回填 `B站/已发布` 与链接；遇到 B 站限频/风控会快速跳过，保留上次结果
- `AI处理.py`：用 DeepSeek 生成 AI 中文标题和最近新视频的内容摘要（只用标题 + RSS 简介，不抓字幕；需要配置 `DEEPSEEK_API_KEY` 或 `DEEPSEEK`）
- `data/ai_config.json`：AI 相关配置（模型、每次生成数量上限、摘要时间窗口等）
- `data/bili.json`：B 站空间同步结果（含未匹配 / 待确认及候选建议）
- `data/manual_match.json`：人工强制匹配表（优先级最高）
- `data/status.json`：上次抓取状态（各频道是否失败）
- `.github/workflows/update.yml`：GitHub Actions 每天自动执行更新

## 本地使用

```bash
# 普通联网环境
python 更新监测.py

# 本地需要走代理时
python 更新监测.py --proxy http://127.0.0.1:7892
```

更新后直接双击 `index.html` 即可查看（无需起服务）。

抓取到新视频时，终端会列出 `NEW:` 清单。

## 人工维护字段（直接改 `data/videos.json`）

| 字段 | 含义 | 示例 |
| :--- | :--- | :--- |
| `中文名` | 汉化后的标题 / 文件夹名 | `绝对零度 01 - 冰封城市100小时` |
| `本地目录` | 本地 `out/yt/` 下对应目录 | `绝对零度 01 - 冰封城市100小时` |
| `状态` | `未处理` / `仅下载` / `预览完成` / `成片完成` / `短片` | `成片完成` |
| `B站` | `未发布` / `已发布` / `不搬` | `已发布` |
| `B站链接` | 发布后的 B 站视频地址 | `https://www.bilibili.com/video/BV...` |
| `备注` | 任意备注 | `云健配音` |

标题含 `#` 的 YouTube Shorts 会自动标成 `短片`，默认不在「全部」列表里显示，可在顶部切到「短片」查看。

## B 站匹配策略

标题常改、封面常换、发布时间也可能和 YouTube 差几天，所以匹配不依赖单一条件，而是综合打分：

- **时长（62%）**：误差 ≤2 秒满分；≤5 秒、≤15 秒、≤12% 依次降低权重，可容忍剪片头 / 剪广告造成的小幅变化
- **标题/简介相似度（28%）**：同时与台账的 `中文名`、YouTube 原英文标题、`本地目录` 比较，并检查集数编号（同为 01 / 02 会加分，对不上会扣分）
- **发布时间窗口（10%）**：B 站发布时间必须不早于原片，间隔越短分越高
- **一对一分配 + 置信度门槛**：高分且明显领先才自动标记；有歧义或分数不足会放进页面的“待确认”区，并给出候选建议，不会乱标
- **已确认的映射会锚定**：前一天匹配成功的 BV 号会保留，不会每天来回跳

如果自动匹配仍不对，编辑 `data/manual_match.json` 人工指定（优先级最高）：

```json
{
  "BV1xxxxxxxxx": "YouTube视频ID"
}
```

## 面向长期（50+ 频道）的设计

- 频道抓取已改为 8 线程并行，单频道失败只记录错误，不拖垮整次更新
- 页面在频道数超过 8 个时自动隐藏大卡片，改用顶部下拉框筛选
- 列表默认分页 40 条，支持“加载更多”、排序（最新 / 待处理优先 / 时长 / 播放量）和关键词搜索
- 额外建议（目前未启用，需要时再加）：
  - 新视频超过 30 秒以上的改动，可跑一次音频/画面指纹（如 chromaprint / 抽帧哈希）做深度校验
  - 每日指标另存历史快照，用来画播放增长曲线
  - 新视频多时按频道分组刷新或拆成每周汇总邮件/Issue 提醒

## DeepSeek AI 功能

在 GitHub 仓库里配置 Secret（**不是**放到网页或代码里）：

1. 打开仓库页面 → 顶部 **Settings** → 左侧 **Secrets and variables** → **Actions**
2. 点 **New repository secret**，Name 填 `DEEPSEEK_API_KEY`，Secret 填 DeepSeek 的 API Key，保存即可

`data/ai_config.json` 已预置好，一般不需要改：

| 配置项 | 当前值 | 说明 |
| :--- | :--- | :--- |
| `auto_title` | `true` | 给没有人工中文名的长视频生成 `AI中文名`，每次最多 `title_batch` 条，结果永久缓存 |
| `title_batch` | `60` | 首次可一次补完存量，之后每天只有新视频 |
| `auto_summary` | `true` | 仅对 `状态=未处理` 且最近 `summary_days` 天内发布的视频生成摘要 |
| `summary_batch` | `3` | 每次最多生成 3 条摘要，控制成本 |
| `summary_days` | `14` | “新发布”的时间窗口（天） |
| `summary_max_chars` | `20000` | 送给模型的 RSS 视频简介最大字符数 |
| `timeout` | `90` | 单次调用 DeepSeek 的超时时间（秒） |

- 摘要只依据视频标题和频道 RSS 提供的简介生成，不抓取字幕，速度更快也不怕反爬。
- 已有 `AI中文名` / `AI摘要` 的视频不会重复调用 API；人工填写的 `中文名` 永远优先于 AI 标题。
- 页面上 AI 中文标题会标注“AI 中文名”，摘要可点开查看。
- 筛选栏里有“已发布”标签，点击即可集中查看 B 站已发布作品（B 站标题、发布时间、时长、播放、对应原片、直达链接），数据来自 `data/bili.json`。

## 页面人工标记（GitHub 写入）

页面右上角「GitHub 标记设置」里填一个 Fine-grained PAT 后，每张视频卡片右侧的「人工标记」按钮可以设置：

- B 站状态：`已发布` / `不搬` / `未发布`
- B 站链接或 BV 号（标记已发布时填）
- 中文名、备注

保存后页面会通过 GitHub API 把人工标记写入仓库 `data/overrides.json` 并自动 commit；脚本导出的数据和页面均以人工标记为最高优先级，自动匹配/自动抓取不会覆盖。Token 只存在你当前浏览器的 localStorage 里，不会进仓库。

### 生成 Token（只需一次）

1. GitHub 右上角头像 → Settings → Developer settings → Personal access tokens → **Fine-grained tokens** → Generate new token
2. Resource owner 选 `eziru`；Repository access 选 **Only select repositories** → 只勾 `eziru/yt-monitor`
3. Permissions → Repository permissions → **Contents: Read and write**（其余保持 No access）
4. 生成后复制 `github_pat_...`，到监测台页面点「GitHub 标记设置」粘贴保存

注意：这个 Token 相当于该仓库的写入权限，只保存在你本机浏览器；如果泄露可在 GitHub 里随时撤销重生成。

## 页面直接添加频道

监测台右上角点「＋ 添加频道」，粘贴 YouTube 频道链接（`https://www.youtube.com/@xxx`）、`@handle`、频道 ID（`UC` 开头）或该频道任意视频链接，提交即可，无需改代码。

流程：页面用 GitHub Token 把请求写入 `data/pending_channels.json` → 这次提交自动触发 GitHub Actions → `更新监测.py` 解析频道（ID、名称、订阅数、最新视频）并并入 `data/channels.json` → 页面会轮询显示结果，成功后刷新即可看到新频道。处理结果记录在 `data/channel_add_result.json`。只复用已有的 `Contents: Read and write` Token，不需要额外权限。

## 部署到 GitHub Pages

1. 在 GitHub 新建仓库（如 `yt-monitor`），把本目录推上去；
2. 仓库 Settings → Pages → Source 选 `Deploy from a branch`，分支 `main`、目录 `/ (root)`；
3. 仓库 Settings → Actions → General → Workflow permissions 选 `Read and write permissions`（工作流需要提交数据更新）；
4. 之后每天北京时间 9:00 自动更新，也可以在 Actions 页手动点 `Run workflow`。

- 频道卡片上的简介备注由 AI 根据该频道最近视频标题自动生成（存在 `channels.json` 的 `AI备注` 字段），添加频道时不需要手动填备注。
