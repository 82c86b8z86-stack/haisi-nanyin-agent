#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 project/assets 的 CSV 导出为 LightRAG 可消费的文档与图谱三元组。

设计原则：
1. 只导出结构化字段，不解析答案正文，避免凭空补关系。
2. 默认只导出「已发布」的问答与术语；--include-draft 用于开发调试。
3. 所有 D 引用必须能在资料台账中解析，所有实体/关系类型必须在 ontology.json 白名单内。
4. 曲目 ID 持久化在 server/data/id_map.json，创建后不复用。

用法：
    python server/tools/export_to_lightrag.py --include-draft
    python server/tools/export_to_lightrag.py --status 已发布

产物（默认 server/data/export/）：
    documents.jsonl   每行一个实体文档（FAQ / 曲目 / 术语 / 资料）
    triples.csv       图谱三元组（subject, relation, object, evidence）
    manifest.json     本次导出的统计、错误与警告
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

STATUS_PUBLISHED = "已发布"
REF_SPLIT_RE = re.compile(r"\s*/\s*(?=D\d{3})")
LIST_SPLIT_RE = re.compile(r"\s*[/、，,]\s*")
REF_ID_RE = re.compile(r"^(D\d{3})(.*)$")
ID_RE = re.compile(r"^[A-Z]\d{3}$")


