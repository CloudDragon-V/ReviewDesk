# ReviewDesk 0.6 Vue 编辑、运行与审查工作台

这个目录只负责界面。代码分析、SQLite 数据库、检索、说明书和 DeepSeek / OpenAI 请求位于 `../../后端功能/reviewdesk/`。浏览器通过本机接口提交模型请求和用户填写的密钥，已保存的密钥不会从后台回传。

## 运行与构建

已构建的 `dist/` 由 `../workbench.py` 提供本地 HTTP 服务，安装包运行时不需要 Node.js，也不依赖在线 CDN。不要直接双击 `dist/index.html`，因为工作台需要访问本地 API。

开发时需要 Node.js 20.19+ 或 22.12+：

```powershell
cd "前端功能\web"
npm ci
npm run build
npm test
```

`npm run dev` 使用 Vite；默认把 `/api` 转发到 `http://127.0.0.1:8765`，因此先用 `workbench.py --port 8765 --no-browser` 启动后台。正式运行建议直接使用 Python 入口或安装后的桌面快捷方式。

## 修改入口

- `src/revision-workflow.js` 负责版本选择、并行读取、函数与变量检索及分页。文件树渲染范围由 `src/explorer-utils.js` 中的 `fileWindow` 计算。浏览器基准与复测步骤见[运行流畅度](../../其它/需求规则目录/0.6.9运行流畅度.md)。

- `src/App.vue`：项目导入、任务轮询、视图切换、API 设置、版本对比和模型请求预览。
- `src/components/GenerationPanel.vue`：需求块扫描、模型与费用预览、补丁检查及应用。
- `src/components/RunPanel.vue`：草稿编译、解释器与参数、运行输出轮询、超时和停止。
- `src/components/WorkspaceExplorer.vue`：左侧文件目录树、文件搜索与问题导航，联动中央源码和审查解释。
- `src/components/CodeChatPanel.vue` 管理编辑文件的对话、停止和重新生成。流式响应由 `src/chat-stream.js` 读取，`src/components/ChatMarkdown.vue` 渲染回复和代码块。
- `src/components/WorkbenchIcon.vue`：导航与工具栏的 SVG 线条图标，无外部图标依赖。
- `src/components/ReviewPanel.vue`：本地/AI 审查入口、严重度/文件/状态筛选、人工标记、源码定位及 Markdown/JSON 导出。
- `src/components/ReviewJournal.vue` 展示当前项目的日期分组、可展开记录、虚拟员工步骤和原报告入口。
- `src/v3-utils.js`：目录过滤、显式根目录去除、严格源码解码和审查展示辅助逻辑。
- `src/components/CallGraph.vue`：按文件分组的可点击调用图；未知目标保留为文字记录。
- `src/components/SourceView.vue`：源码只读定位，使用 Vue 文本节点显示源码。
- `src/components/ManualViewer.vue`：详细说明书、阅读目录、分段显示、原版本源码定位、完整 Markdown 下载及导出重试。
- `src/components/FindingCard.vue`：本地问题的 `evidence` / `recommendation` 与源码定位。
- `src/components/JobHistory.vue`：近期任务、中断/失败状态与实际或未知用量。
- `src/utils.js`：Markdown 安全渲染、图布局、搜索和超长文档分页等可离线测试的逻辑。
- `src/style.css`：界面样式与宽度适配。
- `src/workbench-layout.css`：0.5.6 工作区配色、留白、中央代码区、底部任务面板与响应式布局。
- `src/explorer-utils.js`：文件目录树、展开和搜索；1500 文件分支展示。

0.5.6 使用按需展开的工作区：常用导航直接可见，其余收进“更多”；项目管理、审查工具和问题详情默认收起。一键收起保留筛选与备注草稿。Ctrl+Shift+Enter 切换专注代码，Esc 恢复；Ctrl+B/Ctrl+J 切换侧栏与任务。栏宽和导航/项目展开状态通过 `/api/settings/layout` 保存在本机数据库。

目前只导入 Python。后端通过语言适配器扩展，前端未来可从 `/api/bootstrap` 返回的语言列表增加选择器。

