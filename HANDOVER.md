# OpenCode 增强交接文档：持久记忆 + TUI 侧边栏看板 + 网页版聊天（exe 一键启动）

> 交接对象：在本机（Windows）继续维护这三套增强功能的接手者。
> 本文档记录需求来源、已落地的全部改动、关键接口细节、验证证据、已知问题与运维手册。
> **铁律：所有路径、端口、配置字段均来自实际操作与 API 实测，不要凭猜测改动；改前先看第 10 章"踩坑记录"。**

---

## 1. 一句话总览

在原生 OpenCode（v2.5.0，后台服务方式运行）之上做了三层增强：

| 层 | 内容 | 入口 |
|---|---|---|
| 记忆层 | 全局插件 `opencode-mem@3`，跨会话持久记忆 | Web UI `http://127.0.0.1:4747` |
| 终端界面层 | TUI 侧边栏插件 `token-dashboard`（Token 看板 + 项目记录） | 终端右侧边栏 / 命令 `/token-dashboard` |
| 网页层 | 自研中文网页聊天（模型切换、发图片、Ctrl+Z 撤回、多网页防冲突排队） | 双击 `OpenCodeWebChat.exe` → `http://127.0.0.1:28686/` |

---

## 2. 需求演进（三次迭代）

1. **第一轮**：找不到之前的聊天记录；希望给 OpenCode 加持久记忆；界面升级，旁边有 Token 看板栏和项目记录。
2. **第二轮**：网页里也能和 AI 对话；打包成双击即弹网页的 exe 桌面启动程序；网页全中文，网页提问直接进入 OpenCode 会话。
3. **第三轮**：网页改版——参考记忆看板样式、深浅模式、字体规范、桌面图标更换、AI 操作细节同步、多网页并发防冲突；再追加：网页可切换模型、项目记录可点开且排版规范、对话展示不用"框着的窗口"要适配环境、采用好看的网页字体（参考 GitHub 设计规范）、整体风格接近 Codex、对话框可放图片、Ctrl+Z 撤回上一步。

---

## 3. 环境与基础事实（排障前先确认这些）

| 项 | 值 |
|---|---|
| 操作系统 | Windows（PowerShell 5.1，`&&`/`||` 不支持，见第 10 章） |
| OpenCode 版本 | 服务端 `2.5.0`（`opencode.cmd service status` / `/api/info` 实测） |
| OpenCode 服务地址 | `http://127.0.0.1:28894`（端口可能随服务重启变化，不要写死，用发现逻辑拿，见 6.1） |
| 服务鉴权 | HTTP Basic，用户名固定 `opencode`，密码在 `~/.config/opencode/service.json` 的 `password` 字段（43 字符，**不要外泄/不要写进文档或代码**） |
| 会话数据库 | `C:\Users\Administrator\.local\share\opencode\opencode.db`（SQLite，备份后再动） |
| 全局配置目录 | `C:\Users\Administrator\.config\opencode\`（`opencode.jsonc`、`cli.json`、`AGENTS.md`、`service.json`、插件目录 `plugins\`） |
| 工作区 | `D:\Projects\`（下有 `wartech_tactics\` Godot 项目、`_probe3d\` 3D 探针项目、`opencode-web-chat\` 本项目） |
| Python | 3.12.10，PyInstaller 6.22.3、fonttools 4.69、Pillow 已装 |
| Node | v26.15.0（`opencode.cmd` 在 `%APPDATA%\npm\`；PowerShell 执行策略会拦截 `opencode.ps1`，一律用 `opencode.cmd` 或 `& opencode.cmd`） |
| 语言约定 | 全程简体中文（全局 `AGENTS.md` 已约定）；代码/路径/字段名保持原样 |

### 3.1 历史会话为何"消失"（已定位，非数据丢失）

- 会话按工作目录（cwd）归属项目，TUI 默认按当前目录过滤：此前主要会话在 `C:\Users\Administrator`，切到 `D:\Projects` 后看不见。
- 修复：`cli.json` 设置 `tabs.scope = "global"`（会话页签全局可见）+ 侧边栏/网页版展示全部项目与会话。
- 初次盘点时共 7 个根会话，代表性的：`ses_da58fdbabffebdBshH974qjHLk`「把模型切换为 max」、`ses_da5afcbd1ffeFNZN02dRe4Hml8`「Three.js 3D 马里奥小游戏」；当前主会话为 `ses_da251ff9effez8M0hA2FmzQuSg`「记忆功能与 token 看板」。
- Token 总量用 `GET /api/experimental/session/stats` 查（字段：input/output/reasoning/cache.read、sessions/prompts/steps、按模型明细）。

---

## 4. 第一层：持久记忆插件 opencode-mem@3

### 4.1 选型结论（GitHub API 按星数筛过）

| 项目 | 结论 |
|---|---|
| [tickernelz/opencode-mem](https://github.com/tickernelz/opencode-mem)（约 1929★） | ✅ 选用。原生 OpenCode V2 插件，本地 Turso 向量库，自动提炼+回注、Web UI |
| [cytostack/openwolf](https://github.com/cytostack/openwolf)（约 2413★） | 备选。每项目 `.wolf/` 文件记忆，无额外模型调用，但需逐项目 init |
| [rohitg00/agentmemory](https://github.com/rohitg00/agentmemory)（约 30848★） | 备选。独立守护进程 + MCP，安装交互重、需常驻 |

### 4.2 已落地的配置

- `~/.config/opencode/opencode.jsonc`：`"plugins": ["opencode-mem@3"]`（保留原 `model: opencode/deepseek-v4.1-flash-free`）。插件列表 API 确认 `opencode-mem 3.0.5` 为 active、含 tui 伴生部件。
- `~/.config/opencode/opencode-mem.jsonc`（新建，关键项）：

```jsonc
{
  "embeddingModel": "Xenova/all-MiniLM-L6-v2",
  "embeddingDtype": "q8",
  "opencodeProvider": "opencode",
  "opencodeModel": "deepseek-v4.1-flash-free",
  "autoCaptureLanguage": "zh",
  "autoCaptureIdleDelayMs": 60000,
  "webServerEnabled": true, "webServerPort": 4747, "webServerHost": "127.0.0.1",
  "memory": { "defaultScope": "project" },
  "chatMessage": { "enabled": true, "recall": "both", "recallScope": "all-projects", "maxMemories": 3, "excludeCurrentSession": true }
}
```

### 4.3 踩坑与修复（重要）

- 首次启用时默认嵌入模型 `Xenova/nomic-embed-text-v1` 在当前网络下下载超过插件子进程 60 秒上限，反复超时（日志 `embedding-subprocess: timed out after 60000ms`，见 `~/.opencode-mem/opencode-mem.log`）。
- 修复：改用小模型 `Xenova/all-MiniLM-L6-v2` + `embeddingDtype: q8`（约 22MB），并在插件外手动下好完整文件到缓存：`~/.opencode-mem/data/.cache/Xenova/all-MiniLM-L6-v2/{config.json,tokenizer.json,tokenizer_config.json,onnx/model_quantized.onnx}`。实测用插件自带 transformers 加载仅 189ms、输出 384 维。
- **生效条件**：运行中进程已缓存旧配置/失败状态，改完嵌入模型后必须执行一次 `/reload` 或重启 OpenCode 才会按新模型初始化。交接时此步状态需接手人现场确认（见 10.1）。
- Windows 注意：该插件记忆库同一时间只能被一个 OpenCode 会话进程占用，多开可能报 `database is locked`。
- 自动提炼每会话空闲 60 秒后用 deepseek 免费模型做结构化总结（走已登录 provider，无额外 Key）；敏感内容用插件 `<private>...</private>` 标签保护。
- 记忆工具（Code Mode `memory`）：`add/search/profile/list/forget/export/import/migrate`，scope 分 project/all-projects。

---

## 5. 第二层：TUI 侧边栏插件 token-dashboard

### 5.1 位置与结构

`C:\Users\Administrator\.config\opencode\plugins\token-dashboard\`

```
package.json        exports "."→index.ts, "./tui"→dist/tui.js（import/types 对象形式，照 opencode-mem 对齐）
index.ts            服务端占位插件（id: token-dashboard，无逻辑）
index.d.ts          类型占位
dist/tui.js         由 tui.tsx 经 esbuild 构建（--bundle --format=esm --jsx=automatic --jsx-import-source=@opentui/solid，外部依赖 @opencode/plugin/tui、@opentui/solid、solid-js、@opentui/core）
dist/tui.d.ts       类型占位
tui.tsx             源码（改这里后需重新构建 dist/tui.js）
tui.ts / tui.js     根目录入口转到 dist/tui.js（覆盖宿主的发现布局与 fallback 规则）
```

重新构建命令（在插件目录）：
```powershell
npx -y esbuild tui.tsx --bundle --format=esm --loader:.tsx=tsx --jsx=automatic --jsx-import-source=@opentui/solid --outfile=dist/tui.js --external:@opencode/plugin/tui --external:@opentui/solid --external:solid-js --external:@opentui/core
```

### 5.2 功能

- 用 V2 TUI 插件 API 的 `sidebar.content` 插槽挂到聊天右侧边栏：当前会话标题与入/出/推理/缓存 tokens、成本；全部根会话总量；项目记录（项目名 + 会话数）；最近 5 个会话（● 当前/○ 其它、总 tokens、时间）。
- 数据全部来自宿主缓存 `context.data.session.list()/get()/cost()`、`context.data.project.list()`，JSX 表达式即响应式访问器，数据变化自动刷新；金额/token 用紧凑格式化（K/M）。
- 命令 `/token-dashboard`（keymap 注册，palette+slash）打开 `session.panel` 全屏面板看全部根会话与项目。
- 宿主要点（V2 文档核实）：发现布局为 `<全局配置>/plugins/<name>/{index.ts,tui.ts}`；包型插件需 exports 带 `"import"` 条件对象才会被识别出 tui 特性，纯字符串形式不认。

### 5.3 界面全局设置 cli.json（新建）

`~/.config/opencode/cli.json`：主题 `tokyonight`（mode system）、动画开、鼠标开、`session.sidebar=auto`、滚动条开、`thinking=hide`、`tps=true`、`markdown=rendered`、`tabs.scope=global`（关键：解决跨目录看不见旧会话）、终端标题开。

### 5.4 验证状态

- 服务端插件列表确认 `token-dashboard` local/active。
- 逻辑用桩数据跑过运行时测试（渲染文本、总量统计排除子会话、项目计数断言通过）。
- **视觉效果需重启 TUI 后现场确认**（特性标记在长驻服务里有缓存，重启后才按新 package.json 扫描）。

---

## 6. 第三层：网页版聊天（后端 + 中文前端 + exe）

项目目录：`D:\Projects\opencode-web-chat\`

```
OpenCodeWebChat.exe     双击启动（单文件，约 15.5MB，含字体与图标）
server.py               后端（仅 Python 标准库）：静态页服务 + 转发 OpenCode API + 发送队列
web/index.html          中文前端（单文件，深浅主题、项目树、模型切换、图片、撤回、工具详情时间线）
web/app.ico / app.png   应用图标（make_icon.py 生成）
web/fonts/              Inter 四档 woff2 + 思源黑体子集 woff2（7.4MB）
make_icon.py            图标生成脚本（Pillow）
README.md               使用说明
HANDOVER.md             本文档
build/、*.spec          PyInstaller 中间产物
桌面快捷方式              C:\Users\Administrator\Desktop\OpenCode网页版.lnk → exe（IconLocation=exe,0）
```

### 6.1 后端如何调到 OpenCode（关键设计）

不要写死端口、不要让浏览器直连 OpenCode（会跨域且无鉴权方案）。`server.py` 启动时发现服务：
1. 执行 `opencode.cmd service status`，取第一行 `http://127.0.0.1:<port>`；
2. 读 `~/.config/opencode/service.json` 的 `password`，拼 Basic 头 `opencode:<password>`；
3. 遇 401/连接失败自动重新发现一次（应对服务重启换端口）。
浏览器只连本机网页服务 `127.0.0.1:28686`，两端都不对外bind。

