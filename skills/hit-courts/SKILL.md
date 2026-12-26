---
name: hit-courts
description: 在 macOS 上用 qc 查询和预约哈工大的羽毛球场、健身房、乒乓球馆和游泳馆，核对场馆、时段、余量、价格、登录状态和预约结果。用于用户提及哈工大、逸夫体育馆或这个校内约场助手时。
---

在已安装本工具的 Mac 上执行 `"$HOME/.local/bin/qc"`，下文简写为 `qc`。使用命令参数传递日期、时段和编号。按北京时间理解今天、明天、后天和周几。仅当用户明确要预约时可执行一次真实提交。询问余量、咨询方案或调试时保持只读，不替用户支付。

## 查场

- `qc slots 明天 19-21` 一次读取四个项目匹配时段。`qc slots 明天 --sport 乒乓球馆` 查看各馆全天时段。`qc venues` 查实际项目、馆名、`placeId` 和 `sportId`。项目键为 `badminton`、`gym`、`table_tennis`、`swim`。
- 按 `calendars` 逐馆报告日期、起止、`remaining`、`price` 和 `state`。`unreadable` 有内容表示数据不完整。`available` 当下有余量，`waitlist` 候补，`scheduled` 依据原羽毛球规则估算尚未放场。`template` 表示推测时段，不能说已有空场。价格为空不能当免费。
- `qc status` 只看本机，`qc check` 才验证场馆会话并按需续期。`login_required` 时请本人在 本人 Mac 的终端登录。不要收集口令或验证码，不读钥匙串。`qc probe` 只检查入口。

## 预约

1. 用 `qc book 明天 19-21 --sport 羽毛球 --place-id "$place"` 预览。以实际返回的绝对日期、项目和场馆为准，不能猜编号。若匹配多个场馆且用户未授权任选，先问清。单个起点只取一格。两段分开下单，无法保证同时成功、同一片场地或锁定价格。用户要求这些条件时不提交。
2. 用户明确授权且时段、项目、费用条件符合，`blocked` 为空时，代入已核定的值，执行一次 `qc book "$day" "$span" --sport "$sport" --place-id "$place" --sport-id "$sport_id" --submit`。不得擅自换馆、扩大时间、增加费用或启用后台服务。`scheduler_required` 表示未写入未来计划。
3. `plan_created` 只表示已记录。用 `qc plans "$day"` 按 `id` 逐段核对，只有 `done` 且有 `orderId` 才能说约到。`waiting` 等待执行，`skipped` 已跳过，`failed` 未完成，`unknown` 必须由用户去小程序核单。提交后若响应丢失或进程中断，先回查，不要重发。提醒本人在小程序核实付款和同行人员。这里的计划仅含本机通过 qc 创建的计划，不包含其他客户端的预约。
