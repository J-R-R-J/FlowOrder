# 流序 FlowOrder

> Visual, local-first agent workflow builder for Windows — 本地优先的可视化 Agent 工作流工具。

[![Release](https://img.shields.io/github/v/release/J-R-R-J/FlowOrder?include_prereleases&label=release)](https://github.com/J-R-R-J/FlowOrder/releases)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2B-0078D6)](https://github.com/J-R-R-J/FlowOrder)
[![Python](https://img.shields.io/badge/python-3.13-3776AB)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/tests-665%20passing-11ff99)](https://github.com/J-R-R-J/FlowOrder)
[![Plugins](https://img.shields.io/badge/plugins-Python%20%2B%20HTML-8A2BE2)](PLUGIN.md)

**English** | [简体中文](README.zh-CN.md)

## What it is

FlowOrder is a desktop workflow editor for chaining AI models, local files, HTTP APIs, code and automation nodes. Workflows run on a local FastAPI backend; the UI is a vanilla ES-module front end in a pywebview window. Plugins are Python nodes with their own UI, assets and dependencies, executed in a sandboxed worker process.

## Install

1. Download `FlowOrder-Setup-*.exe` from [Releases](https://github.com/J-R-R-J/FlowOrder/releases).
2. Run the installer; choose a program directory and a data directory (HKCU by default, HKLM optional with admin).
3. Launch **FlowOrder** from the Start menu.

Run from source (Python 3.13):

```bash
python -m pip install -r requirements.txt
python main.py
```

## Use

- Drag nodes from the left library onto the canvas, connect ports, press **Run**.
- Templates: open a built-in or saved workflow from **Templates**.
- Models & keys: **Settings → Models & Keys** (Windows DPAPI encrypted, masked in API).
- Tools & approval: **Approvals** — permission matrix (read-only / scoped / full) × approval mode (human / auto-AI), one-shot escalations, audited bypass mode.
- Plugins: drop a folder into the data directory `nodes/`, or declare packages in `nodes/packages.json`. See [PLUGIN.md](PLUGIN.md).
- Maintenance: run `FlowOrder.exe --safe-mode` for port changes, plugin disable, cache cleanup and update checks.

## v0.7.0 highlights

- Approval permission matrix + bypass mode with AST/allowlist fallback and 60s command cap.
- Plugin lifecycle: `packages.json` enable list, quarantine, mandatory worker isolation.
- Plugin UI: sandboxed tab iframe and Shadow-DOM settings, including the `setting/setting.html|css|js` convention.
- New nodes: `doc_output` (Markdown → PDF/DOCX), `plot_chart` (AST-restricted matplotlib), `.enbx` support in `document_loader`.
- Study workflow template: multi-image + multi-file → Markdown/DOCX/PDF.
- Window focus via `SetForegroundWindow` only (no input injection), global emergency-stop hotkey.
- Independent safe mode with backup-before-clean and SHA256-verified updates.
- 665 automated tests passing.

## Docs

- [Plugin development](PLUGIN.md)
- [Safety mode](docs/safe-mode.md)
- [Installer](docs/installer.md)
- [DevSidecar port notes](docs/devsidecar-port.md)

## Repository layout

```
main.py            entry point (--worker / --safe-mode)
backend/           FastAPI app, executor, sandbox, tools, security
builtin_nodes/     built-in node plugins (Python)
frontend/          ES-module UI, safe-mode page
templates/         built-in workflow templates
tests/             unittest suite
installer/         Inno Setup script + asInvoker manifest
```
