# 汉化生成

正式配置是 `work/manifests/translated-full-cd-dram.json`。当前路径把译文、font-00/font-01、506 专用字库和图片修改合并到新资源树，再构建完整双轨 BIN/CUE。

## 输入

| 输入 | 位置 |
| --- | --- |
| 原版提取树 | `work/extracted/original` |
| 004 名称、物品、直写译文 | `work/translation/program004-*.txt` |
| 439 声音测试译文 | `work/translation/program439/PROGRAM.439.txt` |
| 506/507/508/509/517 译文 | `work/translation/program5xx/PROGRAM.*.txt` |
| 原文目录与元数据 | `work/text`，由资源导出生成 |
| 人工字形映射 | `work/fonts/proofread` |
| 中文字体 | `work/fonts` 中配置引用的 TTF |
| 原图/编辑图 | `work/imageori` / `work/imageedit` |

文本保留编号、偏移、原长度和原文，只在第二个 `|` 后编辑译文。未知控制标记保留；`0x03`、`0x09` 及其参数必须按 `<0x03><0xNN>`、`<0x09><0xNN>` 成对保留，参数为 `0x00` 也不能写成 `\n`。`<0x06>` 或 `<0x13>` 后的 `<0x03>` 是前置控制的参数，不要误当成独立控制码。旧版 `<0x03>\n`、`<0x09>\n` 只作为兼容输入，新的导出和译文统一使用显式参数格式。
缺少原文目录时先按[导出流程](export-workflow.md)恢复；不能把译文覆盖回原文。
图片仅编辑复制出的 PNG，保持 P 模式、尺寸及色数上限。Logo等已确认本地8bpp页面允许色板变化，透明索引会自动归零；其他资源保持原色板、透明度和图块色板组。
相同资源的 conditional 与灰度视图共享像素索引，编辑其中一个即可，详情见[图片反写](generic-image-writeback.md)。

构建器自动生成字体分配表和有效 glyph map，不需要手工运行各字体模块。
font-00/font-01/506/439 分别用配置中的 12px/10px/16px/16px 字体，详细路由和位流见[文本与字库](text-font-formats.md)。439 使用自己的固定 16x16 4bpp 字库和 4 字节对齐文本槽，不经过 PROGRAM.004 或 506 的码表。

## 一键生成

运行根目录 `build_translation.bat`。它会替换配置指定的生成树，执行以下步骤：

```powershell
python tools/build_game_translation.py --manifest work/manifests/translated-full-cd-dram.json --replace-output --report temp/build-report-latest.json
python tools/report_image_import.py --report temp/build-report-latest.json
pwsh -NoProfile -File tools/rebuild.ps1 -SourcePath temp/extracted/translated-full-cd-dram -OutputDirectory output/translated-full-cd-dram -Name 'Dark Savior translated-full-cd-dram'
pwsh -NoProfile -File tools/verify.ps1 -CuePath 'output/translated-full-cd-dram/Dark Savior translated-full-cd-dram.cue'
```

单独逐步执行时，前一步退出码非零必须停止，不能打包失败构建留下的中间树。
`--replace-output` 只用于可再生构建输出，不能指向原版树或人工输入目录。

结果：`temp/extracted/translated-full-cd-dram`；镜像位于 `output/translated-full-cd-dram`，使用完整 `.cue` 启动。
`work/extracted` 只保留 `original`。`temp/extracted` 中的汉化树是可再生中间产物，清理后下一次构建会重新生成；正式译文、字体和图片编辑仍保存在 `work`。
构建报告为 `temp/build-report-latest.json`。原音轨和多 INDEX 布局保持，数据轨单独重建。

默认输出目录名沿用 `translated-full-cd-dram`，不表示加载器仍是旧版。2026-10-20 的兼容候选单独保存在 `temp/extracted/translated-compat-20261020` 和 `output/translated-compat-20261020`，报告为 `temp/build-report-compat-20261020.json`。保留的旧镜像不会随源码更新自动改变；执行上述构建流程才会生成采用当前加载器的新镜像。

## 图片构建

正式配置的 `image_assets` 会按原图根清单自动选择通用写入器；同样支持显式 `generic_image_assets`。
仅验证图片时：

```powershell
python tools/rebuild_game_images.py --source-root work/extracted/original --check --report temp/image-check.json
python tools/build_game_translation.py --manifest work/image-build.json --report temp/image-build-report.json
```

同一张图只应属于一个编辑输入配置。构建器在原版上核对像素修改，再合并进汉化树，已被字体/文本改过的重叠字节会报冲突。
压缩超容量、图块调色板组错误或不支持的色板/透明度修改会记录为警告，并只跳过对应图片；其他图片仍会继续构建。未知编辑 PNG、尺寸变化、源文件版本变化以及与前序构建冲突仍会直接停止。请在 `temp/build-report-latest.json` 的 `image_assets.warnings` 中检查跳过项。

## 载荷与验收

正式方案在 `ZZCN/ZZCN.BIN` 存放扩展字库、11-bit 码表和四份外置 selector 表，通过 CD loader 载入 DRAM。载荷大小以本次构建报告为准；2026-10-20 的兼容候选对应 204800 字节（100 个扇区），低于 1MB DRAM 容量。历史 loader 已验证 1MB（卡 ID `0x5A`）和 4MB（卡 ID `0x5C`）扩展卡。新兼容 loader 已获用户确认，可在独立 YabaSanshiro 和 RetroArch 的 YabaSanshiro 核心运行；Yabause 仍黑屏待查，本轮 Ymir、Beetle 回归尚待确认。
保留 `source_mode=cd_file`、`codebook_storage=dram_mirror`、`selector_dram.enabled=true`，不使用旧 carrier 探针。
CD loader 使用 `0x25818000` FIFO 的 32 位传输，每扇区复制 512 次，不追加字节交换。每次取扇区前用 `Get Sector Number`（`0x5100`）查询分区 0 实际扇区数，包含空缓冲区重试及超时。`ZZCN` 独立目录让载荷 File ID 为 2，避开目录分页差异；载荷目录和恢复用的游戏目录编号由构建器计算，读取后恢复 `D_SAVIOR`。状态等待包括 ESEL、DRDY、EHST、EFLS，命令完成后读取 CR4 确认响应。旧 16 位端口、大目录编号及仅等待 CSCT 的方案已弃用，原因见 [CD→DRAM 兼容性调查](cd-dram-compatibility.md#已弃用的加载方式)。
载荷 header 的 CRC 和复制完成标记来自构建时计算，运行时不重算整份载荷 CRC。验收要核对 DRAM 内容或实际中文场景，不能仅以完成标记作为传输正确的证明。
不要在生成资源树中写日志、反汇编数据库或报告，以免影响文件排序和数字 File ID。

```powershell
py -3 -m unittest discover -s tools/tests -v
```

测试需要原盘提取树，覆盖结构识别、004 对照、配色条件、图片反写、共享地图和输入拒绝规则。
按当前用户安排，运行测试由用户加载新 CUE、多次按 Start 推进到实际游戏后反馈；代理不自行启动模拟器。恢复代理执行 Ymir 验收时，仍须依照 [Ymir 前置检查](ymir-invocation.md)，复用已验证的 DRAM profile。
启动测试不等于所有文本和图片都完成游戏画面验收；实际译文、分页、字形与场景配色需在对应场景检查。
