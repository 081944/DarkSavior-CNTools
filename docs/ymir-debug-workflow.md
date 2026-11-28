# 构建后的 Ymir 验证

每次启动或建立新RPC连接前，完整阅读[启动规程](ymir-invocation.md)，确认新生成的CUE、复用的profile和实际进程PID。正式汉化运行时兼容 1MB（卡 ID `0x5A`）和 4MB（卡 ID `0x5C`）DRAM；Ymir 验收仍按启动规程使用 32Mbit DRAM profile。
此处只保留构建验收所需步骤；旧VDP抓图、资源搜索、内存候选扫描脚本不属于正式流程。

## 会话

连接实际 `\\.\pipe\ymir-debug-<PID>`，先收 `instance.ready`，依次请求 `instance.status`、`breakpoint.list`、`watchpoint.list`、`debug.events`。
确认光盘和profile身份后，用一条长连接完成设置断点、继续、接收异步 `debug.stopped`、清理断点和最终状态记录。
不要轮询status猜测命中，也不要复用旧PID、连接或旧断点。

启动路径验证可使用master断点 `0x0600C5EC`；当前镜像也可用已验证的 `0x06024A74`。
命中后核对event_sequence、target、PC和寄存器，清除本次断点；保存最终status/events并释放客户端。
`exec.reset`重置当前游戏，不创建profile；更换镜像必须更换进程。

## 验证范围

| 验证点 | 用途 |
| --- | --- |
| `0x00292124` | 004初始化及CD→DRAM loader接入 |
| `0x002A2EDA`，R12 | font-00字形读取是否进入构建报告指定的DRAM范围 |
| `0x00294324`，R5 | 已解码逻辑token/控制分发 |
| `0x002A5790`，R3 | 原版5xx原始资源流，不能把读取次数当字符数 |

先通过离线回写/解码和镜像校验，再测试启动以及实际修改涉及的场景。DRAM里有数据不等于游戏已用正确指针渲染。
CD→DRAM loader 的验收必须确认 `ZZCN/ZZCN.BIN` 已完整复制，并检查中文场景实际显示；当前兼容候选使用 `0x25818000` 的 32 位 FIFO 读取，每扇区 512 次，不能追加 `swap.b`。2026-10-20 起用户手动加载测试时，由用户推进进入游戏并反馈；不得把 Logo 或标题画面作为 DRAM 验收通过。
每次取扇区前用 `Get Sector Number`（`0x5100`）查询分区 0，不能用是否出现新 CSCT 判断是否还有缓冲数据。完成标记只是构建 CRC 常量，运行时没有重算载荷 CRC；内存验收需逐字节比对本次构建的载荷。旧加载方案的弃用原因和各核心验收状态见 [CD→DRAM 兼容性](cd-dram-compatibility.md)。
检查实际中文字形、分页、名称/物品字体路由、通用“是/否”和图片透明度。启动断点命中只证明启动链路，不证明所有场景均通过。
原版模块映射、图片色板和字体布局的长期结论分别保存在资源格式文档中，不依赖一次调试的PID或缓存状态。

启动日志和原始RPC消息保存在 `temp/debug`；逐次测试结论保存在 `temp/maintenance` 或 `temp/analysis`，不要写入打包资源树。
