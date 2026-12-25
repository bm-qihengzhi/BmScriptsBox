---
title: 按需下载模型 · /api/model/download
description: POST /api/model/download 在脚本运行时按需下载模型，NDJSON 流式返回下载进度，自动记录脚本归属
status: 稳定
docType: reference
audience: 脚本开发者
docVersion: 0.3.0
---

# POST /api/model/download

> **脚本里让用户选 small / mini / large？别在安装时全下——运行时按需下载，边下边报进度。**

安装阶段的 `[[bmscriptsbox.models]]` 会一次性把模型全部下好。如果脚本要按用户选择加载不同规模的模型，装的时候全量下载并不现实，这时用本接口在**运行时按需下载**。

> 请求地址必须来自参数文件的 `environment.api_base`（端口默认 9527，但用户可自定义，**不要写死端口**）；下面示例中的 `$API_BASE` 表示该值。

与 [查询模型路径](./model-path) 配合：先查路径，拿不到再下载。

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
| `repo_id` | 字符串 | 是 | — | 形如 `org/name`，如 `Qwen/Qwen2.5-0.5B-Instruct` |
| `script_id` | 字符串 | 是 | — | 发起方脚本 id，取参数文件里的 `environment.script_id`；用于记录归属 |
| `source` | 字符串 | 否 | `modelscope` | `modelscope` 或 `huggingface` |
| `files` | 字符串数组 | 否 | `["*"]` | 文件模式；多次请求同一 repo 会取**并集**，不会互相覆盖 |

**请求示例**

```bash
curl -X POST "$API_BASE/api/model/download" \
  -H "Content-Type: application/json" \
  -d '{"repo_id":"Qwen/Qwen2.5-0.5B-Instruct","script_id":"<你的脚本id>","files":["config.json","tokenizer.json"]}'
```

---

## 响应：NDJSON 流

响应不是一次性 JSON，而是**每行一个 JSON 事件**（`application/x-ndjson`），脚本可以边读边更新进度。

| 事件 | 字段 | 说明 |
| --- | --- | --- |
| `start` | `repo_id` / `source` / `files` | 开始处理 |
| `progress` | `done` / `total` / `percent` / `file` | 每下完一个文件一条 |
| `done` | `path` / `files` / `bytes` / `elapsed` / `cached` | 成功；`cached=true` 表示本地已有、未重新下载 |
| `error` | `code` / `message` | 失败；流到此结束 |

```json
{"event":"start","repo_id":"Qwen/Qwen2.5-0.5B-Instruct","source":"modelscope","files":["config.json","tokenizer.json"]}
{"event":"progress","done":1,"total":2,"percent":50,"file":"config.json"}
{"event":"progress","done":2,"total":2,"percent":100,"file":"tokenizer.json"}
{"event":"done","repo_id":"Qwen/Qwen2.5-0.5B-Instruct","path":"D:\\BmScriptsBox\\BmPackages\\BmModels\\Qwen\\Qwen2.5-0.5B-Instruct","files":["config.json","tokenizer.json"],"bytes":7032636,"elapsed":7.9,"cached":false}
```

**HTTP 状态码**（只有参数错误会直接返回，下载过程都在流里）

| 状态码 | 含义 |
| --- | --- |
| 200 | 已开始处理，后续事件见响应流 |
| 400 | 参数错误（`repo_id` 格式、缺少 `script_id`、`source` 不支持） |
| 404 | `script_id` 对应的脚本不存在 |
| 507 | 剩余磁盘空间不足 1GB |

---

## 脚本中使用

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

model_dir = None
for raw in resp.iter_lines(decode_unicode=True):
    if not raw:
        continue
    evt = json.loads(raw)
    if evt["event"] == "progress":
        print(f'下载中 {evt["percent"]}%（{evt["done"]}/{evt["total"]}）')
    elif evt["event"] == "done":
        model_dir = evt["path"]
    elif evt["event"] == "error":
        raise RuntimeError(evt["message"])

print("模型目录:", model_dir)
```

---

## 归属与清理

- 每次下载都会把 `script_id` 记入盒子清单的 `owners`
- 资源清理只删除「TOML 未声明 **且** 没有任何已安装脚本在 owners 里」的模型
- 脚本卸载后 owner 自动失效，模型在**下一次资源清理**时才被回收（不会立刻删）

---

## 注意事项

::: warning 同步阻塞
下载完成前请求不会结束，脚本侧必须 `timeout=None`；期间不要串行等待多个模型，否则用户会觉得"卡住"。
:::

- **并发**：同一 `repo_id` 被多个脚本同时请求时，后来者排队等待，不会重复下载
- **断线**：脚本主动断开不会中止后台下载（下载会继续完成）
- **没有界面**：盒子不会为按需下载弹窗；需要提示用户时，脚本自己调 [发送通知](./notify)
- **`files` 并集**：同一 repo 分次下载不同文件不会互相覆盖，完整性校验按并集进行
- **老版本**：本接口自 2.3.0 起提供

---

## 相关文档

- 模型怎么声明 → [模型管理](../model-download)
- 查询已下载模型路径 → [查询模型路径](./model-path)
- HTTP API 总览 → [HTTP API](./)
