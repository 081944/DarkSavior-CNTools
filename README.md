# Dark Savior 汉化工具

这是《Dark Savior》（世嘉土星版）的资源提取、文本/字库编辑和汉化镜像生成工具。项目针对日版双轨 BIN/CUE，能够从原盘导出已支持的文本、字库和图片，合并译文及编辑资源，最后生成可在实机或模拟器中运行的完整汉化 BIN/CUE。

当前汉化方案保留原版资源结构，把中文文本和扩展字库放入 `ZZCN/ZZCN.BIN`，由游戏初始化 hook 通过 CD Block 载入 DRAM。DRAM 运行时基址为 `0x22400000`。历史版本已验证 1MB 和 4MB 扩展卡；2026-10-20 的新加载器已获用户确认，可在独立 YabaSanshiro 和 RetroArch 的 YabaSanshiro 核心运行。Yabause 核心仍有黑屏待查，本轮 Ymir、Beetle 回归尚待确认，见 [兼容性及弃用说明](docs/cd-dram-compatibility.md)。

## 1. 依赖与环境

项目面向 Windows，依赖分为以下几类：

| 依赖 | 用途 |
| --- | --- |
| Python 3.10 或更高版本 | 资源导出、文本编译、字库生成、镜像构建辅助脚本 |
| `Pillow` | 字库栅格化、图片导入和图片校验 |
| `pycdlib` | 创建数据 ISO |
| PowerShell | 执行提取、重建和校验脚本 |
| .NET Runtime 5.0 x64 | 运行 Sega Saturn Patcher 的 CLR 命令行工具 |
| Sega Saturn Patcher | 从 BIN/CUE 提取文件、转换数据轨并生成 BIN |
| Ymir，可选 | 模拟器启动和调试验收 |

Python 依赖记录在 [requirements.txt](requirements.txt) 中。使用系统 Python 安装：

```powershell
py -3 --version
py -3 -m pip install -r requirements.txt
```

打包流程还要求系统 PATH 中可以直接找到 `dotnet`：

```powershell
dotnet --info
```

Sega Saturn Patcher 的 CLR 入口应位于：

```text
tools/debug/SegaSaturnPatcher/CLR/CLR.dll
```

Ymir 不是资源构建的必要依赖，只用于运行验收。Ymir 的 profile、BIOS、备份内存和调试规程见 [Ymir 前置检查](docs/ymir-invocation.md)。

### 需要自备的文件

仓库只放源码、译文和校对数据。原盘、Sega Saturn Patcher、四款开源字体和 BIOS 都不入库，克隆后必须自行补齐，文件名和放置位置见 [自备文件清单](docs/自备文件清单.md)。补完先自查：

```powershell
py -3 .\tools\check_assets.py
```

该脚本只读，缺必需文件时列出路径并以 1 退出。

## 2. 使用方式

### 准备原盘

将日版原盘的完整 CUE 和两条 BIN 放入 `input/original`，默认文件名为：

```text
input/original/Dark Savior (Japan).cue
input/original/Dark Savior (Japan) (Track 1).bin
input/original/Dark Savior (Japan) (Track 2).bin
```

原盘必须包含 MODE1/2352 数据轨和带 INDEX 的 AUDIO 音轨。不要只把数据 BIN 当作 CUE 使用。

首次提取资源：

```powershell
pwsh -NoProfile -File .\tools\extract.ps1
```

默认输出到 `work/extracted/original`。提取依赖 Patcher 和系统 `dotnet`。

### 导出资源

从项目根目录运行：

```powershell
.\export_resources.bat
```

也可以直接调用 Python 工具：

```powershell
py -3 .\tools\export_game_resources.py --source .\work\extracted\original
```

导出的文本和元数据位于 `work/text`，原版字库校对输入位于 `work/fonts/original`，原图包位于 `work/imageori`。导出程序不会覆盖已有人工编辑目录。

### 编辑和生成汉化镜像

译文输入位于 `work/translation`，编辑图片位于 `work/imageedit`，人工字形映射位于 `work/fonts/proofread`。当前正式配置是：

```text
work/manifests/translated-full-cd-dram.json
```

一键生成资源树、BIN/CUE 并校验：

```powershell
.\build_translation.bat
```

这个入口依次执行：

1. 生成 `temp/extracted/translated-full-cd-dram`；
2. 回写文本、字库和图片；
3. 生成完整双轨 BIN/CUE；
4. 校验 CUE、轨道扇区数和音轨 SHA256。

最终镜像位于：

```text
output/translated-full-cd-dram/
```

启动或烧录时使用其中的完整 `.cue`，不要直接选择单独的数据 BIN。构建报告位于 `temp/build-report-latest.json`。

上述是默认构建输出路径；目录名不能代表其中镜像的加载器版本。2026-10-20 的兼容性测试镜像另存于 `output/translated-compat-20261020`，对应报告为 `temp/build-report-compat-20261020.json`。已存在的旧镜像不会随代码或文档更新而自动改变；下次执行默认构建才会将当前实现写入默认输出。

