# VidFast 双画布与 Codex MCP 设计

日期：2026-08-30

状态：已批准实施

本设计在与一期原生画布设计冲突时取代一期设计。既有安全任务、素材管理和版本化画布存储继续复用，不回退已经实现的能力。

## 1. 目标

把 VidFast 从“带一个最小节点编辑器的视频客户端”升级为以项目为入口、同时提供普通画布和智能画布的本地创作工作台。

VidFast 负责项目、画布、素材、任务、视频和 ComfyUI 的可靠执行；Codex 可以负责 LLM 推理、生图和跨节点编排，VidFast 也可以直接调用用户显式配置的 LLM 平台。Codex 通道通过 MCP 与本地任务邮箱协作，VidFast 不调用、嵌入或反向代理 Codex；原生 LLM 通道只请求用户配置的独立 API 平台。

完成后，用户可以：

1. 创建项目，并立即进入该项目的空主页。
2. 在一个项目中创建多张普通画布或智能画布；画布在产品层级上等同于 Codex 中的对话。
3. 在普通画布中显式连接素材、提示词、LLM、生图、视频、ComfyUI、分组、循环和结果节点；LLM 可选择原生 API 或 Codex 待办。
4. 在智能画布中通过中央生成面板组织素材、提示词、分组和循环，并把整个工作流交给 Codex。
5. 从网页把画布输入冻结为本地 Codex 待办；网页本身不调用或唤醒 Codex。
6. 让绑定的 Codex 任务读取待办，使用自身 LLM 与生图能力，并将文本和媒体写回本地交付目录。
7. 让 Codex 通过 VidFast MCP 修改画布、提交视频、调用本地 ComfyUI、查询任务并附加结果。
8. 对每次运行保留独立结果，刷新或重启后仍能恢复。

## 2. 非目标

- 不反向代理 Codex、ChatGPT 或 OpenAI 账号能力。
- 不从 VidFast 启动 Codex App Server、Codex SDK 或隐藏的 Codex 进程。
- 不读取 Codex 对话历史、登录信息、Cookie、访问令牌或内部任务数据库。
- 不接入 RunningHub。
- 本轮不实现原画布中的重型图片编辑器：扩图、遮罩、画笔、文字标注、宫格拆分/拼接、360°预览和视频帧导出后续单独设计。
- 不直接运行或导入 `画布/` 的 FastAPI 后端、Provider 配置、用户数据或任务记录。
- 不允许连线本身自动触发付费任务。

## 3. 产品层级

```text
VidFast
└── 项目
    ├── 普通画布
    ├── 智能画布
    └── 项目共享素材
```

项目是第一层工作入口。创建项目后立即进入新项目主页，不自动创建画布。空项目明确提供“新建普通画布”和“新建智能画布”。

画布类似 Codex 对话：一个项目可有多张画布，按最近更新时间排列。项目主页支持：

- 新建普通/智能画布；
- 打开、重命名、复制和跨项目移动；
- 导出画布或带素材导出；
- 移入回收站、恢复和永久删除；
- 记住上次打开的项目和画布；
- 显示画布类型、节点数、更新时间和未完成任务数。

默认项目不可删除。其他项目删除前必须先移动或删除其中画布与受管素材。

## 4. 共享领域模型

### 4.1 Project

项目继续使用稳定 ID，并增加可选的显示排序与最后打开时间。项目不保存 Provider、Codex 凭证或任务执行设置。

### 4.2 Canvas

画布 schema 升级到版本 2，增加：

- `kind`: `classic | smart`；
- `codex_binding`: 仅保存绑定状态、启动提示版本和最近交接时间，不保存 Codex 内部任务 ID；
- `nodes`、`edges`、`viewport` 继续由 VidFast 唯一正式写入；
- 现有 schema 1 画布迁移为 `classic`。

画布类型创建后不自动转换。未来若支持转换，必须使用显式的复制转换流程。

### 4.3 Node

普通画布支持：

- `asset`
- `prompt`
- `llm`
- `image_generation`
- `video_generation`
- `comfyui`
- `group`
- `loop`
- `result`

智能画布支持素材、提示词、分组、循环和结果节点；中央 composer 保存执行模式与参数，而不是伪装成一个普通生成节点。

LLM、生图、视频和 ComfyUI 每次运行都生成新的 `run_id`。结果节点只追加，不覆盖旧结果。

