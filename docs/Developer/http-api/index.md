---
title: HTTP API
description: 盒子本地 HTTP 服务的接口一览，覆盖触发脚本、串联调用、查模型路径、按需同步或异步下载模型与发送通知。服务端口可自定义，脚本请求地址必须从参数 environment.api_base 读取。
status: 稳定
docType: reference
audience: 脚本开发者
docVersion: 0.3.0
---

# HTTP API

> **盒子在本地开了一个 HTTP 服务，你的脚本可以直接调它——触发其他脚本、查模型路径、发通知。**

盒子启动时会运行一个本地 HTTP 服务（Flask，默认端口 **9527**，用户可在「设置 → 本地 HTTP 服务端口」中修改，修改后重启生效）。你的脚本在运行期间可以通过它触发其他脚本、查询模型路径、给用户发通知。

> 接口仅供本地调用，默认不监听外部网络，也**不需要任何令牌**。
>
> **请求地址必须从参数文件的 `environment.api_base` 读取，不要把 `http://127.0.0.1:9527` 写死在脚本里。** 用户的端口配置可能不同。

---

## 接口一览

| 接口 | 方法 | 说明 | 谁会用到 |
| --- | --- | --- | --- |
| [/api/execute](./execute) | POST | 触发任意脚本执行，支持同步和异步 | 外部程序、定时任务、脚本自调 |
| [/api/link](./link) | POST | 脚本串联专用，只放行节点，恒为同步 | 脚本 A 调脚本 B |
| [/api/model/path](./model-path) | GET | 查询已下载模型的文件夹路径 | 用到 AI 模型的脚本 |
| [/api/model/download](./model-download) | POST | 运行时按需下载模型，同步 NDJSON 流或异步任务，字节级进度与断点续传 | 需要 small / mini 多档模型的脚本 |
| [/api/model/download/<job_id>](./model-download#异步任务接口) | GET | 查询异步下载任务状态与进度 | 大模型异步下载 |
| [/api/model/download/<job_id>](./model-download#异步任务接口) | DELETE | 取消异步下载任务（保留 `.part` 供续传） | 大模型异步下载 |
| [/api/notify](./notify) | POST | 发送桌面气泡通知 | 静默执行的脚本告知用户结果 |
| [/api/health](./health) | GET | 健康检查 | 确认盒子服务是否在跑 |

---

## 怎么用

盒子的地址不用硬编码。每次启动脚本，盒子都会把地址注入参数文件的 `environment.api_base`：

```python
import json, sys, requests

payload = json.load(open(sys.argv[1], encoding='utf-8'))
api_base = payload["environment"]["api_base"]     # 例如 http://127.0.0.1:9527，实际端口以注入值为准

requests.post(f"{api_base}/api/notify", json={"notify_type": "success", "message": "处理完成"})
```

详见 [脚本运行机制](../run-mechanism) 与 [参数注入](../parameter-passing)。

脚本联动（A 调 B）用的是 `/api/link`，完整机制见 [脚本联动](../script-linking)。

---

## 通用约定

- 请求与响应均为 **JSON**（除 `/api/execute` 额外支持 `application/x-www-form-urlencoded`；`/api/model/download` 同步模式响应为 **NDJSON 流**，每行一个 JSON 事件；`async=true` 时返回 `202` + `job_id`）
- 端口默认 `9527`，可在「设置 → 本地 HTTP 服务端口」中修改（1024-65535），修改后需重启盒子生效；**脚本请求地址只能从参数 `environment.api_base` 读取，禁止写死端口**
- 所有接口都只在 `127.0.0.1` 上监听，外部机器访问不到
- 服务会校验 `Host`（仅允许 `127.0.0.1:<当前端口>` / `localhost:<当前端口>`）并拒绝携带外部 `Origin` / `Referer` 的浏览器跨站请求；脚本用 `requests` 或命令行调用通常不带这些头，不受影响

---

## 相关文档

- 脚本联动完整机制 → [脚本联动](../script-linking)
- 参数注入 → [参数注入](../parameter-passing)