### 6.2 网页后端接口一览（`server.py` Handler）

| 路由 | 方法 | 转发到 OpenCode | 说明 |
|---|---|---|---|
| `/` | GET | — | 返回 `web/index.html` |
| `/app.ico`、`/fonts/*` | GET | — | 图标与字体（woff2，带缓存头） |
| `/api/health` | GET | — | `{"ok":true}` |
| `/api/state` | GET | `/api/session` + `/api/project` + `/api/experimental/session/stats` | 一次给前端：根会话精简列表、项目、总统计 |
| `/api/sessions/{id}/context` | GET | `/api/session/{id}/context` + `/api/session/active` | 归一化时间线（含工具细节）+ `running` + `queued` |
| `/api/sessions` | POST | `/api/session` | 建会话，body `{title?, location:{directory}}` |
| `/api/sessions/{id}/prompt` | POST | `/api/session/{id}/prompt` | **经发送队列**（见 6.3），body `{text, client_id?, files?:[{uri}]}` |
| `/api/models` | GET | `/api/model` | 精简为 `{id, providerID, name, variants[], vision}`；`vision` = `capabilities.input` 含 `"image"` |
| `/api/agents` | GET | `/api/agent` | 过滤掉 compaction/title/summary 内部智能体，只留 Build/General/Explore/Plan |
| `/api/sessions/{id}/model` | POST | `/api/session/{id}/model` | body 转发 `{model:{id, providerID, variant?}}` |
| `/api/sessions/{id}/agent` | POST | `/api/session/{id}/agent` | body 转发 `{agent}` |
| `/api/sessions/{id}/revert/stage` | POST | 同名 | body `{messageID}`，暂存撤回 |
| `/api/sessions/{id}/revert/commit` | POST | 同名 | body `{}`，确认撤回 |
| `/api/sessions/{id}/revert` | DELETE | 同名 | 取消暂存撤回 |
| `/api/exit` | POST | — | 延迟 0.3s 调用 `server.shutdown()` |

OpenCode 侧关键请求体（均已用 OpenAPI/`/api` 实测核对）：
- 发消息：`POST /api/session/{id}/prompt`，必填 `{"text": "..."}`，图片文件为 `files:[{"uri":"data:image/png;base64,..."}]`（上限约 20MB/文件；服务端亦支持 `file:` URL 与 `media:` 引用）。该接口**立即返回消息 id 即排队完成**，不等 AI 答完。
- 切模型：`POST /api/session/{id}/model`，`{"model":{"id":"<modelID>","providerID":"opencode","variant":"max?"}}`（注意字段是 `id` 不是 `modelID`）。
- 切智能体：`POST /api/session/{id}/agent`，`{"agent":"build"}`。
- 撤回：`POST .../revert/stage {"messageID":"msg_..."}` → `POST .../revert/commit {}` / `DELETE .../revert`。
- 取对话（时间顺序）用 **`/context`** 接口；`/message` 接口是倒序且给扁平 `text`，助手正文在 `content` parts 里，不要选错。

### 6.3 上下文归一化（前端时间线的数据来源）

`normalize_context()` 把 OpenCode context 条目转成网页结构（丢弃 system/idle 条目以免噪音）：
- user → `{id, role:user, text, images[], time}`；图片在原始条目 `files:[{data:"<纯base64>", mime:"image/png", source:{type:"inline"}}]`，后端拼回 `data:<mime>;base64,<data>` 供前端回显；
- assistant → `{id, role:assistant, text, events[], time, finished}`，`events` 按原始顺序：`{kind:"text"}`、`{kind:"tool", id, name, status, input(≤600字), output(≤1500字), truncated}`（取自 `part.state.{status,input,content[].text,metadata.truncated}`）、`{kind:"reasoning"}`；
- 判断"本轮是否完成/正在运行"：优先看 `/api/session/active`，兜底规则为"最后一条 user 之后是否已有带正文的 assistant"。

### 6.4 多网页并发防冲突（已实现并实测）

- **不同会话**：天然并行，无冲突。
- **同一会话**：后端每会话一个 FIFO 队列（`_queues`）+ 忙碌标记（`_busy`）：同一时刻只发一条到 OpenCode 并等其完成（`_wait_finished` 轮询 context，见到该用户消息之后带 `finish` 的 assistant 即判完成，超时 600s 放行并记日志），再发下一条；前端显示「排队中，前方还有 N 条」。
- **重复提交去重**：前端每次发送生成 `client_id`（`crypto.randomUUID` 或时间戳兜底），后端 120 秒窗口内同 id 直接返回 `{duplicated:true}` 不重复发；前端按钮发送期间禁用是第二道防线。
- **多标签页同步**：`BroadcastChannel("opencode-web-chat")` 任一页发送/新建后通知其余页立即 `pollMessages + loadState`；选中会话存在 `sessionStorage`（每标签页独立，可各看不同会话）。
- **单实例防双开**：`Server` 子类显式 `allow_reuse_address=False` + `daemon_threads=True`。背景：Windows SO_REUSEADDR 会让两个实例同时监听、请求被随机分发（曾因此出现旧版页面/404 混答的诡异问题）。端口占用时二次启动 exe 只打开已有网页然后退出。

### 6.5 前端功能清单（web/index.html）

- 布局：左栏（品牌、会话搜索、**项目会话树**、Token 看板卡、刷新/关闭服务）+ 右主区（顶栏控制、撤回确认条、对话流、底部悬浮输入框）。全幅自适应，窄屏侧边栏变顶部区；中心列 max-width 820px 居中。
- 项目树：项目按最新会话倒序，行内为「chevron + 文件夹图标 + 项目名（单行省略）+ 完整路径小字（单行省略）+ 数量徽章」；点击展开/收起（打开状态记在 `state.openProjects`，当前会话项目默认展开）；会话行显示标题、时间、模型与档位，当前项高亮；搜索框按标题/模型过滤并自动展开命中分组；空项目给「在此目录新建会话」。
- 主题与字体：GitHub Primer 中性色系（深色底 `#0d1117`、边框 `#30363d`、文字 `#f0f6fc`/muted `#9198a1`；浅色底 `#fff`、侧栏 `#f6f8fa`、边框 `#d1d9e0`）+ 紫色品牌强调（`#7c3aed/#8b5cf6`，与记忆看板和新图标一致）。深/浅切换按钮在顶栏，`localStorage["opencode-web-theme"]` 持久化，首开跟随系统，head 内联脚本先定主题防闪烁。
- 字体：`--font-sans: "Inter","Noto Sans SC",-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif`；等宽走 JetBrains Mono/ui-monospace 栈。均为本地 `@font-face`（见 6.7）。
- 对话渲染：助手纯文本流无气泡框（仅头像），用户消息柔和气泡靠右；Markdown 轻量实现（代码块、表格、标题、列表、粗体、行内代码、链接，先转义再变换）；工具/思考为可展开详情卡（状态 pill、输入参数、输出结果），展开状态用 `openCards` 集合跨轮询保留；运行中显示「AI 正在处理…」。
- 模型切换：顶栏「模型名 + provider」胶囊按钮 → 下拉面板（搜索框 + 列表，当前项打勾，支持图片的模型带「👁 图片」标）；档位下拉随模型 variants 生成（无变体时禁用）；智能体下拉（Build/General/Explore/Plan）。切换成功后刷新状态并广播其他标签页。
- 图片输入：按钮选图、`Ctrl+V` 粘贴、拖拽整窗投放（虚线遮罩提示）三种；前端 Canvas 缩放至最长边 1568px（PNG 小图保 PNG，其余 JPEG 0.88），上限 6 张/单图 18MB，缩略图可逐张删；发送时附为 `files[].uri` 数据 URL；当前模型已知不支持图片（`vision:false`）时发送前确认提醒。历史图片在用户消息中回显。
- Ctrl+Z 撤回：焦点在对话区时触发（输入框内不拦截、保持文字撤销），找最近一条带 id 的 user 消息 → stage → 横条确认（显示将被移除条数）→ commit/取消。**撤回仅对话上下文，不回滚文件改动。** AI 运行中时提示等待结束后再撤回。
- 轮询节奏：对话 2s、状态 15s；`renderMessages` 以内容 key 跳过无变化重绘，贴近底部时自动滚底。

### 6.6 图标

`make_icon.py`（Pillow）绘制 1024px：紫色竖向渐变（#8b5cf6→#6d28d9）圆角底 + 白色对话气泡 + 三个紫点，输出多尺寸 `web/app.ico`（16–256）与预览 `web/app.png`。打包时 `--icon web/app.ico`，快捷方式 `IconLocation` 指 exe 第 0 组图标。换样式时改脚本重跑即可。

### 6.7 字体子集生成（已完成，记录以便复现）

```powershell
pip install fonttools brotli
# Inter 四档：fontsource jsdelivr latin-400/500/600/700-normal.woff2 → web/fonts/inter-<w>.woff2（各约 24KB）
# 思源黑体可变字体全量 17.8MB，子集后 7.4MB：
python -m fontTools.subset NotoSansSC-VF.ttf --output-file=web/fonts/noto-sans-sc.woff2 --flavor=woff2 `
  --unicodes="U+0020-007E,U+00A0-00FF,U+2000-206F,U+2190-22FF,U+3000-303F,U+FF00-FFEF,U+3400-4DBF,U+4E00-9FFF" `
  --layout-features="*" --desubroutinize --notdef-glyph --recommended-glyphs
```
CSS 中思源声明为 `font-weight: 100 900` 可变字体一档通吃。代价：exe 从 8MB 增至约 15.5MB；若要瘦身可改收窄到 GB2312 字集再子集。

### 6.8 启动 / 停止 / 重新打包

