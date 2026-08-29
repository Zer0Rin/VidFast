# VidFast Provider Extension Skill Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a repository-local Codex Skill and concise user guide that let users adapt their downloaded VidFast source tree to another documented API provider without adding a runtime plugin system or weakening existing safety guarantees.

**Architecture:** The executable guidance lives in `skills/provider-extension/SKILL.md`; a short human-facing workflow lives in `docs/provider-extension.md`; README links to both and states that changing Base URL alone does not adapt a different protocol. A focused static-contract test locks the critical documentation, safety, paid-task recovery, and verification requirements without changing runtime code.

**Tech Stack:** Markdown, Codex `SKILL.md` frontmatter, Python 3 standard-library `unittest`, existing VidFast offline test suite.

## Global Constraints

- Do not implement runtime plugin discovery or dynamic loading.
- Do not change VidFast generation, adapter, task persistence, media, or WebUI runtime behavior in this plan.
- Do not claim the current code already implements FireArk or MiniMax official direct APIs; that is a separate implementation project.
- Do not claim that an arbitrary API becomes compatible by changing API Key and Base URL.
- Require the target provider's official documentation; undocumented fields, limits, prices, and states must not be guessed.
- Require direct edits to the user's downloaded source tree, not a plugin directory consumed at runtime.
- Preserve early paid-task ID persistence, restart-only polling/download recovery, credential secrecy, provider-response sanitization, temporary-media cleanup, loopback-only WebUI binding, and explicit authorization for live paid tests.
- Do not touch the untracked `画布/` directory.

---

## File Structure

- Create `skills/provider-extension/SKILL.md`: agent-executable provider integration workflow and non-negotiable safety gates.
- Create `docs/provider-extension.md`: short user-facing preparation and invocation guide.
- Create `test_provider_extension_docs.py`: static contract for the Skill, guide, and README scope wording.
- Modify `README.md`: clarify Base URL compatibility and link the local extension workflow.

### Task 1: Provider Extension Skill Contract

**Files:**
- Create: `test_provider_extension_docs.py`
- Create: `skills/provider-extension/SKILL.md`

**Interfaces:**
- Consumes: the existing repository layout and the safety behavior documented in `README.md`.
- Produces: a repository-local Skill at `skills/provider-extension/SKILL.md` with frontmatter name `vidfast-provider-extension`; Task 2 links users to this exact path.

- [ ] **Step 1: Write the failing Skill contract test**

Create `test_provider_extension_docs.py` with this initial content:

