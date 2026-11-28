# PROGRAM.506 字库人工校对包

这是存档/读档模块 `D_SAVIOR/PROGRAM.506` 的独立字库，不是 `PROGRAM.004`
的 `font-00` 或 `font-01`。不要把两者的 token 映射混用。

- `glyph-sheet.png`：221 个 16x16 字形；从左到右、从上到下排列，每行 16 个。
  左上角为 slot 0 / token `0x21`，右下角为 slot 220 / token `0xFD`。
- `glyphs.csv`：人工填写用的主映射表。只填写或修正 `char` 列；`token`、偏移、
  宽度及哈希是原始数据证据，不能修改。
- `glyphs.tsv`：与 CSV 相同的制表符版本，便于逐行审阅。
- `glyphs.json`：每个字形的原始 4bpp 字节及已按实际列式布局还原的像素索引。
- `manifest.json`：源文件、偏移、调色板、字宽表和字距表的边界记录。

字形 ID 范围是 `0x21..0xFD`。文本中的 `0x20` 是空格控制值，不在字库图中。
此字库的 4bpp 像素按列存储，每列 8 个字节，高半字节在上、低半字节在下；
它不能用作 `PROGRAM.507/.508/.509/.517` 的 `PROGRAM.004` codebook。

填写 `char` 后，未映射的 token 必须保持为空；文本导出应把它们显示成 `<0xNN>`，
不能按相邻字形或 CP932 猜测字符。