```powershell
# 双击启动：D:\Projects\opencode-web-chat\OpenCodeWebChat.exe（或桌面「OpenCode网页版」）
# 源码直跑：
cd D:\Projects\opencode-web-chat
python server.py              # 启动并自动弹浏览器 http://127.0.0.1:28686/
python server.py --no-browser # 只起服务（测试用）
# 停止：网页左下「关闭服务」，或 POST /api/exit
# 重新打包（改图标先跑 python make_icon.py）：
python -m PyInstaller --onefile --windowed --name OpenCodeWebChat --icon "web/app.ico" --add-data "web;web" --distpath . --workpath build --specpath . server.py
```

日志在 `%TEMP%\opencode-web-chat.log`（窗口版 exe 无控制台输出，排障看此文件）。

---

## 7. 验证记录（均留有实测证据）

| 场景 | 方法 | 结果 |
|---|---|---|
| 直连 OpenCode API（Basic 鉴权） | urllib + service.json 密码 | `/api/info`、`/api/session`、stats 均 200 |
| 建会话+发消息+取回复 | 直连脚本：建会话→prompt→轮询 context | 秒回排队、助手正文在 `content[{type:text}]`、轮询即得 |
| 工具细节同步 | 用归一化接口读主会话 | 153 条 tool 事件带 input/output |
| 排队+去重 | 连发 A（要求 shell 执行）+A 重复（同 client_id）+B | B 排队（queued=1）在 A 完成后才发；重复发送被 `duplicated:true` 拦截；最终用户消息恰 2 条，顺序正确 |
| 模型切换 | 切 Flint 后发问、切 Muse 后发问 | 两次均收到回复；模型列表 13 个，agents 过滤后 4 个 |
| 图片识别 | 红圆 PNG 数据 URL 发送 | Muse 答「红色」✅；Flint（纯文本模型）答不出（能力问题，已做前端提醒） |
| 图片回显修复 | 按原始结构 `{data,mime}` 修归一化 | context 接口返回 `images` 长度 1、`data:image/png;base64,...` |
| Ctrl+Z 撤回 | stage 最后一问 → commit | 消息 4→2、用户条数相应减少 ✅ |
| 字体/图标 | `/fonts/*`、`/app.ico` 路由 | 200；图标预览目检通过 |
| exe 启动 | 从 `%TEMP%` 目录双击等价启动 | health 200、v3 页面标志齐、字体 200、exit 后端口释放且无进程残留 ✅ |
| 记忆插件 | 插件列表 + 4747 端口 | `opencode-mem 3.0.5` active、Web UI HTTP 200；嵌入模型直测 189ms/384 维 |
| TUI 插件逻辑 | 桩数据渲染测试 + esbuild 语法检查 | 断言通过；**视觉待重启确认**（见 5.4） |

测试产生的会话（无害，可在界面里忽略或删除）：「网页版连通测试」「网页版接口测试」「并发排队测试」「v3功能测试 模型图片撤回」「图片识别测试2」等。

---

## 8. 已知限制与待确认项

1. **记忆插件生效确认（待办）**：嵌入模型配置是在插件首次加载之后改的，运行进程里仍是失败缓存。接手第一步：执行 `/reload` 或重启 OpenCode 后，用 `memory` 工具 `add` 一条测试记忆并 `search` 回读验证；仍超时则看 `~/.opencode-mem/opencode-mem.log` 末尾并确认缓存目录模型文件齐全（见 4.3）。若想换回中文更好的嵌入模型（如 `Xenova/bge-m3`），先在插件外下好模型再改配置+重启+对已有记忆重嵌入。
2. **TUI 侧边栏视觉确认（待办）**：重启终端后确认右侧边栏出现 Token 看板区块、`/token-dashboard` 面板可打开；插件 `features` 不含 tui 时多半是 package.json exports 写法或未重启，处理顺序：核对本文件 5.1 的 expectations → 重启 → 查日志。
3. **撤回不回滚文件**：stage 的 `files` 参数当前未传；如需"连文件改动一并回滚"可传 `{"files": true}` 并实测后再上线。
4. **图片轮询成本**：context 接口每次返回用户图片的完整 base64，2 秒一轮在本机可接受；若图片很多/很大，可考虑后端缓存或只返回一次（尚未做）。
5. **超大历史会话**：上下文全量返回，万条级会话打开网页会慢；前端无虚拟列表。需要时再做分页（`/message` 接口有 cursor 分页可参考）。
6. **同会话的终端并发不在队列内**：网页队列只管网页发送；终端与网页对同一会话同时发消息仍可能交错，建议单会话单入口。
7. **队列等待上限 600 秒**：超时会放行下一条并记日志，避免永久卡死；长任务（900 秒级）可能被误判完成。
8. **上游模型瑕疵示例**：个别免费模型回复里会漏出 `</think>` 等原始标记（测试中 Flint 出现过），属模型输出问题，非前端 bug，可考虑在归一化时过滤。
9. **Markdown 实现为轻量版**：表格分隔行、嵌套列表、任务列表等复杂语法不保证完美渲染；需要时可换成熟解析器（注意 XSS 转义与离线打包体积）。

---

## 9. 运维手册（常见问题 → 处理）

| 症状 | 先查 | 处理 |
|---|---|---|
| 双击 exe 没弹网页 | 28686 是否被占（`Get-NetTCPConnection -LocalPort 28686`）；`%TEMP%\opencode-web-chat.log` | 已有实例在跑时新启动会自动开网页后退出；异常残留实例先全部杀掉再双击（见 10.2） |
| 网页能开但会话列表为空/报错 | OpenCode 服务是否在跑（`opencode.cmd service status`）；日志中发现逻辑报错 | 确认服务在跑后刷新；密码文件被改则重新发现即可（后端每次发现都读文件） |
| 出现旧版页面/随机 404 | 多半是端口上有两个实例（旧 exe 或旧 python） | 杀光所有 `OpenCodeWebChat.exe` 与命令行含 `opencode-web-chat\server.py` 的 python 进程，只留一个 |
| 记忆工具超时 | `~/.opencode-mem/opencode-mem.log` 末尾；模型缓存文件是否齐全 | 按 4.3：确认 MiniLM q8 四件套在缓存里 → `/reload` 或重启 → 再试 add |
| TUI 右侧无看板 | 终端宽度（sidebar=auto 窄屏自动隐藏）；插件特性标记 | 先放宽终端；仍无查 `cli.json` 与插件目录，重启后看 `/token-dashboard` 命令是否出现 |
| 切模型失败 | 模型列表接口返回的 `providerID/modelID` 与请求体（字段名是 `id` 不是 `modelID`） | 对照 6.2 请求体；变体名必须在该模型 variants 内 |
| 发图后 AI 说看不到 | 当前模型 `vision` 是否为 true（模型下拉有 👁 标记） | 换支持图片的模型（如 Muse Ember、DeepSeek V4.1 Flash）再发 |
| Ctrl+Z 无反应 | 焦点是否在输入框/搜索框内（那是文字撤销）；AI 是否正在回答 | 点对话区空白处再按；运行中需等回答结束 |
| 排队不发送 | 后端日志「等待会话回答超时」；queue 状态看 context 接口 `queued` | 长任务等满 10 分钟自动放行；频繁触发则调大 `_wait_finished` 超时（改 `server.py` 后重打包） |
| 全局配置改了不生效 | OpenCode 配置有热加载，但插件自身配置（嵌入模型等）多需 reload/重启 | 源码/配置改动后先 `/reload`，不行再重启 OpenCode；网页版改 `server.py`/前端后必须重打包 exe（或跑源码版验证） |

---

## 10. 踩坑记录（接手必读）

1. **PowerShell 旧版对 `&&`/`||` 报错**：本机 PS 5.1 不支持逻辑连接符，命令写成单行 `a && b` 会整体解析失败；改用分号分隔或 `cmd /c "..."`。`opencode.ps1` 被执行策略拦截，一律用 `opencode.cmd`；`npx` 同理用 `cmd /c "npx ..."`。
2. **陈旧实例抢端口造成"串话"**：测试中曾出现旧 exe 实例未退出、靠 SO_REUSEADDR 与新实例同时监听 28686，请求被随机分发，表现为"改完代码却返回旧页面/旧接口 404"。根治：`allow_reuse_address=False`（已落地）+ 测试前先杀光同类进程并确认端口空闲，测试后查无残留进程。
3. **消息接口选错**：`/message` 返回倒序+扁平字段，助手正文藏在 `content`；网页应使用 `/context`（正序、结构完整）。图片在 context 中是 `{data: 纯base64, mime}` 而非 data URL，归一化时要拼前缀——猜结构必然踩坑，先抓真实样本。
4. **插件包 exports 写法影响 TUI 特性识别**：exports 的 `"./tui"` 必须是 `{"import": "...", "types": "..."}` 对象形式（照 opencode-mem），纯字符串形式服务端显示无 `tui` 特性；且长驻服务的特性缓存要重启才刷新。
5. **嵌入子进程 60 秒上限**：插件在 Windows 用子进程跑本地嵌入，首下大模型必然超时且失败状态被缓存；正确姿势是插件外先下好模型入缓存，再改配置、重启。
6. **opencode-mem 配置文件要先写好再让插件首启**：若插件先于 `opencode-mem.jsonc` 加载，会以"无 provider"启动并打日志（其后配置会被重读 provider，但嵌入模型变更不会）。顺序：先落配置，后启插件。
7. **Windows 单实例锁**（opencode-mem Turso 库）：多开 OpenCode 会锁库报错，属插件已知限制，不是配置错误。
8. **控制台中文乱码不等于数据错**：PowerShell 管道回显 UTF-8 时显示为乱码（如 √/中文变乱码）属于代码页问题；校验文本请落盘文件后用 Python 按 utf-8 读，或看字节数，避免误判数据损坏。
9. **HTTP 0.0 与 HTTP/1.0**：`BaseHTTPRequestHandler` 默认协议影响不大；曾见 curl 侧 `HTTP 000` 表示连接被拒（服务已停），是正常关闭信号而非错误。
10. **PyInstaller 窗口版无标准输出**：排障靠 `%TEMP%\opencode-web-chat.log`；`log()` 已对 stdout 缺失做保护。重打包前确认没有旧 exe 实例在跑，否则文件占用导致覆盖失败或新旧混跑。

---

## 11. 文件与配置总清单