```python
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SKILL_PATH = ROOT / "skills" / "provider-extension" / "SKILL.md"
GUIDE_PATH = ROOT / "docs" / "provider-extension.md"
README_PATH = ROOT / "README.md"


class ProviderExtensionDocumentationTests(unittest.TestCase):
    def setUp(self):
        self.skill = SKILL_PATH.read_text(encoding="utf-8")

    def test_skill_has_discoverable_frontmatter_and_direct_edit_scope(self):
        self.assertTrue(self.skill.startswith("---\n"))
        self.assertIn("name: vidfast-provider-extension", self.skill)
        self.assertIn("description:", self.skill)
        self.assertIn("直接修改", self.skill)
        self.assertIn("不建设运行时插件系统", self.skill)

    def test_skill_requires_official_provider_documentation(self):
        for token in (
                "官方 API 文档", "认证方式", "素材输入", "任务创建",
                "任务查询", "任务 ID", "状态", "结果字段", "不得猜测"):
            with self.subTest(token=token):
                self.assertIn(token, self.skill)

    def test_skill_preserves_security_and_paid_task_recovery(self):
        for token in (
                "API Key", "尽早持久化", "不得重新提交", "原始响应",
                "签名 URL", "临时文件", "本机回环地址", "明确授权"):
            with self.subTest(token=token):
                self.assertIn(token, self.skill)

    def test_skill_requires_offline_protocol_and_regression_tests(self):
        for token in (
                "离线测试", "请求字段", "素材角色", "状态归一化",
                "重启恢复", "完整测试", "py_compile", "node --check"):
            with self.subTest(token=token):
                self.assertIn(token, self.skill)


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run the focused test and verify it fails because the Skill is absent**

Run:

```bash
python3 -m unittest -v test_provider_extension_docs.py
```

Expected: `ERROR` from `setUp()` with `FileNotFoundError` for `skills/provider-extension/SKILL.md`.

- [ ] **Step 3: Create the minimal complete Provider extension Skill**

Create `skills/provider-extension/SKILL.md` with this content:

```markdown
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
```

- [ ] **Step 4: Run the focused Skill tests and verify they pass**

Run:

```bash
python3 -m unittest -v test_provider_extension_docs.py
```

Expected: `Ran 4 tests` and `OK`.

- [ ] **Step 5: Commit the Skill and its contract**

```bash
git add skills/provider-extension/SKILL.md test_provider_extension_docs.py
git commit -m "docs: add provider extension skill"
```

### Task 2: User Guide and README Scope

**Files:**
- Modify: `test_provider_extension_docs.py`
- Create: `docs/provider-extension.md`
- Modify: `README.md:1-32`
- Modify: `README.md:280-347`

**Interfaces:**
- Consumes: `skills/provider-extension/SKILL.md` from Task 1.
- Produces: a user workflow at `docs/provider-extension.md` and README links that use the exact Skill path `skills/provider-extension/SKILL.md`.

- [ ] **Step 1: Add failing guide and README scope tests**

Add these methods to `ProviderExtensionDocumentationTests` in `test_provider_extension_docs.py`:

```python
    def test_user_guide_explains_inputs_flow_and_responsibility(self):
        guide = GUIDE_PATH.read_text(encoding="utf-8")
        for token in (
                "官方 API 文档", "skills/provider-extension/SKILL.md",
                "直接修改源码", "离线测试", "真实联调", "本地定制",
                "不属于 VidFast 官方支持"):
            with self.subTest(token=token):
                self.assertIn(token, guide)

    def test_readme_does_not_equate_base_url_with_protocol_compatibility(self):
        readme = README_PATH.read_text(encoding="utf-8")
        self.assertNotIn("也可以替换为兼容服务地址", readme)
        self.assertIn("更换 Base URL 不会自动适配另一种 API 协议", readme)
        self.assertIn("docs/provider-extension.md", readme)
        self.assertIn("skills/provider-extension/SKILL.md", readme)
        self.assertIn("用户本地定制", readme)
```

- [ ] **Step 2: Run the focused tests and verify the new assertions fail**

Run:

```bash
python3 -m unittest -v test_provider_extension_docs.py
```

Expected: the four Skill tests pass; the guide test errors with `FileNotFoundError`; the README test fails because the old compatibility sentence remains.

- [ ] **Step 3: Create the concise user guide**

Create `docs/provider-extension.md` with this content:

```markdown
# 接入其他 API 来源

VidFast 的 Base URL 可配置，但更换 URL 不会自动适配另一家服务商的认证、素材上传、任务创建、查询和结果协议。

如果你从 GitHub 下载了 VidFast 源码，可以让自己的 Codex 根据目标服务商的官方 API 文档直接修改源码。这个过程属于你的本地定制，不属于 VidFast 官方支持范围。

## 准备材料

请向 Codex 提供服务商的官方 API 文档，至少包含：

- 认证和 Base URL；
- 模型 ID 与参数；
- 图片、视频和音频的上传或 URL 输入方式；
- 创建任务与查询任务接口；
- 状态、结果和错误字段；
- 素材、时长、分辨率、并发和费用限制。

如果文档不完整，Codex 应指出缺口，而不是猜测协议。

## 交给 Codex

在 VidFast 仓库中告诉 Codex：

```text
请完整阅读 skills/provider-extension/SKILL.md。
根据我提供的服务商官方 API 文档，直接修改当前 VidFast 源码完成接入。
先整理协议映射和文档缺口，得到确认后再修改；不要执行真实付费测试。
```

然后附上官方文档文件或链接。

## 完成标准

Codex 应为新来源补充离线测试，并运行完整测试、Python 编译检查和前端 JavaScript 语法检查。离线测试必须拦截真实网络请求。

如果你需要真实联调，让 Codex 先列出模型、请求次数、预计费用和成功判据。只有你明确同意并提供自己的凭据后，才能执行真实联调。

接入完成后请保留修改记录。服务商后续改变 API 时，应重新提供最新官方文档，让 Codex 更新这份本地定制。
```

- [ ] **Step 4: Correct the README connection wording**

In the `### 连接配置` numbered list, replace:

