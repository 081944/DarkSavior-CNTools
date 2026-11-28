# 当前文档索引

操作只分资源导出和汉化生成。这里保留当前实现、资源格式和必要验证规程；影响当前操作的弃用原因保留在对应文档中，完整历史调查过程从 Git 历史查询。

| 文档 | 内容 |
| --- | --- |
| [自备文件清单](自备文件清单.md) | 原盘、Patcher、字体、BIOS 的路径、授权与获取方式 |
| [资源导出](export-workflow.md) | 环境、原盘提取、文本/字库/图片导出及目录 |
| [汉化生成](translation-build-workflow.md) | 正式配置、编辑规则、完整构建和验证 |
| [资源结构](program-resource-model.md) | 光盘、模块、507 文件结构和地址换算 |
| [文本与字库](text-font-formats.md) | selector、控制码、字体路由、506、DRAM 载荷 |
| [CD→DRAM 兼容性](cd-dram-compatibility.md) | 当前加载流程、旧方案弃用原因、模拟器验收状态及 Yabause 黑屏调查 |
| [图片格式](ui-image-formats.md) | 已确认图块、地图、压缩、004 资源族 |
| [通用图片解析](generic-image-scanner.md) | 结构识别、版本规则、输出状态及覆盖限制 |
| [图片反写](generic-image-writeback.md) | 编辑契约、导入、共享资源、回读验证 |
| [普通尾部配色](tail-image-palette-path.md) | 公共调色板调用链和 conditional 的适用范围 |
| [图片调用分析](native-image-discovery.md) | 正式扫描器使用的静态分析方法和证据边界 |
| [Ymir 前置检查](ymir-invocation.md) | 构建验收时必须遵守的路径、CUE、profile、窗口与 RPC 规则 |
| [Ymir 验证](ymir-debug-workflow.md) | 新镜像启动和字体/文本的必要验证点 |
| [壁画故障交接](wall-mural-crash-investigation-20261105.md) | 图片破碎、507 恢复异常的运行证据与复现存档 |
| [壁画修复与回归](wall-mural-next-steps-20261105.md) | 原盘目录编号/CDDA 元数据修复、507 全量内存校验及推进到下一存档点的 Ymir 回归结果 |

工具分工见 [tools/README.md](../tools/README.md)。报告和汉化中间树写入 `temp`；原盘提取及译文、字体、图片输入放 `work`；镜像放 `output`。`work/extracted` 仅保留 `original`，生成树统一位于 `temp/extracted`。
