---
name: vidfast-provider-extension
description: Use when adapting a downloaded VidFast source tree to an API provider that is not already implemented, after the user supplies that provider's official API documentation.
---

# VidFast Provider 扩展

## 适用范围

使用本 Skill，根据目标服务商的官方 API 文档直接修改用户下载的 VidFast 源码。这里的 Provider 是具体 API 来源，不是模型名称。

本 Skill 不建设运行时插件系统，也不承诺通过更换 API Key 与 Base URL 兼容不同协议。只有请求、上传、查询和结果结构确实一致时，才可复用已有 adapter。

## 开始前门禁

开始修改前，必须获得目标服务商的官方 API 文档，至少覆盖：

- Provider 名称、Base URL 与认证方式；
- 平台模型 ID；
- 本地文件、URL、base64 或素材库等素材输入方式；
- 首帧、尾帧、参考图、参考视频和参考音频的字段与素材角色；
- 任务创建请求、任务 ID 字段和付费发生时点；
- 任务查询接口、状态集合和终止条件；
- 成功结果、视频地址、用量与错误字段；
- 文件格式、数量、尺寸、时长和字节限制；
- 价格提醒、并发限制、回调方式与签名 URL 有效期。

若文档没有说明关键事实，列出缺失项并暂停相应实现。不得猜测，不得用另一家平台或同名模型的行为替代目标 Provider 文档。

## 接入步骤

### 1. 检查当前实现

完整阅读这些文件中与目标协议有关的部分：

- `model_registry.json`
- `vidfast_registry.py`
- `vidfast_adapters.py`
- `vidfast_video.py`
- `vidfast_webui.py`
- `vidfast_media.py`
- `vidfast_safety.py`
- `vidfast_task_store.py`
- 对应的 `test_vidfast_*.py`

先记录当前工作区状态，保留用户已有修改，不触碰无关目录。

### 2. 整理协议映射

在写代码前向用户展示一份简短映射：

```text
Provider：
认证：
创建接口：
查询接口：
素材传输：
平台模型 ID：
任务 ID 路径：
状态映射：queued / running / succeeded / failed
视频地址路径：
已确认限制：
文档缺口：
```

只有用户提供的文档足以支持实现时才继续。

### 3. 决定复用或新增 adapter

- 请求字段、上传流程、查询流程和结果结构全部兼容时，可以复用现有 adapter。
- 仅模型名称相同、路径相似或都使用异步任务，不代表协议兼容。
- 存在实质差异时，在 `vidfast_adapters.py` 中新增独立 adapter，并在 `build_adapter()` 的注册表中显式注册。
- 在 `model_registry.json` 中声明真实参数、素材规则、状态和结果字段。
- 复用既有媒体预检、下载、安全过滤、任务存储和恢复逻辑，不复制这些模块。
- 只有目标来源确实需要新的连接字段时，才修改 WebUI 配置。

### 4. 保留安全与付费任务约束

任何改动都必须满足：

- API Key 不写入源码、普通配置文件、浏览器存储或任务历史。
- 平台创建付费任务后，任务 ID 必须通过既有回调尽早持久化。
- 程序重启后只恢复任务查询与下载，不得重新提交原付费请求。
- Provider 原始响应、认证头、签名输入地址和临时路径不得进入公开状态或持久化历史。
- Provider 错误、用量和结果 URL 必须经过既有安全过滤。
- 上传产生的临时文件必须清理；清理失败只能显示脱敏提示。
- WebUI 必须继续只监听本机回环地址，并保护有副作用的请求。
- 未经用户明确授权，不执行真实付费生成或破坏性远端操作。

不得为了让单次请求成功而放宽以上约束。

### 5. 先测试再实现

离线测试必须拦截全部外部 HTTP 请求，并至少覆盖：

- adapter 构造、认证头与请求字段；
- 本地文件和 URL 素材输入及素材角色；
- 任务 ID 提取和创建后的提前回调；
- queued、running、succeeded、failed 状态归一化；
- 视频地址、用量和脱敏错误提取；
- 畸形响应、超限素材和不支持组合；
- 凭据、签名 URL、Provider 原始响应和本地路径不被持久化；
- 重启恢复不会再次创建任务；
- 当前所有模型的回归测试继续通过。

先运行新增测试并确认失败，再写最小实现使其通过。

### 6. 完整验证

运行：

```bash
python3 -m unittest discover -v
python3 -m py_compile vidfast_registry.py vidfast_adapters.py vidfast_media.py vidfast_capabilities.py vidfast_probe.py vidfast_video.py vidfast_webui.py vidfast_settings.py vidfast_task_store.py vidfast_safety.py
node --check webui/app.js
```

完整测试通过后，汇报修改文件、支持范围、未实现能力和文档依据。

## 真实联调

离线测试通过不代表平台真实可用。准备一份最小联调说明，列出模型、请求次数、预计费用和成功判据。只有用户明确授权并自行提供凭据后才能执行；真实结果属于用户本地适配，不构成 VidFast 官方兼容声明。