| 路径 | 用途 | 备注 |
|---|---|---|
| `~/.config/opencode/opencode.jsonc` | 全局主配置（模型、`plugins:["opencode-mem@3"]`） | 改前备份 |
| `~/.config/opencode/opencode-mem.jsonc` | 记忆插件配置 | 关键项见 4.2 |
| `~/.config/opencode/cli.json` | TUI 界面设置 | 含 `tabs.scope=global` |
| `~/.config/opencode/AGENTS.md` | 全局语言约定 | 勿删 |
| `~/.config/opencode/service.json` | 服务密码 | **敏感，勿外泄** |
| `~/.config/opencode/plugins/token-dashboard/` | TUI 侧边栏插件 | 源码 `tui.tsx`，改后重构建 |
| `~/.config/opencode/plugins/zh-locale.js` | 既有中文回复插件 | 本次未动 |
| `~/.opencode-mem/data/` | 记忆库（Turso）与模型缓存 `.cache/` | 备份记忆先停插件 |
| `~/.local/share/opencode/opencode.db` | 全部会话记录 | 勿手改，先备份 |
| `D:\Projects\opencode-web-chat\server.py` | 网页后端（唯一后端源码） | 改后重打包 |
| `D:\Projects\opencode-web-chat\web\index.html` | 网页前端 | 改后重打包 |
| `D:\Projects\opencode-web-chat\web\fonts\*` | Inter + 思源子集字体 | 生成方法见 6.7 |
| `D:\Projects\opencode-web-chat\make_icon.py` | 图标生成 | 产物 `web/app.ico` |
| `D:\Projects\opencode-web-chat\OpenCodeWebChat.exe` | 双击启动程序 | 约 15.5MB |
| 桌面 `OpenCode网页版.lnk` | 快捷方式 | 指向同 exe |

---

## 12. 后续可选改进（未做，按优先级）

1. 会话删除/重命名、生成中断按钮（对应 OpenCode 的 delete/update/interrupt 接口）。
2. 记忆实测闭环（第 8.1 项）与 TUI 视觉确认（第 8.2 项）—— **接手第一天先做这两项确认**。
3. 撤回带文件回滚的开关（stage `files:true` 实测）。
4. 大会话消息分页/虚拟滚动、图片轮询增量化。
5. 归一化时过滤模型漏出的原始推理标记。
6. 字体瘦身（GB2312 子集）或换全量思源静态字重按需加载。
7. 网页里会话导出（Markdown）、项目固定/收藏。

---

*文档生成于三轮迭代全部完成、exe 最终版验证通过之时。后续每次改动请同步更新本文件第 6/8/9 章。*

---

## 13. 第四轮改版（Studio 重设计交付）：已验收内容

基础改版（11:58 前后由上一手完成并留存的源码）含：打开文件夹接口与入口（`POST /api/open-folder`，无效目录 400）、多会话标签（本地持久化 `oc-web-tabs`、Ctrl+Tab/Ctrl+Shift+Tab、关闭切邻位）、新建对话弹窗（Ctrl+N）、项目管理弹窗、命令面板（Ctrl+K、Enter 执行首项、Escape 关闭）。本轮在此之上补齐：

| 项 | 实现 | 验证 |
|---|---|---|
| 多 Agent 群聊 | `POST /api/multi-agent/run`：Manager 线程按角色顺序建子会话（`parentID` 主会话、`agent` 指定）并执行，产出截断 3000 字逐级交接；`GET /api/multi-agent/runs?sessionID=`、`GET .../runs/{id}`、`POST .../{pause,resume,stop,message}`；暂停=中断当前子会话并等待恢复（恢复重发该阶段，prompt 带"接续"标记）、终止=置位+中断；`@角色名` 前端拦截直达该子会话队列。前端：多Agent 弹窗内置三预设角色（架构师 plan/开发者 build/审查者 build）可增删改；顶栏下协作面板显示各阶段状态 pill、产出详情、日志。子会话完成信号以 `synthetic` 型 `<background-result>` 条目回主会话，归一化为 user 交接卡 | 两阶段主流程 done 且产出非空；pause→paused、resume→done、stop→stopped 均实测通过（`runs/run-f52916d276`、`run-8185bbb1f8`、`run-71a54d98c8`，主会话 `ses_da1b1fe75ffefU2i8uF6e6TJV5`「多Agent测试主会话」） |
| 左右布局 + 状态同步 | 用户消息右侧气泡（头像「我」+ 标签「我」）；助手左侧，归一化新增 `agent`/`model` 字段，前端标注「Agent 名 · 模型名」 | 截图与接口均确认 |
| 顶部状态机 | 后端 `compute_task_state()` 输出 `taskState`：idle/thinking/tool/done/error（由 active 列表、idle.outcome、末条 assistant 的 finish/tool 状态推导）；前端状态灯文字联动，多 Agent 运行时覆盖为"多 Agent 协作中/已暂停" | context 接口返回字段实测；截图可见空闲态 |
| Token 按模型 + 折叠 | `/api/state` 的 `stats.byModel`（含 id/providerID/variant/steps/四项 tokens/成本）；前端卡默认折叠（摘要条：入/出/模型数/成本），点击展开，偏好记 `oc-token-open`（默认收起） | byModel 实测 7 组；截图见折叠摘要 |
| 通知与音效 | Web Audio 合成发送音（880→1318Hz）与完成音（659/784/1046 三音），`oc-sound` 全局开关（🔊/🔇 在顶栏）；完成时（轮询检测 running→完成且消息更新）发浏览器 Notification（需授权，发送时在用户手势中申请），点击通知聚焦回当前会话；多 Agent 终态同样触发 | 代码检查 + 逻辑路径走读；浏览器真实弹窗需用户在桌面浏览器点一次发送后观察 |
| 三大趣味图标 | 顶栏 💥🎨💡：失重模式（transform-only 物理漂浮+两两碰撞交换速度、再点平滑归位，交互不受影响）；UI 风格 5 套（经典暗紫=默认主题变量、极简瑞士、赛博终端、暖阳陶土、深海幽蓝，存 `oc-web-ui`）；灯效 5 档（关闭/霓虹/极光弥散/磨砂毛玻璃/呼吸光卡，存 `oc-fx`，`#fx-layer` 纯视觉层 pointer-events:none）；其中霓虹为全动态：三层渐变流动（neon-flow 7s）+ 扫光束（neon-sweep 5.2s）+ 色彩轮转 hue-rotate 16s + 卡片辉光变色（neon-border 4.5s）+ 鼠标聚光 `#neon-spot` 跟随指针（rAF 节流，仅霓虹模式）；进阶层：环绕轨道双光点（冷青/暖粉带尾迹，13s 公转 + 内圈 19s 反向虚线环）、外框细亮线+粗柔光呼吸、细扫描线下移、卡片 conic 高光沿边流动（`--neon-a` 自定义属性旋转）、背景冷紫青与暖橙分区流动（轻重三层：弱底 wash→中层光带→强层边框/聚光），`prefers-reduced-motion` 时停用动画；预览可用 URL 参数 `?theme=dark&fx=neon&ui=cyber` 强制打开对应模式截图 | 语法检查通过，页面截图中图标与布局正常；动效本身需在桌面浏览器手动点验 |
| 顺带修复 | `_ma_last_output` 改取最后非空正文（恢复执行后产出不再为空）；`synthetic` 交接条目归一化（主会话归一化出 5 条交接）；新增 `HEAD` 支持；归一化过滤模型漏出的 `</think>` 标记 | 接口复测通过 |

打包验收（本轮）：已先杀光旧实例并确认 28686 空闲，删除 `build/`、`dist/`、`__pycache__/`、`.spec` 后干净重打包；新 exe 启动后比对"服务页面与磁盘 index.html 字节完全一致"（102858 字节），Edge 无头截图验收通过（发现的 Token 标题折行问题已修并重包再验）。最终 exe：`OpenCodeWebChat.exe` 约 15.6MB；验收后服务已关闭（端口空闲、无残留进程），双击桌面快捷方式即可使用。

仍待人工在桌面浏览器点验：失重/灯效动效流畅度、系统通知弹窗实际弹出、深色主题截图（无头 Edge 强制深色参数未生效，以浅色截图为准，深色变量与上版相同）。

### 13.1 第五轮：频繁加载失败 / 新建失败 / 状态对不上的根因与修复

- **根因 1（加载失败 Failed to fetch）**：`Failed to fetch` 是浏览器连不上 28686（服务没在运行），不是接口逻辑报错。触发场景：我方每次重打包/测试都会关服务，用户旧标签页在服务关闭期间轮询即弹该 toast。服务端日志与 Windows 事件日志均无崩溃记录。修复：前端请求加 12 秒超时（AbortController）并区分网络错误；断线后不再反复弹 toast，改为顶部红色横幅 `#conn-bar` 常驻提示「双击桌面快捷方式启动」，服务恢复后自动隐藏并重拉数据（页面不需刷新）；后端主循环加自愈重启（非 `/api/exit` 人为关闭时异常自动重建监听）。
- **根因 2（状态对不上）**：`/api/session/active` 实测返回 `{sessionID: {"type":"running"}}` 字典（按 id 建索引），旧代码按列表解析恒为不活跃，靠兜底启发式导致"思考中"阶段误报空闲；且完成态 `done` 会一直挂在顶栏不回落。修复：按字典/列表双格式解析活跃 id；无 finish 的 assistant 在非活跃时归为 `thinking`；前端「已完成」只闪亮约 6 秒后回落「空闲」。复测序列：慢任务全程 `tool→done` 与实际执行一致；截图可见运行中同步显示「思考中…」。
- **根因 3（新建失败的潜在诱因）**：服务发现依赖 PATH 里的 `opencode.cmd`，桌面双击启动环境 PATH 不全时可能找不到。修复：`_find_opencode_cmd()` 回退到 `%APPDATA%\npm\opencode.cmd` 等已知位置，`cmd` 解释器回退到 `%SystemRoot%\System32\cmd.exe`；空 PATH 实测 `/api/state` 正常返回 18 个会话。前端新建/发送在网络错误时给出明确指引而非笼统失败。
- **标签样式**：去掉会话标签的盒状背景（透明底、无边框，仅文字 + 紫色下划线表示激活），标签名按钮同步透明。
- 本轮最终 exe 已启动并保持运行（验证时端口在听、health/state 正常、内嵌页面与磁盘逐字节一致）；后续交付默认让服务保持运行，用户浏览器刷新标签页即用新前端。

### 13.2 第六轮：多 Agent 群聊 / 状态点 / 缓存进度条（前置批）与 13.3 消耗排行 + 余额耗尽红点

13.2（群聊协作、任务中发送排队、标签/会话行状态点红绿、Token 环形图与近 7 天柱状图、上下文/缓存/系统内存三条进度条）已随上一版本打包验收，细节不再重复。此处只记 13.3 新增两项的口径与坑：

