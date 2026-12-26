---
name: hit-courts
description: 在 Windows 或 macOS 上用 qc 查询和预约哈工大的羽毛球场、健身房、乒乓球馆和游泳馆，打开本机网页登录，核对场馆、时段、余量、价格、登录状态和预约结果。用于用户提及哈工大、逸夫体育馆或这个校内约场助手时。
---

下文把可执行文件简写为 `qc`。macOS 使用 `"$HOME/.local/bin/qc"`，Windows PowerShell 使用 `& "$env:LOCALAPPDATA\HIT-Courts\bin\qc.cmd"`。Windows 仅传入已解析并核对的日期、时间、项目和整数编号，不将用户原话拼入批处理命令。按北京时间理解今天、明天、后天和周几。仅当用户明确要预约时可执行一次真实提交。询问余量、咨询方案或调试时保持只读，不替用户支付。

## 本机网页登录

- 用户要登录或查场遇到 `login_required` 时，直接执行 `qc login --web` 打开默认浏览器。已有有效会话时直接查场，不反复要求登录。不要为了测试登录而重新绑定。
- 要用内置浏览器时运行 `qc login --web --no-open`，保留进程并打开 `login_pending` 返回的本机地址，交还用户操作。地址仅限同一台电脑，10 分钟有效。不要在输入期间读取页面、截图、索要密码或代填验证码。保存密码由本人在页面上勾选，学校会话受 Windows 当前用户 DPAPI 或 macOS 钥匙串保护，网页关闭后仍可用。
- 等命令返回 `logged_in` 或本人确认完成后执行 `qc check`，再继续原查询。若失效可重新打开，不要自动重复提交登录或发短信。`qc status` 只查看本机状态，`qc probe` 只验证入口。学校认证使用 HTTPS，场馆接口使用 HTTP，提醒本人只在可信网络登录。

## 查场

- `qc slots 明天 19-21` 一次读取四个项目匹配时段。`qc slots 明天 --sport 乒乓球馆` 查看各馆全天时段。`qc venues` 查实际项目、馆名、`placeId` 和 `sportId`。项目键为 `badminton`、`gym`、`table_tennis`、`swim`。
- 按 `calendars` 逐馆报告日期、起止、`remaining`、`price` 和 `state`。`unreadable` 有内容表示数据不完整。`available` 当下有余量，`waitlist` 候补，`scheduled` 依据原羽毛球规则估算尚未放场。`template` 表示推测时段，不能说已有空场。价格为空不能当免费。

## 预约

1. 用 `qc book 明天 19-21 --sport 羽毛球 --place-id "$place"` 预览。以实际返回的绝对日期、项目和场馆为准，不能猜编号。若匹配多个场馆且用户未授权任选，先问清。单个起点只取一格。两段分开下单，无法保证同时成功、同一片场地或锁定价格。用户要求这些条件时不提交。
2. 用户明确授权且时段、项目、费用条件符合，`blocked` 为空时，代入已核定的值，执行一次 `qc book "$day" "$span" --sport "$sport" --place-id "$place" --sport-id "$sport_id" --submit`。不得擅自换馆、扩大时间、增加费用或启用后台服务。`scheduler_required` 表示未写入未来计划。
3. `plan_created` 只表示已记录。用 `qc plans "$day"` 按 `id` 逐段核对，只有 `done` 且有 `orderId` 才能说约到。`waiting` 等待执行，`skipped` 已跳过，`failed` 未完成，`unknown` 必须由用户去小程序核单。提交后若响应丢失或进程中断，先回查，不要重发。出单后立即提醒本人在小程序查看释放时间、核实付款和同行人，免费订单也可能有时限。这里的计划仅含本机通过 qc 创建的计划，不包含其他客户端的预约。
