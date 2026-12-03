#!/usr/bin/env python3
"""从版本功能清单建立进度，校验计划及实际执行状态。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from tempfile import NamedTemporaryFile


FEATURE_HEADER = "模块|一级菜单|二级菜单|三级菜单|功能描述|功能说明|变更类型".split("|")
MODULE_HEADER = "模块|覆盖功能|直接前置模块及交付条件|开发批次".split("|")
PLAN_SECTIONS = ["开发定位", "页面", "接口", "数据库"]
LEGACY_PLAN_SECTIONS = (
    ["背景与检索", "数据库", "接口", "页面", "验收"],
    ["需求与定位", "前置条件", "实施步骤", "数据库", "接口", "页面", "验收与完成"],
)
REVIEW_SECTIONS = ["材料与版本", "需求覆盖与裁决", "用户确认"]
MATERIALS = ["PRD", "全量功能清单", "原型", "现有前端", "现有后端"]
INITIAL = {"plan": "pending", "development": "not_started", "acceptance": "not_started"}
STATES = {
    "plan": {"pending", "blocked", "ready"},
    "development": {"not_started", "in_progress", "done"},
    "acceptance": {"not_started", "blocked", "failed", "passed"},
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def markdown(path):
    return path.read_text(encoding="utf-8-sig")


def frontmatter(text):
    """只读取本工具使用的 YAML 顶层单行字段。"""
    lines = text.splitlines()
    require(lines and lines[0] == "---" and "---" in lines[1:], "缺少 YAML 文档元信息")
    end = lines.index("---", 1)
    fields = {}
    for line in lines[1:end]:
        if match := re.fullmatch(r"([a-z_][a-z_0-9]*):\s*(.*?)\s*", line):
            key, value = match.groups()
            require(key not in fields, f"文档元信息重复：{key}")
            fields[key] = value.strip("'\"")
    return fields, "\n".join(lines[end + 1:])


def ids(text, prefix):
    return list(dict.fromkeys(re.findall(rf"(?<![A-Za-z0-9-]){prefix}-[0-9]+(?![A-Za-z0-9-])", text)))


def markdown_sections(body):
    sections = {}
    active = None
    fenced = False
    for line in body.splitlines():
        if line.strip().startswith(("~~~", chr(96) * 3)):
            fenced = not fenced
        elif not fenced and line.startswith("## "):
            active = line[3:].strip()
            require(active not in sections, f"章节重复：{active}")
            sections[active] = []
        elif active and line.strip():
            sections[active].append(line)
    require(not fenced, "存在未闭合的代码块")
    return sections


def markdown_rows(text, header):
    table = False
    fenced = False
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("~~~", chr(96) * 3)):
            fenced = not fenced
            table = False
        if fenced or not (stripped.startswith("|") and stripped.endswith("|")):
            table = False
            continue
        cells = [item.strip() for item in re.split(r"(?<!\\)\|", stripped[1:-1])]
        if cells == header:
            require(not rows and not table, f"重复的清单表头：{'、'.join(header)}")
            table = True
            continue
        if table and not all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            require(len(cells) == len(header), f"清单列数与表头不符：{stripped}")
            rows.append(cells)
    require(rows, f"缺少清单数据行：{'、'.join(header)}")
    return rows


def named_id(value, prefix):
    match = re.fullmatch(rf"({prefix}-[0-9]+)\s+(.+)", value)
    require(match, f"须使用 {prefix}-数字 编号和名称：{value}")
    return match.groups()


def ordered_nodes(graph, label):
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError as error:
        cycle = " → ".join(reversed(error.args[1]))
        raise ValueError(f"{label}存在循环：{cycle}") from error


def read_catalog(path):
    text = markdown(path)
    modules = {}
    for title, scope, conditions, batch in markdown_rows(text, MODULE_HEADER):
        module_id, name = named_id(title, "M")
        require(module_id not in modules, f"模块编号重复：{module_id}")
        require(batch.isdecimal() and int(batch) > 0, f"{module_id} 的开发批次需要确认：{batch}")
        upstream = ids(conditions, "M")
        require(conditions == "无" or upstream, f"{module_id} 缺少明确的前置模块：{conditions}")
        modules[module_id] = {
            "name": name, "batch": int(batch), "features": ids(scope, "F"),
            "depends_on": upstream, "delivery_conditions": conditions,
        }

    features = {}
    for module, _, _, _, title, description, change in markdown_rows(text, FEATURE_HEADER):
        feature_id, name = named_id(title, "F")
        candidates = ids(module, "M") or [
            key for key, value in modules.items() if value["name"] == module
        ]
        require(len(candidates) == 1 and candidates[0] in modules,
                f"{feature_id} 的主责模块无法唯一定位：{module}")
        module_id = candidates[0]
        require(feature_id not in features, f"功能编号重复：{feature_id}")
        require(change in {"新增", "修改", "删除"}, f"{feature_id} 的变更类型需要确认：{change}")
        dependencies = re.findall(r"(?:^|[；;])\s*功能依赖[：:]([^；;]*)", description)
        require(len(dependencies) <= 1, f"{feature_id} 的前置功能须写在一段内")
        upstream = []
        if dependencies:
            field = dependencies[0].strip()
            match = re.fullmatch(rf"{feature_id}\s+依赖\s+(.+)", field)
            require(match, f"{feature_id} 的功能依赖格式不符：{field}")
            upstream = ids(match.group(1), "F")
            require(upstream, f"{feature_id} 的功能依赖缺少前置编号")
        features[feature_id] = {
            "name": name, "module_id": module_id, "change": change, "depends_on": upstream,
            "plan_path": f"modules/{module_id}/{feature_id}.md",
        }

    for module_id, module in modules.items():
        scope = {key for key, value in features.items() if value["module_id"] == module_id}
        expected = set(module["features"])
        missing, extra = sorted(scope - expected), sorted(expected - scope)
        require(scope and scope == expected,
                f"{module_id} 覆盖功能不一致。模块表遗漏 {missing}，额外编号 {extra}")
        for dependency in module["depends_on"]:
            require(dependency in modules, f"{module_id} 引用不存在的前置模块 {dependency}")
            require(modules[dependency]["batch"] < module["batch"],
                    f"{module_id} 的前置模块 {dependency} 须位于更早批次")
        for dependency in ids(module["delivery_conditions"], "F"):
            require(dependency in features and features[dependency]["module_id"] in module["depends_on"],
                    f"{module_id} 的前置交付功能 {dependency} 不属于其直接前置模块")

        delivery = ids(module["delivery_conditions"], "F")
        required_features = []
        for upstream in module["depends_on"]:
            specified = [key for key in delivery if features[key]["module_id"] == upstream]
            required_features.extend(specified or modules[upstream]["features"])
        module["required_features"] = required_features

    module_ancestors = {}
    for module_id in sorted(modules, key=lambda key: modules[key]["batch"]):
        upstream_modules = set(modules[module_id]["depends_on"])
        module_ancestors[module_id] = upstream_modules.union(
            *(module_ancestors[key] for key in upstream_modules)
        )

    for feature_id, feature in features.items():
        for dependency in feature["depends_on"]:
            require(dependency in features, f"{feature_id} 引用不存在的前置功能 {dependency}")
            module, upstream = feature["module_id"], features[dependency]["module_id"]
            if upstream != module:
                require(upstream in module_ancestors[module],
                        f"{feature_id} 的前置功能 {dependency} 所属模块 {upstream} 未纳入 {module} 的依赖")
    order = ordered_nodes({key: value["depends_on"] for key, value in features.items()}, "功能依赖")
    for module in modules.values():
        scope = set(module["features"])
        module["features"] = [feature_id for feature_id in order if feature_id in scope]
    return modules, features


def audit(prd, catalog):
    require(markdown(prd).strip(), "PRD 为空")
    prd_hash, catalog_hash = sha256(prd), sha256(catalog)
    modules, features = read_catalog(catalog)
    return {
        "prd_sha256": prd_hash, "catalog_sha256": catalog_hash,
        "modules": modules, "features": features,
    }


def review_snapshot(prd, catalog, review):
    snapshot = audit(prd, catalog)
    fields, body = frontmatter(markdown(review))
    require(fields.get("input_confirmation") == "confirmed",
            "需先取得用户确认并记录输入核对结果")
    for key in ("prd_sha256", "catalog_sha256"):
        require(fields.get(key) == snapshot[key], f"确认记录的 {key} 与当前材料不一致")
    sections = markdown_sections(body)
    for heading in REVIEW_SECTIONS:
        require(sections.get(heading), f"确认记录缺少章节内容：{heading}")
    material_lines = "\n".join(sections["材料与版本"])
    for name in MATERIALS:
        require(re.search(rf"^- {name}[：:][ \t]*\S", material_lines, re.MULTILINE),
                f"确认记录缺少材料定位或状态：{name}")
    return snapshot


def source_record(path):
    return {"path": str(path.resolve()), "sha256": sha256(path)}


def plan_digest(root, feature_id, feature):
    path = root / feature["plan_path"]
    require(path.resolve().is_relative_to(root.resolve()), f"{feature_id} 的计划文件超出输出目录")
    require(path.is_file(), f"{feature_id} 缺少计划文件 {feature['plan_path']}")
    fields, body = frontmatter(markdown(path))
    require(fields.get("feature_id") == feature_id and fields.get("module_id") == feature["module_id"],
            f"{feature_id} 的计划编号与进度不一致")
    sections = markdown_sections(body)
    headings = list(sections)
    compact = ("开发定位" in sections and len(sections) > 1
               and headings == [heading for heading in PLAN_SECTIONS if heading in sections])
    require((compact or headings in LEGACY_PLAN_SECTIONS) and all(sections.values()),
            f"{feature_id} 的计划章节须按模板填写正文")
    return sha256(path)


def read_progress(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    require(data["schema_version"] == 1, "进度文件版本不受支持")
    sources = data["sources"]
    for key in ("prd", "catalog", "review"):
        source = sources[key]
        require(sha256(Path(source["path"])) == source["sha256"], f"{key} 已变化，需要重新核对输入")
    modules, catalog_features = read_catalog(Path(sources["catalog"]["path"]))
    require(data["modules"] == modules, "进度模块与全量功能清单不一致")
    require(data["features"].keys() == catalog_features.keys(), "进度存在功能遗漏或额外编号")
    for feature_id, expected in catalog_features.items():
        feature = data["features"][feature_id]
        require(all(feature.get(key) == value for key, value in expected.items()),
                f"{feature_id} 的进度定位或依赖与清单不一致")
        for phase, allowed in STATES.items():
            entry = feature[phase]
            require(entry["state"] in allowed, f"{feature_id} 的 {phase} 状态无效")
            if entry["state"] != INITIAL[phase]:
                require(isinstance(entry["evidence"], str) and entry["evidence"].strip(),
                        f"{feature_id} 的 {phase} 缺少依据")
    return data


def prerequisites(data, feature):
    module = data["modules"][feature["module_id"]]
    return set(feature["depends_on"]) | set(module["required_features"])


def unfinished_prerequisites(data, feature):
    return [
        dependency for dependency in sorted(prerequisites(data, feature))
        if data["features"][dependency]["development"]["state"] != "done"
    ]


def check_execution(data, root, *, plan_ids=None):
    for feature_id, feature in data["features"].items():
        if feature["plan"]["state"] == "ready" and (plan_ids is None or feature_id in plan_ids):
            require(plan_digest(root, feature_id, feature) == feature["plan"]["sha256"],
                    f"{feature_id} 的就绪计划已变化，请重新审查")
        if feature["development"]["state"] != "not_started":
            require(feature["plan"]["state"] == "ready", f"{feature_id} 开发前必须有就绪计划")
            if missing := unfinished_prerequisites(data, feature):
                raise ValueError(f"{feature_id} 开发前须确认 {'、'.join(missing)} 已完成")
        if feature["acceptance"]["state"] != "not_started":
            require(feature["development"]["state"] == "done", f"{feature_id} 验收前必须完成开发")


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def save_progress(path, data, *, create=False):
    """主代理串行更新；在同一目录写临时文件后原子提交。"""
    temporary = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(dump(data))
        if create:
            os.link(temporary, path)
        else:
            temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def initialize(args):
    snapshot = review_snapshot(args.prd, args.catalog, args.review)
    sources = {key: source_record(getattr(args, key)) for key in ("prd", "catalog", "review")}
    for key in ("prd", "catalog"):
        require(sources[key]["sha256"] == snapshot[f"{key}_sha256"], f"{key} 在核验时已变化")
    features = snapshot["features"]
    for feature in features.values():
        feature.update({phase: {"state": state, "evidence": ""} for phase, state in INITIAL.items()})
    args.progress.parent.mkdir(parents=True, exist_ok=True)
    save_progress(args.progress, {
        "schema_version": 1, "sources": sources, "modules": snapshot["modules"], "features": features,
    }, create=True)


def update(args, data):
    require(args.feature_id in data["features"], f"功能不存在：{args.feature_id}")
    require(args.state in STATES[args.phase] and args.evidence.strip(), "状态不适用或缺少依据")
    feature = data["features"][args.feature_id]
    previous = feature[args.phase]
    entry = {
        "state": args.state, "evidence": args.evidence.strip(),
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if args.phase == "plan" and args.state == "ready":
        entry["sha256"] = plan_digest(args.progress.parent, args.feature_id, feature)
        if feature["development"]["state"] != "not_started":
            require(entry["sha256"] == previous.get("sha256"),
                    "实施已开始，须先保留证据并核对计划变化对开发和验收的影响")
    if args.phase in {"development", "acceptance"}:
        require(args.state != INITIAL[args.phase] or previous["state"] == args.state,
                "已有执行状态须保留证据并在新基线重新核验")
    feature[args.phase] = entry
    relevant_plans = {args.feature_id} | prerequisites(data, feature)
    check_execution(data, args.progress.parent, plan_ids=relevant_plans)
    save_progress(args.progress, data)


def next_module(data):
    modules = sorted(data["modules"].items(), key=lambda item: item[1]["batch"])
    for module_id, module in modules:
        pending = [key for key in module["features"] if data["features"][key]["plan"]["state"] == "pending"]
        if pending:
            return {"module_id": module_id, "features": pending}
    return {"module_id": None, "features": []}


def status_report(data):
    counts = {phase: dict.fromkeys(sorted(states), 0) for phase, states in STATES.items()}
    blocked = {}
    development_ready = []
    development_waiting = {}
    acceptance_pending = {}
    for feature_id, feature in data["features"].items():
        for phase in STATES:
            counts[phase][feature[phase]["state"]] += 1
        plan_state = feature["plan"]["state"]
        development_state = feature["development"]["state"]
        if plan_state == "blocked":
            blocked[feature_id] = feature["plan"]["evidence"]
        if plan_state == "ready" and development_state == "not_started":
            if missing := unfinished_prerequisites(data, feature):
                development_waiting[feature_id] = missing
            else:
                development_ready.append(feature_id)
        acceptance = feature["acceptance"]
        if development_state == "done" and acceptance["state"] != "passed":
            acceptance_pending[feature_id] = {
                "state": acceptance["state"],
                "evidence": acceptance.get("evidence", ""),
            }
    return {"modules": len(data["modules"]), "features": len(data["features"]),
            "states": counts, "blocked": blocked, "next": next_module(data),
            "development_ready": development_ready, "development_waiting": development_waiting,
            "acceptance_pending": acceptance_pending}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("audit", "init"):
        command = commands.add_parser(name)
        command.add_argument("prd", type=Path)
        command.add_argument("catalog", type=Path)
        if name == "init":
            command.add_argument("progress", type=Path)
            command.add_argument("--review", type=Path, required=True)
    for name in ("validate", "next", "status", "update"):
        command = commands.add_parser(name)
        command.add_argument("progress", type=Path)
        if name == "update":
            command.add_argument("feature_id")
            command.add_argument("--phase", choices=STATES, required=True)
            command.add_argument("--state", required=True)
            command.add_argument("--evidence", required=True)
    args = parser.parse_args()
    try:
        if args.command == "audit":
            print(dump(audit(args.prd, args.catalog)), end="")
        elif args.command == "init":
            initialize(args)
        else:
            data = read_progress(args.progress)
            if args.command == "update":
                update(args, data)
            else:
                check_execution(data, args.progress.parent)
                if args.command == "next":
                    print(dump(next_module(data)), end="")
                elif args.command == "status":
                    print(dump(status_report(data)), end="")
                else:
                    print(f"通过：{len(data['modules'])} 个模块，{len(data['features'])} 个功能")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        print(f"校验失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