## 接口与验证

界面展示模块、调用关系、变量事件和分支条件。外部库与动态调用在调用列表中单独列出；处理记录集中展示实际的读取或分析问题。

AI 审查与 AI 讲解分别获取 `/api/review/preview` 和 `/api/manual/preview`，确认时带上一次性的 `preview_id`；后台验证版本、发送上下文、范围和费用参数，两个预览不可互换。本地检查和本地说明不调用收费接口。说明默认简要概览，详细内容支持按文件/函数生成；大报告自动分卷，可下载单卷或完整 ZIP。超过 5000 个非空白字符的自动文档由后台生成；界面显示实际状态和文件位置。单卷中的超长说明每次只渲染约 60000 字符，读者可以翻页或下载完整文档。

导入本机目录时保存来源身份，支持重新扫描；浏览器上传和粘贴仅保存快照，需通过“导入新版本”获取改动。任务历史可打开已完成结果；仅排队任务支持取消，已发送的模型请求不承诺撤回。

Markdown 关闭 HTML，禁止图片自动加载；源码不使用 HTML 注入。下载令牌仅附加到本机的指定文档下载路径。

`reviewdesk-source:` 是本地源码引用协议，不会访问网络。界面严格校验相对路径/正整数行号，并读取报告 `revision_id` 对应的源码；不能用当前项目同名文件替代旧快照。导出失败保留下载按钮；重试仅调用 `/api/manuals/{id}/export`，不重新生成说明或调用模型。顶部任务历史通过 `/api/jobs?limit=20` 读取。

`npm test` 覆盖安全渲染、调用图正确边界、源码保持、Unicode 长度、下载令牌路径和百万字文档分页。

`tests/browser-smoke.cjs` 是真实浏览器集成测试，需要独立测试后台与 Playwright。默认访问 `http://127.0.0.1:8876`，会创建示例和测试项目，不应指向用户正在使用的数据目录。通过 `REVIEWDESK_TEST_URL`、`PLAYWRIGHT_PATH`、`PLAYWRIGHT_CHANNEL` 配置环境，`REVIEWDESK_TEST_OUTPUT` 指定独立证据目录。测试不发送收费 AI 请求，也不写入或移除密钥；截图与结果默认写入 `../../其它/verification/`。隔离服务应禁止读取实际凭据和调用模型；无密钥时可用 `REVIEWDESK_TEST_KEY_FIXTURE=1` 明确模拟bootstrap的has_key，仅用于进入真实预览界面，不能作为已配置真实密钥的证据。

`tests/bugfix-smoke.cjs` 验证问题卡、说明书源码联动、旧版本以及导出失败/重试，`tests/task-history-smoke.cjs` 验证真实任务列表和明确的中断请求夹具；默认分别输出到 `../../其它/verification/20260929-bugfix-ui/`，不会覆盖早期盲评证据。

`tests/v3-browser-smoke.cjs` 验证文件夹上传、GBK 解码、跨文件调用、本地审查、状态持久化、Markdown/JSON 下载、范围说明及任务结果重开。AI 完成使用明确的 HTTP 夹具，真实预览由后端生成；不能将其当成真实付费模型验收。0.3 四组浏览器记录位于 `../../其它/verification/v03-ui/`，汇总见 `../../其它/verification/v03-browser-validation.json`。

0.5.7 GPT 审查接入：`src/utils.js` 的 `modelProvider`、`providerName` 管理服务商显示，`parseKeyFile` 解析导入的密钥文件。App 中的审查模型和 OpenAI 费用上限独立保存；说明书与搜索词扩展沿用 DeepSeek。详见 `../../其它/需求规则目录/0.5.7GPT审查.md`。

0.5.8 代码编辑：`src/components/CodeEditor.vue` 封装 CodeMirror，`src/code-editor.js` 管理 Python 补全、文档历史与会话缓存。App 管理各文件草稿、保存/格式化接口、空白代码入口及保存后审查；`ReviewPanel.vue` 顶部常驻服务商和具体模型选择。详见 `../../其它/需求规则目录/0.5.8代码编辑工作区.md`。
