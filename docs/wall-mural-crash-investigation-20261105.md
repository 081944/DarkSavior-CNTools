# 壁画乱码及后续对白异常调查交接（2026-11-05）

## 当前结论

**尚未找到最终根因，尚未修复。** 已抓到图片传输与文本解码的两处实际错误，但尚未证明它们有同一个上游原因。不能把“再次命中断点”或“换一个候选镜像”当作修复通过。

项目实际路径：`D:\CN\DarkSavior-CNTool`。用户要求今晚停止，明天继续。

原版使用正常存档完成壁画及后续一次对白，用户确认正常；这个基线已经足够，**明天不要重复要求用户测试原版**。用户明确指出此前重复断在下游、反复换镜像读档效率低。接下来应直接反查汉化版最早的错误读取/调用。

## 用户现象与复现方式

- 在壁画前使用钥匙，壁画图片字符错乱；随后所有对白也会乱码，甚至死机。
- 两张最初截图是应正常显示的日文壁画画面。
- 用户已提供可用存档，并稳定复现。由用户手动加载、推进，不要自行加载旧即时存档替代正常读档。
- 用旧完整汉化镜像及 10/20 兼容候选，均可复现。兼容候选也经过冷启动、游戏内正常存档加载，不能归咎于旧即时存档。

## 存档与 profile

- 用户文件：`temp/savesave/` 下 `.bkr`、`.smpc` 和 `.bup`。
- `.bkr` 是有效的 32768 字节 Saturn 备份 RAM，含 `DARKSAVE_01`；`.smpc` 是时钟/系统状态。
- 已转换且用户确认可导入：`temp/savesave/ymir-import/DARKSAVE_01_from_player.bup`。
- 当前复用的长期 profile：`tools/debug/profiles/ymir-save-investigation-20260923`，DRAM 32Mbit、AutoLoadGameCarts=false。禁止未经授权创建/切换新 profile。
- profile 的 `state/bup-int.bin` 已放入玩家存档，原文件备份在 `temp/debug/crash-20261104/bup-int-before-player-20261104-215915.bin`。

## 已确认的图片链错误

截图对应 `PROGRAM.514` 的 slot 000，是预渲染图片，不是漏提取的对白。

已有检查：

- 514/515 共 27 个图片槽均有图片反写结果；离线解压像素与编辑 PNG 一致。
- 槽外字节及资源尺寸保持；盘内文件与构建树一致。
- 原生 SH-2 解压器的离线解释执行，在连续解压及每次 1024 字节分块方式下均通过，未发现解压越界。
- 这些检查只证明资源和离线解压结果，不证明运行时传输时序安全。

运行时实测：

| 位置 | 含义 |
| --- | --- |
| `0x00294080` | 分块解压并入队传输的函数 |
| `0x00294098` | 一个 1024 字节块解压完成，准备入队 |
| `0x060FE9D4` | 所有图块共用的 1024 字节源缓冲区 |
| `0x002D002C` | 下一块的 VRAM 目标地址 |
| `0x06012660` | 异步复制入队；R4=源、R5=目标、R6=长度 |
| `0x06012596` | 队列消费；R1=源、R2=目标、R3=长度 |
| `0x060F5F00` | 队列条目起点 |
| `0x060FE1BC` / `0x060FE1C0` | 队列写指针 / 数量 |

汉化版：前一块还没有被 DMA 读取，下一块已经重写 `0x060FE9D4`；消费前一块时，SHA256 与后一块一致，与前一块不一致。图片块重复/错乱由此得到直接解释。

原版对照：首幅图片 8 个块均是 produced → dma_read，8/8 源内容匹配，没有覆盖。

### 最新调用栈证据（汉化 PID 3004）

