# Antigravity Daily Work Summary（每日工作总结）

[English Documentation](./README_EN.md) | 中文说明

一个面向 **Antigravity** 的轻量级每日工作总结插件，支持**按逻辑日自动增量总结对话**、**漏跑补全**、**精简日报 / 详细日报 / 周报 / 月报四视图时间轴**、**本地 JSON + Markdown 双存储**，并提供毫秒级秒开的侧边栏面板与浏览器独立网页版。

> 本 README 中的所有界面截图均使用虚构模拟数据生成，不含任何个人隐私或真实对话记录。

---

## 界面预览

![功能动态演示](docs/demo-preview.gif)

### 网页版 · 详细日报（浅色模式）
![网页版详细日报浅色模式](docs/demo-web-detail-light.png)

### 网页版 · 精简日报（深色模式）
![网页版精简日报深色模式](docs/demo-web-brief-dark.png)

### 网页版 · 周报视图
![网页版周报视图](docs/demo-web-weekly-light.png)

### Antigravity 插件侧边栏面板
<p align="left">
  <img src="docs/demo-plugin-panel.png" alt="插件侧边栏面板" width="380" />
</p>

---

## 核心功能

- **增量总结 & 启动自动补漏**：按水位线只提取上次截止之后的新增对话；支持自定义每日固定时间（如 `09:00`），启动插件 3 秒后自动静默检查漏跑，且**只补录过期定时窗口，绝不提前吞入今日进行中的对话**。
- **跨凌晨逻辑日划分**：支持配置睡眠空白阈值（如 `4` 小时）与凌晨截断小时，熬夜工作到次日凌晨的对话仍归属前一天，符合真实作息。
- **四维度时间轴视图**：
  - **详细日报**：按对话为单元展示阶段性换行总结、所属项目标签、活跃次数、覆盖时间段、跨日天数、已归档 / 已删除 / 已编辑状态徽章。
  - **精简日报**：以天为单位生成简洁连贯的当日总览，支持单日右上角 `↻ 重算`，不重扫原始记录即可单独刷新。
  - **周报 / 月报**：基于每日精简总结一键聚合生成周期报告并落盘为 `weekly-YYYY-WXX.md` / `monthly-YYYY-MM.md`；支持开启「每周自动汇总上一完整周的周报」。
  - **单对话 & 项目面板**：右键项目标签可一键切换到该项目专属时间轴；右键或点击对话卡片可查看单对话历史轨迹，空白间隔日自动折叠为同色折线并显示 `间隔 N 天`。
- **双端实时搜索与主题切换**：支持按标题、项目、总结内容与日期进行空格多词实时筛选并高亮命中关键词（`Ctrl+K` 聚焦、`Esc` 清空）；内置跟随系统 / 深色 / 浅色三档手动切换。
- **可编辑 & 初版备份**：双击任意卡片（详细日报、精简日报、周报、月报）即可内联编辑，自动保留最初 AI 生成版本并支持随时对比恢复，同步更新对应 `.md` 文件。
- **独立每日评价与自定义提示词**：
  - 支持在设置页分别自定义「单对话总结」「每日精简总结」「周报总结」「每日评价语气」四组提示词。
  - 评价生成开关独立控制，且**详细日报与精简日报可各自单独选择显示或隐藏评价**（搜索栏右侧带快捷开关胶囊）。
- **双引擎可选**：支持默认 **Antigravity 内置对话**（可直接选择内置模型与思考档位，并可开启自动归档总结对话），也可切换为任意 **OpenAI 兼容第三方 API** 静默运行、不占用侧边栏。
- **秒开架构 & 双端完成提示**：Node.js 轻量 Web UI Sidecar 打开时仅读取本地缓存 JSON，不阻塞扫描；任一端或后台定时任务完成总结/追溯后，插件面板与网页版均会自动刷新并弹出顶部浮动完成提示。
- **历史补全**：网页版内置「补全历史」弹窗，支持按最近 N 天补量或勾选「总结全部历史日志」（自动跳过已总结对话，不影响当前水位线）。

---

## 一键安装

**Windows (PowerShell):**

```powershell
$p = "$env:USERPROFILE\.gemini\config\plugins\daily-work-summary"; git clone https://github.com/shaojiuli/antigravity-daily-work-summary.git $p; Copy-Item "$p\config.example.json" "$p\config.json"
```

**macOS / Linux (Bash):**

```bash
p="$HOME/.gemini/config/plugins/daily-work-summary" && git clone https://github.com/shaojiuli/antigravity-daily-work-summary.git "$p" && cp "$p/config.example.json" "$p/config.json"
```

安装后直接在 Antigravity 的 **Plugins** 中开启 **Daily Work Summary** 即可使用（纯 Python 3 标准库 + Node.js，无需 `pip install`）。

---

## 详细配置与使用

### 1. 复制插件到 Antigravity 插件目录

将本仓库内容放到：

- **Windows**: `%USERPROFILE%\.gemini\config\plugins\daily-work-summary\`
- **macOS / Linux**: `~/.gemini/config/plugins/daily-work-summary/`

### 2. 初始化配置

将 `config.example.json` 复制为 `config.json`，按需修改：

- `storage_root`：保存根目录（程序会自动在其下创建 `DailyWorkSummary/` 文件夹，统一存放 `summaries_store.json` 与每日/每周/每月 `.md` 报告）。
- `target_hour` / `target_minute`：每日定时触发时间。
- `api_provider`：`antigravity`（默认）或 `openai`。

### 3. 启用环境说明

- 依赖 **Node.js**（用于运行 Sidecar 面板服务）与 **Python 3**（标准库即可运行 `daily_summary.py`，无需额外 `pip install`）。
- 如果本机有多个 Python 环境，可通过环境变量 `DWS_PYTHON` 指定解释器路径。

### 4. 启动面板

在 Antigravity 的 **Plugins** 中启用 **Daily Work Summary**，打开侧边栏即可使用；点击顶部 **「🌐 网页版」** 可在默认浏览器中打开带左侧项目树的完整时间轴视图。

你也可以在对话中输入 `/daily-summary` 触发零上下文污染的提前总结。

---

## 目录结构

```text
daily-work-summary/
├── plugin.json                 # Antigravity 插件清单
├── daily_summary.py            # 增量提取、逻辑日划分、存储与导出、周/月报引擎
├── config.example.json         # 配置模板（复制为 config.json 使用）
├── sidecars/
│   └── panel/
│       ├── sidecar.json        # Sidecar 注册配置
│       ├── main.mjs            # 轻量 HTTP API 与后台 10 分钟调度心跳
│       └── index.html          # 插件面板与网页版共用的单页时间轴前端
├── skills/
│   └── daily-summary/
│       └── SKILL.md            # /daily-summary 快捷技能定义
└── docs/                       # 模拟数据示例截图
```

---

## 隐私与安全

- `daily_summary.py` 提取对话文本时会对常见密钥模式进行脱敏。
- 插件自身创建的总结对话（`daily-work-summary*`）自动排除在待总结列表与侧边栏项目树之外。
- `.gitignore` 已排除 `config.json`、`summaries_store.json`、`state.json` 及所有生成的个人日报文件，避免误提交私人数据。

## License

[MIT License](./LICENSE)
