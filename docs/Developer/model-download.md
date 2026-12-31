---
title: 模型管理
description: 在 TOML 里声明 repo_id 与 revision，盒子安装时自动下载 AI 模型；涵盖双下载源、文件过滤、存储目录与按需下载。
status: 稳定
docType: how-to
audience: 脚本开发者
docVersion: 0.3.0
---

# 模型管理


声明脚本依赖的 AI 模型（Embedding、LLM 等），盒子在安装时自动从 HuggingFace / ModelScope 下载，并通过本地 API 接口向脚本提供模型路径。无需手动下载，支持多平台。

* 开发者：在` [[bmscriptsbox.models]]` 中声明模型来源与版本即可。

* 用户：安装时自动下载，全程无需额外操作。

* 共享机制：多个脚本共用同一模型时只下载一次，统一缓存，避免冗余存储。

* 下载保障：`.part` + HTTP Range 断点续传、字节级进度、大小/哈希校验；HuggingFace 模型自动走国内镜像。

---

## 三步上手

### 第一步：声明模型

在 `bm-scripts-box-rc.toml` 的根级添加 `[[bmscriptsbox.models]]` 段：

```toml
[[bmscriptsbox.models]]
source = "modelscope"
repo_id = "BAAI/bge-small-zh-v1.5"
files = ["*.safetensors", "*.json"]
```

### 第二步：盒子自动下载

脚本安装时，`ModelManager` 自动执行：

```plaintext
安装流程
  │
  ├─ 1. 检查 BmModels.json 清单 → 来源/版本/文件均完整则跳过
  ├─ 2. 磁盘预检 → 按待下总大小 × 1.1 + 5GB 余量检查
  ├─ 3. 列出仓库文件 → 按 files 模式过滤
  ├─ 4. 逐个文件下载到 .part（HTTP Range 续传，字节级进度）
  ├─ 5. 校验大小/哈希 → 原子落盘并更新 BmModels.json 记录
  └─ 6. 继续后续安装流程
```

关键行为：

- **断点续传**：下载中断或取消后重新安装，从 `.part` 已有字节用 HTTP Range 继续，不重复下载已完成的文件
- **实时进度**：ModelScope 和 HuggingFace 下载均提供字节级进度、速度与预计剩余时间，显示在安装进度条上
- **失败回滚**：模型下载失败时，安装流程终止并回滚已创建的目录和数据库记录
- **取消**：检查取消标志后中止，保留 `.part` 供下次续传

### 第三步：运行时获取模型路径

脚本通过本地 HTTP API 查询模型路径：

```python
import os
import sys
import json
import requests

payload = json.load(open(sys.argv[1], encoding='utf-8'))
api_base = payload["environment"]["api_base"]     # 实际端口由盒子配置决定，不要写死

# 查询模型所在文件夹
resp = requests.get(f"{api_base}/api/model/path", params={
    "repo_id": "BAAI/bge-small-zh-v1.5"
})
data = resp.json()
model_dir = data["data"]["path"]

# 拼接具体文件名后加载
model_file = os.path.join(model_dir, "model.safetensors")
```

> 接口返回的 `path` 是模型所在的**文件夹路径**，不是具体文件路径。脚本需自行拼接模型文件名。接口详情见 [查询模型路径 · /api/model/path](./http-api/model-path)。

---

## 字段说明

| 字段 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `source` | 字符串 | 否 | `"modelscope"` | 模型来源，可选 `modelscope` 或 `huggingface` |
| `repo_id` | 字符串 | 是 | — | 模型仓库 ID，形如 `org/name`，从模型主页复制 |
| `files` | 字符串数组 | 否 | `["*"]` | 需要下载的文件匹配模式，支持通配符 |
| `revision` | 字符串 | 否 | ModelScope `master`、HuggingFace `main` | 分支、标签或 commit；不同版本分开记录 |

**多模型声明：** 一个脚本可以依赖多个模型，每个模型独立声明：

```toml
[[bmscriptsbox.models]]
source = "modelscope"
repo_id = "BAAI/bge-small-zh-v1.5"
files = ["*.safetensors", "*.json"]

[[bmscriptsbox.models]]
source = "huggingface"
repo_id = "Qwen/Qwen2-0.5B-Instruct"
files = ["*.safetensors", "*.json", "tokenizer.*"]
revision = "main"    # 可选：指定分支、标签或 commit
```

---

## 模型来源怎么选

### ModelScope（国内推荐）

国内用户首选。盒子直接调用 ModelScope HTTP API 获取文件列表，用内置下载器下载，无需安装额外 SDK。

适用场景：国内网络环境、模型文件较大需断点续传、不依赖 `huggingface_hub` SDK。

### HuggingFace

通过 `huggingface_hub` SDK 的 `HfApi(endpoint=...)` 列出文件并读取文件大小/哈希，下载环节使用盒子内置下载器（支持断点续传与字节级进度），自动启用国内镜像加速。

始终优先 `HF_ENDPOINT` 镜像（默认 `https://hf-mirror.com`）并沿用系统代理，不直连 `huggingface.co`，无需手动配置代理。

---

## 文件过滤

