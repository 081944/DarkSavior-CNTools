# 资源导出

从项目根目录运行。原始提取树、文本、字体和图片均来自原盘文件，不需要模拟器内存或历史调查产物。

## 环境与原盘

需要 Python 3.10+、PowerShell。使用 `py -3 -m pip install -r requirements.txt` 将 Pillow、pycdlib 安装到一键脚本使用的 Python 环境。
项目直接使用该环境的依赖，不再携带单独的 Python 库目录。
光盘包装器另需以下环境与文件：

- `tools/debug/SegaSaturnPatcher/CLR/CLR.dll`：Sega Saturn Patcher 1.91 命令行版。
- 系统安装 .NET Runtime 5.0.17（Windows x64），`dotnet` 可从 PATH 调用。命令行版需要 `Microsoft.NETCore.App 5.0.x`，只安装 ASP.NET Core 不够，也不需要 Desktop Runtime。
- `input/original/Dark Savior (Japan).cue` 和 CUE 引用的两条 BIN。

Patcher和原盘不在 Git 中；更换机器时须单独准备，并安装 Python 依赖及 .NET 运行库，不能仅克隆源码就运行打包。
首次提取：

```powershell
pwsh -NoProfile -File tools/extract.ps1
```

已有 `work/extracted/original` 时无需重复提取；不要直接编辑原版树。

## 统一入口

```powershell
python tools/export_game_resources.py
```

也可双击根目录 `export_resources.bat`。选中的输出目录必须不存在或为空；需要重导时先移走已有导出，或指定新的路径。脚本不会删除旧成果。

| 类型 | 默认输出 | 内容 |
| --- | --- | --- |
| 文本 | `work/text` | 004 名称/物品/直写文本，439 声音测试文本，506 字符串，507/508/509/517 完整记录表及元数据 |
| 字库 | `work/fonts/original` | 004 font-00/font-01 字形图、逐字位图/编号；506 的完整像素、字宽、字距目录 |
| 图片 | `work/imageori` | 仅有图片的资源目录，PNG 和反写清单；无多层分类目录 |

单独重导一种资源：

```powershell
python tools/export_game_resources.py --only text --text-output temp/export-check/text
python tools/export_game_resources.py --only fonts --font-output temp/export-check/fonts
python tools/export_game_resources.py --only images --image-output temp/export-check/images
```

文本总量：四份 5xx 表分别 1001、1179、422、515 条；506 为 58 条；004 可编辑名称 64 条、物品/界面文本 163 条、直写文本 3 条。
004 名称 JSON 为兼容既有元数据保留第 227 条重叠记录，但不将它输出为可编辑物品；其重叠的固定字形槽由直写文本处理。
未知字符保留 token 标记；原文显示依赖人工校对映射，不用 Unicode/CP932 猜测字形。

### 5xx 控制码导出格式

`PROGRAM.507/508/509/517` 中的 `0x03`、`0x09` 都是带一个参数的运行时控制码。文本导出会把完整序列写成 `<0x03><0xNN>` 或 `<0x09><0xNN>`；参数为 `0x00` 时也必须显式写成 `<0x00>`，不能用换行 `\n` 代替。

编辑译文时应保留控制码和参数作为一个整体。控制码可以因中文语序移动到译文中的合适位置，但不能删除参数或把后面的汉字直接接在裸控制码后面。`<0x06>` 名称控制和 `<0x13>` 显示控制后的 `0x03` 是它们各自的参数，例如 `<0x13><0x03>`，不属于独立的 `0x03`，不要额外补参数。

旧版候选文件中的 `<0x03>\n`、`<0x09>\n` 仍可兼容导入；重新导出或整理候选文件后，应改为显式参数格式。这样可以避免反写后游戏把下一个汉字当成控制码参数而吞字。

## 准备汉化输入

把新文本模板复制到 `work/translation` 后，在保留原文的行末增加第二个 `|` 和译文。
已有译文不要用新导出覆盖。名称标记可能引用现有名称译文，需与名称表保持一致。
`work/fonts/proofread` 是人工维护的映射，生成字库不得覆盖它。

从 `work/imageori` 复制需要改的 PNG 到 `work/imageedit`，保持资源目录及文件名。
不要直接修改原图包或清单。P 模式、索引、尺寸、色板及透明度要求见[图片反写](generic-image-writeback.md)。

### PROGRAM.004 的标题、角色名和怪物选择图片

统一图片导出入口已经包含以下资源，不需要单独的提取或反写脚本。
原图位于 `work/imageori/PROGRAM.004/`；制作中文图时复制到
`work/imageedit/PROGRAM.004/`，保持下表中的文件名和尺寸。

| 内容 | PNG 文件名 | 尺寸 |
| --- | --- | --- |
| 第四平行世界“追猎真相”标题左块 | `tail-02E000-slot-016.png` | 192×40 |
| 同一标题右块 | `tail-02E000-slot-017.png` | 64×40 |
| 德沃斯 | `tail-02E000-slot-010.png` | 48×16 |
| 布雷达 | `tail-02E000-slot-011.png` | 80×16 |
| 夏兰 | `tail-02E000-slot-012.png` | 64×16 |
| 切莉娜 | `tail-02E000-slot-013.png` | 80×16 |
| MONSTER SELECT 菜单标题 | `resident-headers-header-07.png` | 96×24 |
| DARK SAVIOR 文字标题左块 | `tail-02E000-slot-014.png` | 192×32 |
| 同一文字标题右块 | `tail-02E000-slot-015.png` | 32×32 |

两组标题都应按左右块拼接后的完整画面设计，再按原边界拆回两个 PNG；
拼接预览不能直接作为编辑输入。以上资源保持 P 模式、原色板、透明度和图块色板组，
仅修改像素索引。怪物选择标题与其他菜单标题共用压缩流，构建器会合并已有编辑。

正式 manifest 已配置 `image_assets.original=work/imageori` 和
`image_assets.edited=work/imageedit`。中文图放入编辑目录后，
`build_translation.bat` 会自动处理这些资源，无需追加文件列表。
制作完成后先运行 `py -3 tools/check_image_edits.py` 严格预检；
压缩后必须装入原槽位，超容量或色板/透明度不符合要求的图片不能保证写入。
普通构建可能跳过此类图片，须检查构建报告的 `image_assets.warnings`。

高级图片扫描仍可直接运行 `tools/scan_game_images.py`；004 专用资源解析器是通用入口依赖和回归参照，不再作为另一套正式目录流程。
下一步使用[汉化生成流程](translation-build-workflow.md)。