### 4.4 Run

所有运行使用统一状态：

```text
draft
waiting_codex
claimed
running
validating_delivery
succeeded
failed
cancelled
```

运行冻结创建时的画布修订、节点输入、提示词、素材 ID/哈希、模型或工作流参数。后续编辑不改变已创建的运行。

## 5. 普通画布

普通画布是显式工作流编辑器，优先复刻原 `画布/static/canvas.html` 与 `canvas.js` 中经过验证的基础交互，但使用 VidFast 的 React 与 Python 服务重新实现。

基础交互包括：

- 双击空白处打开节点创建菜单；
- 拖放本地素材；
- 框选、多选、复制、粘贴、删除；
- Alt 拖动复制，Alt+Shift 拖动复制并保留输入连线；
- 撤销、恢复、自动整理、小地图和适应视图；
- 节点与连线的明确选中状态；
- 快捷键帮助；
- 选中节点导出工作流 JSON 或带资源 ZIP；
- 导入工作流并追加到当前画布。

节点端口使用闭合的类型规则。客户端先拒绝错误连线，服务端保存和执行前再次验证。

普通画布可以运行单个 VidFast 原生节点，也可以把选中或相连的一组节点冻结为 Codex 待办。

## 6. 智能画布

智能画布参考原 `smart-canvas.html` 与 `smart-canvas.js` 的中央 composer 工作方式，保留：

- 中央提示词与动态参数；
- 素材输入预览；
- 素材、提示词、分组、循环和结果节点；
- 框选、分组、复制粘贴、自动整理、小地图和快捷键；
- 工作流导入导出；
- 资产库；
- 生成日志与结果历史。

执行模式为：

- Codex LLM；
- Codex 生图；
- VidFast LLM；
- VidFast 视频；
- 本地 ComfyUI。

“交给 Codex”冻结当前图与 composer 输入，生成一个完整工作流待办。Codex 按依赖顺序执行。循环必须有服务端验证的有限上限；视频付费步骤必须在 Codex 对话中展示 VidFast 返回的费用与参数摘要，并等待用户明确确认。

“使用 VidFast LLM”冻结 composer 的创作要求、所选素材、模型和参数，直接请求用户配置的 OpenAI 兼容聊天平台，并以新的 `run_id` 追加文本结果节点。该路径不经过 Codex，也不共享 Codex 登录态或任务信息。

## 7. Codex 绑定

VidFast 不读取 Codex 内部任务标识，因此绑定是显式上下文绑定：

1. 画布生成包含稳定 `canvas_id` 的启动提示。
2. 用户使用该提示创建一个长期 Codex 任务。
3. Codex 调用 `open_canvas(canvas_id)` 读取画布上下文和协作规则。
4. 后续工具调用始终显式携带 `canvas_id`。
5. Codex 任务依靠自身对话历史保持画布上下文。

VidFast 可以显示“已生成绑定提示”或“最近有 Codex 交接”，但不能声称知道或控制具体 Codex 任务。

## 8. MCP 能力

MCP 是命令与控制层，不承载大文件。

### 8.1 读取

- `list_projects`
- `get_project`
- `list_canvases`
- `open_canvas`
- `list_assets`
- `list_pending_requests`
- `get_request`
- `list_jobs`
- `get_job`

### 8.2 画布修改

- `create_project`
- `create_canvas`
- `rename_canvas`
- `add_nodes`
- `update_nodes`
- `move_nodes`
- `connect_nodes`
- `delete_nodes`

画布修改使用结构化补丁、`base_revision` 和幂等键。MCP 不接受整份画布 JSON 覆盖。

### 8.3 Codex 待办

- `create_codex_request`
- `claim_codex_request`
- `fail_codex_request`
- `publish_delivery`
- `cancel_codex_request`

`publish_delivery` 是交付验收、素材入库和结果挂接的唯一正常入口。启动恢复和“重新验收”操作复用同一内部服务，不再暴露第二套导入语义。

### 8.4 原生执行

- `prepare_video_run`
- `submit_video_run`
- `prepare_comfyui_run`
- `submit_comfyui_run`
- `refresh_job`

`prepare_video_run` 返回服务端规范化摘要和短期单次确认令牌。`submit_video_run` 必须携带相同快照和令牌。ComfyUI 先返回工作流与参数摘要，再运行。