运行测试：

```powershell
py -3 -m unittest discover -s tools/tests -v
```

完整的编辑规则、构建参数和输出约束见 [汉化生成](docs/translation-build-workflow.md)；资源目录和模块结构见 [资源结构](docs/program-resource-model.md)。

## 3. 原版文本与字库逻辑

### 3.1 模块和地址空间

原版不是把全部文字集中放在一个文件中，而是由常驻的 `PROGRAM.004` 引擎和多个场景/存档模块共同完成：

| 区域 | 作用 |
| --- | --- |
| `PROGRAM.004`，运行时约为 `0x00292000` | 常驻文本解码器、字库描述表、绘制调用和名称/物品处理 |
| `PROGRAM.507/508/509/517`，通常位于 `0x002C0000` | 场景对话的 selector 表和压缩文本记录 |
| `PROGRAM.506` | 存档界面专用文本和 16×16 字库 |

文件名本身不是格式保证；一个 PROGRAM 文件可以同时包含代码、脚本、文本、图块和调色板。模块基址必须按所属程序判断，不能把不同文件中的同一个文件偏移直接相加。

### 3.2 5xx 对话的调用和解码

`PROGRAM.507/508/509/517` 的对话记录有相同的总体模型：

1. 程序先在文件头读取 selector 表指针。selector 表由大端 u16 bank 偏移组成，每个 bank 最多对应 256 条记录。
2. 脚本给出 selector 编号，程序根据 bank 和记录偏移找到一条以字节长度开头的变长码流。
3. `PROGRAM.004` 的状态相关 codebook 逐位读取码流，沿树转移状态，直到得到一个逻辑 token 或控制值。
4. 控制值负责换行、对白开始、对白结束等操作；普通 token 则进入字库路由和字形读取流程。
5. 渲染器根据当前字体描述符找到位图、advance/字距信息，把字形按当前光标位置绘制到画面，并更新下一字的绘制位置。

原版 codebook 输出的是 10-bit 逻辑值。码流采用变长编码，是为了在有限的光盘文件和内存空间中压缩高频文本；selector 又把大量记录按 bank 分组，便于脚本用小编号快速定位，而不需要为每条记录保存完整地址。

### 3.3 原版字库路由

`PROGRAM.004` 的描述表位于文件 `+0x15908`，每项大小为 `0x14` 字节。描述符提供字形位图起点、结束位置和 advance 等信息。原版主要使用两套不同尺寸的 1bpp 字库：

| 字库 | 尺寸和布局 | 原版 token 范围 | 主要用途 |
| --- | --- | --- | --- |
| font-00 | 11×13，连续位打包 | `0x21..0x309` | 对白、名称及共享文本 |
| font-01 | 11×11，连续位打包 | `0x21..0xFD` | 物品、菜单及指定 5xx 文本 |

字体选择不是单纯由文件名决定。物品通常使用 font-01；指定 selector、共享文本和部分前缀记录会路由到 font-00。font-00 和 font-01 的尺寸不同，是因为对白与菜单的显示区域、行高和字距要求不同，不能把所有 token 直接塞进一套字库。

`PROGRAM.004` 的名称和物品固定文本使用固定宽度的 10-bit token 记录，和 5xx 的变长 selector 码流不是同一种存储格式。名称表从 `+0x2838F` 开始；“是/否”等固定项目也要按独立槽位处理。

`PROGRAM.506` 是另一个例外：它使用独立的 16×16、4bpp、列序字库和独立的字符串表，不能套用 `PROGRAM.004` 的 codebook 或字库布局。

### 3.4 原版为什么采用这种结构

这种设计同时满足了几个限制：

- 通过变长 codebook 压缩对话，减少光盘读取量和常驻内存占用；
- 用 selector/bank 组织大量记录，让脚本可以快速索引文本；
- 用不同字体描述符适配对白、菜单和存档界面不同的像素尺寸；
- 将场景模块维持在固定大小，避免文本增长破坏模块尾部的图片、目录和未知数据；
- 让常驻 `PROGRAM.004` 复用同一套解码和绘制代码，而不是每个场景重复实现。

更细的字段、文件边界和控制值说明见 [文本、字库和 DRAM 载荷](docs/text-font-formats.md) 和 [资源结构](docs/program-resource-model.md)。

## 4. 汉化版的修改方式与原因

### 4.1 总体原则

汉化版不把译文直接覆盖回原版资源，而是以原盘提取树为只读来源，复制需要修改的文件，经过编译器和结构校验后生成新的资源树。未识别区域、原音轨、CUE 的 INDEX 布局和未涉及的资源保持原样。

这样做的原因是原版文件包含代码、文本、图片、目录和保留区混合布局。只要扩大一段文本而没有同步修正后续指针，就可能覆盖图片或让脚本跳到错误地址。因此项目把“译文可编辑”和“原版二进制布局不可破坏”作为两个独立约束。

