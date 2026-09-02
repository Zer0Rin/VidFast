# VidFast 视频生成客户端

VidFast 是一个纯 Python、本地运行的视频生成 API 客户端，提供 WebUI 与 CLI，目前支持 `seedance-2.0` 和 `minimax-h3`。项目把服务商 API 文档整理为可重复使用的素材校验、任务提交、状态恢复和结果下载流程，无需启动 ComfyUI，也不需要安装第三方 Python 包。

## 核心能力

- 图片、视频、音频多模态输入，以及首帧、尾帧和参考素材约束；
- 根据模型能力校验时长、分辨率、画幅、素材数量和文件大小；
- 提交付费任务前展示参数与费用相关提示，并要求用户明确确认；
- 将 Base URL 与任务状态保存在本地，API Key 优先保存在 macOS 钥匙串；
- 中断后恢复任务查询，使用 `.part` 临时文件保护下载结果；
- 仅监听本机回环地址，并限制同一输出目录只能运行一个实例。

## 测试与可靠性

仓库包含离线单元测试和语法检查。测试通过 mock 拦截 HTTP 与 macOS 钥匙串，不发送真实请求、不保存真实 Key，也不创建付费任务。完整命令见[离线测试](#离线测试)。

## 最简单的使用方式：本地 WebUI

在终端进入本目录，启动本地页面：

```bash
cd VidFast
python3 vidfast_webui.py
```

浏览器会自动打开 `http://127.0.0.1:8765/`。第一次使用时，在“连接配置”中填写 API Base URL 和 API Key。Key 会保存到当前 macOS 用户的系统钥匙串，不会写进源码、普通配置文件或浏览器存储。

### 连接配置

点击页面右上角“连接配置”：

1. 填写 API Base URL。默认是 `https://cephalon.cloud/user-center/v1/model/video`；只有实现相同 VidFast 服务协议的地址才能直接替换。
2. 第一次使用时填写 API Key；以后只改 URL 时可将 Key 留空。
3. Base URL 保存在 `output/vidfast_webui/settings.json`，API Key 仍保存在 macOS 钥匙串。

更换 Base URL 不会自动适配另一种 API 协议。不同服务商可能采用不同的认证、素材上传、任务创建、查询和结果结构；接入其他来源需要修改源码，参见[接入其他 API 来源](docs/provider-extension.md)。

修改 Base URL 只影响之后创建的任务；任务栏中已有任务继续使用提交时的地址查询。也可在启动时指定初始地址：

```bash
python3 vidfast_webui.py --base-url 'https://api.example.com/user-center/v1/model/video'
export VIDFAST_BASE_URL='https://api.example.com/user-center/v1/model/video'
```

这只是远端 API 地址，WebUI 本身仍只监听 `127.0.0.1`。

Python 的网络 opener 会沿用进程启动时捕获到的系统代理状态。修改 Clash 的代理模式或端口后，请重启 WebUI；动态代理刷新会在后续单独实现，本版本不会自动刷新代理。

### 手动检测 Seedance 图片上传能力

“连接配置”底部可选择 Seedance 2.0 并点击“检测上传能力”。页面会先明确显示模型和已保存的 Base URL，再要求确认；只有确认后才会发送请求。一次检测预计进行 6–8 次素材上传，不创建视频任务，也不会使用任何用户图片。

检测会创建只含自动生成空白 BMP 的临时素材组，依次报告连接、认证、创建素材组、尺寸测试、清理和保存结果。取消后仍会尝试清理；如果平台没有成功删除临时素材组，页面会显示清理提醒。成功结果只对检测时捕获的 Base URL 生效，“恢复注册表默认”可删除该地址的本地实测记录。

此操作会产生真实上传请求和网络流量，请只在确有需要时手动执行。H3 不支持安全探测：其任务接口可能创建付费生成，因此页面会禁用检测并继续使用注册表实测上限 30MiB。

之后的使用流程只有四步：

1. 点击 `+` 或直接拖入图片、视频、音频；
2. 每个素材会得到固定编号，例如 `图片 1`、`视频 1`、`音频 1`；
3. 点击素材编号，把 `@图片 1` 插入提示词，然后描述画面、动作或声音；
4. 点击蓝色箭头，核对模型和参数后再确认生成。

删除素材不会重排或复用编号。例如删除 `图片 1` 后再添加图片，新素材会是 `图片 2`，避免提示词引用错对象。图片素材卡可选择“参考图”“首帧”或“尾帧”，视频和音频固定为多模态参考；页面会提示首尾帧与 Reference 模式的互斥规则，最终仍由后端再次校验。素材限制为最多 9 张图片、3 段视频、3 段音频。

两个模型各自保存独立参数，切换模型不会重置另一套输入：

| 参数 | Seedance 2.0 | MiniMax H3 |
|---|---|---|
| 时长 | 4–15 秒任意整数 | 4–15 秒任意整数 |
| 分辨率 | `480p/720p/1080p/4k` | `768P/2K` |
| 画幅 | 含 `adaptive` 的 Seedance 画幅 | H3 画幅，不含 `adaptive` |
| 生成声音 | 支持 | 支持 |
| 水印 | 支持 | 不显示 |
| 提示词增强 | 不显示 | 支持 |

左侧任务栏会持续显示排队、提交、生成、下载、完成或失败状态。任务记录保存在输出目录的 `tasks.json`，关闭并重新启动 WebUI 后仍然存在；已获得平台任务 ID 的未完成任务会自动恢复查询。任务栏中的 `↻` 可手动重新查询，`×` 只删除本地记录，不会删除已经下载的视频文件。

任务成功后会直接在页面播放，并自动保存到：

```text
VidFast/output/vidfast_webui/
```

WebUI 只允许监听本机回环地址，局域网和互联网无法访问；同一个输出目录同时只允许启动一个实例，避免两个进程互相覆盖任务状态。关闭终端中的服务请按 `Ctrl+C`。如果不希望自动打开浏览器：

```bash
python3 vidfast_webui.py --no-browser
```

即使手动设置 `--host`，程序也会拒绝 `0.0.0.0` 或局域网地址，避免意外暴露 Key 配置和付费任务入口。

### 原生画布工作区

快速生成仍是启动后的默认页面；页头中的“画布”是与它并列的节点式工作区。终端启动方式不变，最终用户只需运行：

```bash
python3 vidfast_webui.py
```

画布支持项目与多画布管理、图片/视频/音频素材、提示词、LLM、生图、视频、本地 ComfyUI、分组、循环和结果节点。连线只描述输入关系，绝不会自动运行；每一次视频生成都会先由服务端重新校验当前画布并生成参数、素材与费用摘要，只有点击“确认并生成”后才创建付费任务。LLM 与生图节点创建 Codex 本地待办，不经过 VidFast 反向代理。

导入素材会复制到 `output/vidfast_webui/canvas/` 下的受管目录。画布文档只保存受管素材 ID，不保存原始绝对路径、文件字节、临时对象 URL 或确认令牌。任务仍统一显示在全局任务栏中，并沿用快速生成的持久化、恢复查询和本地视频下载机制。

工具栏可以导出轻量的 `.vidfast.json`，也可以导出包含受管素材的 `.vidfast.zip`。ZIP 导入会校验清单、路径和文件摘要，把素材重新注册为当前项目的新 ID 后再追加节点，不会引用原项目的素材 ID。

仓库中的 `画布/` 不是运行依赖；新画布参考了其中有效的本地 ComfyUI 协议与交互经验，但由 `canvas_ui/` 和独立 Python 服务重新实现，并随 WebUI 从 `webui/canvas/` 提供。

#### 让 Codex 通过本地 MCP 处理画布

VidFast 提供独立的 stdio MCP 服务。它只读写本机的项目、画布、待办和受管交付目录，不会启动 Codex、读取 Codex 内部数据，也不会把 LLM 或生图请求反向代理到 Codex。

在 Codex 的 MCP 配置中添加以下本地命令，并把路径替换为当前 VidFast 的绝对路径：

```toml
[mcp_servers.vidfast]
command = "python3"
args = [
  "/绝对路径/VidFast/vidfast_mcp_server.py",
  "--output-dir",
  "/绝对路径/VidFast/output/vidfast_webui"
]
```

网页点击“交给 Codex”后只会创建本地待办。回到绑定的 Codex 任务输入“处理待办”，Codex 可通过 `list_pending_requests` 读取冻结内容，通过返回的 `delivery_relative_path` 写入 `manifest.json`、`result.md` 和媒体文件，最后创建 `READY` 并调用 `publish_delivery`。只有发布验收通过后，结果才会进入素材库并显示在画布中。

MCP 中的 `prepare_video_run` / `submit_video_run` 和 `prepare_comfyui_run` / `submit_comfyui_run` 是本地原生执行工具：前者仍要求使用预检返回的单次确认令牌，后者只连接已配置的本机 ComfyUI。它们直接使用 VidFast 的持久任务和受管素材服务，不调用或反向代理 Codex。

#### 本地 ComfyUI

在画布中创建 ComfyUI 节点后，可直接导入 ComfyUI 的“API 格式”工作流 JSON。VidFast 会识别可编辑的文本、整数、小数、布尔参数以及图片、视频、音频输入；选择工作流后，这些参数会显示在节点检查器中。检查器底部可以配置 1–8 个本机 HTTP 地址，默认是 `http://127.0.0.1:8188`，不接受远程地址。

运行时会先显示工作流、参数和受管素材摘要。确认后 VidFast 依次调用本机 ComfyUI 的 `/upload/image`、`/prompt`、`/history/{prompt_id}` 和 `/view`，把每个媒体输出导入项目素材库并追加独立结果节点。`prompt_id` 会先落盘再开始轮询；VidFast 重启后会继续查询同一任务，不会重复提交工作流。RunningHub 不在本轮实现范围内。

画布前端开发需要 Node.js 22.12 或更高版本：

```bash
cd canvas_ui
npm ci
npm test
npm run build
npx playwright install chromium
npm run e2e
```

单元测试离线运行。浏览器验收测试会启动隔离输出目录和假供应商，只验证确认、任务状态、结果补建与重载恢复，不会连接真实平台或创建付费任务。

## 命令行向导（备用）

也可以先在终端保存 Key：

```bash
python3 vidfast_video.py configure
```

输入过程不会显示字符，Key 同样保存到 macOS 系统钥匙串。

然后运行交互向导：

```bash
python3 vidfast_video.py
```

交互向导会依次询问：

1. Seedance 2.0 或 MiniMax H3；
2. Prompt；
3. 首尾帧或参考图片、视频、音频路径；
4. 时长、分辨率、画幅和音频设置；
5. 视频下载位置。

提交前会展示完整摘要。H3 会显示输出费用估算；输入参考视频可能另行计费。只有明确输入 `y` 确认后才创建付费任务。

## API Key 读取顺序

程序按以下优先级读取 Key：

1. Python 的 `api_key=` 或命令行 `--api-key`；
2. 环境变量 `VIDFAST_API_KEY`；
3. macOS 钥匙串。

也可以不使用钥匙串，改用环境变量：

```bash
export VIDFAST_API_KEY='你的密钥'
```

不要把真实 Key 写入 README、脚本或发送给其他人。

## 完整命令行用法

命令行生成默认仍会询问是否确认。自动化脚本只有在明确接受扣费时才添加 `--yes`。

### Seedance：参考图片和音频

```bash
python3 vidfast_video.py generate \
  --model seedance-2.0 \
  --prompt '真人风格，看着镜头微笑说话' \
  --reference-image ./face.jpg \
  --reference-audio ./voice.mp3 \
  --duration 5 --resolution 720p --ratio 9:16 \
  --generate-audio --save ./seedance-result.mp4
```

### Seedance：参考视频

```bash
python3 vidfast_video.py generate \
  --model seedance-2.0 \
  --prompt '保持参考视频的运镜和动作节奏' \
  --reference-video ./motion.mp4 \
  --duration 5 --resolution 1080p --ratio 16:9 \
  --save ./seedance-video.mp4
```

### H3：多模态参考

```bash
python3 vidfast_video.py generate \
  --model minimax-h3 \
  --prompt '图中的人物按照参考视频的动作节奏表演，并匹配参考音频' \
  --reference-image ./character.png \
  --reference-video ./motion.mp4 \
  --reference-audio ./voice.mp3 \
  --duration 10 --resolution 768P --ratio 9:16 \
  --generate-audio --enhance-prompt \
  --save ./h3-result.mp4
```

同一个选项可以重复使用：

```bash
--reference-image a.png --reference-image b.png
--reference-video a.mp4 --reference-video b.mp4
--reference-audio a.mp3 --reference-audio b.wav
```

### 只提交、稍后查询

```bash
python3 vidfast_video.py generate --yes --no-wait \
  --model minimax-h3 --prompt '一只猫在窗台上晒太阳'

python3 vidfast_video.py query \
  --model minimax-h3 --task-id '任务 ID'
```

`query` 对排队或运行中的任务返回 `success: null`，不会把进行中误报成失败。

### 单独下载

下载签名视频地址不需要 API Key：

```bash
python3 vidfast_video.py download \
  --url 'https://example.com/video.mp4?...' \
  --save ./result.mp4
```

下载期间先写入 `.part` 文件，完整下载后才替换最终文件；失败时会清理临时文件。

## Python 中调用

```python
from vidfast_video import VidFastVideoClient

client = VidFastVideoClient()  # 自动读取环境变量或 macOS 钥匙串

result = client.generate(
    model="minimax-h3",
    prompt="角色按照参考动作向镜头走来",
    reference_images=["./character.png"],
    reference_videos=["./motion.mp4"],
    reference_audios=["./voice.mp3"],
    duration=10,
    resolution="768P",
    aspect_ratio="9:16",
    generate_audio=True,
    enhance_prompt=True,
)

if result["success"]:
    saved = client.download_video(result["video_url"], "./result.mp4")
    print(saved)
else:
    print(result["status"], result["error"])
```

Python 库调用不会额外询问确认；调用 `generate()` 本身即表示调用方同意创建任务。

## 输入限制

| 项目 | Seedance 2.0 | MiniMax H3 |
|---|---|---|
| Prompt | 非空 | 非空，最多 7000 字符 |
| 时长 | 4–15 秒，默认 5 | 4–15 秒 |
| 分辨率 | `480p/720p/1080p/4k` | `768P/2K`，没有 720P |
| 参考图片 | 最多 9 张 | 最多 9 张 |
| 参考视频 | 最多 3 段 | 最多 3 段，每段 2–15 秒、总时长不超过 15 秒 |
| 参考音频 | 最多 3 段 | 最多 3 段，必须搭配参考图或参考视频 |
| 混合总数 | 按平台规则 | H3 Reference 素材最多 12 个 |
| 本地文件和 URL | 可由素材接口分别处理 | 单个任务内不能混用 |

模式规则：

- 首帧和尾帧各最多一张，可以同时使用。
- Seedance 的首尾帧、参考图片、参考视频三种视觉模式互斥。
- H3 的首尾帧模式与多模态 Reference 模式互斥。
- H3 图生视频时画幅由输入图片决定，传入的 `AspectRatio` 可能被忽略。

图片上传会先执行本地预检查，但绝不会覆盖原文件：

- Seedance 本地 multipart 图片采用 `<4MiB` 的安全目标；注册表当前记录 5MiB 硬上限。平台文档中的 URL 模式 30MiB 属于另一种传输方式，不能拿来替代 multipart 安全目标。
- H3 图片硬上限为 30MiB。10–30MiB 的图片保持原字节上传并显示警告；只有超过 30MiB 才尝试优化。
- 需要优化时只处理图片，依次尝试 JPEG q90、q85、q80，并在必要时保守缩小长边。优化副本只放在当前任务的临时目录；原始图片不会被重编码、移动或删除。
- 已满足硬上限和安全目标的图片直接上传原字节，不做二次编码。视频和音频只校验或显示文字警告，绝不转码。

H3 本地视频不超过 50MiB、音频不超过 15MiB。图片尺寸、视频时长和 FPS 等需要解析媒体内容的规则仍由平台最终校验。H3 从第 6 张参考图片开始可能产生额外费用，浏览器会在提交前显示张数和单价，并要求单独确认。

## 结果结构

```python
{
    "success": True,       # True=成功；False=失败；None=已提交或仍在运行
    "model": "minimax-h3",
    "task_id": "...",
    "status": "FINISH",
    "video_url": "https://...",
    "usage": {...},
    "error": None,
    "raw": {...},
}
```

H3 会同时兼容平台结果中的 `MediaUrl` 和 `FileUrl`；只有两者都不存在时，才会将成功响应视为协议错误。

## 实现说明

- Seedance 本地素材先上传到 `/materials`，得到 `asset://` 地址后创建任务。
- H3 本地素材直接通过 multipart 创建任务；公网素材使用 JSON `FileInfos`。
- 两个模型均采用异步创建和轮询，同一用户同一模型最多 5 个进行中任务。
- WebUI 在创建平台任务后立即持久化任务 ID；程序意外退出后不会重新提交付费生成，只会继续查询原任务并下载结果。
- `tasks.json` 采用原子替换写入并限制为当前用户读写，只保存界面恢复需要的公开字段，不保存 API Key、上传临时路径、原始平台响应或带签名的输入素材地址。
- Seedance 成功地址通常带有时效签名，建议立即下载。
- multipart 请求使用 Python 标准库在内存中组装。程序会先检查单文件大小，但一次提交大量大文件时仍需要预留足够内存。
- 真人肖像生成可能需要先在VidFast控制台完成活体认证。

### 模型注册表与扩展

`model_registry.json` 是 CLI、WebUI、校验器和协议适配器共用的静态注册表，当前版本号为 `1`。每个 `models[]` 条目包含：

| 字段 | 用途 |
|---|---|
| `id` / `label` | 稳定模型 ID 与界面名称 |
| `adapter` | Python 协议适配器名称 |
| `endpoints` | 任务和可选素材接口路径 |
| `parameters` | 按顺序渲染的参数；支持 `integer`、`select`、`boolean`、`text`、`textarea` |
| `assets` | 图片、视频、音频的扩展名、数量、尺寸建议及各 transport 的字节限制 |
| `modes` | 首尾帧、参考素材互斥与组合规则 |
| `warnings` | 费用等提交前提醒 |
| `statuses` / `response_fields` | 平台状态和结果字段映射 |
| `probe` | 是否允许非生成式上传检测及其范围；H3 必须为不支持 |

同协议模型可以复用现有 adapter。例如复制 Seedance 条目后，可以改成下面的核心字段，并按真实服务限制补齐其余 `assets`、`modes`、状态和响应字段：

```json
{
  "id": "seedance-compatible-example",
  "label": "Seedance Compatible Example",
  "adapter": "seedance-v1",
  "parameters": [
    {"name": "duration", "label": "时长", "type": "integer", "default": 6, "min": 4, "max": 12},
    {"name": "resolution", "label": "分辨率", "type": "select", "default": "1080p", "options": ["720p", "1080p"]}
  ],
  "assets": {
    "image": {"max_count": 4, "transports": {"multipart": {"hard_bytes": 8388608, "safe_bytes": 6291456}}}
  }
}
```

使用 `h3-v1` adapter 时，每一个 `parameters[]` 项还必须声明 `provider`，用于把界面参数明确映射到平台请求。系统不会猜测字段名；缺少映射、目标字段重复或映射不完整时，会在加载注册表时直接指出具体路径。

| `provider` 字段 | 允许值与含义 |
|---|---|
| `location` | `output_config` 写入 `OutputConfig`；`top_level` 写入请求顶层 |
| `provider_name` | 平台实际字段名；不能使用协议保留字段，也不能与另一参数映射到同一目标 |
| `encoding` | `identity` 原值发送；`enabled_disabled` 把布尔值编码为 `Enabled` / `Disabled`；`enabled_only` 仅在 `true` 时发送 `Enabled`；`enum` 按 `values` 转换枚举 |
| `values` | 仅 `enum` 使用；必须完整覆盖参数 `options` 中的每一个值 |

最小 H3 参数示例：

```json
{
  "name": "camera_style",
  "label": "镜头风格",
  "type": "select",
  "default": "documentary",
  "options": ["documentary", "cinematic"],
  "provider": {
    "location": "top_level",
    "provider_name": "CameraStyle",
    "encoding": "enum",
    "values": {
      "documentary": "DOCUMENTARY",
      "cinematic": "CINEMATIC"
    }
  }
}
```

所有注册参数都会先应用注册表默认值，再进入 provider 映射。`enabled_only` 的 `false` 会省略目标字段；可空值为 `null` 时同样不发送。其余编码会把默认值或用户显式值写到声明的位置。

注册表只描述数据和已知协议能力；如果新模型使用不同的请求、上传、轮询或结果结构，仍需新增并注册 Python 适配器，不能只修改 JSON。修改注册表后需重启 WebUI 才会重新加载。

### 用户本地定制 Provider

如果目标服务商没有使用现有协议，请不要只替换 Key、Base URL 或复制注册表条目。将服务商的官方 API 文档交给你自己的 Codex，并要求它先完整阅读 [`skills/provider-extension/SKILL.md`](skills/provider-extension/SKILL.md)。完整准备流程和责任边界见[接入其他 API 来源](docs/provider-extension.md)。

这类改动会直接修改你下载的 VidFast 源码，属于用户本地定制，不代表 VidFast 官方支持该服务商。Skill 会要求 Codex 保留凭据保护、付费任务恢复、响应脱敏、临时素材清理和完整离线测试。

## 离线测试

```bash
python3 -m unittest -v test_vidfast_registry.py test_vidfast_adapters.py test_vidfast_media.py test_vidfast_capabilities.py test_vidfast_probe.py test_vidfast_video.py test_vidfast_webui.py test_vidfast_task_store.py
python3 -m py_compile vidfast_registry.py vidfast_adapters.py vidfast_media.py vidfast_capabilities.py vidfast_probe.py vidfast_video.py vidfast_webui.py vidfast_settings.py vidfast_task_store.py
node --check webui/app.js
```

测试通过 mock 拦截 HTTP 和 macOS 钥匙串，不发送真实请求、不保存真实 Key，也不消耗额度。

## 许可证

[MIT License](LICENSE)

## 协作开发

VidFast 由 [Zer0Rin](https://github.com/Zer0Rin) 发起和维护，并与 OpenAI Codex、DeepSeek 协作开发。
