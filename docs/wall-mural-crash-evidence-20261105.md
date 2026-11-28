# 壁画故障：随 Git 保存的关键事件

这是本次调试证据的可携带摘要；完整说明见 [调查交接](wall-mural-crash-investigation-20261105.md)。以下值来自本机原始 RPC 事件和图块内存哈希，保留正常对照，避免另一台电脑重新验证已经确认的现象。

汉化图片记录中，seq3484 生成目标 0x25E67CE0 的块；seq3485 在另一 GBR 上下文生成下一块；seq3486 消费前一目标时，实际哈希已等于下一块，和 expected_sha256 不同。

资源记录中，seq3487 将目录长字 0 写入 0x002C0004；seq3489 在 0x002A4FC6 准备把 R6=0 写入文本表指针 0x002D0078。寄存器为写入前的值。原版 8 个块的生产/消费哈希全相等。

此摘要不包含整段游戏代码、BIOS 或完整原盘内存；本机 temp 下的原始文件未随提交传输。若后续需要回看未摘要的指令/原始日志，应另行复制本机 temp/debug/crash-20261104，不应假设 git clone 已包含它们。

```json
{
  "status": "Unfixed; observations are confirmed, upstream cause is not established",
  "translated_picture": [
    {
      "kind": "produced",
      "sequence": 3481,
      "pc": "0x00294098",
      "gbr": "0x060DEF00",
      "sp": "0x06001FCC",
      "destination": "0x25E678E0",
      "sha256": "5f70bf18a086007016e948b04aed3b82103a36bea41755b6cddfaf10ace3c6ef",
      "expected_sha256": null
    },
    {
      "kind": "dma",
      "sequence": 3482,
      "pc": "0x06012596",
      "gbr": "0x060E0100",
      "sp": "0x06001FE0",
      "destination": "0x25E678E0",
      "sha256": "5f70bf18a086007016e948b04aed3b82103a36bea41755b6cddfaf10ace3c6ef",
      "expected_sha256": "5f70bf18a086007016e948b04aed3b82103a36bea41755b6cddfaf10ace3c6ef"
    },
    {
      "kind": "produced",
      "sequence": 3484,
      "pc": "0x00294098",
      "gbr": "0x060DF400",
      "sp": "0x06001FBC",
      "destination": "0x25E67CE0",
      "sha256": "5f70bf18a086007016e948b04aed3b82103a36bea41755b6cddfaf10ace3c6ef",
      "expected_sha256": null
    },
    {
      "kind": "produced",
      "sequence": 3485,
      "pc": "0x00294098",
      "gbr": "0x060DEF00",
      "sp": "0x06001FCC",
      "destination": "0x25E680E0",
      "sha256": "df4dbeb5b3a6b77fe555c8886b2f33cc7cb06831249ba8d62d2b5926ecb17905",
      "expected_sha256": null
    },
    {
      "kind": "dma",
      "sequence": 3486,
      "pc": "0x06012596",
      "gbr": "0x060E0100",
      "sp": "0x06001FE0",
      "destination": "0x25E67CE0",
      "sha256": "df4dbeb5b3a6b77fe555c8886b2f33cc7cb06831249ba8d62d2b5926ecb17905",
      "expected_sha256": "5f70bf18a086007016e948b04aed3b82103a36bea41755b6cddfaf10ace3c6ef"
    }
  ],
  "translated_resource_restore": [
    {
      "sequence": 3487,
      "reason": "watchpoint",
      "pc": "0x06009BC0",
      "watch_address": "0x002C0004",
      "registers": {
        "cpu_suspended": false,
        "delay_slot": false,
        "delay_slot_target": 100703162,
        "gbr": 101576448,
        "mach": 4294967295,
        "macl": 0,
        "pc": 100703168,
        "pr": 100703488,
        "r0": 6144,
        "r1": 2,
        "r10": 3135936,
        "r11": 0,
        "r12": 100671320,
        "r13": 3026948,
        "r14": 100671228,
        "r15": 100671228,
        "r2": 1536,
        "r3": 0,
        "r4": 2883588,
        "r5": 4,
        "r6": 629243904,
        "r7": 0,
        "r8": 6144,
        "r9": 3138112,
        "sr": 256,
        "vbr": 100663296
      }
    },
    {
      "sequence": 3488,
      "reason": "watchpoint",
      "pc": "0x002A54C2",
      "watch_address": "0x002FB03D",
      "registers": {
        "cpu_suspended": false,
        "delay_slot": false,
        "delay_slot_target": 2774180,
        "gbr": 101581056,
        "mach": 0,
        "macl": 586806,
        "pc": 2774210,
        "pr": 2774148,
        "r0": 0,
        "r1": 1,
        "r10": 0,
        "r11": 101617440,
        "r12": 101702936,
        "r13": 101573152,
        "r14": 101652224,
        "r15": 100671460,
        "r2": 3125309,
        "r3": 0,
        "r4": 2886346,
        "r5": 0,
        "r6": 101670656,
        "r7": 0,
        "r8": 24,
        "r9": 101645154,
        "sr": 256,
        "vbr": 100663296
      }
    },
    {
      "sequence": 3489,
      "reason": "watchpoint",
      "pc": "0x002A4FC6",
      "watch_address": "0x002D0078",
      "registers": {
        "cpu_suspended": false,
        "delay_slot": false,
        "delay_slot_target": 2772932,
        "gbr": 101581056,
        "mach": 0,
        "macl": 0,
        "pc": 2772934,
        "pr": 2706414,
        "r0": 4294967295,
        "r1": 2772932,
        "r10": 2949236,
        "r11": 2949548,
        "r12": 2880330,
        "r13": 0,
        "r14": 101652224,
        "r15": 100671420,
        "r2": 1,
        "r3": 2783498,
        "r4": 2949236,
        "r5": 574696284,
        "r6": 0,
        "r7": 778,
        "r8": 2949120,
        "r9": 32768,
        "sr": 1,
        "vbr": 100663296
      }
    }
  ],
  "original_control": {
    "first_image_passed": true,
    "copies": [
      {
        "seq": 15,
        "kind": "produced",
        "dest": 635861216,
        "hash": "e69c27e4bdc5208ea48114bcd88c15062b493402a50bd8d991367b3a75751c80"
      },
      {
        "seq": 16,
        "kind": "dma_read",
        "dest": 635861216,
        "hash": "e69c27e4bdc5208ea48114bcd88c15062b493402a50bd8d991367b3a75751c80",
        "expected": "e69c27e4bdc5208ea48114bcd88c15062b493402a50bd8d991367b3a75751c80"
      },
      {
        "seq": 17,
        "kind": "produced",
        "dest": 635862240,
        "hash": "2221020371a1b6c4af4b4d766fa2cb69ccd3e31ac98ac647c702b44ca3df9069"
      },
      {
        "seq": 18,
        "kind": "dma_read",
        "dest": 635862240,
        "hash": "2221020371a1b6c4af4b4d766fa2cb69ccd3e31ac98ac647c702b44ca3df9069",
        "expected": "2221020371a1b6c4af4b4d766fa2cb69ccd3e31ac98ac647c702b44ca3df9069"
      },
      {
        "seq": 20,
        "kind": "produced",
        "dest": 635863264,
        "hash": "a59a96af34e176a4d585427716016d54957a48ca34d486299e11fa7bf86a8393"
      },
      {
        "seq": 21,
        "kind": "dma_read",
        "dest": 635863264,
        "hash": "a59a96af34e176a4d585427716016d54957a48ca34d486299e11fa7bf86a8393",
        "expected": "a59a96af34e176a4d585427716016d54957a48ca34d486299e11fa7bf86a8393"
      },
      {
        "seq": 22,
        "kind": "produced",
        "dest": 635864288,
        "hash": "089370d3da5147a6b0aa80af16fb73b3318001e966d3273d40096d9128c0ca6b"
      },
      {
        "seq": 23,
        "kind": "dma_read",
        "dest": 635864288,
        "hash": "089370d3da5147a6b0aa80af16fb73b3318001e966d3273d40096d9128c0ca6b",
        "expected": "089370d3da5147a6b0aa80af16fb73b3318001e966d3273d40096d9128c0ca6b"
      },
      {
        "seq": 26,
        "kind": "produced",
        "dest": 635865312,
        "hash": "cf0fecee454c60d1ccebb7c54d943ad29313af7e52d526e52ffcdacbc8d31a0d"
      },
      {
        "seq": 27,
        "kind": "dma_read",
        "dest": 635865312,
        "hash": "cf0fecee454c60d1ccebb7c54d943ad29313af7e52d526e52ffcdacbc8d31a0d",
        "expected": "cf0fecee454c60d1ccebb7c54d943ad29313af7e52d526e52ffcdacbc8d31a0d"
      },
      {
        "seq": 28,
        "kind": "produced",
        "dest": 635866336,
        "hash": "9dfd8674f8bcb3998e130aa4d27ccee13f447ed392afd8d3eb2e28e7b8bf4f4a"
      },
      {
        "seq": 29,
        "kind": "dma_read",
        "dest": 635866336,
        "hash": "9dfd8674f8bcb3998e130aa4d27ccee13f447ed392afd8d3eb2e28e7b8bf4f4a",
        "expected": "9dfd8674f8bcb3998e130aa4d27ccee13f447ed392afd8d3eb2e28e7b8bf4f4a"
      },
      {
        "seq": 31,
        "kind": "produced",
        "dest": 635867360,
        "hash": "3ea7d44d184cb4a1b8559a47be9946cd9a74dd9d200e8a82f47c03554871db4a"
      },
      {
        "seq": 32,
        "kind": "dma_read",
        "dest": 635867360,
        "hash": "3ea7d44d184cb4a1b8559a47be9946cd9a74dd9d200e8a82f47c03554871db4a",
        "expected": "3ea7d44d184cb4a1b8559a47be9946cd9a74dd9d200e8a82f47c03554871db4a"
      },
      {
        "seq": 34,
        "kind": "produced",
        "dest": 635868384,
        "hash": "61d546c5c798ea240d610f64c0500c58b69fe3745a9eb2c297bc875eee067848"
      },
      {
        "seq": 35,
        "kind": "dma_read",
        "dest": 635868384,
        "hash": "61d546c5c798ea240d610f64c0500c58b69fe3745a9eb2c297bc875eee067848",
        "expected": "61d546c5c798ea240d610f64c0500c58b69fe3745a9eb2c297bc875eee067848"
      }
    ]
  },
  "startup_loader": {
    "actual_load_entries": 1,
    "finish_entries": 1046,
    "nested_load_observed": false
  },
  "fixture_sha256": [
    {
      "file": "DARKSAVE_01.bup",
      "Hash": "0F773F75E08DD997F025CB697DEE49F72B08E0BF4C19FF91EDF6A433ADF7B58D"
    },
    {
      "file": "bup-int.bin",
      "Hash": "1479C9487F5E80D5E77FB8BD01170B65F2E8CCE3005738F751E3482E25246047"
    }
  ]
}
```
