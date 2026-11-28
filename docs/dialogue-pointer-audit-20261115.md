# 对白乱码修复后的指针审计（2026-11-15）

本轮在已修复 `PROGRAM.004` 内嵌 `PROGRAM.517` 的镜像上补查其他入口。审计范围内未发现第二处同类漏改；这不是全游戏逐场景验收结论。本轮没有追加生产代码或资源修改。

## 全资源副本与旧地址扫描

- 扫描原版提取树中 544 个非音频文件，共 93,223,480 字节；排除调试侧文件。
- 四份对白资源以文件头、正文首/中/尾锚点查找副本，并逐字节确认完整副本。
- 另对本次构建实际修改的全部 12 个原文件，搜索其完整原版内容是否内嵌于其他文件。
- 唯一额外完整副本是 `PROGRAM.004 +0x2E000` 的 65,536 字节 `PROGRAM.517`，其 `+0x2E004` 已正确指向 `0x2242E4F0`。
- 扫描新构建中原 selector、初始状态、两套字体位图和字宽地址，均无旧地址残留；四处原码表字面量按设计由初始化 hook 在运行时改写，已独立回读验证。
- 同时搜索原地址加 `0x20000000` 的未缓存别名，未发现额外引用。
- 按第二个 header 指针识别出的 `PROGRAM.514/515` 另属图片容器：资源 ID `FF000000`、目录指针 `002C000C`，与 `scan_game_images.py` 的固定槽格式一致，不使用对白 codebook。
- 四个对白资源中正文以外的 `+0x0B2A` 字节 `002C2F04` 是 VM 的 `002C` 与 `2F04` 两个相邻字，不是指向正文的绝对指针；已结合现有 VM 解析规则复核，未执行全局字节替换。

## 四张 selector 表

| 资源 | DRAM 指针 | 记录数 | bank 数 |
| --- | --- | ---: | ---: |
| PROGRAM.507 | `0x2241AB64` | 1001 | 4 |
| PROGRAM.508 | `0x22422CFC` | 1179 | 5 |
| PROGRAM.509 | `0x2242AF50` | 422 | 2 |
| PROGRAM.517（含 004 副本） | `0x2242E4F0` | 515 | 3 |

四份独立资源仍各为 64 KiB，除 selector 字段外的前 64 字节 header 与原版一致。本轮从最终构建载荷重建虚拟码表，按构建报告实际的 1831 个状态、11-bit 叶值解析：全部 3117 条记录长度、token 数、消耗位数与构建报告一致，解码后重新编码逐字节相同；14 个 bank 起点和前三份资源的末尾边界字节全部正确。不能把配置的 `0x800` 容量误当成本次实际使用的状态数。

## 当前 Ymir 运行内存

复用 PID `11224`，EXE 为 `E:\Emu\Ymir-src-VDP\out\build\Full-x86-64-AVX2-MSVC-Release\apps\ymir-sdl3\ymir-sdl3.exe`。

CUE 为 `E:\HH\DarkSavior-CNTool\output\translated-full-cd-dram\Dark Savior translated-full-cd-dram.cue`，profile 为 `E:\HH\DarkSavior-CNTool\tools\debug\profiles\ymir-save-investigation-20260923`。每次会话核对实际进程命令行，并从 ready/status 开始记录 RPC。

- 004 加载基址是 **`0x00292000`**。四处码表入口 `0x00293A48 / 0x00294BB8 / 0x00294C1C / 0x00294C8C` 实际值全部为 `0x22412B5C`。
- 四处初始状态引用实际值全部为 `0x002BFBFE`，目标实际为 `030A`。
- font-00 位图/字宽为 `0x22400100 / 0x22407E8C`，font-01 为 `0x22408592 / 0x22409BBA`，均与本次报告一致。两个未搬移辅助表的首 16 字节也与原版一致。
- 主对白上下文 `0x002D0074` 的码表为 `0x22412B5C`，selector 为 `0x2242E4F0`，游标为 `0x2242F6D6`，位于同一张新 517 表内。
- 本轮等待解码器 continuation 50 秒未出现新的解码事件，因此不声称本轮又捕获了新一句对白；上述上下文和静态入口是实际内存回读。
- 先前已从冷启动捕获内嵌 517 指针写入和文本分发，并验证 204,800 字节 DRAM 载荷与本次镜像零差异。本轮没有加载旧即时存档。
- 结束时断点和监视点为空，RPC `exec.continue` 后确认 `state=running`，已释放连接。

### 旧证据更正

上一轮临时脚本 `final_validate_resident.py` 把槽位运行地址按 `0x00290000 + 文件偏移` 计算，所读取的四个槽位地址错误，不能作为入口验证证据。本轮使用正确基址 `0x00292000` 重新读取并断言四处入口。上一轮的完整 DRAM 比对与 selector 上下文读数不受此换算错误影响。

## 原始证据

审计脚本保存在 `temp/debug/rpc/audit_resource_pointers.py`、`audit_all_modified_copies.py`、`audit_built_old_addresses.py`、`audit_interior_references.py`、`audit_aliases.py`、`audit_selector_banks.py`、`check_pointer_audit.py`。

- `temp/analysis/pointer-audit-20261115/audit.json`
- `temp/analysis/pointer-audit-20261115/all-modified-copies.json`
- `temp/analysis/pointer-audit-20261115/built-old-address-occurrences.json`
- `temp/analysis/pointer-audit-20261115/selector-interior-references.json`
- `temp/analysis/pointer-audit-20261115/aliases-and-headers.json`
- `temp/analysis/pointer-audit-20261115/selector-bank-validation.json`
- `temp/analysis/pointer-audit-20261115/checked-summary.json`
- `temp/debug/live-11224/all-pointer-runtime-audit/{rpc.jsonl,result.json}`
- `temp/debug/live-11224/pointer-audit-finish/{rpc.jsonl,result.json}`
- 先前镜像全文件一致性、DRAM 载荷和 74 项测试分别见 `temp/debug/resident517-disc-validation-20261115.json`、`temp/debug/live-11224/resident517-final-validation/result.json`、`temp/debug/resident517-tests-20261115.log`。

该扫描覆盖未压缩副本、已知绝对地址及别名、selector bank/记录和当前运行时入口；未覆盖所有游戏场景、所有动态计算地址或未知压缩格式中的副本。原生截图和整段壁画/后续死机场景仍需实际验收。
