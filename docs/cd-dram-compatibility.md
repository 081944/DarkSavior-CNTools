# CD→DRAM 当前加载方式与兼容性（2026-10-20）

本文是当前加载方式、弃用原因和运行验收状态的统一记录。实现对应 `tools/extend_program004.py` 的 `_build_cd_dram_hook`、`tools/build_game_translation.py` 的 `iso_file_ids`，正式配置为 `work/manifests/translated-full-cd-dram.json`。保留的旧镜像不会因源码更新自动变化；本轮测试使用下文明确列出的兼容候选 CUE。

## 证据与边界

2026-11-05 构建修正：保留原盘根目录编号、DS_CDDA 的外部音轨记录及三个 `_*PR7.TXT` 条目，
新增 ZZCN 追加在原条目之后，目录 ID=10、载荷 ID=2、恢复 D_SAVIOR ID=4。
MODE1/2352 转换改为逐扇区编码，避免 Patcher CLI 重排目录和清零 CDDA 记录。
最终 `output/translated-wall-rootfix-v2-20261105` 镜像在本机 Ymir 正常读档完成壁画及后续流程，
用户确认到达下一个存档点且一切正常；507 恢复区 65536 字节与构建树完全一致。
具体镜像哈希、运行证据与覆盖边界见 [壁画修复与回归](wall-mural-next-steps-20261105.md)。
下文 2026-10-20 的镜像编号和结果保留为历史记录，不代表本次修正后的目录布局或跨模拟器验收结果。

用户提供源码：`D:\tools\yabasanshiro-1.20.46-9a0c56\yabasanshiro-1.20.51`。
本机独立程序目录版本为 1.20.46；RetroArch 现有 YabaSanshiro 核心窗口报告 `v3.4.2 09ed8e5`。
源码版本与两个运行程序不完全相同，因此下面描述的是对照源码确认的实现冲突。用户已确认本轮候选在这两个 YabaSanshiro 程序中可以运行；其他目标的验收状态单独列出，不能只凭源码推断全部通过。

1. `yabause/src/cs2.c:281` 的 `Cs2ReadWord` 没有 `0x90000` 或 `0x18000` 扇区读取分支，未实现地址读取返回 0。旧汉化 loader 用 `mov.w @0x25890000`，因此这份实现不会返回载荷字节。
2. `cs2.c:469` 的 `Cs2ReadLong` 在 `case 0x18000` 读取大端 32 位数据，推进 `datatransoffset` 及 `cdwnum` 各 4 字节。这是本次选择的传输方式。
3. `cs2.c:3219` 的 `Cs2ReadFile` 直接用 `fileinfo[rffid]`；`cs2.h` 的 `MAX_FILES` 为 256。旧载荷 File ID 为 538；`Cs2ReadFileSystem` 分页时将实际条目放在缓存的索引 2 起，并记录 `curdirfidoffset`，但 `Read File` 未扣除该偏移。直接使用 538 会越出目录缓存边界。
4. `cs0.c` 的 `DRAM32MBITCs0Read/Write*` 覆盖物理 `0x02400000..0x027FFFFF`，与汉化未缓存别名 `0x22400000` 对应。卡 ID 0x5A/0x5C 也存在。因此当前证据指向 CD→DRAM 的读取端，不要求移动 DRAM 基址。
5. `Cs2ReadWord` 读取 CR4 会清除 `_command`；`Cs2ResetSelector` 的 CMOK 与 ESEL 存在分开的时序。loader 补充响应确认、选择器完成、传输就绪及主机传输完成等待。
6. CSCT 是扇区到达事件，不能等同于缓冲区非空；其他命令清除 HIRQ 时，缓冲区可能已经积累多个扇区。`Cs2GetSectorNumber`（`cs2.c:2630`）在 CR4 返回分区中的实际扇区数。loader 每次取扇区前查询分区 0，避免文件已读完、缓冲区仍有数据却收不到新 CSCT 的情况。

历史 Beetle 修复说明：标准数据窗口上的 **16 位** 读取会消耗两个 FIFO 半字，旧实现因此改用了 `0x25890000`。本次改为标准数据窗口上的 **32 位** 读取，同时保存整个长字；不能只把旧地址改回去而仍保留 16 位循环，也不能追加 `swap.b`。

## 当前加载流程

- 独立小目录 `ZZCN/ZZCN.BIN`，文件 ID=2，避免 `Read Directory` 分页；新根目录在原条目后追加。
- `0x25818000`，`mov.l` 读、`mov.l` 写，每扇区 512 次。
- 读取 CR4 确认响应，等待 ESEL/DRDY/EHST/EFLS。
- 用 Get Sector Number 查询缓冲区，包含零扇区重试和超时；不再把 CSCT 事件作为缓冲区非空的依据。
- 读完恢复 `D_SAVIOR` 目录；保持先前汉化镜像的根目录编号、原游戏目录内的文件编号和 DRAM 数据布局。
- 构建器拒绝需要分页的载荷和非 4 字节对齐的目标。

正常首次加载按以下顺序执行；若完成标记已命中，则跳过复制并进入原初始化及指针重定向路径：

