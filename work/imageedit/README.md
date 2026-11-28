# 通用图片编辑目录

从`../imageori/`复制需要修改的PNG到这里，保持完整相对路径。例如：

`PROGRAM.004/resident-status-00.png`

保留P模式、尺寸、调色板和透明信息，只编辑像素索引。缺少的PNG表示保持原图。
带`--conditional-`后缀的条件配色图也能用来编辑索引，但不会反写其调色板；
同一资源的多个视图若修改结果不同，导入会拒绝。
带`--ambiguous`后缀的图只供查看，不允许导入。

操作说明：`docs/generic-image-writeback.md`。
