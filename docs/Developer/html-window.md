---
title: HTML 窗口服务
description: 盒子原生自带 HtmlInvoke（开源 WebView 命令行工具）——任意语言脚本用 HTML 写界面，一行命令打开，无需声明下载
status: 稳定
docType: how-to
audience: 脚本开发者
docVersion: 0.4.0
---

# HTML 窗口服务

> **用 HTML + CSS + JavaScript 给脚本写图形界面，盒子原生自带窗口工具，脚本无需安装任何依赖。**

[HtmlInvoke](https://github.com/bm-qihengzhi/HtmlInvoke) 是不忙盒子开源的 WebView 命令行工具（单文件 exe，约 1.3 MB），**盒子原生自带**，已放进所有脚本的 `PATH`。你的脚本**不需要在 TOML 里声明下载**，也不用装 Electron、WebView 控件库或任何运行时，直接调用即可。

[自动生成运行界面](./auto-generated-ui)适合「填几个参数就运行」的弱交互脚本；需要多步骤、实时进度、图表、自定义布局时，就用这一章的方式自己写 HTML 页面。

---

## 怎么用

一行命令：

```bash
htmlinvoke open --wait --wait-timeout-ms 0 <本地HTML路径 | http://127.0.0.1:PORT/>
```

- 位置参数：本地 `.html` 文件路径（**直接传路径，不要加 `file://`**），或脚本自己起的 `http://127.0.0.1:<PORT>/`；
- `--wait`：等待用户操作或关窗。用户关窗时命令返回退出码 `2`，脚本据此退出并清理自己的服务；
- `--wait-timeout-ms 0`：不限等待时间，窗口开着脚本就一直运行。表单场景可省略，默认 30 秒超时。

外观参数都可选，不传则使用盒子按脚本信息给出的默认值：

```bash
htmlinvoke open --wait ./ui.html \
  --title "我的工具" --width 900 --height 650 --icon ./assets/icon.png
```

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--title` | 脚本名 | 窗口标题 |
| `--icon` | 脚本图标（无则语言图标） | 标题栏图标，PNG / ICO |
| `--width` / `--height` | 1000 × 800 | 窗口尺寸（逻辑像素） |

### 三种典型用法

**1. 展示页：本地 HTML 文件**

页面随脚本打包或由脚本生成，直接传路径，不需要起 HTTP 服务。相对路径的 CSS / JS / 图片都能正常加载：

```bash
htmlinvoke open --wait ./report.html --title "运行报告"
```

**2. 表单页：离线 HTML 拿一次结果**

页面填完后调一次 `window.webview.resolve(value)`，脚本从 stdout 拿 JSON，不需要起服务、不需要设计通信协议：

```html
<script>
  document.querySelector('#ok').onclick = () => {
    window.webview.resolve({ name: '不忙', choice: 'confirm' });
  };
</script>
```

```python
import subprocess, json

p = subprocess.run(['htmlinvoke', 'open', '--wait', 'form.html'],
                   capture_output=True, text=True)
if p.returncode == 0:
    result = json.loads(p.stdout)   # {'name': '不忙', 'choice': 'confirm'}
elif p.returncode == 2:
    pass                            # 用户直接关了窗口
```

**3. 交互应用：脚本自起 HTTP 服务**

需要前后端持续双向通信（实时进度、调用后端 API、推送数据）时，脚本自己起一个只监听 `127.0.0.1` 的 HTTP/WebSocket 服务，页面用 `fetch` 直接与它对话：

```python
import http.server, threading, subprocess

class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"status": "running"}')

server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()

# 主线程等窗口关闭；关窗后命令返回 exit 2
subprocess.run(['htmlinvoke', 'open', '--wait', '--wait-timeout-ms', '0',
                f'http://127.0.0.1:{port}/'])

server.shutdown()   # 顺手停掉服务，不留后台端口
```

### 直接把 `.html` 当脚本入口

纯前端页面可以把 `language` 声明为 `html`，盒子会用同一套窗口服务打开它，并自动带入脚本名与图标：

```toml
[bmscriptsbox.runtime]
language = "html"
language_version = ">=0.0.0"
entry = "index.html"
```

---

## 效果

| 方面 | 效果 |
| --- | --- |
| 接入成本 | 单文件工具盒子自带、零声明；任意语言脚本一行命令可用 |
| 窗口外观 | 系统原生 WebView 窗口，默认标题/图标/配色与盒子统一，可按需覆盖 |
| 打开速度 | 盒子启动时已预热窗口池，打开脚本窗口几乎是瞬间显示 |
| 窗口复用 | 同一脚本重复触发复用同一个窗口，不同脚本各自独立 |
| 退出清理 | 盒子退出时自动清理窗口进程，不留后台残留 |

---

## 边界条件

::: warning 本机信任模型，不是沙箱
HtmlInvoke 不提供权限隔离。脚本自己起的 HTTP 服务请**只监听 `127.0.0.1`**，敏感接口自行加随机 token、校验 `Origin` / `Host`；本机任何进程都能访问本地端口。
:::

- **不用管启动和停止**：窗口服务的生命周期由盒子统一管理，脚本**无需调用 `htmlinvoke stop` 或任何停止命令**，也不要自己拉起常驻服务；脚本只管调用 `htmlinvoke open` 使用窗口即可，盒子退出时会自动清理。
- **关窗必须让脚本收到通知**：命令要带 `--wait`，并在退出码 `2` 时关闭脚本自己的 HTTP 服务；不带 `--wait` 会导致服务残留。
- **`--wait` 是单向、一次性结果回传**：只支持页面调一次 `window.webview.resolve(value)` / `reject(reason)`，不是双向业务通道；需要持续通信请自己起 HTTP/WS 服务。
- **退出码约定**：`0` = 页面 `resolve`（stdout 输出 JSON）、`1` = `reject`、`2` = 用户关窗、`3` = 超时。
- **本地文件路径直接传**，不要加 `file://`；支持空格、中文路径和相对资源。
- **多窗口**：热窗口池默认 2 个，同时开更多窗口时会额外创建，但共享同一个浏览器内核；同一 daemon 下的窗口共享浏览器存储，没有独立 profile / 隐身模式。

---

## 常见问题

**Q：需要在 TOML 里声明下载 htmlinvoke 吗？**
A：不需要。它是盒子原生自带的开源工具，所有脚本的 `PATH` 里都有，直接调用即可。

**Q：Python / Node 脚本一定要自己起 HTTP 服务吗？**
A：不一定。只展示页面或收一次表单结果时，传本地 HTML 文件即可；只有需要前后端持续双向通信时才需要起服务。

**Q：关窗后我的 HTTP 服务还在？**
A：命令没带 `--wait`，脚本收不到关窗事件。用 `htmlinvoke open --wait --wait-timeout-ms 0`，并在返回 `2` 时关闭服务。

**Q：可以自己改标题、图标、大小吗？**
A：可以，追加 `--title`、`--icon`、`--width`、`--height`；不传就用盒子按脚本信息给出的默认值。

---

## 相关文档

- 弱交互脚本的免手写界面 → [自动生成运行界面](./auto-generated-ui)
- 脚本入口与运行方式 → [多语言支持](./multi-language)、[脚本运行机制](./run-mechanism)
- 脚本单实例与并发触发 → [单实例与并发](./single-instance)