1. 保存 PR、SR 和 R0..R10；识别 1MB/4MB 卡，检查完成标记。
2. Abort File（`0x7500`）、Reset Selector（`0x483C`，等待 ESEL），设置过滤器、2048 字节扇区及 CD 连接。
3. 从根目录进入 `ZZCN`，每次 Change Directory（`0x7000`）后等待 EFLS；Read File（`0x7400`）读取载荷。
4. 每次取扇区前发 Get Sector Number（`0x5100`），读取 CR4 中的分区 0 实际扇区数；若为零则有限重试。
5. Get And Delete Sector Data（`0x6300`）请求一个扇区，等待 DRDY；从 `0x25818000` 连续读取 512 个大端长字，并完整写入 DRAM。
6. End Data Transfer（`0x0600`）后等待 EHST，再处理下一扇区。各命令先等 CMOK，再读 CR4 确认响应。
7. 全部扇区复制后，经根目录恢复 `D_SAVIOR` 并等待 EFLS，再写入完成标记。恢复保存状态，调用原初始化，随后重定向解码器表指针并返回。字库描述符已由构建器预先设置。

HIRQ 等待及空缓冲区轮询均有次数上限；超时会转入 `finish` 路径，不会写入本次完成标记，也不代表复制成功。当前实现的完成标记使用构建 CRC 常量，运行时没有重新计算载荷 CRC。

## 已弃用的加载方式

下列旧说明仅作历史依据，不再作为当前构建或修改建议；历史实现可从 Git 查询。

| 旧方式 | 弃用原因 | 当前替代方式 |
| --- | --- | --- |
| 标准数据窗口上的 16 位 FIFO 循环 | 历史 Beetle 调查中一次读取会消耗两个半字，而循环只保存一个，造成载荷丢半字 | `0x25818000` 的 `mov.l` 读取和 `mov.l` 写入，每扇区 512 次，完整保存长字 |
| `0x25890000` 的 16 位 FIFO 循环 | 曾用于绕过 Beetle 的半字问题，但提供的 YabaSanshiro 源码未实现该读取分支，无法满足跨模拟器要求 | 同上；不能只换地址而保留 16 位循环，也不追加 `swap.b` |
| `D_SAVIOR/ZZCN.BIN`，File ID=538 | 对照源码的 `Read File` 直接索引 256 项缓存，未扣除目录分页偏移，538 超出缓存范围 | 独立目录 `ZZCN/ZZCN.BIN`，载荷 File ID=2；目录 ID 由构建器计算 |
| 每扇区只等新的 CSCT 事件 | CSCT 表示扇区到达事件；事件可能已被其他命令清除，但缓冲区仍有扇区，后续不一定再产生到达事件 | 每次取扇区前用 `0x5100` 查询实际扇区数，包含零扇区重试及超时 |
| 只等 CMOK，省略 CR4 确认及各阶段完成事件 | 对照实现用 CR4 读取确认命令响应，CMOK 也不等同于选择器、目录或主机传输阶段全部完成 | 读取 CR4，并按命令阶段等待 ESEL、EFLS、DRDY、EHST |
| 加载载荷后不恢复游戏目录 | 游戏后续按数字 File ID 读取资源，目录上下文和排序变化会影响文件定位 | 新目录排序在现有重建条目之后，构建器计算目录 ID，复制后恢复 `D_SAVIOR` |

早期 P001 carrier、分段载荷和延后字库装载分支保留用于历史探针兼容，正式配置已统一到 `source_mode=cd_file`。当前字库、码表及四份 selector 表由同一个独立载荷维护，不能照旧探针把它们拆回临时模块或切换源模式。

## 运行验收状态

以下状态截至 2026-10-20，区分本轮候选和历史加载器：

| 目标 | 本轮候选结果 | 证据与边界 |
| --- | --- | --- |
| 独立 YabaSanshiro | 用户确认可以运行 | 本机独立程序；不等同于所有版本或全部场景验收 |
| RetroArch / YabaSanshiro | 用户确认可以运行 | 与独立程序分别测试 |
| RetroArch / Yabause | 黑屏待查 | 已取得黑屏存档；实际卡点见下文，等待同核心原版对照 |
| Ymir、RetroArch / Beetle | 本轮回归尚待确认 | 用户此前确认旧加载方式可运行，不能代替本轮验收 |
| 实机、1MB/4MB 卡 | 本轮回归尚待确认 | 映射和卡型有历史验证，新加载器验收单独记录 |

本机 RetroArch 的 4MB 选项键值不同：YabaSanshiro 为 `yabasanshiro_addon_cart = "4M_extended_ram"`；Yabause 为 `yabause_addon_cartridge = "4M_ram"`。不能将一方的选项值照搬到另一核心。Ymir 使用启动规程指定的 DRAM 32Mbit profile。

## 验证与用户测试

静态测试执行实际生成的 SH-2 扇区循环，核对所有 2048 字节及目标尾部哨兵；还执行完整的 100 扇区循环，在 CSCT 始终为零、最初三次查询为空的条件下核对全部 204800 字节。该测试模拟命令响应与 FIFO，不等同于真实模拟器验收。另构建小型 ISO，独立检查预测目录 ID 与实际目录顺序、原条目编号保持一致。已有缺卡提示测试继续执行。

