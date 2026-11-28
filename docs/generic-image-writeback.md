# 通用图片导出与反写

工具只整理目前已经支持的资源，不再扩展格式推断。004专用导入/导出入口保持不变。
通用扫描v5在每个资源上记录`importable`、`writeback`或明确的`writeback_reason`。
保留原有色板依据和条件配色状态；可反写像素不代表最终场景色板已验证。

## 工作目录

- `work/imageori/`：通用扫描的原始图片包、清单和分析报告。
- `work/imageedit/`：只放需要修改的PNG，保持原始包内的完整相对路径。
- `work/image-build.json`：仅应用通用图片修改的构建示例。
- `temp/analysis/generic-image-writeback-validation/`：验证用图片、报告和重新导出的结果，不是正式编辑输入。

导出整个资源树（目标目录须不存在或为空）：

```powershell
python tools/scan_game_images.py --source-root work/extracted/original
```

原始包不要直接修改。把选定PNG复制到`edited`的相同位置，例如：

```text
work/imageori/PROGRAM.004/resident-status-00.png
work/imageedit/PROGRAM.004/resident-status-00.png
```

## 编辑约束与支持范围

所有图片保持PNG的P模式、尺寸和原色数上限。
已确认索引0透明、色板直接位于本文件的8bpp地图页面（包括Logo、标题文字、小Logo和GAME OVER）
允许修改或重排调色板。编辑软件将透明索引移到末尾也可以，写入器会交换像素索引和色板，恢复游戏的索引0透明规则。
只支持一个全透明索引，不支持半透明；没有PNG透明标记时沿用旧Logo写入器的索引0透明约定。
色彩按原版Color555编码，每通道取高5位，保留原色板bit15；只写入使用中的非透明颜色，未用项保持原值。
共享同一色板的多张编辑图须对用到的同一项给出相同颜色，否则报冲突；共享色板也会影响未编辑的引用页面，报告会列出影响范围。

其余资源仍保持调色板顺序和透明表，只编辑像素索引。不要转RGB/RGBA后自动量化，
也不要让编辑软件重排其调色板。同RGB颜色的两个索引也可能有不同用途。
固定每个4bpp图块的色板组；2bpp标签保持索引0–3。灰度图是索引预览，不把灰色写入游戏调色板。

| 已完成类型 | 反写行为 |
| --- | --- |
| 常驻UI资源族（004共146项） | 原始图块、线性2bpp、行/列排列4bpp、共享流切片及特殊尾部布局 |
| 普通尾部索引链 | 保持六字节头的尺寸/标志，反向排列图块，更新压缩长度 |
| PROGRAM.514/515 固定槽图片 | 使用已验证的5xx共用16色调色板和索引0透明，解析绝对指针表和六字节图片头，按原压缩槽容量反写列主序4bpp图块 |
| 精灵容器 | 原始4bpp或距离LZSS，保留描述符、终止符和原存储位置 |
| 五/六u32地图描述符 | 4/8bpp图块和地图反写；符合上述条件的8bpp页面支持本地色板反写；所有已识别共享地图一起校验 |
| 已验证无头页面 | 根据已核对地图、压缩方式和本地色板反写 |
| 位深歧义、未解决资源 | 保留查看/诊断，不允许反写 |

带`--conditional-`后缀的条件配色图可以作为同一资源的编辑视图，只取其像素索引，
不会写入它引用的公共色板。修改多个视图时必须一致；原样复制的视图不会抵消另一个视图的修改。
候选切片沿用现有源布局反写，仍保留场景含义未确认的标记。

共享直接图块/流会影响其他引用者，报告`affected_assets`列出已识别的受影响资源。
本地色板变更数记录为`palette_updates`，颜色受影响的页面列在`palette_affected_assets`。
共享地图采用精确图块复用和写时复制，保留未编辑页面。缺少图块容量时拒绝，
不会用相近图块替换编辑结果。尚未识别的运行时消费者不在这份影响清单中。

资源与文件均不扩容、不搬移；压缩结果大于原压缩数据占用时不会写入该图片，即使后面看起来有空白也不用。
压缩超限时会尝试对所有共享页面精确去重、紧凑排列图块，仍超限则跳过对应图片并记录警告；不会近似替换图块。
仅地图引用变化、解压数据未变时保留原压缩编码。没有像素或有效色板变化时整个资源文件保持逐字节相同。

## 预检、导入与构建

先预检全部修改，不写入游戏资源树：

```powershell
python tools/rebuild_game_images.py --source-root work/extracted/original --check --report temp/analysis/generic-images-check.json
```

需要把任何超限、调色板或其他可跳过错误视为失败时，使用严格快速检查：

```powershell
python tools/check_image_edits.py
```

检查通过返回退出码`0`；发现问题返回退出码`1`，并指出具体PNG或资源。默认报告写入
`temp/analysis/image-edit-check.json`，也可用`--report`指定路径。该脚本不生成资源树，也不修改原版文件。

生成独立的完整资源树（输出目录必须全新）：

```powershell
python tools/rebuild_game_images.py --source-root work/extracted/original --output-tree temp/extracted/translated-generic-images --report temp/analysis/generic-images-import.json
```

也可以使用已有翻译构建流程：

```powershell
python tools/build_game_translation.py --manifest work/image-build.json --report temp/analysis/generic-images-build.json
```

在已有翻译manifest中增加以下配置即可与文本等修改共用构建流程：

```json
"generic_image_assets": {
  "original": "work/imageori",
  "edited": "work/imageedit"
}
```

构建器先按原始源文件验证图片修改，再合并到翻译树。原大小和图片区域不能已被其他步骤
不兼容地修改；冲突时终止，不覆盖文本/字体等修改。不相关区域保留。
旧的`image_assets`可继续使用，并根据根清单格式自动选择通用或旧版写入器；
两套图片输入修改同一区域时同样检查冲突。

导入重新解析原始资源，核对源SHA256和反写契约，不直接信任清单中的偏移。
所有输入文件和目标区域先完成检查，再写资源；未知PNG、错误版本、歧义资源、越界、
共享冲突和重新解压不一致都返回失败。图块调色板组错误、不可表示的像素/色板修改和压缩超限只跳过对应图片，并写入导入报告的`warnings`字段。
输出替换文件而不是写穿硬链接，防止翻译树与原版树共享链接时误改原版。

## 回读与重新导出核验

```powershell
python tools/rebuild_game_images.py --source-root work/extracted/original --verify-tree temp/extracted/translated-generic-images --verification-output temp/analysis/generic-images-reexport --report temp/analysis/generic-images-verify.json
```

按原始包中经重新解析验证的布局，实际解码生成树中的图片，逐项比较请求的修改和所有已知共享视图。
本地页面色板也从生成树回读校验，重新导出的PNG显示实际写入的颜色和透明度。
可选`--verification-output`写出实际回读的P模式PNG，目录必须全新。
此命令检查提交编辑涉及的文件；全树原样回写测试另见验证记录。

压缩长度或地图改变后，直接盲扫修改版文件可能不再命中基于版本校验的资源规则。
因此日常编辑始终以同一个原版包为基线，保留全部编辑PNG，每次从原版重建；
回读使用上面的基线核验命令，而不把修改版当成新的原版。不同版游戏须重新导出原版包。
核验图使用原始包配色，仅证明索引/布局与请求一致，不代替所有场景的运行时颜色验收。

打包仍使用`tools/rebuild.ps1`和`tools/verify.ps1`；Ymir验证遵守`docs/ymir-invocation.md`，
继续复用既有测试profile。
