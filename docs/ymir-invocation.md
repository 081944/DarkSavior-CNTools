# Ymir 启动与会话前置检查

这份文档是每次使用 Ymir 前的唯一启动规程。它只处理实例身份、镜像、profile、窗口和 RPC 连接；断点与图片定位见 [`ymir-debug-workflow.md`](ymir-debug-workflow.md)。

## 当前固定路径

项目根目录是 `E:\HH\DarkSavior-CNTool`，Ymir 源码工程是同级的 `E:\HH\Ymir-src-VDP`。

```text
Ymir:    E:\HH\Ymir-src-VDP\out\build\Full-x86-64-AVX2-MSVC-Release\apps\ymir-sdl3\ymir-sdl3.exe
Launcher: tools\debug\launch_ymir_project.ps1
RPC pipe: \\.\pipe\ymir-debug-<PID>
Profiles: tools\debug\profiles\ymir-original
          tools\debug\profiles\ymir-save-investigation-20260923
```

profile 是长期状态的一部分。RPC 客户端断开、游戏重启或 Ymir 到达标题画面，都不应触发新 profile。只有测试目标的 CUE/profile 不同，或明确需要全新 BIOS 状态时，才使用另一套固定 profile。

配置、BIOS、备份内存、存档和窗口状态保存在 `tools/debug/profiles`，不属于可清理的临时文件；调试日志和抓取仍在 `temp/debug`。
这两套目录是原有 profile 的整体迁移，没有新建或重置配置。原版默认使用 `ymir-original`，汉化/DRAM 默认复用 `ymir-save-investigation-20260923`。
launcher 不再默认依赖模拟器源码目录中的另一套 BaseProfile。

正式 launcher 的默认构建目录是
`out\build\Full-x86-64-AVX2-MSVC-Release`。如果 Ymir 被重新构建到其他目录，必须通过
`-BuildDirectory` 显式指定已经验证的目录；不得回退到已不存在的
`build-vdp-rel-vs`，也不得扫描目录后猜测可执行文件。

## 选择测试目标

| 用途 | CUE | profile |
| --- | --- | --- |
| 原版基线 | `input\original\Dark Savior (Japan).cue` | `ymir-original` |
| 翻译/DRAM | `output` 下本次生成的完整测试 CUE | `ymir-save-investigation-20260923` |

原版和翻译测试都必须加载完整 CUE，不能把数据 BIN 当作光盘参数。CUE 中的 `FILE` 路径相对于 CUE 所在目录解析。所有轨道文件必须存在、大小是 2352 字节扇区的整数倍，并保留 `MODE1/2352` 数据轨道和 `AUDIO` 音轨。

DRAM profile 在启动前必须确认以下内容：

```toml
[Cartridge]
AutoLoadGameCarts = false
Type = 'DRAM'

[Cartridge.DRAM]
Capacity = '32Mbit'
```

## 启动或复用

在项目根目录执行正式 launcher。它会解析绝对路径、检查 CUE 轨道、检查 profile、列出已有实例，然后启动新进程。
启动前由调用者检查现有实例；同一镜像的日常调试可以直接复用匹配PID，无需再次运行launcher。
构建修改后的验收需要关闭旧测试实例并启动本次生成的镜像：

```powershell
& '.\tools\debug\launch_ymir_project.ps1' `
  -CuePath 'output\patched\Dark Savior CN.cue' `
  -ProfilePath 'tools\debug\profiles\ymir-save-investigation-20260923' -Dram
```

启动原版时使用：

```powershell
& '.\tools\debug\launch_ymir_project.ps1' `
  -CuePath 'input\original\Dark Savior (Japan).cue' `
  -ProfilePath 'tools\debug\profiles\ymir-original'
```

launcher 启动新实例时使用 `--profile "..." --disc "..." --paused --debug-rpc`，工作目录是 CUE 所在目录，并默认使用隐藏启动窗口。它会记录到 `temp\debug\launches`。旧的临时 launcher 不属于标准流程。

`-ProfilePath` 必须指向已有 profile。launcher 不负责创建或复制 profile；缺失时必须停止，等待用户明确批准创建或选择另一套 profile。

启动或复用后必须记录并核对：

- Ymir 可执行文件的绝对路径；
- CUE 和 profile 的绝对路径；
- PID、命令行和 RPC pipe；
- `MainWindowHandle`、窗口标题、可见/最小化状态和前台窗口所有者 PID；
- CUE 每条轨道的文件、类型、字节数和扇区数。

如果已有实例是上次测试的旧CUE，先核对命令行和profile，再正常关闭旧测试进程，复用同一profile启动新CUE。
其他任务的实例不要连接或结束。创建或选择另一profile必须先得到用户批准；不能因为RPC失败就换profile。
不要因为实例到了标题画面就结束进程。

## 游戏重启与模拟器重启

普通调试中的“重启游戏”使用当前实例的 RPC：

```json
{"jsonrpc":"2.0","id":1,"method":"exec.reset","params":{}}
```

这会重置 Saturn 运行状态并暂停，不会新建 Ymir、profile 或 pipe；已经完成的 BIOS 时钟初始化也会继续保存在当前 profile 中。重启模拟器进程只用于更换 CUE、profile、Ymir 构建或验证修改后的新镜像。

## RPC 首次连接

只能连接实际 PID 对应的 pipe，不能猜 PID。客户端顺序固定为：

1. 打开 `\\.\pipe\ymir-debug-<PID>`。
2. 第一条消息必须是 `instance.ready`。
3. 请求 `instance.status`，确认状态和 `debug_tracing`。
4. 请求 `breakpoint.list`、`watchpoint.list`、`debug.events`，记录现场。
5. 身份和状态确认后，才设置断点、读取内存或继续运行。

`instance.status` 不承诺返回 CUE/profile 路径；身份以 launcher 输出的已解析路径、进程命令行、profile 文件和窗口标题共同确认。若出现 `No disc inserted`，立即停止并记录完整路径、工作目录、参数、PID 和首条 status，不要换一个猜测路径重试。

## 会话规则

一个调试任务从设置断点到结束使用一条长连接。该连接必须同时处理：

- 带 `id` 的 RPC response；
- 无 `id` 的 `debug.stopped` 异步事件；
- 断点/监视点命中后的寄存器和反汇编查询。

不能通过“发几次请求后断开”来模拟会话，也不能轮询 `instance.status` 猜断点是否命中。若连接意外断开，重新连接后用上次保存的 `event_sequence` 请求 `debug.events`：

```json
{"jsonrpc":"2.0","id":2,"method":"debug.events","params":{"after_sequence":12,"limit":64}}
```

服务端保留最近 256 条 `debug.stopped` 事件。事件的 `event_sequence`、`reason`、`target`、`pc` 和 `registers` 是断点记录的依据；断点/监视点列表还提供 `hit_count` 和 `last_hit`。

## 日志

每个会话至少保存到 `temp\debug`：

- `launches\*.log`：已解析路径、轨道校验、profile、PID、窗口和参数；
- `rpc\*.jsonl`：从 `instance.ready` 开始的原始消息；
- 断点、寄存器、内存、VDP1 snapshot 和图片预览；
- 最后的 `instance.status`、`debug.events` 和结论。

修改 Ymir、构建规则或翻译资源后，必须重新生成资源树和 BIN/CUE，运行 `tools\verify.ps1`，关闭不匹配的旧测试实例，再用新CUE、复用的profile和新pipe验证。只修改文档不需要重建镜像或启动 Ymir。