- seq3484：额外更新，GBR=`0x060DF400`。
- 调用链：`0x06019958` 事件调度 → `0x0601AF86` 条件回调 → PROGRAM.003 `0x00285D18` → export `[0x0029200C]` → PROGRAM.004 `0x00293B34` → `0x00294080`。
- 紧接 seq3485：主循环 `0x0600CC0A` → 同一 export → 同一图片更新，GBR=`0x060DEF00`。
- seq3486：消费目标 `0x25E67CE0` 的图块时，源已经是下一块。这里自动保持暂停并保存了证据。
- PROGRAM.003 原始文件 offset `0x6000` 至文件末，与现场 `0x00280000` 起的字节完全相同；事件指针 `0x002895A7` 附近也一致。不能说事件脚本字节被汉化反写破坏。
- 尚未确定为什么汉化版在这里两条路径都推进图片，也尚未排除运行时长/状态变化。

证据目录 `temp/debug/crash-20261104/`：

- `confirmed-picture-buffer-reuse.json`：较早兼容版两次生产、后消费的哈希证明。
- `compat-wall-callstacks.json`：最新上述调用栈和寄存器、图块哈希。
- `original-first-image-copy-check.json`：原版 8/8 正常对照。
- `compat-extra-update-caller.bin`：基址 `0x00280000`，长度 `0x12000`。
- `compat-image-mismatch-engine.bin`：基址 `0x06000000`，长度 `0x30000`。

## 已确认的文本错误链

汉化版结束壁画后，`0x002C0000` 资源区留下的是 ISO 的 D_SAVIOR 目录记录，开头 `22 00 15 00 ...`，并非 PROGRAM.507 内容。

1. `0x06009BC0` 的 CPU 复制实际把 CD 数据窗口 `0x25818000` 的目录数据写到资源区。
2. 资源头 `0x002C0004` 变为零。
3. `0x00294BE6` 从该位置读取 R6=0。
4. `0x002A4FC6` 准备把 R6 写进文本上下文 `0x002D0078`。
5. 后续 selector 4 因零表指针，得到游标 `0x0000217B`，落入 BIOS 指令区域；正确码流位置应是 `0x2241AB94`。
6. 文本分发 `0x00294324` 取得错误 token `0x49`，而该记录应以 `<0x0D>` 字体控制开始。
7. 字形绘制读取的是正确 DRAM 字库中的错误字形：错误在上游码流选择，不是字库位图被覆盖。

最新 seq3487 是目录数据覆盖资源头事件；seq3489 是零指针写入事件。用户再次报告“命中”后读取的就是此现场。监视点在写入前触发。

### 已抓到的请求与调用链

- GFS 文件句柄/请求上下文：`0x002FE1D4`。最新快照中 file id=`0x1FD`，与 PROGRAM.507 请求相符。
- 误写时 CPU 复制长度为 6144 字节，源为 CD 数据端口。
- 调用栈包含 `0x06009D00` → `0x06009778` → `0x060096F0` → `0x06003DF4` / `0x06003ED2` 等库处理路径；游戏调用侧包含 `0x002A0F26`、`0x0029F7E6`、`0x00295BE6`。
- 较早完整 CD trace 中，目录读取之后确实还出现 PROGRAM.507 正确 FAD 区间的盘读取，盘上 507 头也正确。因此**不能断言“文件 ID 选错了”，更不能仅靠替换零指针宣布修复**。
- 最新 trace 在图片复制错误后才开启，记录 18 个命令、0 个新扇区读取；它不是完整读取史。不要把这一份不完整 trace 当作没有读过 507 的证明。

可继续反查的原生库位置（来自内存反汇编，尚未给出完整符号）：

| 地址 | 已观察用途 |
| --- | --- |
| `0x060097F8` | 获取/准备下一段源缓冲请求 |
| `0x06009880` | 准备当前段传输 |
| `0x06009C5C` | 根据读请求与传输描述符调用复制函数 |
| `0x06009BC0` | 实际长字写入目标 |
| `0x0029F7C4` | 根据资源头 ID 决定恢复 507 等资源 |
| `0x002A0F08` | 请求读取资源的游戏包装器 |

最新证据：