新镜像单独输出到 `output/translated-compat-20261020`，保留先前的正式镜像；报告为 `temp/build-report-compat-20261020.json`。
完整 CUE：`D:\CN\DarkSavior-CNTool\output\translated-compat-20261020\Dark Savior translated-compat-20261020.cue`。
盘内核对记录：`temp/compat-image-validation-20261020.json`；单元测试记录：`temp/compat-unit-tests-20261020.log`。
盘内核对会对比旧汉化镜像的根目录编号及原盘 `D_SAVIOR` 的全部文件编号，直接从最终 MODE1/2352 BIN 读取载荷和 PROGRAM.004，与构建树逐字节比对。既有 ISO 构建器会略去原盘的 `DS_CDDA` 和 `_*PR7.TXT` 根条目；这是先前汉化重建已存在的行为，因此不将根目录编号描述为与原盘完全相同。
按用户最新要求，由用户加载并推进游戏，代理不启动模拟器代测。用户已确认独立 YabaSanshiro 和 RetroArch 的 YabaSanshiro 核心可以运行；RetroArch 的 Yabause 核心仍黑屏，调查见下节。本轮候选在 Ymir、Beetle 上的回归结果尚未单独确认。

最终离线验证已通过：70 项单元测试全部通过；安全补丁区域剩余 68 字节；载荷 204800 字节/100 扇区，SHA256 为 `3bccba5a551b0cdd49a6a5bc8fda623ba50d5798eda855eff5786c92d87ca9b2`。最终 BIN 中的 PROGRAM.004 与构建树一致，SHA256 为 `8f826952f8389ca73e2c5a9207fe0415828e893c67e78645017542cfe3d7fd39`。目录 ID=6、载荷 ID=2、恢复目录 ID=3；D_SAVIOR 的 538 个目录记录与原盘顺序一致。CUE 校验通过，数据轨 50120 扇区、音轨 115505 扇区，音轨 SHA256 与原盘一致。

后续优先完成 Yabause 同核心原版对照，并补充本轮候选在 Ymir、Beetle 及实机上的回归。使用完整 CUE、4MB 扩展卡，冷启动，禁用自动加载旧即时存档。多次按 Start，进入开场游戏场景，观察是否黑屏、是否显示中文、字形有无交换/缺字、下一场景读盘是否正常。Logo/标题画面不算通过。

此版本仍沿用原先的完成标记方案：marker 是构建 CRC 常量，运行时没有重新计算整份载荷 CRC。不能以 marker 存在证明传输内容逐字节正确，后续内存比对或真实中文场景验证仍然必要。

## Yabause 黑屏存档调查

用户在 2026-10-20 21:21:16 保存了 `D:\tools\RetroArch-Win64\states\Yabause\Dark Savior translated-compat-20261020.state`。只读解压到 `temp/debug/yabause-black.rawstate`；分析记录为 `temp/debug/yabause-black-findings.json`。当前游戏选项为 `yabause_addon_cartridge = "4M_ram"`，存档中的卡类型也对应 4MB DRAM。

- 主 SH-2 的 PC 为 `0x06011B20`，位于原游戏地图/角色边界查询循环。内存中 `0x06011ACC..0x06011B61` 的 150 字节与原版 `PROGRAM.002` 偏移 `0x5ACC` 完全一致。这一时刻 CPU 没有停在汉化 CD→DRAM 传输循环中。
- GBR 为 `0x060DF100`；偏移 `0x40..0x4B` 的六个有符号半字为 `[-16, 72, -16, 16, 100, 16]`。原程序将两组范围端点逻辑右移 4 位，再相减加一，得到两个 `0xF0000002` 的初始扫描计数。存档中的 R2、R3 与此相符；R9 已在内层循环中递减。这说明存在异常庞大的扫描范围，但尚未确定负坐标出现及未被处理的上游原因。
- 最近的 CD 文件范围为 FAD `24254..24336`，对应 `PROGRAM.352` 的 83 个扇区；其 169628 字节在 `0x06080000` 与原盘资源、候选构建树完全一致。当前无活动数据传输，分区 0 为空。汉化载荷 `ZZCN.BIN` 的起始 FAD 是 `45720`，两者不同。
- Low WRAM 中汉化 hook 代码与候选构建匹配，但四个运行时表指针仍指向原生 `0x002BAEC4`。该快照没有证明表重定向已经完成，也无法仅凭这一点重建此前执行过程。
- 所对照的 libretro/Yabause 源码修订为 `8926b0c6c347f8c5c755911ddb0ac695420ffbf8`，不宣称与本机 DLL 完全对应。该源码的 CART 存档只写卡类型，没有序列化 DRAM 内容，因此不能从本份存档断言载荷在 DRAM 中是否完整。

仍待用户用同一 Yabause 核心冷启动原版日版 CUE，多次按 Start 推进到实际游戏，并保存对照存档。原版对照结果到达前，不将该黑屏定性为 CD→DRAM 加载器故障，也不据此修改已在 YabaSanshiro 通过的加载器。
