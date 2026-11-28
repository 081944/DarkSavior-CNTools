#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""译文只读校对检查器。

只读取 work/translation 下的译文，不修改任何文件。
检查项：结构、控制标签、换行、NAME、宽度硬上限、标点、术语、同原文分歧。

输出：
  temp/proofread-report.csv       逐条问题
  temp/proofread-divergences.csv  同原文不同译的分组
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRANS = ROOT / "work" / "translation"
OUT = ROOT / "temp" / "proofread"
GLOSSARY = TRANS / "专用名词表.txt"

ENTRY_RE = re.compile(r"^\[([^\]]+)\]\s+@(0x[0-9A-Fa-f]+)\s+len=(\d+)\s*\|\s?(.*)$")
TAG_RE = re.compile(r"<[^>]+>")
NAME_RE = re.compile(r"<NAME:(0x[0-9A-Fa-f]+):([^>]*)>")
CTRL_RE = re.compile(r"<0x([0-9A-Fa-f]+)>")
PAIR_RE = re.compile(r"(?<!<0x06>)(?<!<0x13>)(?<!<0x03>)(?<!<0x09>)<(0x03|0x09)>(?!<0x[0-9A-Fa-f]{2}>)")
KANA_RE = re.compile(r"[\u3041-\u3096\u30A1-\u30FA]")
CJK_PUNCT_RE = re.compile(r"[\u4e00-\u9fff][,.]|[,.]\s*[\u4e00-\u9fff]")
HALF_PAREN_RE = re.compile(r"[\u4e00-\u9fff][()]|[()][\u4e00-\u9fff]")

# (建议行宽, 硬上限)；超过硬上限才在该检查器里报高
LIMITS = {
    "5xx": (21, 26),
    "ui": (6, 7),
    "439": (20, 22),
    "506": (20, 22),
    "004": (None, None),
    "direct": (None, None),
}

FILES = [
    ("PROGRAM.507", "5xx", TRANS / "program5xx" / "PROGRAM.507.txt"),
    ("PROGRAM.508", "5xx", TRANS / "program5xx" / "PROGRAM.508.txt"),
    ("PROGRAM.509", "5xx", TRANS / "program5xx" / "PROGRAM.509.txt"),
    ("PROGRAM.517", "5xx", TRANS / "program5xx" / "PROGRAM.517.txt"),
    ("PROGRAM.506", "506", TRANS / "program5xx" / "PROGRAM.506.txt"),
    ("PROGRAM.439", "439", TRANS / "program439" / "PROGRAM.439.txt"),
    ("program004-names", "004", TRANS / "program004-names.txt"),
    ("program004-items", "004", TRANS / "program004-items.txt"),
    ("program004-direct-text", "direct", TRANS / "program004-direct-text.txt"),
]


def normalize_tag(tag: str) -> str:
    m = NAME_RE.fullmatch(tag)
    return f"<NAME:{m.group(1)}>" if m else tag


def visible(s: str) -> str:
    return TAG_RE.sub("", s)


def split_boxes(s: str) -> list[str]:
    return re.split(r"<0x02>|<0x07>", s)


def width_lines(s: str, kind: str) -> list[int]:
    seps = [r"\\n"] + ([r"<0xFF>"] if kind == "439" else [])
    pattern = "|".join(seps)
    return [len(visible(x)) for box in split_boxes(s) for x in re.split(pattern, box)]


def add(rows, file, sel, offset, severity, category, detail, src, zh):
    rows.append({
        "file": file,
        "selector": sel,
        "offset": offset,
        "severity": severity,
        "category": category,
        "detail": detail,
        "source": src,
        "translation": zh,
    })


