# 流序 FlowOrder

> 本地优先的 Windows 可视化 Agent 工作流工具。

[![Release](https://img.shields.io/github/v/release/J-R-R-J/FlowOrder?include_prereleases&label=release)](https://github.com/J-R-R-J/FlowOrder/releases)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2B-0078D6)](https://github.com/J-R-R-J/FlowOrder)
[![Python](https://img.shields.io/badge/python-3.13-3776AB)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-665%20passing-11ff99)](https://github.com/J-R-R-J/FlowOrder)
[![License: MPL 2.0](https://img.shields.io/badge/license-MPL%202.0-blue)](LICENSE)
[![Plugins](https://img.shields.io/badge/plugins-Python%20%2B%20HTML-8A2BE2)](https://github.com/J-R-R-J/FlowOrder)

[English](README.md) | **简体中文**

## 简介

流序是一个桌面工作流编辑器：把模型、文件、HTTP、代码与自动化节点连成流程。后端是本地 FastAPI，前端是原生 ES Module，pywebview 承载窗口。插件是 Python 节点，可自带 UI、资源与依赖，运行时强制进入隔离 Worker。

## 安装

1. 从 [Releases](https://github.com/J-R-R-J/FlowOrder/releases) 下载 `FlowOrder-Setup-*.exe`。
2. 运行安装器，选择程序目录与数据目录（默认 HKCU；管理员模式可选 HKLM）。
3. 从开始菜单启动 **流序**。

源码运行（Python 3.13）：

```bash
python -m pip install -r requirements.txt
python main.py
```

## 用法

- 从左侧节点库拖节点到画布，连线后点「运行」。
- 模板：在「模板」页打开内置或已保存流程。
- 模型与密钥：「设置 → 模型与密钥」（Windows DPAPI 加密，接口只返回掩码）。
- 审批：「审批」页的权限矩阵（只读 / 指定目录 / 完全 × 人工 / 自动 AI）、一次性越权、可审计的豁免模式。
- 插件：把目录放进数据目录 `nodes/`，或在 `nodes/packages.json` 声明导入目录；
- 维护：运行 `FlowOrder.exe --safe-mode` 改端口、临时禁用插件、清缓存、检查更新。

## v0.7.0 新增

- 审批权限矩阵与豁免模式（AST/白名单兜底、命令 60 秒上限）。
- 插件生命周期：packages.json 启用名单、坏插件隔离、强制 Worker 隔离。
- 插件 UI：sandbox 标签页 + Shadow DOM 设置项，支持 `setting/setting.html|css|js` 约定。
- 新节点：`doc_output`（Markdown → PDF/DOCX）、`plot_chart`（AST 受限 matplotlib）、`document_loader` 支持 `.enbx`。
- 学习工作流模板：多图多文件 → Markdown/DOCX/PDF。
- 窗口聚焦只调用 `SetForegroundWindow`（不注入键鼠），全局急停热键。
- 独立安全模式：先备份再清理、SHA256 校验更新。
- 665 个自动化测试通过。

## 文档

- [安全模式](docs/safe-mode.md)

## 许可证

Mozilla Public License 2.0，见 [LICENSE](LICENSE)。