- **年月日消耗排行（Token 看板「消耗排行」区，按年/按月/按日三页签，默认按日，偏好记 `oc-rank-mode`）**：上游 `GET /api/experimental/session/stats` 只给 `activity: [{date, steps}]`，没有按日 tokens；按各会话 `/context` 消息求和会严重少算（context 是压缩后尾部，实测消息求和只有总计约四成）。正确做法是利用 stats 支持 `from`（含）/`to`（不含）毫秒区间参数，按本地日历逐日（最近 366 个活跃日）、逐月、逐年分别查区间总量求和——已验证两天求和与全量总步数/tokens 完全一致（1109 步）。排行按「输入+输出+推理」计量（不含缓存读取，条形紫/绿/黄三分，行内另列缓存读与步数），Top 10 显示。本地日期分组靠 `timezone` 参数：后端 `_local_tz_name()` 识别本机 IANA 时区（中文 Windows 的 `time.tzname` 是「中国标准时间」，映射表里必须含中文名，否则退回 UTC、凌晨时段日期差一天）；前端近 7 天柱状图优先用后端逐日结果（本地口径）而非上游 activity。
- **免费余额耗尽红点**：上游 `/api/model` 没有余额字段（cost 全为 0）。判定来源是各会话上下文里 `error.type == "provider.free-limit"` 的 assistant 错误（实测 DeepSeek V4.1 Flash Free 与 Big Pickle 命中，`retryAfterMs` 约 18.2 小时）。后端 `_compute_exhausted()` 扫全量会话 context，按 provider/id 聚合，被标红当且仅当现在 < 最后一次该错误时间 + retryAfterMs（无 retryAfterMs 时按 24 小时兜底）；缓存 180 秒、后台线程刷新、启动预热（`_warm_caches`），不阻塞 `/api/state` 轮询。前端四处红点（CSS 类 `.exh-dot`，呼吸动画）：①Token 看板「按模型分类」每行模型名前的红点 + 行内红色「免费余额已用完」+ 分类区顶部汇总提示；②模型切换面板行首红点 + 粉色「余额已用完」徽标，选中时弹确认；③顶栏当前模型按钮旁红点（当前模型耗尽时）；④「上下文与缓存」卡当前模型旁红点。`/api/models` 与 `/api/state` 的 byModel 均带 `free`/`exhausted`/`exhaustedUntil` 字段供前端判定。⚠️ `.exh-dot` 用了 `display:inline-block`，必须配 `.exh-dot[hidden]{display:none}`，否则 `hidden` 属性无效、未耗尽模型也亮点（已修复）。实测：Big Pickle 与 DeepSeek V4.1 Flash Free 两行红点、其余模型无点、当前会话 Muse 模型按钮无点。
- 仍待人工确认：桌面浏览器刷新后肉眼看一眼消耗排行与红点（自动截图已验）；余额恢复后红点随过期自动消失（以 retryAfterMs 为准，未实测跨恢复时刻）。

### 13.4 第七轮：环形图裁切修复 / 同模型档位合并 / 「详细消耗」大图弹窗

- **环形图被裁原因**：小环图 `viewBox 0 0 104 104` 里圆半径 `r=52`、笔画宽 11，环外缘到 57.5 已溢出画布，四边被裁。修复：半径改 43（外缘 48.5 留边），并把画环抽成 `donutArcs(parts,total,cx,cy,r)` 供大图复用（大图 `viewBox 240`、中心 120、半径 100、笔画 25，外缘 112.5 不裁）。
- **同模型档位合并**：后端 `byModel` 仍按 variant 分行返回，前端 `aggregateByModel()` 按 `providerID/id` 求和合并（tokens/steps/cost/缓存求和，exhausted 取或、until 取最大，档位明细保留在行内小字「档位合并：max档 X · high档 Y…」）。看板摘要「N 个模型」也按合并后计数。实测：原始 8 行合并为 4 行（Muse Ember、DeepSeek V4.1 Flash Free、Flint、Big Pickle）。
- **详细消耗弹窗**：Token 看板标题下方常驻按钮「详细消耗」（`#token-detail-btn`，折叠状态下也可见）→ 打开 `#token-detail-dialog` 大弹窗（`max-width:940px`，内部滚动）：左大环形图 + 图例（含缓存读取行）、右汇总明细（输入/输出/推理/缓存读写/会话提问步骤/活跃天数/当前会话/成本）、最近 30 天每日消耗柱状图（`rankings.daily`，悬停看每日明细）、按年/月/日排行大行（Top 15，弹窗内独立页签）、按模型消耗大条形（合并档位 + 红点耗尽提示）。弹窗打开时点过后续状态轮询会自动刷新（`renderStats` 检测 show 后重渲）。每日柱宽上限 48px，避免只有 2 天时柱子占满整行。
- 本轮为纯前端改动（`web/index.html`），已干净重打包 exe 并启动保持运行：内嵌页面与磁盘逐字节一致，浏览器实测合并行数/弹窗打开/月日页签切换/关闭均正常，截图确认大环完整不裁。

### 13.5 会话重命名

- 背景：新建会话默认标题「网页版会话 MM-DD HH:MM」，用户要求事后可改名。
- 后端：`POST /api/sessions/{id}/rename` `{title}` → 上游 `PATCH /api/session/{id}`（openapi 确认 `session.update`，body `{title}`，返回 204）。空名 400、标题截断 120 字。`oc()` 用 urllib 按 method 发 PATCH，兼容。
- 前端：重命名弹窗 `#rename-dialog`（静态 HTML，`data-close` 委托自动绑定）；入口四处——双击顶部标签名、双击左侧会话行、右击标签/会话行（`contextmenu` 阻止默认菜单）、双击顶栏当前会话标题；侧栏分组标题加「双击改名」提示，悬停标题带说明。保存后 `loadState(true)` + `broadcastRefresh()` 同步其他标签页，当前会话标题同步更新。
- 实测：接口建会话→改名→`/api/state` 读回新名、空名 400；浏览器双击标签打开弹窗（预填原名）→改名→标签与顶栏标题同步更新。
- ⚠️ 打包坑：替换 exe 时若旧实例未杀干净，PyInstaller 会留 `OpenCodeWebChat.previous.exe` 且旧进程可能继续占 28686 serving 旧页面（本轮实测 55KB 旧页面）。验收先查端口 owner 进程路径，确认是新 exe 再比对内嵌字节；`.previous.exe` 可删。

### 13.6 右击菜单删除 / 会话导出 / 代码复制与图片大图 / 模型收藏

- **右击菜单（`#ctx-menu` 通用浮动菜单，点击任意处或 Esc 关闭）**：右击会话行/标签/顶栏会话名 → 重命名会话、导出 Markdown、导出 JSON、删除会话（红色）；右击项目分组标题（工具按钮区除外）→ 删除项目（红色，菜单里显示含几个会话）。双击改名保持不变。
- **删除**：后端 `POST /api/sessions/{id}/delete`（上游 `DELETE /api/session/{id}`，连子会话）与 `POST /api/projects/delete {projectID}`（后端按 projectID 解析顶级会话逐个删，返回 deleted/failed；同时清该会话的后端排队）。前端均有 `confirm()` 二次确认。⚠️ 上游没有删项目本体的接口（只有 GET/PATCH），删完项目记录仍在后端 —— 前端用 `oc-hidden-projects` 本地隐藏名单过滤（`loadState` 时过滤 `state.projects`），在同目录新建会话时自动解除隐藏。实测：临时目录建 3 个验证会话，单删 1 个、项目删 2 个均成功且状态接口不再返回；浏览器右击菜单删测试会话全流程通过。
- **导出**：顶栏「导出」按钮（当前会话）或右击菜单（任意会话），前端用已归一化的消息生成 `标题_年月日_时分.md/.json` 浏览器下载；Markdown 含正文与工具调用摘要，图片在 MD 里只写占位、原图数据在 JSON 里。非当前会话导出时实时拉该会话 context。
- **代码复制 + 图片放大**：`md()` 生成的代码块右上角带「复制」按钮（`navigator.clipboard`，失败回退 execCommand，点后变「已复制」）；`renderMessages` 渲染后给工具卡里的 `pre` 也补复制按钮（真实会话里代码块多数来自工具输出）。点击对话/群聊中的图片打开全屏灯箱 `#img-lightbox`，点击任意处或 Esc 关闭。
- **模型收藏**：模型面板每行右侧 ☆/★（记 `oc-fav-models`，格式 `providerID/id`），收藏的模型排到列表最前；星标点击阻止冒泡，不会误触发切换模型。实测收藏 DeepSeek 后它升到列表第一。

### 13.7 右下角「产出文件」窗口

- 需求：生成产物（视频/图片/MD 等）集中出现在右下角，点击直接打开。
- 后端：`GET /api/outputs` 扫描产出根目录（`D:\Projects` + 全部会话目录，去重，深度 2、跳过 `.git/node_modules/build` 等、上限扫 3 万项、缓存 10 秒），按修改时间倒序返回最近 80 个白名单文件（图片/视频/md/txt/pdf/json/html/csv/office/zip）。`GET /api/outputs/file?path=...` 流式发文件：路径必须在产出根内且扩展名在白名单（越界 403）；图片/视频/PDF/md 等 inline 预览、其他 attachment、`download=1` 强制下载；支持 `Range`（206，视频拖动进度）；文件名走 RFC5987 UTF-8。
- 前端：固定右下角面板 `#outputs-panel`（悬在输入框上方避免挡发送按钮），标题带数量、刷新钮、折叠钮（状态记 `oc-outputs-collapsed`），每 15 秒自动刷新。每行类型徽标（图片紫/视频红/文档绿）+ 文件名 + 日期大小；点击：图片→全屏灯箱，视频→播放器弹窗（自动播放，关闭暂停），md/txt→文档弹窗渲染 Markdown（CRLF 先归一化），json/csv→弹窗纯文本，其他→新标签打开/下载。
- 实测：造测试图片/MD/1 秒 MP4 验证列表出现且置顶、PNG/MD 文件服务正确、Range 返回 206、越界路径 403；浏览器内点开 MD 预览、图片灯箱、视频弹窗（readyState 4 可播放）、面板折叠/展开均正常。测试文件已清理。

### 13.8 产出窗口按会话窗口过滤 / 图视频缩略图 / 模型头像

- **按窗口过滤**：产出窗口只显示当前会话窗口目录（`currentSession().directory`）下的文件——后端 `GET /api/outputs?dir=...` 新增按目录扫描（`_outputs_for_dir`，按目录缓存 10 秒；目录须在 `D:\Projects` 或任一会话目录内，越界 403）；前端 `loadOutputs()` 按当前会话目录请求，`selectSession` 时立即刷新，带请求序号防切换竞态；未选中会话时提示「请选择会话后显示该窗口的产出文件」。实测：两个临时目录各建会话+测试图，A 窗口只见 A 图、B 窗口只见 B 图，接口层亦然；清理后复验。
- **缩略图**：图片行显示真实缩略图（`<img loading=lazy>` 走文件接口），视频行用 `<video preload=metadata #t=0.1>` 取首帧并叠播放三角；文档/其他仍用文字徽标。
- **模型头像**：聊天头像不再统一「AI」，改 `modelBadge()`——按模型名给缩写徽标（Muse→Mu、DeepSeek→DS、GPT→GPT、Claude→Cl、Gemini→Ge、Grok→Gr、GLM→GL、Kimi→Ki、Qwen→Qw 等，未知取 id 前两字母，兜底 AI）+ 以 `providerID/id` 哈希的固定渐变配色（离线可用，不引外链图标）；主聊天、思考中行、多 Agent 群聊气泡三处均已适配，用户头像仍为「我」。实测主会话 Muse 消息头像为 Mu 且带模型配色渐变。

