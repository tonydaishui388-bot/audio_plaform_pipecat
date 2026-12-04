# 对话页

中文语音对话页。浏览器只连接 Pipecat bot 的 SmallWebRTC 信令，不访问模型服务。

## 当前进程

- PID：3063245
- 监听：`127.0.0.1:8105`（HTTP）。同一进程还在出站 IPv4 的 UDP 8105 上回答 STUN，因为 Firefox 会忽略绑在 `127.0.0.1` 上的 STUN，也会把本机地址藏成 `.local`。
- 访问：http://127.0.0.1:8105
- 日志：`web/logs/web.log`
- PID 文件：`web/web.pid`
- Python：3.12（系统 `python3.12`，没有额外安装前端依赖）
- Pipecat bot：`http://127.0.0.1:8104`（`POST` / `PATCH /api/offer`）。当前 bot PID 3368504。bot 进程不由本页启动。

请用 `http://127.0.0.1:8105` 打开。用 `localhost` 打开时，浏览器会把来源看成另一个站点，信令会被跨域策略拦住。

## 启动

在仓库根目录：

```bash
bash web/start.sh
```

默认 `WEB_HOST=127.0.0.1`、`WEB_PORT=8105`。页面文件只有 `web/index.html` 和 `web/app.js`，由 `web/server.py` 直接提供，不经过打包。

bot 没在 8104 监听时，先在仓库根目录执行 `bash bot/start.sh`，不要改 bot 里的模型接入。本页启动脚本不会去拉起或停止 bot。

为了让这台多网卡机器上的浏览器能把通话握完，`bot/bot.py` 在启动时做了两件和模型无关的事：WebRTC 只公布出站 IPv4，并把 DTLS 固定为 1.2。模型地址和管道没有改。

停掉对话页时只结束 `web/web.pid` 里的进程，不要动其他端口上的服务。
