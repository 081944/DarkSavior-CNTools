# 正式工具索引

从项目根目录运行。日常只使用[资源导出](../docs/export-workflow.md)与[汉化生成](../docs/translation-build-workflow.md)两条主线。

## 入口与包装

| 工具 | 用途 |
| --- | --- |
| `check_assets.py` | 只读自查原盘、Patcher、字体等不入库文件是否齐全 |
| `extract.ps1` | 原始 BIN/CUE 提取到资源树 |
| `export_game_resources.py` | 文本、字库和图片统一导出；根目录 `export_resources.bat` 调用它 |
| `build_game_translation.py` | 按正式 manifest 生成汉化资源树 |
| `rebuild.ps1` / `rebuild_data_iso.py` | 生成数据 ISO、数据 BIN、完整 CUE，复用原音轨 |
| `verify.ps1` | 检查 CUE、扇区、ISO 签名和音轨哈希 |
| `report_image_import.py` | 总构建的图片导入结果摘要 |
| `bin_cue_to_iso.ps1` | 原始数据轨转换；原盘验证辅助 |

根目录 `build_translation.bat` 串联资源构建、图片报告、打包、校验。
配置为 `work/manifests/translated-full-cd-dram.json`；仅图片配置为 `work/image-build.json`。

当前 CD→DRAM 实现使用独立文件 `ZZCN/ZZCN.BIN`、`0x25818000` 的 32 位 FIFO 读取，以及 `Get Sector Number` 缓冲区查询；目录编号由 `build_game_translation.py` 计算，加载后恢复 `D_SAVIOR`。旧 16 位端口、大目录 File ID 和仅等待 CSCT 的方式已弃用，原因及运行验收状态见 [CD→DRAM 兼容性](../docs/cd-dram-compatibility.md)。旧 carrier/分段装载分支仅供历史探针兼容，正式 manifest 使用 `source_mode=cd_file`。

## 文本和字体依赖

| 模块 | 职责 |
| --- | --- |
| `rebuild_program5xx.py` | 完整 selector 导出、编译、回写和码流验证 |
| `dialogue_tokens.py` / `program_script_references.py` | 共用字符显示与已确认脚本引用解析 |
| `extract_program004_name_streams.py` | 名称/物品固定 10-bit 记录导出 |
| `rebuild_program004_names.py` / `rebuild_program004_items.py` / `rebuild_program004_direct_text.py` | 名称、物品和固定字形槽回写 |
| `extract_fonts.py` | 原版 004 字库导出，保护人工校对目录 |
| `font_routing.py` | font-00/font-01 和共享字形路由规则 |
| `generate_font00_intermediates.py` / `generate_font01_intermediates.py` | 可再生分配表和 glyph map |
| `patch_program004_font.py` / `patch_program004_font01.py` | 两套字体栅格化与位流写入 |
| `rebuild_program506.py` | 存档字符串及独立 16×16 字库回写 |
| `extend_program004.py` | 扩展变长码表、11-bit 支持和 CD→DRAM 载荷/loader |

## 图片依赖

| 模块 | 职责 |
| --- | --- |
| `scan_game_images.py` / `rebuild_game_images.py` | 正式通用导出、反写、回读核验 |
| `image_layouts.py` | 图块排列与描述符验证；不包含候选色板猜测 |
| `program_image_assets.py` | 精灵容器、距离 LZSS 编解码 |
| `extract_static_ui.py` / `rebuild_static_ui_images.py` | 已验证静态页面、506 字体目录、环形 LZSS、旧清单兼容 |
| `program004_image_assets.py` / `program004_image_rules.json` | 已验证 004 资源族解析与专用回归参照 |
| `engine_image_profile.py` | 将 004 规则按结构/代码版本接入通用入口 |
| `native_image_analysis.py` / `scene_image_calls.py` | 正式扫描器使用的图片调用与配色证据分析 |

这些文件虽有较早的命名，仍被正式流程或格式兼容使用，不能当作历史调查脚本删除。
测试位于 `tools/tests`；在项目根目录运行 `py -3 -m unittest discover -s tools/tests -v`。测试会自动创建所需的 `temp` 目录。
`debug/launch_ymir_project.ps1` 只用于项目规定的镜像验收；启动前读 [Ymir 规程](../docs/ymir-invocation.md)。

Python 库使用 `py -3 -m pip install -r requirements.txt` 安装；.NET Runtime 5.0 x64 安装到系统，通过 PATH 中的 `dotnet` 调用。
第三方 Patcher 位于 `debug/SegaSaturnPatcher`；Ymir持久配置及存档位于 `debug/profiles`，不纳入 Git，也不随 `temp` 清理。
`tools` 内不再保留 archive、analysis、临时捕获或一次性探针；历史代码可从 Git 恢复。