### 13.9 任务完成栏（用时 + 本轮 Token，出现在输入框上方）

- 需求：任务完成后自动告知「做了多久、用了多少 Token」，完成栏出现在下方（输入框上方）。
- 后端：`normalize_context` 的 assistant 条目新增透传 `tokens`/`cost`/`timeCompleted`（上游每一步 assistant 都带 tokens 实测确认；按步求和与上游 stats 按步计数的口径一致）。
- 前端：`#done-bar` 位于 `#composer` 内、输入框上方；`pollMessages` 检测到本轮由运行转完成且最终助手消息未报过时，调用 `showDoneBar()`——用时优先取消息时间（最后用户消息 `time` → 本轮助手最大 `timeCompleted`，精确且含排队等待），缺失时回落前端记录的 `turnStartedAt`（运行态首次被检测到/发送时）；Token 汇总最后用户消息之后的全部助手步骤（输入+输出+推理合计，另列缓存读），全零时显示「Tokens 暂无明细」。文案如「任务已完成 · 用时 10 秒 · Tokens 3.03k（输入 2.9k · 输出 84 · 推理 48 · 缓存读 12.5k）」；30 秒自动收起、可点 × 关闭、下一轮开始运行时自动隐藏。`lastDoneMsgId` 防重复弹出。
- 范围：普通对话任务；多 Agent 群聊仍走其自己的协作面板状态，不重复弹完成栏。
- 实测：浏览器端到端测试会话发「shell 睡 6 秒后回复」，状态序列 思考中→工具调用中→已完成，完成栏随任务结束弹出且文案含真实用时（10 秒）与分项 Token，截图确认位置在输入框上方。测试会话已删。

### 13.10 完成提示改为消息内常驻灰色小字（取代 13.9 的输入框完成栏）

- 用户更正：不要输入框上方的临时完成栏；改为每轮任务完成后，在对应聊天窗口里、该轮最后一条助手消息下方**常驻**显示一行灰色小字（11px、`var(--muted)`），每次对话完成后都会在对应窗口显示。
- 实现：删除 `#done-bar` 元素/CSS 与 `showDoneBar/hideDoneBar`（含 30 秒自动收起）；`renderMessages` 渲染时对每条助手消息调用 `turnMetaText(msgs, idx)`——找到其所属一轮（上一条用户消息之后至本条），汇总该轮全部助手步骤的 tokens；仅当该轮已结束（下一条是用户消息，或已不在运行且为末条）时才返回文本（运行中不提前显示半截数据）；用时 = 该轮最后助手消息 `timeCompleted` − 用户消息 `time`（缺失时不显示用时）。小字以 `.turn-meta` 追加在该消息气泡内正文下方，随消息列表持久存在（切换窗口回来仍然在，因为每次渲染都按消息数据重算）。`fmtDuration` 复用不变。
- 实测：浏览器真任务（shell 睡 6 秒）完成后，小字出现在 DONE-MARKER 回复正下方，灰色 11px，文案「用时 12 秒 · Tokens 2.76k（输入 2.63k · 输出 88 · 推理 38 · 缓存读 12.4k）」；主长会话历史轮次共 25 条小字均正常渲染；输入框上方已无完成栏。测试会话已删。

### 13.11 任务暂停按钮（中断当前生成 + 停住排队，继续后依次执行）

- 需求：任务进行中没有暂停按钮，增加暂停按钮。
- 语义（诚实口径，上游无真正的「冻结生成」API）：点暂停 = 调上游 interrupt 中断当前生成 + 后端把该会话置入 `_paused_sessions`，队列 worker 出队前检查该集合而停住（已排队消息不发送）；点继续 = 清除标记，worker 继续依次发送排队消息。暂停时无排队则不会自动续跑，用户发送新消息即可接着聊（上下文保留在上游会话）。
- 后端：`POST /api/sessions/{id}/pause`（置标记 + `_ma_interrupt`）、`POST /api/sessions/{id}/resume`（清标记，队列非空且无 worker 时拉起 worker）；`queue_status`/上下文接口/`/api/state`/`/api/active` 均透传 `paused`；删除会话/项目时同步清标记。
- 前端：输入框工具栏发送按钮左侧 `#pause-btn`，仅在运行中/已暂停/有排队时显示；暂停时文案变「▶ 继续」；顶栏状态变「已暂停」（琥珀灯），标签/侧栏会话点变琥珀色。暂停期间发送新消息会排队停住，提示点继续恢复。
- 实测：接口层——慢任务运行中排第二条后暂停，上下文确认已中断且第二条未发出（仅 1 条用户消息）、paused=true，resume 后排队消息正常回复；浏览器层——真任务执行中按钮出现，点暂停状态变「已暂停」且按钮变继续，暂停时发消息显示排队中且未回复，点继续后排队消息回复完成、按钮自动隐藏。测试会话已删。

### 13.12 详细消耗弹窗：模型行下拉展开每日用量 + 日历逐条查询

- 需求：按模型消耗列表每行加下拉，点开统计该模型按日期的 Token 使用量；弹窗增加日历系统，选模型后看某天该模型的具体每条用量。
- 后端：`_period_tokens` 顺带用 `_models_of` 按模型（档位合并）拆分每日期间用量，`_compute_rankings` 汇总为 `rankings.dailyByModel`（每模型每天一行）与 `rankings.modelsList`（全量模型排序），月/年条目剥离 byModel 防膨胀。新增 `GET /api/model-steps?model=provider/id&date=YYYY-MM-DD`：逐会话用 `/message?type=assistant&order=desc&limit=200` 首页 + `cursor.next` 往旧翻页（每会话上限 25 页、按 (model,date) 缓存 60 秒），筛出该模型当天带 tokens 的每一步（时间/档位/分项 token/会话名/文本或工具预览），排序后返回并附合计。实测 DeepSeek 2026-12-10 逐条合计与 stats 日聚合逐项完全一致（211 条有 token 步骤，合计 1,559,926；stats 步数 223 含无 token 的错误步）。
- 已知口径差：上游 stats 按日期区间的 models 名单会偶发漏掉当天小用量模型（如 DeepSeek 12-11 仅 1.77 万时的一次计算缺失），逐日条形图/行展开可能暂缺当天小额数据；日历逐条走消息扫描，为准。
- 前端：详细消耗弹窗「按模型消耗」每行加 ▾ 下拉（`buildModelRow(..., expandable=true)` 仅弹窗内，主卡片不展开），展开渲染该模型每日行；弹窗新增日历区（月份切换、周一起始、紫点+当日总量、未来日禁用），与上方单模型选择器共用选中模型，点日期调 `/api/model-steps` 渲染每条（时间/档位/分项/预览/会话名）与当日合计。实测：DeepSeek 行展开含 12-10 的 1.56M 行；日历选 2026-12-10 显示 211 条明细与合计，截图确认。

### 13.13 模型测试按钮（逐个模型最低档位实测免费额度）与桌面副本同步

- 需求：做一个模型测试按钮，点击遍历各模型的最低档位测试免费 token 是否可用，没有则亮红点。
- 后端：`POST /api/models/test` 单飞启动测试线程，`GET /api/models/test` 返回进度/结果快照。测试在单个临时会话（用完即删）里逐个切模型到其最低档位（variants 首项；无档位用默认）发「只回复OK两个字」，`_wait_finished` 等完成（60 秒超时）后判读末条助手：free-limit 错误→exhausted（按 retryAfterMs 算恢复时间），其他错误→error（如上游 Model unavailable），有 tokens/回复→ok。模型列表获取失败会重试一次并明确报错（曾出现一次瞬时空列表导致 0 结果，已修）。结果经 `_merged_exhausted()` 合并进耗尽名单（ok 的摘除红点、exhausted 的按恢复时间加入），`/api/state` 与 `/api/models` 同步生效。
- 前端：Token 看板标题旁「模型测试」按钮，测试中显示 `测试中 n/total · 当前模型` 并禁用；结果弹窗逐行展示模型/所测档位/状态（可用绿标、本次 tokens / 已用完红点+预计恢复时间 / 异常原因）。结果存 `oc-model-tests` 并在启动时恢复，`exhaustedInfo()` 优先于扫描名单判读（ok 直接清除红点）。实测两轮（接口+浏览器按钮全流程）：12 个模型 11 个可用（含 DeepSeek low 档、Big Pickle 已恢复），Tidepool 为上游不可用异常（非额度问题，不亮红点）。
- ⚠️ **双 exe 副本坑（用户找不到新功能的主因）**：桌面上同时存在 `C:\Users\Administrator\Desktop\OpenCodeWebChat.exe`（旧副本）和项目内 `D:\Projects\opencode-web-chat\OpenCodeWebChat.exe`（构建源）。用户双击桌面副本启动的旧进程（12月10日构建）会占住 28686，新构建的 exe 启动时只会打开网页就退出，造成「功能做好了却看不到」。处置：构建后把新 exe 同步覆盖桌面副本（运行中先把旧文件改名 `.previous.exe` 再拷入新文件，进程不杀）；交付时用旧实例自身的关闭接口优雅重启桌面新版并核验端口 owner 路径与页面字节。以后只保留桌面这一个启动入口，项目内 exe 仅作构建产物、不要直接双击混用。

### 13.14 Token 看板升级为 GitHub 式年度消耗热力图（TokenTracker 样式）

- 需求：Token 看板升级为 GitHub 的 TokenTracker 样式（贡献热力图等）。
- 后端：`rankings` 新增 `streak`（当前连续活跃天数）与 `activeDays`，取自上游 stats 全量字段；`_EMPTY_RANKINGS` 同步补齐，避免空排行时前端取不到字段。
- 前端：新增 `renderHeatmap(host, daily, weeks, clickable)`——GitHub 深色 5 档绿（`#262b33/#0e4429/#006d32/#26a641/#39d353`），按当日 tokens 相对峰值四档；月份标签行、周一起始、未来日期格隐藏、悬停 title 显示当日分项（输入/输出/推理/缓存读/步数），右下角 Less/More 图例。主看板「累计成本」下方放 26 周年度消耗热力图（可点击），并新增「连续活跃 / 单日峰值」一行（连续天数、活跃天数、峰值日与数值）；详细消耗弹窗顶部放 52 周版本（全部模型，不可点击）。数据同源于 `rankings.daily`（活跃日回填），与年月日排行一致。
- 点击跳转：主看板热力格可点击，`heatJumpToDate(ds)` 打开详细消耗弹窗并把日历定位到当天（`_calPreset` 标记防止 `renderCalendar` 在首次渲染时把预设日期覆盖回该模型最后活跃日，随后清除）；日历逐条仍按当前选中模型加载（格子是全模型聚合，弹窗内可切换模型与日期）。
- 已知口径：热力图按 `rankings.daily` 渲染，上游按区间查询可能漏掉当天小用量模型（见 13.12），当天小额数据可能暂缺；日历逐条走消息扫描为准。
- 实测（备用端口 28687，无头 Edge CDP）：主看板 182 格（26×7）、有数据 4 格可点击、未来格 1 个隐藏；「连续活跃」行显示「连续 4 天 · 活跃 4 天 · 单日峰值 8.72M（2026-12-11）」；点 2026-12-10 格后弹窗 364 格（52×7），日历标题「2026 年 12 月」、选中日 `2026-12-10`，逐条加载 898 条（当前选中模型口径）并显示合计。导航项 Space 键激活一并复测通过。截图 `oc-v18-heatmap.png` / `oc-v18-heat-detail.png`（在 `%TEMP%`）。
- 交付：干净重打包（清 `build/`、`__pycache__`、`.spec` 后构建，exe 15,769,384 字节，项目内与桌面副本 SHA256 一致 `15618B04…CE8`；旧桌面版留存 `.previous.exe`）。用旧实例 `/api/exit` 优雅重启桌面新版后验证：28686 端口 owner 为桌面新 exe，实际提供的页面与磁盘 `web/index.html` 字节完全一致（221,015 字节，含热力图与导航标记）。用户浏览器需刷新一次页面才会拿到新版前端。