- `compat-restore-final-3004.json`：seq3487..3489 的原始事件。
- `compat-first-directory-copy-stack.bin`：从原始 RPC 日志找回的第一次目录误写调用栈；基址 `0x06001EFC`，256 字节。
- `compat-restore-gfs-context-3004.bin`：基址 `0x002FD000`，长度 `0x3000`。
- `compat-restore-resource-3004.bin`：基址 `0x002C0000`，长度 `0x10000`；后续捕获可能已推进到完整目录残留状态。
- `compat-restore-events-3004.json`、`compat-restore-3004-trace/cdblock-trace.json`。
- 原始消息：`rpc-startup-3004.jsonl`，之前为 `rpc-compat-2352.jsonl`、`rpc-restart-3032.jsonl`。

## 已排除或不能直接成立的解释

- “这组图片漏提取”：不是，已有 514/515 图片资源及译图。
- “图片压缩解出来就错”：现有离线及运行时解压块检查未支持；实际抓到的是后续复制前覆盖。
- “hook 代码被壁画覆盖”：兼容现场的 hook 区、selector/decoder/value-width 跳转和字体描述符与盘内构建逐字节一致，完整 DRAM 载荷也匹配。但这只能排除字节覆盖，不能排除 hook 语义/ABI/副作用错误。
- “旧 ID538 loader 单独导致”：新独立 ZZCN 目录、file id=2 的兼容版也复现。
- “CD loader 重入”：最新启动监视中真正加载入口仅一次、finish 1046 次，未出现加载尚未完成又嵌套进入。证据 `compat-startup-loader-monitor.json`。
- “零指针回退/改同步复制就完整解决”：尚未验证，可能只是遮盖两个下游症状。未做这些生产修改。

## 当前重点假设（未证实）

CD→DRAM hook 在游戏 GFS 已初始化后，发 `0x483C` Reset Selector，清空全体 CD 缓冲和过滤条件/输入连接，再读载荷并恢复目录；没有保存恢复完整的原生 GFS/CD 状态。

本机 Ymir 源码 `libs/ymir-core/src/ymir/hw/cdblock/cdblock.cpp` 的 `CmdResetSelector()` 确认 0x3C 清全部 buffer partitions、filter conditions、filter inputs/CD connection。此事实提示应查原生库缓存的扇区/分区/传输描述符是否与硬件状态失配，**目前没有足够运行时证据证明它就是根因**，更不能据此直接改 loader。

其他尚未证实的方向：额外事件回调与主循环并行推进的状态/时序；hook 对 SR.T 等调用状态的影响。不要把这些猜测写成结论。

## 镜像与构建状态

### 已复现的汉化候选

`D:\CN\DarkSavior-CNTool\output\translated-compat-20261020\Dark Savior translated-compat-20261020.cue`

对应资源树 `temp/extracted/translated-compat-20261020`、报告 `temp/build-report-compat-20261020.json`。本轮没有改动其内容。

旧完整汉化在 `output/translated-full-cd-dram/`，同样已复现。

### 今晚生成但停止的图片隔离测试

按项目对构建规则修改后的测试授权，新增临时诊断 manifest，仅把 PROGRAM.514/515 的编辑 PNG 反写进原版资源树，用于区分图片与汉化代码影响。

- manifest：`temp/debug/crash-20261104/wall-image-only-build.json`。
- 编辑暂存：`temp/debug/crash-20261104/wall-only-edits/`。
- 重建资源树：`temp/extracted/wall-image-only-20261105`。
- 构建报告：`temp/debug/crash-20261104/wall-image-only-build-report.json`。
- CUE：`D:\CN\DarkSavior-CNTool\output\wall-image-only-20261105\Dark Savior wall-image-only-20261105.cue`。
- 数据 BIN：同目录 `Dark Savior wall-image-only-20261105 (Track 1).bin`。
- 音轨 BIN：同目录 `Dark Savior wall-image-only-20261105 (Track 2).bin`。
- 源树比对只发现 514、515 两个文件不同，无新增文件。
- `tools/verify.ps1` 通过：数据 50120 扇区、音轨 115505 扇区，音轨 SHA256 `D14E0109733CEF9EB1B6BFF0A051D602965D0C4747B53C2E1C19489C97E6ED50`。
- 最终 BIN 内 004、507 与原版一致，514、515 与暂存树一致。验证脚本/记录：`validate_wall_only_disc.py`、`wall-only-disc-validation.json`，均在本证据目录。
- 启动日志：`temp/debug/launches/ymir-vdp1-20261105-010626.log`。
- **没有完成壁画运行测试，不能记录为正常或异常。** 用户指出不要继续反复测原版，此测试已停止，不要明天默认要求用户继续这条路径。