Codex 可以直接修改画布图；只有产生费用或调用外部生成服务时需要确认。

## 9. 本地任务邮箱

任务邮箱位于现有受管画布目录：

```text
output/vidfast_webui/canvas/codex/<canvas-id>/
├── context.md
├── requests/
│   └── <run-id>.json
├── deliveries/
│   └── <run-id>/
│       ├── manifest.json
│       ├── result.md
│       ├── files/
│       └── READY
├── processed/
└── quarantine/
```

VidFast 写 `context.md` 与 `requests/`。Codex 只能向对应交付目录写文本和媒体。Codex 先写临时目录，全部完成后原子发布 `READY`，再调用 `publish_delivery`。如果 MCP 调用中断，VidFast 在刷新或重启时扫描 `READY` 恢复。

任务状态流：

```text
pending → claimed → delivered → validating → imported → attached
                    ↘ failed / cancelled / quarantined
```

交付 manifest 至少包含：

- schema 版本；
- `canvas_id`、`node_id`、`run_id`；
- 输出种类；
- 相对文本文件路径；
- 相对媒体文件路径与声明 MIME；
- Codex 提供的简短结果说明；
- 创建时间。

`run_id` 是交付与结果节点的幂等键。

## 10. 文件与数据安全

安全检查只覆盖会影响正常功能和用户文件完整性的边界，不以假想网络风险扩大本轮范围。

VidFast 验收交付时必须检查：

- 所有路径位于对应 delivery 目录内；
- 拒绝绝对路径、`..`、符号链接和非普通文件；
- 文件扩展名、声明 MIME 与真实 MIME 一致；
- 文件字节数不超过配置限制；
- `canvas_id`、`node_id`、`run_id` 匹配已有待办；
- 文本是有效 UTF-8 且长度在限制内；
- 目标项目和画布仍存在。

VidFast 验收后把媒体复制进正式受管素材目录，再更新索引和画布。Codex 不直接写画布主文件、素材索引或任务数据库。

## 11. 素材库

项目素材库取代当前只显示最近三次上传的临时区域，支持：

- 图片、视频和音频的网格/列表浏览；
- 搜索、类型过滤和基本元数据；
- 从素材库拖入两种画布；
- 重命名、移动到项目、回收、恢复和永久删除；
- 引用检查；
- Codex 交付自动入库；
- 画布和带资源工作流导入产生的素材入库；
- 缺失素材检测。

素材只保存受管 ID，不把用户原始绝对路径写入画布或 MCP 返回。

## 12. ComfyUI

本轮接入本地 ComfyUI，不迁移原 `画布/` 的第三方 RunningHub 实现。

需要支持：

- 配置一个或多个本地 ComfyUI 地址；
- 导入 ComfyUI API 格式工作流 JSON，并可从节点检查器编辑识别出的参数；
- 识别可填写参数和媒体输入；
- 上传受管素材；
- 提交工作流、轮询历史、下载输出；
- 将输出入库并追加结果节点；
- 离线、工作流无效和输出缺失时保留可重试错误。

ComfyUI 与视频任务使用统一公开任务状态，但保留 provider 类型和工作流名称。

工作流的轻量交换使用版本化 JSON；需要携带素材时使用 ZIP。ZIP 内包含 `workflow.json`、`assets.json` 和清单声明的受管素材。导入时素材生成新的受管 ID，工作流节点同步重映射。

## 13. 错误恢复

- Codex 未运行：待办长期保持 `waiting_codex`，不是错误。
- Codex 写入半成品：没有 `READY` 时不读取。
- Codex 中断：已认领待办可以在超时或用户操作后重新认领。
- 重复交付：按 `run_id` 返回现有导入结果。
- 节点被删除：交付仍入项目素材库并进入“未挂接结果”。
- 任务已取消：迟到交付进入隔离区，不自动挂接。
- VidFast 重启：恢复待办、交付、未挂接结果和原有视频/ComfyUI 任务。
- revision 冲突：拒绝旧补丁并返回最新画布，不覆盖。
- 素材缺失：执行前明确列出；视频任务不提交。

## 14. 前端组件边界