`files` 字段支持 `fnmatch` 风格的通配符，可以精确指定要下载的文件：

| 模式 | 说明 | 匹配示例 |
| --- | --- | --- |
| `["*"]`（默认） | 下载仓库中的所有文件 | — |
| `["*.safetensors", "*.json"]` | 仅下载模型权重和配置文件 | `model.safetensors`、`config.json` |
| `["tokenizer.*"]` | 仅下载分词器相关文件 | `tokenizer.json` |
| `["model-00001-of-00002.safetensors", ...]` | 精确指定分片文件名 | 多分片模型 |

> 如果 `files` 中**不带通配符**（纯精确文件名），即使 API 返回的文件列表为空，盒子也会尝试按文件名直接下载。

---

## 运行时按需下载（多档模型）

安装时声明的模型会被**全部**下载。如果脚本要按用户选择加载 small / mini / large 这类不同规模的模型，全量下载既慢又占空间。

这种情况改用 [按需下载模型接口](./http-api/model-download)：脚本运行时调 `POST /api/model/download`，需要哪个下哪个，并且能拿到字节级进度；30GB 级大模型可传 `"async": true` 走异步任务，避免长时间阻塞。

```python
resp = requests.post(f"{api_base}/api/model/download",
                     json={"repo_id": repo_id, "script_id": script_id},
                     stream=True, timeout=None)
for line in resp.iter_lines(decode_unicode=True):
    evt = json.loads(line)
    if evt["event"] == "progress":
        print(f'下载中 {evt["percent"]}%（{evt["bytes_done"]}/{evt.get("bytes_total")}）')
    elif evt["event"] == "done":
        model_dir = evt["path"]
```

按需下载同样会登记在 `BmModels.json` 的 `owners` 里，资源清理时按"是否还有脚本引用"决定是否删除。

---

## 存储位置

模型统一存放在盒子的**模型存储目录**，默认在 `BmPackages/BmModels`，用户可在「设置 → 数据管理 → 模型存储目录」改到其他磁盘；切换或改回默认目录时，已有模型可通过模态窗口选择迁移，避免重复下载。

```plaintext
BmScriptsBox/
  ├─ BmPackages/
  │   └─ BmModels/              # 默认模型存储目录，可在设置中修改
  │       ├─ BAAI/
  │       │   └─ bge-small-zh-v1.5/
  │       │       ├─ model.safetensors
  │       │       └─ config.json
  │       └─ Qwen/
  │           └─ Qwen2-0.5B-Instruct/
  │               ├─ model-00001-of-00002.safetensors
  │               ├─ model-00002-of-00002.safetensors
  │               ├─ config.json
  │               └─ tokenizer.json
  └─ BmData/
      └─ BmModels.json          # 模型下载清单（含 source / revision / files / owners）
```

`BmModels.json` 记录所有已下载模型的信息（来源、版本、路径、文件模式 `files`、文件元数据 `files_meta`、存储根 `root`、引用它的脚本 `owners`），盒子据此判断模型是否已下载、是否需要重新下载，以及清理时是否还有脚本在用。切换目录后旧目录遗留的模型也会被资源清理扫描回收。

---

## 完整示例

一个需要 Embedding 模型和 LLM 的脚本，声明两个模型来源：

```toml
[bmscriptsbox]

[bmscriptsbox.info]
id = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
name = "AI 对话助手"
desc = "基于本地模型的智能对话脚本"
version = "1.0.0"

[bmscriptsbox.runtime]
language = "python"
language_version = ">=3.8"
entry = "main.py"
terminal = "always"

# Embedding 模型（ModelScope，国内下载快）
[[bmscriptsbox.models]]
source = "modelscope"
repo_id = "BAAI/bge-small-zh-v1.5"
files = ["*.safetensors", "*.json"]

# LLM 模型（HuggingFace，使用国内镜像加速）
[[bmscriptsbox.models]]
source = "huggingface"
repo_id = "Qwen/Qwen2-0.5B-Instruct"
files = ["*.safetensors", "*.json", "tokenizer.*"]
```

---

## 常见问题

**Q：模型下载失败会影响脚本安装吗？**
A：会。模型下载失败时，安装流程终止并回滚已创建的目录和数据库记录。

**Q：多个脚本用同一个模型，会重复下载吗？**
A：不会。盒子检查 `BmModels.json` 清单，已下载则跳过，共享同一份文件。

**Q：磁盘空间不足会怎样？**
A：盒子按待下文件总大小 × 1.1 + 5GB 余量检查模型存储目录所在磁盘，不足直接终止；HTTP 接口在剩余不足 1GB 时返回 507，其余空间不足在流内返回 `kind=no_space`。

**Q：安装时不想把所有档位的模型都下下来？**
A：把模型从 TOML 里去掉（或只声明必用的），其余用 [按需下载接口](./http-api/model-download) 在运行时按用户选择下载。

---

## 相关文档

- 查询模型路径接口 → [查询模型路径 · /api/model/path](./http-api/model-path)
- 运行时按需下载 → [按需下载模型 · /api/model/download](./http-api/model-download)
- 脚本语言与运行环境 → [环境配置](./environment-config)