def load_glossary() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line in GLOSSARY.read_text(encoding="utf-8").splitlines():
        if "|" not in line or line.lstrip().startswith("#"):
            continue
        jp, zh = line.split("|", 1)
        mapping[jp.strip()] = zh.strip()
    return mapping


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    entries: dict[str, list[dict]] = {}
    name_tokens: dict[str, Counter] = defaultdict(Counter)
    glossary = load_glossary()

    for file_name, kind, path in FILES:
        if not path.exists():
            add(rows, file_name, "-", "-", "高", "结构", "译文文件不存在", "", "")
            continue
        seen: dict[str, int] = {}
        parsed: list[dict] = []
        for lineno, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not raw_line.strip() or raw_line.lstrip().startswith("#"):
                continue
            m = ENTRY_RE.match(raw_line)
            if not m:
                add(rows, file_name, "-", f"line {lineno}", "高", "结构",
                    "条目格式无法解析", "", raw_line[:120])
                continue
            sel, offset, length, rest = m.groups()
            if "|" not in rest:
                add(rows, file_name, sel, offset, "高", "结构", "缺少译文分隔符", rest, "")
                continue
            src, zh = rest.rsplit("|", 1)
            entry = {"sel": sel, "offset": offset, "src": src, "zh": zh}
            parsed.append(entry)

            if sel in seen:
                add(rows, file_name, sel, offset, "高", "结构",
                    f"选择器重复（首次出现 line {seen[sel]}）", src, zh)
            seen[sel] = lineno

            if not zh.strip():
                if int(length) == 0:
                    continue
                add(rows, file_name, sel, offset, "高", "结构", "译文为空", src, zh)
                continue

            src_vis, zh_vis = visible(src), visible(zh)

            # 控制标签：多重集比较，NAME 只比较 token
            src_tags = Counter(normalize_tag(t) for t in TAG_RE.findall(src))
            zh_tags = Counter(normalize_tag(t) for t in TAG_RE.findall(zh))
            missing = src_tags - zh_tags
            extra = zh_tags - src_tags
            if missing:
                missing_high = Counter()
                missing_mid = Counter()
                missing_low = Counter()
                for tag, count in missing.items():
                    if tag.startswith("<NAME:"):
                        missing_high[tag] = count
                        continue
                    value = int(CTRL_RE.fullmatch(tag).group(1), 16)
                    if value <= 0x1F and value != 0x0F:
                        missing_high[tag] = count
                    elif value <= 0xFF:
                        missing_mid[tag] = count
                    else:
                        missing_low[tag] = count
                for counter, severity in (
                    (missing_high, "高"), (missing_mid, "中"), (missing_low, "低")
                ):
                    if counter:
                        detail = "缺少 " + " ".join(f"{t}×{n}" for t, n in counter.items())
                        add(rows, file_name, sel, offset, severity, "控制码", detail, src, zh)
            if extra:
                detail = "多出 " + " ".join(f"{t}×{n}" for t, n in extra.items())
                add(rows, file_name, sel, offset, "中", "控制码", detail, src, zh)

            # 非 NAME 标签的顺序（对白重新断句时 NAME 顺序可自然调整）
            src_seq = [normalize_tag(t) for t in TAG_RE.findall(src) if not NAME_RE.fullmatch(t)]
            zh_seq = [normalize_tag(t) for t in TAG_RE.findall(zh) if not NAME_RE.fullmatch(t)]
            if not missing and not extra and src_seq != zh_seq:
                add(rows, file_name, sel, offset, "中", "控制码",
                    "控制标签顺序与原文不同", src, zh)

            # <0x03>/<0x09> 必须带参数
            for tag in PAIR_RE.findall(zh):
                add(rows, file_name, sel, offset, "高", "控制码",
                    f"{tag} 后缺少 <0xNN> 参数", src, zh)
                break

            # 宽度硬上限
            soft, hard = LIMITS[kind]
            if hard is not None:
                limit = hard
                over = [(i, n) for i, n in enumerate(width_lines(zh, kind), 1) if n > limit]
                for idx, n in over:
                    add(rows, file_name, sel, offset, "高", "宽度",
                        f"第 {idx} 行 {n} 字，超过硬上限 {limit}", src, zh)

            # NAME token → 译名一致性
            for token, name in NAME_RE.findall(zh):
                name_tokens[token][name] += 1

            # 标点与用字
            if file_name != "program004-direct-text":
                if "「" in zh_vis or "」" in zh_vis:
                    add(rows, file_name, sel, offset, "中", "标点",
                        "中文引号未统一为 “”", src, zh)
                if "・" in zh_vis:
                    add(rows, file_name, sel, offset, "中", "标点",
                        "间隔号使用了 ・，应为 ·", src, zh)
                if CJK_PUNCT_RE.search(zh_vis):
                    add(rows, file_name, sel, offset, "低", "标点",
                        "中文相邻位置出现半角 , 或 .", src, zh)
                if HALF_PAREN_RE.search(zh_vis):
                    add(rows, file_name, sel, offset, "低", "标点",
                        "中文相邻位置出现半角括号", src, zh)
                if zh_vis != zh_vis.rstrip():
                    add(rows, file_name, sel, offset, "低", "标点",
                        "译文行尾有空白", src, zh)

            if KANA_RE.search(zh_vis):
                add(rows, file_name, sel, offset, "高", "用字",
                    "译文残留日文假名", src, zh)

            # 术语
            if "海鸥" in zh_vis:
                add(rows, file_name, sel, offset, "高", "术语",
                    "シ-ガル 应统一为「西格尔」，当前为「海鸥」", src, zh)
            if file_name == "program004-items" and sel == "0065" and "力量手镯" in zh_vis:
                add(rows, file_name, sel, offset, "中", "术语",
                    "译名「力量手镯」与术语表「剑力量」不一致", src, zh)

        entries[file_name] = parsed

    # NAME token 对应多个译名
    for token, names in sorted(name_tokens.items()):
        if len(names) > 1:
            add(rows, "-", token, "-", "高", "NAME",
                "同一 NAME token 对应多个译名：" + " / ".join(sorted(names)), "", "")

    # 同原文不同译
    by_src: dict[str, list[tuple[str, str, str]]] = defaultdict(list)
    for file_name, parsed in entries.items():
        for e in parsed:
            by_src[e["src"]].append((file_name, e["sel"], e["zh"]))
    divergences = []
    for src, items in by_src.items():
        distinct = {zh.strip() for _, _, zh in items}
        if len(items) > 1 and len(distinct) > 1:
            divergences.append({
                "source": src,
                "variants": len(distinct),
                "locations": " ".join(f"{f}#{s}" for f, s, _ in items),
                "translations": " || ".join(sorted(distinct)),
            })
    divergences.sort(key=lambda x: (-x["variants"], x["source"]))

    order = {"高": 0, "中": 1, "低": 2}
    rows.sort(key=lambda r: (order[r["severity"]], r["file"], r["selector"]))

    report = OUT / "proofread-report.csv"
    with report.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else [
            "file", "selector", "offset", "severity", "category", "detail", "source", "translation"
        ])
        writer.writeheader()
        writer.writerows(rows)

    div_csv = OUT / "proofread-divergences.csv"
    with div_csv.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["source", "variants", "locations", "translations"])
        writer.writeheader()
        writer.writerows(divergences)

    summary = {
        "findings": len(rows),
        "by_severity": dict(Counter(r["severity"] for r in rows)),
        "by_category": dict(Counter(r["category"] for r in rows)),
        "entries": {f: len(v) for f, v in entries.items()},
        "divergences": len(divergences),
        "glossary_entries": len(glossary),
        "report": str(report),
        "divergences_csv": str(div_csv),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
