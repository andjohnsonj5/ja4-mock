# HLTV Scorebot (JA4) 实战记录

## 目标
- 用浏览器指纹（JA4 风格）稳定拿到 HLTV 比赛实时数据。
- 对比页面比分更新（`scoreboard`）与比赛日志胜负更新（`log -> RoundEnd`）的先后与延迟。

## 最终可行方案
### 1. 连接方式
- 使用 `curl_cffi`，`impersonate='chrome131'`（浏览器 TLS/HTTP 指纹）。
- Engine.IO v3 + Socket.IO polling 流程：
1. `GET /socket.io/?EIO=3&transport=polling` 取 `sid`
2. `POST` 发送 `40`（打开 namespace）
3. `POST` 发送 `readyForMatch` 订阅
4. `GET` 轮询接收 `42["log", ...]`、`42["scoreboard", ...]`

### 2. 关键订阅包（核心修复）
- 正确格式：
```text
42["readyForMatch","{\"token\":\"\",\"listId\":\"<matchId>\"}"]
```
- 注意：第二个参数必须是 **JSON 字符串**，不是对象。

## 遇到的问题与解决
### 问题 1：拿不到 `GAMELOG`（只收到 `40` 或超时）
- 现象：仅收到 open 包或轮询超时，无 `log` 事件。
- 根因：`readyForMatch` 参数格式发错（对象而非字符串化 JSON）。
- 解决：按前端实际实现发送字符串化 payload（见上）。

### 问题 2：`scorebot-lb` 403/520/HTTP2 INTERNAL_ERROR
- 现象：`403`（WS upgrade 拒绝）、`520`、`curl (92)`/`curl (18)` 等。
- 处理策略：
1. 保持 JA4 指纹（`curl_cffi` impersonate）
2. 先访问 HLTV 比赛页，带上上下文 Cookie
3. 优先使用 polling（当前环境下比 websocket 更稳定）
4. 请求头带 `Origin/Referer` 指向 HLTV 比赛页
5. 必要时 `HTTP/1.1`（降低 `HTTP/2` 异常概率）

### 问题 3：Playwright 访问 HLTV 被 Cloudflare challenge
- 现象：`Just a moment...` 无法直接读 DOM。
- 解决：不依赖 Playwright 页面态，直接走 JA4 + scorebot 协议流。

## 数据字段说明
### `log`（GAMELOG）
- 示例事件：
- `RoundStart`
- `RoundEnd`（含 `winner`、`winType`、`counterTerroristScore`、`terroristScore`）
- `Kill` / `Assist`
- `BombPlanted`

### `scoreboard`
- 当前比分、回合、地图、双方阵营玩家状态等。

## 延迟对比方法
- 同一会话内同时监听：
- `42["scoreboard", ...]`
- `42["log", ...]` 中的 `RoundEnd`
- 记录到达时间戳（客户端接收时刻），按同一比分对齐比较：
- `delta = t(scoreboard) - t(roundEnd)`

## 本次实测结果（用户指定比赛）
- 比赛：`https://www.hltv.org/matches/2390884/rebels-vs-saw-master-league-portugal-season-18`
- 采样结果（窗口内）：
- `score_updates`: 2 次
- `round_ends`: 1 次
- 对齐到比分 `1:4` 时：
  - `RoundEnd @ 60.01s`
  - `Scoreboard @ 60.01s`
  - `delta = 0.000s`

结论：在该样本中，两者到达时间一致；系统层面仍应按“非绝对同步”处理（不同局面可能出现小幅先后）。

## 代码位置
- 抓取脚本：`hltv_scorebot_fetch.py`
- 关键逻辑：
- JA4 impersonation + polling handshake
- `readyForMatch` 字符串化 payload
- Engine.IO payload 解码