def read_csv(path: Path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def split_list(raw):
    if not raw:
        return []
    raw = raw.strip()
    if raw in ("", "—", "-", "无"):
        return []
    return [p.strip() for p in LIST_SPLIT_RE.split(raw) if p.strip() and p.strip() not in ("—", "-")]


def split_ids(raw):
    """关联条目字段兼容“Q001 / Q003”与“Q001 Q003”两种写法。"""
    if not raw:
        return []
    tokens = re.split(r"[\s/、，,]+", raw.strip())
    return [t for t in tokens if t and t not in ("—", "-")]


def parse_refs(raw):
    """解析出处字段，兼容两种写法：
    - D001#项目简介1-2段 / D003#正文首段
    - D001#D003#D007（无定位，逐项给出警告）
    """
    refs = []
    if not raw or raw.strip() in ("", "—", "-"):
        return refs
    for chunk in REF_SPLIT_RE.split(raw.strip()):
        current = None
        for tok in chunk.split("#"):
            tok = tok.strip()
            if not tok:
                continue
            m = REF_ID_RE.match(tok)
            if m:
                current = {"id": m.group(1), "locator": m.group(2).strip()}
                refs.append(current)
            elif current:
                current["locator"] = (current["locator"] + " " + tok).strip()
    seen, out = set(), []
    for r in refs:
        key = (r["id"], r["locator"])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def is_forbidden_pair(a: str, b: str, never_merge) -> bool:
    pair = {a, b}
    return any(set(p) == pair for p in never_merge)


def load_banned_terms(path: Path):
    if not path.exists():
        return []
    terms = []
    for row in read_csv(path):
        raw = (row.get("禁用词或句式") or "").strip()
        for t in re.split(r"\s*/\s*|、", raw):
            t = t.strip()
            if len(t) >= 2 and "…" not in t and "..." not in t:
                terms.append(t)
    return sorted(set(terms), key=len, reverse=True)


class Registry:
    def __init__(self):
        self.by_id = {}
        self.duplicates = []

    def add(self, eid: str, etype: str, title: str):
        if eid in self.by_id:
            self.duplicates.append(eid)
            return
        self.by_id[eid] = {"id": eid, "type": etype, "title": title}


def load_id_map(path: Path):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_id_map(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def assign_track_id(name: str, id_map):
    tracks = id_map.setdefault("曲目", {})
    if name not in tracks:
        used = set(tracks.values())
        i = 1
        while f"S{i:03d}" in used:
            i += 1
        tracks[name] = f"S{i:03d}"
    return tracks[name]


def main() -> int:
    parser = argparse.ArgumentParser(description="导出南音内容为 LightRAG 文档与三元组")
    parser.add_argument("--assets", default="project/assets", help="CSV 目录")
    parser.add_argument("--out", default="server/data/export", help="输出目录")
    parser.add_argument("--ontology", default="server/config/ontology.json", help="白名单文件")
    parser.add_argument("--id-map", default="server/data/id_map.json", help="曲目 ID 持久化文件")
    parser.add_argument("--status", default=STATUS_PUBLISHED, help="导出状态，默认“已发布”")
    parser.add_argument("--include-draft", action="store_true", help="导出全部状态（开发用）")
    parser.add_argument("--strict-locator", action="store_true", help="缺少出处定位时视为错误")
    args = parser.parse_args()

    assets = Path(args.assets)
    out_dir = Path(args.out)
    ontology = json.loads(Path(args.ontology).read_text(encoding="utf-8"))

    entity_types = ontology["entity_types"]
    relation_types = ontology["relation_types"]
    norm = ontology.get("normalization", {})
    never_merge = norm.get("never_merge", [])

    faq_rows = read_csv(assets / "条目表.csv")
    source_rows = read_csv(assets / "资料台账.csv")
    term_rows = read_csv(assets / "术语表-v0.csv")
    banned_terms = load_banned_terms(assets / "禁用清单-v0.csv")

    # ---------- 别名与归一 ----------
    alias_map = {}
    if norm.get("use_terminology_aliases", True):
        for row in term_rows:
            canon = (row.get("标准写法") or "").strip()
            if not canon:
                continue
            for alias in split_list(row.get("别名或相关写法")):
                if alias and alias != canon and not is_forbidden_pair(alias, canon, never_merge):
                    alias_map[alias] = canon
    for alias, canon in norm.get("manual_aliases", {}).items():
        if not is_forbidden_pair(alias, canon, never_merge):
            alias_map[alias] = canon

    track_aliases = norm.get("track_aliases", {})

    def normalize_track(name: str) -> str:
        return track_aliases.get(name, name)

    # ---------- 实体注册（基于全量数据，保证 ID 稳定） ----------
    registry = Registry()
    for row in source_rows:
        registry.add((row.get("资料编号") or "").strip(), "资料", (row.get("名称") or "").strip())
    for row in term_rows:
        registry.add((row.get("术语ID") or "").strip(), "术语", (row.get("标准写法") or "").strip())
    for row in faq_rows:
        registry.add((row.get("条目ID") or "").strip(), "FAQ", (row.get("问题") or "").strip())

    id_map = load_id_map(Path(args.id_map))
    track_id_by_name = {}
    for row in faq_rows:
        for name in split_list(row.get("关联曲目")):
            name = normalize_track(name)
            if name not in track_id_by_name:
                tid = assign_track_id(name, id_map)
                track_id_by_name[name] = tid
                registry.add(tid, "曲目", name)

    errors, warnings = [], []

    def err(code, eid, msg):
        errors.append({"code": code, "id": eid, "message": msg})

    def warn(code, eid, msg):
        warnings.append({"code": code, "id": eid, "message": msg})

    for dup in registry.duplicates:
        err("DUPLICATE_ID", dup, "ID 重复")

    # 类型前缀必须与白名单一致
    prefix_to_type = {v["prefix"]: k for k, v in entity_types.items() if v.get("prefix")}
    for eid, ent in registry.by_id.items():
        expected = prefix_to_type.get(eid[:1])
        if expected is None:
            err("UNKNOWN_ID_PREFIX", eid, f"ID 前缀 {eid[:1]} 不在白名单")
        elif eid[1:].isdigit() and ent["type"] != expected:
            err("TYPE_PREFIX_MISMATCH", eid, f"ID 前缀对应 {expected}，实际登记为 {ent['type']}")

    # ---------- 状态过滤 ----------
    def status_ok(value: str) -> bool:
        return args.include_draft or (value or "").strip() == args.status

    included_faqs = [r for r in faq_rows if status_ok(r.get("状态"))]
    included_terms = [r for r in term_rows if status_ok(r.get("状态"))]

    referenced_source_ids = set()
    for row in included_faqs:
        for ref in parse_refs(row.get("出处")):
            referenced_source_ids.add(ref["id"])

    if args.include_draft:
        included_sources = source_rows
    else:
        included_sources = [s for s in source_rows if (s.get("资料编号") or "").strip() in referenced_source_ids]

    included_track_ids = set()
    for row in included_faqs:
        for name in split_list(row.get("关联曲目")):
            tid = track_id_by_name.get(normalize_track(name))
            if tid:
                included_track_ids.add(tid)

    # ---------- 关系白名单校验 ----------
    def check_relation(rel, sid, s_type, oid, o_type):
        if rel not in relation_types:
            err("UNKNOWN_RELATION", sid, f"关系类型“{rel}”不在白名单")
            return False
        definition = relation_types[rel]
        subjects = definition.get("subject", [])
        objects = definition.get("object", [])
        if "*" not in subjects and s_type not in subjects:
            err("RELATION_SUBJECT_MISMATCH", sid, f"关系“{rel}”不允许 {s_type} 作为主语")
            return False
        if "*" not in objects and o_type not in objects:
            err("RELATION_OBJECT_MISMATCH", sid, f"关系“{rel}”不允许 {o_type} 作为宾语")
            return False
        return True

    documents = []
    triples = []
    seen_triples = set()

    def add_triple(sid, rel, oid, evidence):
        s_ent = registry.by_id.get(sid)
        o_ent = registry.by_id.get(oid)
        if not s_ent:
            err("MISSING_SUBJECT", sid, "三元组主语不存在")
            return
        if not o_ent:
            err("MISSING_OBJECT", oid, f"{sid} 的关系“{rel}”指向不存在的实体 {oid}")
            return
        if not check_relation(rel, sid, s_ent["type"], oid, o_ent["type"]):
            return
        key = (sid, rel, oid)
        if key in seen_triples:
            return
        seen_triples.add(key)
        triples.append({
            "subject_id": sid,
            "subject_type": s_ent["type"],
            "relation": rel,
            "object_id": oid,
            "object_type": o_ent["type"],
            "evidence": evidence,
        })

    # ---------- FAQ 文档 ----------
    for row in included_faqs:
        qid = (row.get("条目ID") or "").strip()
        refs = parse_refs(row.get("出处"))
        for ref in refs:
            if ref["id"] not in registry.by_id:
                err("UNRESOLVED_REF", qid, f"出处 {ref['id']} 不在资料台账")
            elif not ref["locator"]:
                if args.strict_locator:
                    err("MISSING_LOCATOR", qid, f"出处 {ref['id']} 缺少定位（页码/段落/时间戳）")
                else:
                    warn("MISSING_LOCATOR", qid, f"出处 {ref['id']} 缺少定位")
            add_triple(qid, "引用", ref["id"], ref["locator"] or "资料台账")

        track_ids = []
        for name in split_list(row.get("关联曲目")):
            tid = track_id_by_name.get(normalize_track(name))
            if tid:
                if tid not in track_ids:
                    track_ids.append(tid)
                add_triple(qid, "关联", tid, "条目表·关联曲目")
            else:
                warn("TRACK_NOT_REGISTERED", qid, f"关联曲目“{name}”未登记")

        related_ids = []
        for raw in split_ids(row.get("关联条目")):
            if raw in registry.by_id:
                related_ids.append(raw)
                add_triple(qid, "关联", raw, "条目表·关联条目")
            else:
                warn("INVALID_RELATED_ID", qid, f"关联条目“{raw}”不存在")

        answer = (row.get("答案") or "").strip()
        for term in banned_terms:
            if term in answer:
                warn("BANNED_PHRASE", qid, f"命中禁用表述“{term}”")
        if not (150 <= len(answer) <= 300):
            warn("ANSWER_LENGTH", qid, f"答案长度 {len(answer)} 字，不在 150–300 区间")

        text_lines = [
            f"问题：{row.get('问题','').strip()}",
            f"口语化变体：{row.get('口语化变体','').strip()}",
            f"答案：{answer}",
            f"大类：{row.get('大类','').strip()}",
        ]
        if track_ids:
            text_lines.append("关联曲目：" + "、".join(track_ids))
        documents.append({
            "id": qid,
            "type": "FAQ",
            "title": (row.get("问题") or "").strip(),
            "text": "\n".join(text_lines),
            "relations": [],  # 统一由 triples.csv 承载
            "source_refs": refs,
            "metadata": {
                "大类": row.get("大类", "").strip(),
                "级别": row.get("级别", "").strip(),
                "状态": row.get("状态", "").strip(),
                "关联曲目": track_ids,
                "关联条目": related_ids,
                "版本": row.get("版本", "").strip(),
                "更新时间": row.get("更新时间", "").strip(),
            },
        })

    # ---------- 曲目文档 ----------
    for tid in sorted(included_track_ids):
        ent = registry.by_id[tid]
        related_q = [d for d in triples if d["relation"] == "关联" and d["object_id"] == tid and d["subject_type"] == "FAQ"]
        qids = [d["subject_id"] for d in related_q]
        documents.append({
            "id": tid,
            "type": "曲目",
            "title": ent["title"],
            "text": "曲目：" + ent["title"] + ("\n相关问答：" + "、".join(qids) if qids else ""),
            "relations": [],
            "source_refs": [],
            "metadata": {"关联问答": qids},
        })

    # ---------- 术语文档 ----------
    for row in included_terms:
        tid = (row.get("术语ID") or "").strip()
        canon = (row.get("标准写法") or "").strip()
        aliases = split_list(row.get("别名或相关写法"))
        documents.append({
            "id": tid,
            "type": "术语",
            "title": canon,
            "text": "\n".join([
                f"术语：{canon}",
                f"别名或相关写法：{'、'.join(aliases)}",
                f"大类：{row.get('大类','').strip()}",
                f"使用规则：{row.get('统一使用规则','').strip()}",
            ]),
            "relations": [],
            "source_refs": [],
            "metadata": {
                "大类": row.get("大类", "").strip(),
                "状态": row.get("状态", "").strip(),
                "别名": aliases,
            },
        })

    # ---------- 资料文档 ----------
    for row in included_sources:
        sid = (row.get("资料编号") or "").strip()
        documents.append({
            "id": sid,
            "type": "资料",
            "title": (row.get("名称") or "").strip(),
            "text": "\n".join([
                f"资料：{row.get('名称','').strip()}",
                f"类型：{row.get('类型','').strip()}",
                f"作者或受访者：{row.get('作者或受访者','').strip()}",
                f"原文摘录：{row.get('原文摘录','').strip()}",
                f"出处定位：{row.get('存放位置','').strip()}",
            ]),
            "relations": [],
            "source_refs": [],
            "metadata": {
                "类型": row.get("类型", "").strip(),
                "证据强度": row.get("证据强度", "").strip(),
                "获取日期": row.get("获取日期", "").strip(),
                "存放位置": row.get("存放位置", "").strip(),
            },
        })

    # ---------- 写产物 ----------
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "documents.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for doc in documents:
            f.write(json.dumps(doc, ensure_ascii=False) + "\n")

    with open(out_dir / "triples.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["subject_id", "subject_type", "relation", "object_id", "object_type", "evidence"])
        writer.writeheader()
        writer.writerows(triples)

    manifest = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "mode": "draft" if args.include_draft else "published",
        "status_filter": "ALL" if args.include_draft else args.status,
        "ontology_version": ontology.get("version"),
        "counts": {
            "faq": len(included_faqs),
            "曲目": len(included_track_ids),
            "术语": len(included_terms),
            "资料": len(included_sources),
            "documents": len(documents),
            "triples": len(triples),
        },
        "errors": errors,
        "warnings": warnings,
        "error_summary": dict(Counter(e["code"] for e in errors)),
        "warning_summary": dict(Counter(w["code"] for w in warnings)),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    save_id_map(Path(args.id_map), id_map)

    print(f"[导出] 模式={manifest['mode']} 状态={manifest['status_filter']}")
    print(f"[导出] 文档 {len(documents)} 条：FAQ {len(included_faqs)} / 曲目 {len(included_track_ids)} / 术语 {len(included_terms)} / 资料 {len(included_sources)}")
    print(f"[导出] 三元组 {len(triples)} 条 -> {out_dir / 'triples.csv'}")
    if errors:
        print(f"[错误] {len(errors)} 条：{manifest['error_summary']}")
        for e in errors[:10]:
            print(f"  - {e['code']} {e['id']}: {e['message']}")
    else:
        print("[错误] 0 条")
    if warnings:
        print(f"[警告] {len(warnings)} 条：{manifest['warning_summary']}")
        for w in warnings[:10]:
            print(f"  - {w['code']} {w['id']}: {w['message']}")
    else:
        print("[警告] 0 条")

    return 1 if errors else 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
