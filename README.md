# 海外频道搬运监测台

跟踪关注的 YouTube 频道发布动态、本地下载 / 汉化 / B 站发布状态。

## 目录结构

- `index.html`：仪表盘页面（纯静态，无外部依赖）
- `data/channels.json`：要监测的频道列表
- `data/videos.json`：全部视频总表（脚本会自动更新标题/播放量/发布时间，人工字段会保留）
- `data/data.js`：由脚本生成，供 `index.html` 直接读取（双击本地打开也能看）
- `更新监测.py`：抓取各频道 YouTube RSS 并更新数据
- `同步B站.py`：抓取 B 站账号（UID 44005846）已发布视频，按时长匹配并回填 `B站/已发布` 与链接
- `data/bili.json`：B 站空间同步结果（含未匹配 / 待确认列表）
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

## 部署到 GitHub Pages

1. 在 GitHub 新建仓库（如 `yt-monitor`），把本目录推上去；
2. 仓库 Settings → Pages → Source 选 `Deploy from a branch`，分支 `main`、目录 `/ (root)`；
3. 仓库 Settings → Actions → General → Workflow permissions 选 `Read and write permissions`（工作流需要提交数据更新）；
4. 之后每天北京时间 9:00 自动更新，也可以在 Actions 页手动点 `Run workflow`。