### 13.15 右侧横线标记：悬浮于聊天区、无任何功能（最终形态，前述宽卡片/窄栏点击版均已被取代）

- 演进：原宽卡片导航 → 36px 窄白栏横线式（保留点击跳转+悬停提示）→ 用户再确认改为悬浮覆盖并删除全部功能。最终形态：`#side-nav` 不再是单独栏位（`#main` 不再预留右内边距，`--nav-w` 变量及产出窗右偏移公式已 removed，产出窗改固定 `right:14px`），而是以 `position:fixed; top:50%; right:12px; transform:translateY(-50%)` 悬浮盖在聊天区右边缘，透明无底色、无边框无阴影，`pointer-events:none` 点击直接穿透到聊天区。
- 元素为 7 个纯 `<div class="side-nav-item">`（不再是 button，无 data-nav/data-tip/aria-label）：第一条 24px 深色横线、其余 14px 灰横线，与参考图一致，纯视觉。JS 整块删除：`setNavActive`/`navScrollSidebar`/`NAV_ACTIONS` 及点击监听、初始激活调用全部移除（全文已无引用）。
- 侧栏此前的折叠开关（`oc-nav-collapsed`）、滚动同步高亮、右击复制锚点（`copyTextFallback`）、图标/文字标签/分组线也均已删除（见本节早期版本与 13.14 之后的改动记录）。
- 实测（备用端口 28687，CDP）：7 项 div、0 个 button；栏宽 24px、右距 12px、垂直居中（中心点 475 = 950/2）；背景透明、左边框 0、`pointer-events:none`；`#main` 右内边距 0px；产出窗右界 = 窗口宽-14px；横线中心点 `elementFromPoint` 落到底层元素而非导航项（穿透）；首条横线 24px、其余 14px。截图 `oc-v21-float-init.png`（在 `%TEMP%`）。

### 13.17 Agent 交接结果过长自动折叠

- 问题：后台子 Agent 回传的交接结果（`<background-result …>` 用户消息，标签「🔁 Agent 交接结果」）正文动辄数万字、数百行，直接平铺在聊天流里把页面撑很长。
- 实现：`renderMessages` 中交接消息清洗后超过 500 字或 10 行时，渲染为默认折叠的 `<details class="handoff-card">`，摘要为「展开查看交接内容（共 N 行）」，展开状态与工具卡共用 `openCards` 集合按消息 id 持久化（轮询重渲不收起已展开的）；短于阈值的交接仍直接平铺显示原文。展开内容仍走原 `md()` 渲染、代码块复制按钮逻辑不变。
- 实测（备用端口 28687，主会话真实数据）：3 条交接（417/755/480 行、约 2.7 万/4.7 万/3.3 万字）全部默认折叠，点击摘要可展开且内容完整。截图 `oc-v21-handoff-open.png`（在 `%TEMP%`）。

### 13.18 右侧横线栏改为聊天内容定位栏（每条用户消息一条横线，点击跳转；超过 15 条箭头翻页）

- 用户新要求：侧边栏 UI 交互保留，但功能改为对应聊天窗口跳转——按当前对话内容生成：用户每发一句话就多一条横线，横线定位到说的那句话，依次由上到下排列；定位栏始终位于右侧居中；超过 15 条时缩略显示，出现上下小箭头，点击箭头滚动定位栏。
- 实现（`#side-nav` 仍悬浮于聊天区右边缘居中、不占栏位）：`renderMessages` 渲染时收集全部非交接的用户消息（含排队中的乐观发送）到 `railItems`（预览为首行截断 42 字，纯图片记「[图片消息]」），并缓存对应 DOM 行到 `railRows`；`renderChatRail()` 生成横线按钮（未激活 14px 灰、激活 24px 深、悬停 20px 并浮出该句首行提示），点击平滑滚动到该行并短暂高亮（`.jump-flash`）；聊天滚动时按消息区中心线（50%）同步激活行，长距离跳转后激活与目标一致（初版定位线在 35% 会差一位，已修正）。无用户消息时整栏隐藏，切换会话时重置窗口与激活。
- 超过 15 条时只显示一页 15 条，列表上下各一个小箭头（▲/▼）：按 15 条一页翻页，无更早/更晚页时对应箭头隐藏（`visibility:hidden` 保位）；≤15 条时两箭头都隐藏。滚动聊天使激活行离开当前页时，窗口自动翻到激活行所在页；手动点箭头翻页后，轮询重渲不强制拉回（仅贴底时跟随）。
- 实测（备用端口 28687，CDP）：主会话 5 条用户消息生成 5 条横线、居中（中心 475 = 950/2），初始激活最后一条、悬停提示为该句首行；手动滚到顶部激活同步回第 1 条；点横线平滑跳转且途中闪烁高亮、落定后激活为目标条。40 条合成数据验证翻页：第 1 页 0–14（上箭头隐藏）、第 2 页 15–29、第 3 页 30–39（下箭头隐藏）、回翻正确；3 条合成功能：两箭头均隐藏。截图 `oc-v22-rail-jump2.png`（在 `%TEMP%`）。

### 13.19 右键打开文件夹、会话列表耗尽模型标红、上下文压缩后聊天记录补回

- 右键打开文件夹：会话右键菜单（会话行/标签/顶栏标题共用 `openSessionMenu`）新增首项「打开所在文件夹：<路径>」，项目头右键菜单新增「打开项目文件夹：<路径>」，均走既有 `POST /api/open-folder`（后端校验目录存在后以 explorer.exe 打开）；抽出共用 `openFolderPath()`。会话行的悬停提示同步改为「打开文件夹/重命名/导出/删除」。
- 耗尽模型标红（会话列表）：此前耗尽红点只在 Token 看板模型行、模型切换面板、顶栏当前模型与上下文卡四处，左侧会话列表行内的模型名（副标题时间后的模型+档位）没有标记，用户截图反馈「依旧这样」。现会话行副标题的模型段包 `<span class="sess-model">`，命中 `exhaustedInfo()` 时加 `.exh` 类标红加粗并带恢复时间 title；`applySessionDots()` 每次轮询同步刷新该标记（与状态点同一节奏，模型测试结果/后端名单变化后无需重渲整表）。
- 换模型后聊天记录消失的根因与修复：网页显示取的是上游 `/context`（模型实际上下文），不是完整历史。会话变长或切换模型后上下文超限会触发 compaction——旧消息被一条 compaction 条目替代，不再出现在 context 里，于是网页看起来像被删了（主会话实测：compactionCount=3，仅上下文显示 221 条/12 条用户消息，完整历史实际 1177 条/80 条用户消息）；切换模型本身还会让上游按新模型重算提示缓存（缓存读归零、重新预热，属模型提供方缓存机制，与记录无关）。修复：后端 context 接口检测到 compaction 条目时，用 `_history_msgs_cached()` 分页拉完整历史（8 秒缓存，与 model-steps 的 desc+cursor 翻页方式一致、上限 12 页），把 compaction 时刻之前且 context 缺失的历史消息按原顺序补到显示列表前面；compaction 之后的缺失（如撤回链尾消息）不补，避免破坏撤回语义；未压缩会话行为不变（实测逐条一致、无重复 id）。注意：仅补显示，不改变上游上下文本身；用新模型继续提问时上游仍只带压缩后的上下文。
- 实测（备用端口 28687）：压缩会话接口返回 1177 条且首条为最早的用户消息、id 无重复，未压缩会话返回数与旧逻辑一致；浏览器中主会话渲染 1179 行、定位栏用户条目 44 条、首行即最早记录；右键菜单含「打开所在文件夹：D:\Projects」「打开项目文件夹：D:\Projects」；模拟耗尽名单后 9 行 muse-ember 会话模型名标红（rgb(248,81,73)）并带恢复时间提示，清名单后恢复。截图 `oc-v23-ctx-session.png` / `oc-v23-exh-red.png`（在 `%TEMP%`）。

### 13.20 打开文件夹弹窗到最前面（精确打开对应子文件夹路径）

- 用户反馈：右键打开文件夹时窗口不到最前面（被浏览器挡住），且要对应到子文件夹路径本身、不是只弹父级。实测排查：`explorer.exe <路径>` 本身能进到子文件夹内部（窗口标题为子文件夹名），但新窗口不抢前台（前台仍停在 Edge）。
- 实现：后端新增 `_open_folder_front(directory)` 替换原裸 `Popen(["explorer.exe", …])`——打开前快照现有 `CabinetWClass` 窗口句柄，启动后轮询等新出现的可见窗口（无新窗口时按标题匹配已有同名文件夹窗口，如资源管理器复用旧窗口的情况），再循环 `ShowWindow(SW_RESTORE)` + `BringWindowToTop` + 合成 Alt 释放前台锁 + `SetForegroundWindow`（仍失败时用 `AttachThreadInput` 附加到前台/目标窗口线程队列重试）直到前台确认为目标窗口为止。路径始终是传入的精确目录本身（会话菜单传会话 `directory`、项目菜单传项目 `canonical`），不做父级跳转或 `/select`。
- 实测（备用端口 28687，ctypes 枚举窗口验证）：打开 `D:\Projects\cosmos-remotion` 与 `D:\Projects\opencode-web-chat` 均新建对应子文件夹窗口且成为前台窗口；测试造成的资源管理器窗口已全部关闭清理（测试前无同类窗口，测后亦无）。

### 13.21 会话行显示详细工作路径（workdir 推导）与右键打开到该子文件夹