```markdown
1. 填写 API Base URL。默认是 `https://cephalon.cloud/user-center/v1/model/video`，也可以替换为兼容服务地址。
```

with:

```markdown
1. 填写 API Base URL。默认是 `https://cephalon.cloud/user-center/v1/model/video`；只有实现相同 VidFast 服务协议的地址才能直接替换。
```

Immediately after that numbered list, add:

```markdown
更换 Base URL 不会自动适配另一种 API 协议。不同服务商可能采用不同的认证、素材上传、任务创建、查询和结果结构；接入其他来源需要修改源码，参见[接入其他 API 来源](docs/provider-extension.md)。
```

- [ ] **Step 5: Add the source-extension entry to the registry section**

After the final paragraph of `### 模型注册表与扩展`, add:

```markdown
### 用户本地定制 Provider

如果目标服务商没有使用现有协议，请不要只替换 Key、Base URL 或复制注册表条目。将服务商的官方 API 文档交给你自己的 Codex，并要求它先完整阅读 [`skills/provider-extension/SKILL.md`](skills/provider-extension/SKILL.md)。完整准备流程和责任边界见[接入其他 API 来源](docs/provider-extension.md)。

这类改动会直接修改你下载的 VidFast 源码，属于用户本地定制，不代表 VidFast 官方支持该服务商。Skill 会要求 Codex 保留凭据保护、付费任务恢复、响应脱敏、临时素材清理和完整离线测试。
```

- [ ] **Step 6: Run the focused documentation tests and verify they pass**

Run:

```bash
python3 -m unittest -v test_provider_extension_docs.py
```

Expected: `Ran 6 tests` and `OK`.

- [ ] **Step 7: Run the existing README/static contract tests**

Run:

```bash
python3 -m unittest -v test_vidfast_webui.StaticContractTests
```

Expected: all `StaticContractTests` pass, including `test_readme_documents_registry_media_probe_and_proxy_workflows`.

- [ ] **Step 8: Commit the guide and scope clarification**

```bash
git add README.md docs/provider-extension.md test_provider_extension_docs.py
git commit -m "docs: explain custom provider integration"
```

### Task 3: Full Verification and Scope Audit

**Files:**
- Verify: `skills/provider-extension/SKILL.md`
- Verify: `docs/provider-extension.md`
- Verify: `README.md`
- Verify: `test_provider_extension_docs.py`

**Interfaces:**
- Consumes: all deliverables from Tasks 1 and 2.
- Produces: verified documentation with no runtime-code or unrelated-worktree changes.

- [ ] **Step 1: Run the complete offline test suite**

Run:

```bash
python3 -m unittest discover -v
```

Expected: all existing 336 tests plus the 6 new documentation tests pass; total expected count is 342 and the final line is `OK`.

- [ ] **Step 2: Run Python compilation checks**

Run:

```bash
python3 -m py_compile vidfast_registry.py vidfast_adapters.py vidfast_media.py vidfast_capabilities.py vidfast_probe.py vidfast_video.py vidfast_webui.py vidfast_settings.py vidfast_task_store.py vidfast_safety.py test_provider_extension_docs.py
```

Expected: exit code `0` with no output.

- [ ] **Step 3: Run the frontend JavaScript syntax check**

Run:

```bash
node --check webui/app.js
```

Expected: exit code `0` with no output.

- [ ] **Step 4: Audit scope and repository state**

Run:

```bash
git diff --check
git status --short
git diff HEAD~2 -- README.md docs/provider-extension.md skills/provider-extension/SKILL.md test_provider_extension_docs.py
```

Expected:

- `git diff --check` emits no errors.
- `git status --short` shows no tracked modifications after the two task commits; the pre-existing untracked `画布/` directory may remain.
- The two-commit diff contains documentation and documentation-contract tests only; no runtime Python or WebUI files are changed.

- [ ] **Step 5: Report the verified boundary**

The completion report must state:

```text
Added the repository-local Provider extension Skill and user guide.
Clarified that changing Base URL alone does not adapt another API protocol.
No runtime Provider, FireArk, MiniMax official direct API, or plugin-system code was added.
All offline tests and syntax checks passed; no live paid request was sent.
```

