#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把组员回传的预审文件统一为 UTF-8 CSV，并合并回主表。

支持：
- CSV 编码自动识别（utf-8-sig / gb18030 / gbk）
- xlsx 读取（需要 openpyxl）
- 条目按 条目ID 合并，审校卡按 条目ID + 主张序号 合并

默认只产出到 server/data/submissions/，不改动 project/assets。
加 --apply 才会把合并结果写回主表。

用法：
    python server/tools/ingest_submissions.py
    python server/tools/ingest_submissions.py --apply
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ENCODINGS = ("utf-8-sig", "gb18030", "gbk", "utf-8")


def norm_header(value) -> str:
    return str(value).replace("\ufeff", "").strip() if value is not None else ""


def norm_value(value) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if re.fullmatch(r"-?\d+\.0+", text):
        return text.split(".")[0]
    return text


DATE_RE = re.compile(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$")


def normalize_date(value: str) -> str:
    match = DATE_RE.match((value or "").strip())
    if not match:
        return value
    year, month, day = match.groups()
    return f"{year}-{int(month):02d}-{int(day):02d}"


def normalize_for_field(field: str, value: str) -> str:
    value = (value or "").strip()
    if field in ("更新时间", "获取日期"):
        return normalize_date(value)
    return value


def read_csv_any(path: Path):
    last_error = None
    for enc in ENCODINGS:
        try:
            with open(path, encoding=enc, newline="") as f:
                reader = csv.DictReader(f)
                rows = [{norm_header(k): norm_value(v) for k, v in row.items()} for row in reader]
            return rows, enc
        except UnicodeDecodeError as exc:
            last_error = exc
    raise RuntimeError(f"无法识别编码：{path}（{last_error}）")


def read_xlsx(path: Path):
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("读取 xlsx 需要 openpyxl，请先安装：pip install openpyxl") from exc
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.active
    values = list(ws.iter_rows(values_only=True))
    if not values:
        return [], "xlsx"
    header = [norm_header(c) for c in values[0]]
    rows = []
    for raw in values[1:]:
        if all(c is None or str(c).strip() == "" for c in raw):
            continue
        rows.append({header[i]: norm_value(raw[i]) for i in range(len(header))})
    return rows, "xlsx"


def read_any(path: Path):
    if path.suffix.lower() == ".xlsx":
        return read_xlsx(path)
    return read_csv_any(path)


def load_banned_terms(path: Path):
    if not path.exists():
        return []
    rows, _ = read_csv_any(path)
    terms = []
    for row in rows:
        raw = (row.get("禁用词或句式") or "").strip()
        for term in re.split(r"\s*/\s*|、", raw):
            term = term.strip()
            if len(term) >= 2 and "…" not in term and "..." not in term:
                terms.append(term)
    return sorted(set(terms), key=len, reverse=True)


def write_csv(path: Path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


def card_key(row):
    return (row.get("条目ID", "").strip(), norm_value(row.get("主张序号", "")))


def main() -> int:
    parser = argparse.ArgumentParser(description="统一并合并组员回传的预审文件")
    parser.add_argument("--submit-dir", default="第0周-预审提交", help="组员提交目录")
    parser.add_argument("--assets", default="project/assets", help="主表目录")
    parser.add_argument("--out", default="server/data/submissions", help="输出目录")
    parser.add_argument("--apply", action="store_true", help="把合并结果写回 project/assets")
    args = parser.parse_args()

    submit_dir = Path(args.submit_dir)
    assets = Path(args.assets)
    out_dir = Path(args.out)

    master_entries_path = assets / "条目表.csv"
    card_master_paths = [assets / "审校卡-首批5条.csv", assets / "审校卡-剩余25条.csv"]

    if not master_entries_path.exists():
        print(f"[错误] 找不到主条目表：{master_entries_path}")
        return 1
    if not submit_dir.exists():
        print(f"[错误] 找不到提交目录：{submit_dir}")
        return 1

    master_entries, _ = read_csv_any(master_entries_path)
    banned_terms = load_banned_terms(assets / "禁用清单-v0.csv")
    entry_fields = list(master_entries[0].keys())
    entry_index = {row.get("条目ID", "").strip(): i for i, row in enumerate(master_entries)}

    master_cards = []
    card_fields = None
    for path in card_master_paths:
        if not path.exists():
            print(f"[警告] 缺少主审校卡：{path}")
            continue
        rows, _ = read_csv_any(path)
        if rows and card_fields is None:
            card_fields = list(rows[0].keys())
        master_cards.extend(rows)
    if card_fields is None:
        print("[错误] 没有任何主审校卡可合并")
        return 1

    card_index = {}
    duplicate_master_keys = []
    for i, row in enumerate(master_cards):
        key = card_key(row)
        if key in card_index:
            duplicate_master_keys.append(key)
        card_index[key] = i

    merged_entries = [dict(row) for row in master_entries]
    merged_cards = [dict(row) for row in master_cards]

    report = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "submit_dir": str(submit_dir),
        "groups": [],
        "issues": [],
        "duplicate_master_card_keys": [list(k) for k in duplicate_master_keys],
    }

    issues = report["issues"]
    total_card_rows = total_card_judged = total_reason_filled = 0
    changed_entries = []

    group_dirs = sorted([p for p in submit_dir.iterdir() if p.is_dir()])
    for group_dir in group_dirs:
        group_name = group_dir.name
        entry_files = sorted(group_dir.glob("条目-*.csv"))
        card_files = sorted(list(group_dir.glob("审校卡-*.csv")) + list(group_dir.glob("审校卡-*.xlsx")))
        if not entry_files and not card_files:
            continue

        group_report = {"group": group_name, "files": [], "entries": {}, "cards": {}}
        normalized_dir = out_dir / "normalized" / group_name

        # ---------- 条目 ----------
        group_entry_rows = []
        for path in entry_files:
            try:
                rows, enc = read_any(path)
            except Exception as exc:
                issues.append({"group": group_name, "file": path.name, "error": str(exc)})
                continue
            group_report["files"].append({"file": path.name, "encoding": enc, "rows": len(rows)})
            missing = [c for c in ("条目ID", "问题", "答案", "状态") if c not in (rows[0].keys() if rows else [])]
            if missing:
                issues.append({"group": group_name, "file": path.name, "error": f"缺少列：{missing}"})
                continue
            write_csv(normalized_dir / (path.stem + ".csv"), rows, list(rows[0].keys()))
            group_entry_rows.extend(rows)

        group_changed = []
        for row in group_entry_rows:
            qid = row.get("条目ID", "").strip()
            if qid not in entry_index:
                issues.append({"group": group_name, "entry": qid, "error": "条目ID 不在主表"})
                continue
            i = entry_index[qid]
            for field in entry_fields:
                if field == "条目ID":
                    continue
                new_value = normalize_for_field(field, row.get(field, ""))
                old_value = normalize_for_field(field, str(merged_entries[i].get(field, "")))
                if not new_value or new_value == old_value:
                    continue
                if field == "答案":
                    hits = [term for term in banned_terms if term in new_value]
                    if hits:
                        issues.append({
                            "group": group_name,
                            "entry": qid,
                            "warning": f"答案含禁用表述 {hits}，已跳过该字段合并",
                        })
                        continue
                group_changed.append({"条目ID": qid, "field": field, "old": old_value, "new": new_value})
                merged_entries[i][field] = new_value
        changed_entries.extend(group_changed)
        group_report["entries"] = {
            "rows": len(group_entry_rows),
            "changed_fields": len(group_changed),
            "changed": group_changed,
        }

        # ---------- 审校卡 ----------
        group_card_rows = []
        duplicates_in_group = []
        seen_keys = set()
        for path in card_files:
            try:
                rows, enc = read_any(path)
            except Exception as exc:
                issues.append({"group": group_name, "file": path.name, "error": str(exc)})
                continue
            group_report["files"].append({"file": path.name, "encoding": enc, "rows": len(rows)})
            missing = [c for c in ("条目ID", "主张序号", "审校结论", "一句话理由") if c not in (rows[0].keys() if rows else [])]
            if missing:
                issues.append({"group": group_name, "file": path.name, "error": f"缺少列：{missing}"})
                continue
            write_csv(normalized_dir / (path.stem + ".csv"), rows, list(rows[0].keys()))
            for row in rows:
                key = card_key(row)
                if key in seen_keys:
                    duplicates_in_group.append(list(key))
                seen_keys.add(key)
                group_card_rows.append(row)

        judged = reasons = unknown = 0
        for row in group_card_rows:
            key = card_key(row)
            conclusion = row.get("审校结论", "").strip()
            if key not in card_index:
                unknown += 1
                issues.append({"group": group_name, "card": list(key), "error": "主张在主卡中不存在"})
                continue
            if conclusion and conclusion != "未送审":
                judged += 1
            if row.get("一句话理由", "").strip():
                reasons += 1
            i = card_index[key]
            merged_cards[i]["审校结论"] = conclusion or merged_cards[i].get("审校结论", "")
            merged_cards[i]["一句话理由"] = row.get("一句话理由", "").strip()
            merged_cards[i]["选项"] = row.get("选项", merged_cards[i].get("选项", ""))

        group_report["cards"] = {
            "rows": len(group_card_rows),
            "judged": judged,
            "reason_filled": reasons,
            "unknown_keys": unknown,
            "duplicates_in_group": duplicates_in_group,
        }
        total_card_rows += len(group_card_rows)
        total_card_judged += judged
        total_reason_filled += reasons

        if duplicates_in_group:
            issues.append({"group": group_name, "error": f"组内重复主张 {len(duplicates_in_group)} 处"})

        report["groups"].append(group_report)

    # ---------- 写合并产物 ----------
    out_dir.mkdir(parents=True, exist_ok=True)
    merged_cards_path = out_dir / "审校卡-第0周-合并.csv"
    merged_entries_path = out_dir / "条目表-合并.csv"
    write_csv(merged_cards_path, merged_cards, card_fields)
    write_csv(merged_entries_path, merged_entries, entry_fields)

    all_judged = sum(1 for r in merged_cards if (r.get("审校结论") or "").strip() not in ("", "未送审"))
    all_reason = sum(1 for r in merged_cards if (r.get("一句话理由") or "").strip())

    report["totals"] = {
        "groups": len(report["groups"]),
        "submitted_card_rows": total_card_rows,
        "submitted_card_judged": total_card_judged,
        "submitted_reason_filled": total_reason_filled,
        "master_card_rows": len(merged_cards),
        "master_card_judged": all_judged,
        "master_reason_filled": all_reason,
        "changed_entry_fields": len(changed_entries),
    }

    report_path = out_dir / "merge_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 可选写回主表 ----------
    if args.apply:
        write_csv(assets / "审校卡-第0周-合并.csv", merged_cards, card_fields)
        write_csv(assets / "条目表.csv", merged_entries, entry_fields)
        print("[写回] 已更新 project/assets/条目表.csv 与 审校卡-第0周-合并.csv")

    # ---------- 控制台摘要 ----------
    print(f"[入库] 提交组数：{len(report['groups'])}")
    for g in report["groups"]:
        e = g["entries"]
        c = g["cards"]
        enc = "、".join(sorted({f["encoding"] for f in g["files"]}))
        print(f"  - {g['group']}（{enc}）：条目 {e['rows']} 条，改动字段 {e['changed_fields']}；"
              f"卡片 {c['rows']} 项，已判 {c['judged']}，理由 {c['reason_filled']}")
    print(f"[合并] 主审校卡 {len(merged_cards)} 项，已判 {all_judged}，填写理由 {all_reason}")
    print(f"[合并] 条目改动字段 {len(changed_entries)} 处")
    if issues:
        print(f"[问题] {len(issues)} 条：")
        for item in issues[:10]:
            print(f"  - {item}")
    else:
        print("[问题] 0 条")
    print(f"[产物] {merged_cards_path}")
    print(f"[产物] {merged_entries_path}")
    print(f"[产物] {report_path}")

    return 1 if any("error" in i for i in issues) else 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