## 停工时进程与连接状态

- PID3004 汉化故障实例的证据已封存，此前已正常关闭。
- PID12504 是上述图片隔离版，停止时 paused、图片采样数=0；已清理断点、监视点、RPC 客户端并正常关闭。
- 停工检查未见运行中的 ymir-sdl3 进程。没有可直接继续使用的旧 pipe。
- 最终隔离会话记录：`temp/debug/crash-20261104/wall-only-session-final-12504.json`。
- 明天新启动仍须全文读取 `docs/ymir-invocation.md`，用正式 launcher、完整 CUE、同一 profile，并重新核验 ready/status、进程/路径及新 pipe。不要猜 PID，不要复用旧断点状态。
- 执行文件：`D:\CN\Ymir-src-VDP\out\build\Full-x86-64-AVX2-MSVC-Release\apps\ymir-sdl3\ymir-sdl3.exe`。

## 明天继续的顺序

1. 先读本交接及最新汉化故障证据，不再重复原版正常性验证。
2. 对照 GFS 请求、段传输描述符及误写调用栈，明确“请求 507，为何从 FIFO 拿出目录扇区”的最早可监视位置；尽量先用现有内存、原始日志、源码完成分析。
3. 只在有具体上游断点、能回答新问题后启动已复现的汉化候选；由用户正常读档。不要再以捕捉同一个零指针作为整轮测试目标。
4. 若要验证 CD loader 状态副作用，需比较它进入前/退出后的原生库缓存与 CD 连接/分区状态，或做有明确判据的诊断；恢复目录不等于恢复全部 CD/GFS 状态。
5. 找到具体破坏点后再改生产代码。每次代码/构建规则修改按 AGENTS 要求重建资源树和完整 BIN/CUE、运行 verify、关闭旧镜像实例、复用 profile 启动新镜像验证。
6. 验收应包括壁画全程图片、结束后至少一次正常对白及后续钥匙/道具操作；未测过的内容必须注明。

## 工作区保护

本轮未修改生产脚本、汉化文本或图片。`git status` 中已有用户修改：`work/translation/program5xx/PROGRAM.507.txt`，必须保留，不要覆盖或回退。
新增的是本交接文档、temp 下诊断文件，以及上述 output 测试镜像。仅修改文档不需重新打包。

`temp/debug/inspect_sh2.py` 可用于反汇编：默认原生 004 基址是 **0x00292000**；使用 RAM dump 要显式确认其基址，不能误用 0x00290000。所有 shell 操作用 pwsh，首行 `$ErrorActionPreference = 'Stop'`，文本读写显式 UTF8。

## 随 Git 携带的交接资料

本次交接提交另含 [关键事件摘要](wall-mural-crash-evidence-20261105.md)，以及 `tools/debug/fixtures/wall-mural-20261105/` 中的 BUP 和原始备份 RAM。另一台电脑可以直接查看证据、导入正常存档，不必重新完成原版正常性对照。

`temp` 原始 RPC 日志、完整内存转储、`output` 镜像和本机 Ymir 工程不随 Git 传输。需要使用上述已测试的旧兼容镜像做精确对照时，要另行复制对应完整 CUE 和两条 BIN；重新构建当前源码不保证逐字节复现 10/20 的旧产物。

本次提交也保留了用户已有的 PROGRAM.507 记录0903换行修改。它不是本次根因修复，尚未纳入本文提及的旧镜像运行验证。仅提交现有文本改动，没有执行新的生产资源修改。