- 背景：上游会话对象只有 `location.directory`，且大项目下的会话大多只记到 `D:\Projects` 这级粗路径，栏内也无路径行（仅悬停提示有）。用户要求子项有详细路径、路径准确，右键打开也应到对应子文件夹而非父级。
- 后端：新增 `_session_workdir(s)`，仅当记录目录很宽（盘级单段如 `D:\Projects`，或 `C:\Users\<用户>` 两段）时推导：拉该会话 context，扫描工具调用输入里的绝对路径（排除 AppData/Temp/node_modules/.config 等），按记录目录下的第一级子文件夹计数、最近出现者优先，取最常用的子文件夹作为 `workdir`；无候选或目录本就具体时回退记录目录本身。结果按 (会话id, updated) 缓存 300 秒；`/api/state` 用 6 线程池并行补算后以 `workdir` 字段下发（首次约 0.3s、缓存命中约 0.15s 实测）。
- 前端：会话行标题下方新增路径行 `.sess-path` 显示完整 `workdir`（悬停看全称），行悬停提示首行改为该路径；右键「打开所在文件夹」改开 `workdir`（菜单上直接标出该子路径），与 13.20 的到前台逻辑共用同一打开路径。孤儿兜底分组行同样加路径行。
- 实测（备用端口 28687）：主会话→`D:\Projects\opencode-web-chat`、vibe→`universe-remotion`、Blender→`tank_showcase`、网页版会话→`cosmos-remotion`、无实际文件操作的会话回退 `D:\Projects`、已在具体子目录的会话保持原样；浏览器行内路径与右键菜单文案一致（cosmos 会话菜单为「打开所在文件夹：D:\Projects\cosmos-remotion」）。截图 `oc-v25-workdir-rows.png`（在 `%TEMP%`）。
- 注意：workdir 为按工具路径计数推导的第一级子文件夹，是该会话主要工作目录的确定性近似（对操作集中在单一子项目的会话准确；跨多项目会话取操作最集中的那个），不是上游原始字段。

### 13.16 AI 提问（Questions）待回答卡片：网页内可直接选择并继续运行

- 问题：AI 调用提问工具需要用户选择时，网页版此前完全没有渲染待回答内容，用户无法点击，页面一直显示运行中、任务卡死。实测发现一个真实卡住会话（`ses_d979…`，3 个选项的 Questions 表单）。
- 上游机制（查上游 OpenAPI `/openapi.json` 确认）：提问在新版以「form」形式存在，`GET /api/session/{sid}/form` 返回待回答表单列表（`id=frm_…`、title、`fields[]`：string/multiselect/number/integer/boolean/external，选项为 `{value,label,description}`，string/multiselect 可带 `custom`），`POST /api/session/{sid}/form/{formID}/reply` body `{"answer": {字段key: 值}}` 提交（204），`DELETE .../form/{formID}?message=` 取消并告知提问方。
- 后端：新增 `_pending_forms(sid)`（上游 form 列表代理，2.5 秒缓存，回答/取消后清缓存）；`/api/sessions/{sid}/context` 响应新增 `forms`；`/api/active` 新增 `awaiting`（正在执行且有待回答表单的会话列表）；新增 `POST /api/sessions/{sid}/form-reply` 与 `POST /api/sessions/{sid}/form-cancel` 两个代理接口。
- 前端：`#pending-forms` 卡片渲染在输入框上方（`renderPendingForms`）：单选选项按钮（label+description，可选自定义输入）、多选（带 min/max 校验）、布尔是/否、数字/文本输入、外链字段；选择保存在 `state.formSelections` 且按表单 id 签名跳过重复渲染，轮询重渲不会清掉已选/输入内容；提交前校验必填，提交成功后卡片消失、AI 继续处理；「不回答」经确认后调取消接口。等待期间顶栏状态变为「等待你的回答…」琥珀灯（新建 `st-waiting`）、消息区不再显示「AI 正在处理」、标签/会话行状态点变琥珀（`awaitingIds` 优先于执行中红点判定），新表单出现时弹 toast 提示。
- 实测（备用端口 28687）：真实卡住会话正确渲染 1 张卡、3 个选项与自定义输入框，状态为「等待你的回答…」且无「正在处理」行（未替用户提交）；另用上游直接建表单的临时会话走完选择（选项+数字）→提交全流程，卡片消失、toast「已提交回答，AI 继续处理」；测试会话已删。截图 `oc-v20-form-real.png`（在 `%TEMP%`）。

### 13.22 公网访问（Cloudflare 临时隧道 + 内置口令鉴权）

- 需求：把网页版放到外网（无域名）。结论：不改架构，服务继续只监听 `127.0.0.1`，用 `cloudflared tunnel --url` 出站建临时隧道，公网入口加 HTTP Basic 口令。
- 后端改动（`server.py`）：新增 `PUBLIC_PASS`（`--pass=` / `OWC_PASS` 注入，空值=旧行为）、`_parse_args()` 支持 `--port=`/`--pass=`/`OWC_PORT`；`Handler._require_auth()` 对所有 `do_GET/do_POST/do_DELETE/do_HEAD` 生效：Basic 密码用 `hmac.compare_digest` 比对，失败 401 + `WWW-Authenticate`，同 IP 10 分钟内失败超 40 次改 429，失败后 sleep 0.35s；`end_headers()` 统一加 `X-Content-Type-Options/Referrer-Policy/X-Frame-Options`；`version_string()` 不再暴露 Python 版本。
- 新增脚本：`deploy\start-public.ps1`（自动装 cloudflared、生成/复用 `.public-pass.txt`、默认 28687 起服务、等健康检查、做「无口令必须 401」的安全性兜底、解析 trycloudflare 地址、断线每 5 秒自动重连并打印新地址）、`deploy\stop-public.ps1`（只停 cloudflared 与 28687 上的 python/OpenCodeWebChat 进程，不碰 28686）。
- 实测：源码模式 28687 无口令 401 / 错口令 401 / 正确口令 `GET /` 200；公网 `https://becomes-forge-referral-data.trycloudflare.com` 无口令 401、带口令 `/` 200（237,043 字节）、`/api/state` 200（31,667 字节）。重打包后的 exe（16,229,273 字节）在 28689 以 `--pass` 启动同样 401/200，验证后已杀进程并确认端口释放。
- 踩坑：① PowerShell 5.1 读 `.ps1` 按 ANSI 解码，UTF-8 无 BOM 的中文注释会把脚本解析崩，两个脚本必须存成 **UTF-8 with BOM**；② winget 装的 cloudflared 落在 `C:\Program Files (x86)\cloudflared\cloudflared.exe`，不进 PATH，定位函数已覆盖；③ `Start-Process` 结束 PyInstaller onefile 的父进程后真正监听端口的是子进程，停服务要按端口 owner 杀。
- 已知限制：临时隧道地址每次重启都变、且会进证书透明度日志（务必用脚本默认 28 位随机口令）；电脑关机即不可访问；公网实例（28687）与本机实例（28686）队列不共享，禁止同时对同一会话发消息；桌面副本仍是旧 exe（未替换，避免打断正在使用的 28686 会话），公网模式默认用源码 Python 启动。

#### 13.22.1 公网可用性返修（首版上线后实测「打不开/转圈」）

- 复现与定量：公网 `GET /` 3~4.5s；主会话 `/context` 本地 0.66s/1.09MB，走隧道 **10.6~15.6s**（gzip 后 268KB 仍 10.6s），浏览器 12s 超时全部 abort，cloudflared 日志刷 `stream canceled by remote`；首屏还会拉 `noto-sans-sc.woff2` 7.4MB。隧道实测下载约 100KB/s，1MB 轮询在物理上不可用。
- 后端：`send_json` 对 ≥1KB 的响应做 gzip（带 `Vary`）；`Handler.protocol_version = "HTTP/1.1"` 启用长连接；`_index_bytes()` 在公网模式注入 `<style>` 把 `--font-sans` 去掉 "Noto Sans SC"，浏览器因此不再下载 7.4MB 字体；`/api/state` 增加 `publicMode`；`/context` 支持 `since=<msgId>`（从该条起增量返回，找不到则回退全量，正好覆盖撤回场景）与 `tail=N`（只回最后 N 条并给 `older/total`）。
- 前端：`state.publicMode/publicTail`；`pollMessages(force)` 按最后一条消息 id 自动带 `since`，公网再带 `tail=150`，增量结果按 id 原位替换/追加（不再整包替换）；请求返回时校验 `sid === state.currentId`，丢弃切会话竞态；`selectSession` 清空 `state.messages`，避免拿上一个会话的 id 去请求。
- 实测（同一公网隧道，浏览器式 gzip）：页面 `GET /` 1.53s/61KB（注入 `oc-public-font` 已生效）；`?tail=150` 1.75s/64KB（150 条，older=281，total=431）；`?since=<last>` 1.17s/2.8KB（incremental=true，3 条）。CDP 真实 Edge（`Network.setExtraHTTPHeaders` 带 Authorization）访问公网地址：`connDown=false`、渲染 92 个消息节点、标题正常，确认口令 + 增量合并没有破坏界面。
- 取舍：公网版只显示最近 150 条历史（本机版仍全量）；`since` 命中不了时自动全量，代价是多一次 64KB 首屏级请求。

### 13.23 手机端适配 + 公网入口完全隔离 + Cloudflare Worker 固定地址

- 手机端（web/index.html）：≤900px 改为抽屉式布局（侧栏滑出 + 遮罩，汉堡按钮在头部，选会话/按 Esc/点遮罩自动收起）；头部控件单行横滚；输入区贴底并预留安全区、输入框 16px 防 iOS 聚焦缩放；所有输入类控件统一 16px；触摸热区加大；「产出文件」浮层贴边并跟随输入框高度（ResizeObserver 写入 --composer-h），手机上默认收起；右侧消息定位栏在手机上隐藏；代码块内部横滚不撑破页面；对话框全屏。CDP 390×844 实测 scrollWidth=390 无横向溢出。
- 完全隔离：公网入口不再连本机后台服务，而是独立 OpenCode 实例（端口 28688，数据目录 %LOCALAPPDATA%\opencode-web-chat\public-oc，XDG_DATA_HOME/XDG_STATE_HOME 指向此处），首次启动自动生成库并同步本机主库的 credential/kv（登录凭据 + 模型目录，只读方式打开主库）。server.py 新增 OWC_OC_URL / OWC_OC_PASSWORD 覆盖，discover_opencode 命中时不再探测本机服务。实测：公网 /api/state 0 个会话，本机 31 个；公网 /api/models 17 个（首查可能为 0，属冷启动预热，再查即正常）。
- Cloudflare Worker：flat-frog-e78f 固定地址，静态页由边缘返回，/api/* 反代隧道；deploy\publish-worker.ps1 读 %TEMP%\opencode-web-chat\public-url.txt 后 cf deploy。本次重新部署到新隧道 maine-tuner-networking-findings.trycloudflare.com，/__ocw 配置正确、无口令 401、带口令 /api/health 200、worker 返回的 index.html 与本地 web/index.html SHA256 一致。
- 踩坑：后台 shell 命令带 timeout 被停止时会连子进程一起杀掉（Start-Process 起的服务也没了）；正确做法是从一个立即结束的前台命令 Start-Process 分离启动 start-public.ps1，或给足超时。