### 4.2 文本和字库扩展

汉化版的主要修改分为四层：

1. **译文编译**：保留原记录编号、原文、偏移和容量约束，只替换译文字段；控制码、换行和名称标记按规则重新编码。
2. **字形分配**：根据实际译文生成 font-00/font-01 的有效 glyph map 和分配表。中文 glyph 使用对应字体描述符的尺寸和 advance，不把 font-00、font-01 或 506 的布局混用。
3. **codebook 扩展**：原版 10-bit 逻辑 token 不足以容纳当前中文字符集合，正式方案将 `PROGRAM.004` 的逻辑状态扩展到 `0x800` 个状态，使用 11-bit 值域，最大 token 为 `0x7FF`。
4. **固定格式回写**：名称、物品、004 固定文本和 506 存档界面分别使用各自的回写器，保留原版固定槽位和专用字库限制。

### 4.3 为什么把文本和扩展字库放到 DRAM

四份 5xx 完整文本表的译文通常比日文更长。若直接在 `PROGRAM.507/508/509/517` 的原文件中增长记录，可能覆盖文件尾部的图片或其他未知数据；如果强行压缩，又会破坏 selector bank 和脚本引用。

因此汉化版采用以下方案：

- 仍保留四个 5xx 文件的代码和稳定入口；
- 把扩展字库、11-bit codebook 和四份完整 selector 表放进 CD 上新增的 `ZZCN/ZZCN.BIN`；
- 在 `PROGRAM.004` 的初始化入口加入 CD Block loader，把该文件读入 DRAM；
- 把解码器、selector 指针和字库描述符切换到 DRAM 中的扩展数据；
- 原版资源文件只保留必要的 hook 和兼容入口，避免改动尾部图片和未确认区域。

当前载荷基址和布局为：

| 项目 | 地址/偏移 |
| --- | --- |
| DRAM 基址 | `0x22400000` |
| 载荷数据起点 | `0x22400100` |
| 字库数据偏移 | header 中的 `0x100` |
| codebook 默认偏移 | `0x10000` |
| 卡识别寄存器 | `0x24FFFFFF` |
| 1MB DRAM 卡 ID | `0x5A` |
| 4MB DRAM 卡 ID | `0x5C` |

2026-10-20 兼容候选构建中的 `ZZCN.BIN` 载荷为 204800 字节（100 个扇区），低于 1MB DRAM 容量；实际大小以本次构建报告为准。1MB 与 4MB 卡都使用 `0x22400000` 映射。缺少两种支持卡时，游戏显示：

```text
  未发现1MB或4MB DRAM卡
请安装后重新开始游戏
```

历史版本的地址映射、两种卡型兼容性和提示路径已经过实机验证；新加载器的分项验收状态见前述兼容性文档。`0x02400000` 是 `0x22400000` 对应的物理总线地址，运行时代码使用后者的未缓存映射。

当前加载器从 `0x25818000` 进行 32 位 FIFO 读取，并以 32 位写入 DRAM，每个 2048 字节扇区复制 512 次，不做 `swap.b`。每次取扇区前通过 `Get Sector Number`（`0x5100`）查询分区 0 的实际扇区数，命令响应读取 CR4 确认，并等待相应的 ESEL、DRDY、EHST、EFLS 事件。读取独立目录 `ZZCN` 后恢复 `D_SAVIOR`，目录编号由构建器计算。

旧的标准窗口 16 位读取、`0x25890000` 16 位读取、`D_SAVIOR/ZZCN.BIN` 大编号布局及仅等待 CSCT 的循环均已弃用；各自的失败原因及替代方式见[弃用方案对照](docs/cd-dram-compatibility.md#已弃用的加载方式)。

### 4.4 汉化版为什么这样改

这个改造同时解决了三个问题：

- 中文字符数量超过原版可安全复用的字形槽位，需要新的 glyph 分配和 11-bit token；
- 中文译文长度增长，不能继续依赖 5xx 文件原有的固定尾部空间；
- 1MB DRAM 已足以容纳当前载荷，4MB 卡也可以使用相同的地址和代码路径，不需要为两种容量维护两套资源格式。

最终结果是：原版的脚本调用方式、控制码语义和绘制框架仍被保留；只有 codebook、字库数据、selector 表和相关指针被扩展或重定向。这样可以最大限度减少对原版常驻程序和场景资源的修改范围。

## 相关文档

- [文档索引](docs/README.md)
- [资源导出流程](docs/export-workflow.md)
- [汉化生成流程](docs/translation-build-workflow.md)
- [文本、字库和 DRAM 载荷](docs/text-font-formats.md)
- [CD→DRAM 兼容性与弃用说明](docs/cd-dram-compatibility.md)
- [资源结构](docs/program-resource-model.md)
- [Ymir 前置检查](docs/ymir-invocation.md)
- [Ymir 验证](docs/ymir-debug-workflow.md)