- `ProjectHome`：项目导航、画布卡片和空状态。
- `CanvasLauncher`：选择普通或智能画布。
- `ClassicCanvas`：普通节点工作流。
- `SmartCanvas`：composer 与智能节点工作区。
- `NodePalette` / `CreateMenu`：统一节点定义。
- `AssetLibrary`：项目素材浏览与拖放。
- `NodeInspector`：节点数据、模型、工作流和状态。
- `WorkflowTransfer`：JSON/ZIP 导入导出。
- `CodexHandoff`：绑定提示、待办和交付状态。
- `TaskDrawer`：视频、ComfyUI 和 Codex 待办的统一状态视图。
- `RecoveryInbox`：未挂接结果与隔离交付。

各组件只通过 typed API 和状态层修改数据，不直接拼装存储文件。

## 15. 测试与验收

### 15.1 自动化

- Python 单元测试：schema 2 迁移、画布类型、结构化补丁、邮箱状态机、路径检查、真实 MIME、认领、取消、隔离、幂等导入和未挂接结果。
- React 单元测试：创建项目后进入空主页、画布类型选择、项目/画布操作、节点创建与多选、素材库、Codex 待办和状态显示。
- MCP 契约测试：列举工具、读取画布、修改图、revision 冲突、认领待办、发布文本/图片交付、重复发布。
- ComfyUI 契约测试：使用假 ComfyUI 验证工作流上传、参数、轮询、输出下载与失败重试。
- 浏览器 E2E：覆盖真实本地 HTTP 服务、真实磁盘文件和构建后的前端，但所有远端生成服务使用本地假服务。

### 15.2 功能验收场景

1. 新建项目后立即进入新项目空主页，页面显示两种画布入口。
2. 在同一项目创建普通和智能画布，刷新后仍存在且类型正确。
3. 普通画布完成节点创建、拖放、连线、多选、复制粘贴、撤销恢复、自动整理和工作流导入导出。
4. 智能画布冻结 composer、素材、提示词、分组和循环为 Codex 待办。
5. 使用真实本地目录模拟 Codex 写入 `result.md` 与图片，VidFast 读取并追加结果节点。
6. 重复发布同一交付只产生一个结果。
7. 删除源节点后发布结果，结果进入未挂接区且文件不丢失。
8. 视频节点必须经过真实服务端预检与确认 UI，假供应商收到且只收到一次提交。
9. 本地假 ComfyUI 收到正确工作流和素材，输出进入素材库与结果节点。
10. 停止并重启 VidFast，待办、结果、任务和当前项目仍恢复。

### 15.3 验收结果含义

- 项目创建后自动进入空主页：项目导航闭环已实现，原“创建后无后续”缺陷已修复。
- 两种画布可创建、打开并恢复：双画布 schema、路由和持久化已实现。
- 浏览器交互重载后不丢失：编辑状态、自动保存和 revision 协议正常。
- Codex 文件交付形成结果节点：无反代的 LLM/生图协作链路已实现。
- 同一 `run_id` 不重复：交付和结果补建具备幂等性。
- ComfyUI 假服务端到端完成：本地 ComfyUI 协议适配和结果入库已实现。
- 假 ComfyUI 记录到上传内容、参数替换后的 `/prompt` 请求，且浏览器显示 `/view` 返回的图片：网页运行入口与完整协议链路已实现，而不只是适配器单测。
- 长驻网页能读取 MCP 进程新写入的任务与素材：本地文件协作模型的跨进程可见性已实现。
- 付费视频只提交一次：预检、确认令牌和任务持久化未回归。
- 重启后恢复：磁盘状态是可靠事实源，功能不依赖浏览器内存。

只有自动化通过还不算完成。必须在构建后的实际页面中执行上述场景，检查页面内容、磁盘交付文件、素材记录、画布 JSON 和任务 JSON 是否互相一致。

## 16. 实施与自检循环

每个功能批次遵循：

1. 从本设计拆出可观察的验收结果；
2. 先写失败测试或可重复验收脚本；
3. 实现最小完整功能；
4. 运行单元、契约和浏览器测试；
5. 启动真实 VidFast 页面，使用真实本地文件完成验收；
6. 对照页面、磁盘和 API 三方内容；
7. 发现功能缺口时先修正文档中的错误假设或遗漏，再修代码；
8. 重新执行同一验收以及全量回归；
9. 重复直到无法再发现明显功能问题；
10. 暂停并交给用户实际验收。

本轮优先保证用户可见的功能闭环。与功能无关、只存在于假想部署环境的网络风险不扩大处理范围。
