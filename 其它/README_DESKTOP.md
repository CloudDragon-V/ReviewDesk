# ReviewDesk 原生桌面版源码

本包适用于 Windows 10 / 11 x64 和 CPython 3.14 x64。完整解压后，在含有“前端功能”“后端功能”“其它”的目录打开 PowerShell。

## 从源码启动

```powershell
py -3.14 -m venv "其它/.venv"
& "其它/.venv/Scripts/python.exe" -m pip install -r "其它/requirements-desktop.txt"
& "其它/.venv/Scripts/python.exe" -B "前端功能/desktop.py"
```

环境建好后也可双击 `前端功能/启动软件.cmd`。查看功能时，可在首页打开“离线示例”。需要与原项目库隔离时，给 `desktop.py` 增加 `--data-dir` 参数，指向单独的空目录。

## 开发与验证

在 PyCharm 中选择上面创建的解释器，把“前端功能”和“后端功能”标记为源码根。桌面端直接调用共享 Python 后端。包内的 `前端功能/web/src/assets/fishing` 保存原始资源，构建时自动生成适配桌面的图鉴，不需要 Node.js。

```powershell
$env:PYTHONPATH = "$PWD/后端功能;$PWD/前端功能;$PWD/其它/tests"
$env:QT_QPA_PLATFORM = "offscreen"
& "其它/.venv/Scripts/python.exe" -B -m unittest discover -s "其它/tests" -p "test_desktop*.py"
```

测试使用临时项目或离线数据。依赖本机已有发行目录的用例会在缺少相关文件时跳过。测试结束后，关闭该 PowerShell 窗口再正常启动软件。更多说明见[原生桌面工作台](其它/需求规则目录/原生桌面工作台.md)。

## 构建

使用完整的 CPython 3.14 x64 安装，包括标准库、venv、ensurepip 和许可证。运行 `其它/scripts/build_desktop.py` 生成独立的 PyInstaller 目录。脚本会检查版本和资源，并拒绝覆盖已有构建目录。发行时将输出的 ReviewDeskDesktop 目录完整复制到新的 `其它/运行文件/v0910`，并在主程序旁放入 `其它/LICENSE` 与 `其它/packaging/v0910/使用说明.txt`。使用 `其它/scripts/archive_desktop.py` 归档，安装器另需 Inno Setup 6。

要复核分析复用和报告恢复，请在上面的相同测试环境里运行 `& "其它/.venv/Scripts/python.exe" -B -m unittest test_snapshot_performance test_workflow_v5`。
