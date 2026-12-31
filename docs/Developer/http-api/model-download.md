---
title: 按需下载模型 · /api/model/download
description: POST /api/model/download 在脚本运行时按需下载模型，支持字节级进度、断点续传与异步任务
status: 稳定
docType: reference
audience: 脚本开发者
docVersion: 0.3.0
---

# POST /api/model/download

> **脚本里让用户选 small / mini / large？别在安装时全下——运行时按需下载，边下边报字节级进度。**

安装阶段的 `[[bmscriptsbox.models]]` 会一次性把模型全部下好。如果脚本要按用户选择加载不同规模的模型，装的时候全量下载并不现实，这时用本接口在**运行时按需下载**。

> 请求地址必须来自参数文件的 `environment.api_base`（端口默认 9527，但用户可自定义，**不要写死端口**）；下面示例中的 `$API_BASE` 表示该值。

模型统一存放在盒子的模型存储目录（「设置 → 数据管理 → 模型存储目录」，默认 `BmPackages/BmModels`），调用方不需要传输出路径。与 [查询模型路径](./model-path) 配合：先查路径，拿不到再下载。

---

## 两种模式

| 模式 | 请求 | 返回 | 适用 |
| --- | --- | --- | --- |
| 同步流 | 默认 | `200` + NDJSON 事件流，下载完成前保持连接 | 小模型、快速下载 |
| 异步任务 | `"async": true` | `202` + `job_id`，再用 `GET` 轮询进度、`DELETE` 取消 | 30GB 大模型，避免脚本长时间阻塞 |

---

## 请求

```bash
POST $API_BASE/api/model/download
```

**Headers**

| 字段 | 值 |
| --- | --- |
| Content-Type | `application/json` |

**Body 参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | --- | --- | --- |
| `repo_id` | 字符串 | 是 | — | 形如 `org/name`，仅允许字母数字 `._-` 和单个 `/` |
| `script_id` | 字符串 | 是 | — | 发起方脚本 id，取参数文件里的 `environment.script_id`；用于记录归属 |
| `source` | 字符串 | 否 | `modelscope` | `modelscope` 或 `huggingface` |
| `files` | 字符串数组 | 否 | `["*"]` | 相对路径 glob 列表；拒绝绝对路径和 `..`，多次请求同一 repo 取**并集** |
| `revision` | 字符串 | 否 | ModelScope `master`、HuggingFace `main` | 分支或版本 |
| `async` | 布尔 | 否 | `false` | `true` 时立即返回 `job_id`，转异步任务 |

**请求示例**

```bash
# 同步流（小模型）
curl -X POST "$API_BASE/api/model/download" \
  -H "Content-Type: application/json" \
  -d '{"repo_id":"Qwen/Qwen2.5-0.5B-Instruct","script_id":"<你的脚本id>","files":["config.json","tokenizer.json"]}'

# 异步任务（大模型）
curl -X POST "$API_BASE/api/model/download" \
  -H "Content-Type: application/json" \
  -d '{"repo_id":"org/large-model","script_id":"<你的脚本id>","async":true}'
```

---

## 响应：同步 NDJSON 流

响应不是一次性 JSON，而是**每行一个 JSON 事件**（`application/x-ndjson`），脚本可以边读边更新进度。

| 事件 | 字段 | 说明 |
| --- | --- | --- |
| `start` | `job_id` / `repo_id` / `source` / `files` / `revision` | 开始处理 |
| `progress` | `job_id` / `file` / `file_done` / `file_total` / `files_done` / `files_total` / `bytes_done` / `bytes_total` / `percent` / `speed` / `eta` / `done` / `total` | 单个大文件下载期间也会持续推送；`percent` 优先按字节计算，`speed` 单位 B/s，`eta` 单位秒；`done` / `total` 保留文件数量口径以兼容旧脚本 |
| `done` | `job_id` / `repo_id` / `path` / `files` / `source` / `revision` / `bytes` / `elapsed` / `cached` | 成功；`cached=true` 表示本地已有、未重新下载 |
| `error` | `job_id` / `kind` / `code` / `message` / `retryable` / `status` | 失败；流到此结束 |

```json
{"event":"start","job_id":"5f2c...","repo_id":"Qwen/Qwen2.5-0.5B-Instruct","source":"modelscope","files":["*"],"revision":"master"}
{"event":"progress","job_id":"5f2c...","file":"model.safetensors","file_done":157286400,"file_total":314572800,"files_done":1,"files_total":3,"bytes_done":157286400,"bytes_total":10737418240,"percent":1.5,"speed":14680064,"eta":730,"done":1,"total":3}
{"event":"done","job_id":"5f2c...","repo_id":"Qwen/Qwen2.5-0.5B-Instruct","path":"D:\\BmScriptsBox\\BmPackages\\BmModels\\Qwen\\Qwen2.5-0.5B-Instruct","files":["*"],"source":"modelscope","revision":"master","bytes":10737418240,"elapsed":612.3,"cached":false}
```

`cached: true` 时只有 `start` / `done` 两行。服务端未提供文件大小时持续给出 `bytes_done` / `speed`，不伪造百分比。

**HTTP 状态码**（只有参数级错误会直接返回，下载过程都在流里）

