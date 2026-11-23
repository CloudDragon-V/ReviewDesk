# ReviewDesk 中文代码审查与阅读工作台

ReviewDesk 是面向 Windows 的 Python 代码工作台。打开一个项目后，可以直接编辑源码，沿着函数调用关系阅读代码，或从审查意见跳到对应的代码行。

**0.5.12 新增编辑器 AI 对话。** 在右侧点击「AI 对话」，选好模型并提问。每次发送都会附上当前文件名和此刻编辑框里的代码，包括尚未保存的修改。想看问题列表时可切回「审查与建议」，需要更多编辑空间时可收起右栏。

## 功能

- **导入与编辑**　一次最多导入 1500 个 Python 文件，也可从粘贴的代码或 Git 变更开始。在编辑标签末尾点「＋」新建或批量添加文件。文件树支持删除，本机目录中的文件移入 Windows 回收站，旧版本可继续查看。
- **代码审查**　本地检查结合 Python AST 和 Ruff。使用 DeepSeek 或 GPT 时，可选择健壮性、功能性、效率性三个审查方向，预览发送范围和预计费用，再生成报告。报告支持人工标记和 Markdown、JSON 导出。
- **代码对话**　可针对函数的输入、边界条件和测试方法连续追问。对话模型可独立选择，切回同一文件和模型时可在本次工作台会话内继续。打开空白编辑页也能提问。
- **阅读与检索**　查看模块、函数调用和变量变化，通过关键词、标识符与调用关系查找代码片段，并生成带源码引用的中文说明书。
- **版本与日记**　代码快照、审查报告和核查记录保存在本机 SQLite 中。通过版本对比查看改动，在审查日记回顾文件增删、审查和业务验证。

## 从源码运行

建议使用 Windows 10/11 x64 和 Python 3.14。首次运行时，在项目根目录打开 PowerShell 并执行以下命令。

```powershell
py -3.14 -m venv "其它/.venv"
& "其它/.venv/Scripts/python.exe" -m pip install -r "其它/requirements.txt"
& "其它/.venv/Scripts/python.exe" "前端功能/workbench.py"
```

工作台会在本机浏览器中打开。以后也可以双击 `前端功能/启动软件.cmd`。本地分析可离线使用。要使用模型审查或对话，请在「模型与设置」中配置自己的 DeepSeek 或 OpenAI API 密钥，可选择保存到 Windows 凭据管理器。

仓库包含构建好的前端资源。修改 Vue 界面后，使用 Node.js 20.19+（20.x）或 22.12+，在项目根目录运行以下命令重新构建。开发服务器的启动方式见[前端开发说明](前端功能/web/README.md)。

```powershell
Push-Location "前端功能/web"
npm ci
npm run build
Pop-Location
```

## 目录

| 目录 | 用途 |
|---|---|
| 前端功能 | Vue 编辑器、工作台启动入口和经典 Qt 界面 |
| 后端功能 | 分析器、知识库、检索、模型接口与 FastAPI 本机服务 |
| 其它 | 测试、评估样本、构建脚本、许可证和技术文档 |

日常操作见[项目说明](其它/README.md)，模块职责和数据流见[架构说明](其它/需求规则目录/已实现架构与运行说明.md)。

## 离线测试

在项目根目录安装测试依赖并运行 Python 测试。模型调用使用本地测试数据。

```powershell
& "其它/.venv/Scripts/python.exe" -m pip install -r "其它/requirements-dev.txt"
$env:PYTHONPATH = "$PWD/后端功能;$PWD/前端功能"
& "其它/.venv/Scripts/python.exe" -m unittest discover -s "其它/tests" -v
```

前端测试在 `前端功能/web` 目录执行 `npm ci` 后，通过 `npm test` 运行。 可选的浏览器验收脚本使用 Playwright 和 Microsoft Edge。如已在其他目录安装 Playwright，可设置 `PLAYWRIGHT_PATH` 指向该模块。

## 许可证

项目许可证见 [LICENSE](其它/LICENSE)。工作台和经典桌面程序的依赖许可分别见[工作台第三方声明](其它/WORKBENCH_THIRD_PARTY_NOTICES.md)和[第三方声明](其它/THIRD_PARTY_NOTICES.md)。