| 状态码 | 含义 |
| --- | --- |
| 200 | 同步流已开始 / 任务状态查询成功 |
| 202 | 异步任务已创建，响应含 `job_id` |
| 400 | 参数错误（`repo_id` 格式、缺少 `script_id`、`source` / `files` 非法） |
| 404 | `script_id` 对应的脚本不存在 / 任务不存在 |
| 507 | 模型目录所在磁盘剩余空间不足 1GB |

**错误分类**：流内 `error` 事件与异步任务的 `error` 均带 `kind` 与 `retryable`，可选 `invalid_params` / `not_found` / `no_space` / `network` / `verify_failed` / `cancelled`。

---

## 异步任务接口

`POST` 带 `"async": true` 时立即返回 `202`：

```json
{"success": true, "job_id": "5f2c...", "status": "queued", "data": {"job_id": "5f2c...", "status": "queued"}}
```

| 接口 | 说明 |
| --- | --- |
| `GET $API_BASE/api/model/download/<job_id>` | 查询任务快照：`data.status` / `data.progress` / `data.result` / `data.error`；`status` 为 `queued` / `downloading` / `done` / `failed` / `cancelled` |
| `DELETE $API_BASE/api/model/download/<job_id>` | 取消任务；取消后保留已下载的 `.part`，下次同参数请求会断点续传 |

任务在盒子后台线程运行，脚本退出不会中断下载；重新请求同一模型会复用同一份缓存与续传文件。

---

## 脚本中使用

同步示例（小模型）：

```python
import json
import sys
import requests

payload = json.load(open(sys.argv[1], encoding='utf-8'))
env = payload["environment"]
api_base = env["api_base"]   # 必须从参数注入读取，不要写死端口
script_id = env["script_id"]

resp = requests.post(
    f"{api_base}/api/model/download",
    json={"repo_id": "Qwen/Qwen2.5-0.5B-Instruct", "script_id": script_id},
    stream=True,
    timeout=None,          # 同步下载，必须不设超时
)
resp.raise_for_status()

model_dir = None
for raw in resp.iter_lines(decode_unicode=True):
    if not raw:
        continue
    evt = json.loads(raw)
    if evt["event"] == "progress" and evt.get("percent") is not None:
        print(f'下载中 {evt["percent"]}%（{evt["bytes_done"]}/{evt.get("bytes_total")}），{evt.get("speed")} B/s')
    elif evt["event"] == "done":
        model_dir = evt["path"]
    elif evt["event"] == "error":
        raise RuntimeError(f'{evt.get("kind")}: {evt.get("message")}')

print("模型目录:", model_dir)
```

异步示例（大模型）：

```python
import json
import sys
import time
import requests

payload = json.load(open(sys.argv[1], encoding='utf-8'))
env = payload["environment"]
api_base = env["api_base"]

r = requests.post(f"{api_base}/api/model/download", json={
    "repo_id": "org/large-model", "script_id": env["script_id"], "async": True,
}, timeout=15).json()
job_id = r["job_id"]

while True:
    snap = requests.get(f"{api_base}/api/model/download/{job_id}", timeout=15).json()["data"]
    if snap["status"] in ("done", "failed", "cancelled"):
        break
    p = snap.get("progress") or {}
    print(snap["status"], p.get("percent"), p.get("speed"), p.get("eta"))
    time.sleep(1)

if snap["status"] == "done":
    print("模型目录:", snap["result"]["path"])
else:
    err = snap.get("error") or {}
    print("失败:", err.get("kind"), err.get("message"))
```

---

## 归属与清理

- 每次下载都会把 `script_id` 记入 `BmData/BmModels.json` 的 `owners`（任务开始即登记）
- 清单同时记录 `source / revision / files / files_meta / root`，切换模型目录后旧路径仍可追溯
- 资源清理只删除「TOML 未声明 **且** 没有任何已安装脚本在 owners 里」的模型，并只删除清单记录、位于盒子模型根目录内的路径；未完成的 `.part` 不会被当作完整模型
- 脚本卸载后 owner 自动失效，模型在**下一次资源清理**时才被回收（不会立刻删）

---

## 注意事项

::: warning 同步阻塞
同步模式下载完成前请求不会结束，脚本侧必须 `timeout=None`；30GB 级大模型请用异步接口 + 轮询。
:::

- **磁盘预检**：按待下载总大小 × 1.1 + 5GB 余量检查模型目录所在磁盘，不足直接返回 `error` 事件（`kind=no_space`）
- **断点续传**：先写 `.part`，中断/取消/应用重启后用 HTTP Range 从已有字节继续，校验大小/哈希后才原子落盘
- **并发**：同一 `repo_id` 同时请求排队去重；全局同时只下载 1 个模型仓库，其余排队
- **镜像**：HuggingFace 优先走 `hf-mirror.com`（`HF_ENDPOINT`）并沿用系统代理，ModelScope 走 `modelscope.cn`
- **断线**：脚本主动断开不会中止后台下载（下载会继续完成）
- **没有界面**：盒子不会为按需下载弹窗；需要提示用户时，脚本自己调 [发送通知](./notify)
- **版本**：本接口自 2.3.0 起提供，2.4.3 起支持字节级进度、异步任务与 `revision`

---

## 相关文档

- 模型怎么声明 → [模型管理](../model-download)
- 查询已下载模型路径 → [查询模型路径](./model-path)
- HTTP API 总览 → [HTTP API](./)
