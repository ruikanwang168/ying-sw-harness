#!/usr/bin/env python3
"""验证开发进度 CLI 的确认边界、依赖顺序和执行证据。"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).with_name("progress.py")
PRD = """# 退款 PRD

## 退款进度

列表提供退款异常原因。

## 核对导出

导出复用退款进度的异常原因。
"""
CATALOG = """## 本次版本全量功能清单

| 模块 | 一级菜单 | 二级菜单 | 三级菜单 | 功能描述 | 功能说明 | 变更类型 |
| --- | --- | --- | --- | --- | --- | --- |
| 进度 | 售后 | 退款 | 无 | F-001 异常原因 | 现状：仅显示状态；本次变化：显示异常原因；需求依据：PRD「退款进度」。 | 修改 |
| 导出 | 售后 | 退款 | 无 | F-002 核对导出 | 现状：无导出；本次变化：导出核对结果；需求依据：PRD「核对导出」；功能依赖：F-002 依赖 F-001（提供异常原因）。 | 新增 |

## 模块依赖与执行顺序

| 模块 | 覆盖功能 | 直接前置模块及交付条件 | 开发批次 |
| --- | --- | --- | --- |
| M-001 进度 | F-001 | 无 | 1 |
| M-002 导出 | F-002 | M-001 先交付 F-001 的异常原因 | 2 |
"""
PLAN = """---
last_updated: 2026-12-02
status: active
owner: ying
feature_id: F-001
module_id: M-001
---

# F-001 异常原因

## 背景与检索

在 PRD「退款进度」的退款列表展示异常原因，沿用 refund/query.py 的 lookup 查询。

## 数据库

沿用 refund.progress_reason，保持现有结构。

## 接口

GET /refunds 的每项记录返回可为空的字符串 reason。

## 页面

退款列表展示 reason，值为空时显示已有空值提示。

## 验收

使用含异常原因的退款记录查询列表，确认页面和接口返回同一原因。
"""
LEGACY_PLAN = PLAN.replace("## 背景与检索", "## 需求与定位").replace(
    "## 数据库",
    "## 前置条件\n\n沿用现有查询能力。\n\n"
    "## 实施步骤\n\n复用当前进度记录的原因字段。\n\n## 数据库",
).replace("## 验收", "## 验收与完成")
REVIEW_BODY = """
## 材料与版本

- PRD：测试文件
- 全量功能清单：测试文件
- 原型：本测试不涉及真实浏览器
- 现有前端：测试夹具
- 现有后端：测试夹具

## 需求覆盖与裁决

测试 PRD 中的查询和导出分别对应 F-001、F-002。

## 用户确认

此处模拟确认，仅用于自动化测试。
"""


class ProgressCliTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.prd = self.root / "PRD.md"
        self.catalog = self.root / "本次版本全量功能清单.md"
        self.review = self.root / "输入确认.md"
        self.progress = self.root / "开发任务进度.json"
        self.prd.write_text(PRD, encoding="utf-8")
        self.catalog.write_text(CATALOG, encoding="utf-8")

    def run_cli(self, *arguments, success=True):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *map(str, arguments)],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        output = result.stdout + result.stderr
        if success:
            self.assertEqual(result.returncode, 0, output)
        else:
            self.assertNotEqual(result.returncode, 0, output)
            self.assertNotIn("Traceback", output)
        return result.stdout

    def write_review(self, confirmation="confirmed", body=REVIEW_BODY):
        prd_hash = hashlib.sha256(self.prd.read_bytes()).hexdigest()
        catalog_hash = hashlib.sha256(self.catalog.read_bytes()).hexdigest()
        self.review.write_text(
            f"---\nlast_updated: 2026-12-02\nstatus: active\nowner: ying\n"
            f"input_confirmation: {confirmation}\nprd_sha256: {prd_hash}\n"
            f"catalog_sha256: {catalog_hash}\n---\n\n{body}",
            encoding="utf-8",
        )

    def init(self, *, success=True):
        return self.run_cli(
            "init", self.prd, self.catalog, self.progress, "--review", self.review, success=success
        )

    def update(self, phase, state, evidence=None, *, success=True):
        arguments = ["update", self.progress, "F-001", "--phase", phase, "--state", state]
        if evidence is not None:
            arguments.extend(("--evidence", evidence))
        return self.run_cli(*arguments, success=success)

    def write_plan(self, contents=PLAN):
        path = self.root / "modules" / "M-001" / "F-001.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
        return path

    def test_audit_returns_input_hashes_and_catalog(self):
        result = json.loads(self.run_cli("audit", self.prd, self.catalog))
        self.assertEqual(result["prd_sha256"], hashlib.sha256(self.prd.read_bytes()).hexdigest())
        self.assertEqual(result["catalog_sha256"], hashlib.sha256(self.catalog.read_bytes()).hexdigest())
        self.assertEqual(len(result["modules"]), 2)
        self.assertEqual(len(result["features"]), 2)
        self.assertFalse(self.progress.exists())

    def test_audit_rejects_missing_dependencies_and_cycles(self):
        missing = CATALOG.replace("F-002 依赖 F-001", "F-002 依赖 F-999")
        cycle = CATALOG.replace(
            "需求依据：PRD「退款进度」。",
            "需求依据：PRD「退款进度」；功能依赖：F-001 依赖 F-002（先提供导出）。",
        )
        for invalid in (missing, cycle):
            with self.subTest(catalog=invalid):
                self.catalog.write_text(invalid, encoding="utf-8")
                self.run_cli("audit", self.prd, self.catalog, success=False)

    def test_init_requires_confirmation_for_the_exact_current_inputs(self):
        self.write_review("pending")
        self.init(success=False)
        self.assertFalse(self.progress.exists())

        self.write_review()
        self.prd.write_text(PRD + "\n补充验收条件。\n", encoding="utf-8")
        self.init(success=False)
        self.assertFalse(self.progress.exists())

        self.write_review()
        self.init()
        self.run_cli("validate", self.progress)

    def test_confirmed_record_requires_materials_coverage_and_confirmation_evidence(self):
        self.write_review(body=REVIEW_BODY.replace("- 现有后端：测试夹具\n", ""))
        self.init(success=False)
        self.write_review(body=REVIEW_BODY.split("## 用户确认")[0])
        self.init(success=False)
        self.assertFalse(self.progress.exists())

    def test_plan_order_advances_after_current_module_is_ready(self):
        self.write_review()
        self.init()

        first = json.loads(self.run_cli("next", self.progress))
        self.assertEqual(first["module_id"], "M-001")
        self.assertEqual(first["features"], ["F-001"])

        self.write_plan()
        self.update("plan", "ready", "已逐条核验需求、改动位置和验收。")
        second = json.loads(self.run_cli("next", self.progress))
        self.assertEqual(second["module_id"], "M-002")
        self.assertEqual(second["features"], ["F-002"])

    def test_ready_requires_matching_plan_and_detects_later_changes(self):
        self.write_review()
        self.init()
        pending = self.progress.read_bytes()

        self.update("plan", "ready", "已审核。", success=False)
        self.write_plan(PLAN.replace("module_id: M-001", "module_id: M-002"))
        self.update("plan", "ready", "已审核。", success=False)
        self.assertEqual(self.progress.read_bytes(), pending)

        path = self.write_plan()
        self.update("plan", "ready", "已审核。")
        self.run_cli("validate", self.progress)
        path.write_text(PLAN + "\n新增业务条件。\n", encoding="utf-8")
        self.run_cli("validate", self.progress, success=False)

    def test_acceptance_requires_completed_development_and_evidence(self):
        self.write_review()
        self.init()
        self.write_plan()
        self.update("plan", "ready", "已审核。")

        self.update("acceptance", "passed", "验收记录", success=False)
        self.update("development", "in_progress", "开始实现。")
        self.update("development", "done", "已提交变更，退款查询测试通过。")
        self.update("acceptance", "passed", success=False)
        self.update("acceptance", "passed", "实际查询并确认接口与页面的异常原因一致。")
        self.run_cli("validate", self.progress)

    def test_legacy_plans_and_short_plan_without_database_changes(self):
        self.write_review()
        self.init()
        self.write_plan(PLAN.split("## 验收")[0])
        self.update("plan", "ready", "已审核。", success=False)
        short_plan = PLAN.split("## 背景与检索")[0] + """## 开发定位

PRD「退款进度」，修改 refund/query.py。

## 页面

退款列表展示异常原因，空值沿用现有提示。

## 接口

GET /refunds 返回可为空的 reason，沿用退款列表权限。
"""
        self.write_plan(short_plan.split("## 页面")[0])
        self.update("plan", "ready", "已审核。", success=False)
        for contents in (LEGACY_PLAN, PLAN, short_plan):
            with self.subTest(headings=contents.count("## ")):
                self.write_plan(contents)
                self.update("plan", "ready", "已审核。")
                self.run_cli("validate", self.progress)

    def test_development_requires_deliveries_listed_only_at_module_level(self):
        self.catalog.write_text(
            CATALOG.replace("；功能依赖：F-002 依赖 F-001（提供异常原因）", ""),
            encoding="utf-8",
        )
        self.write_review()
        self.init()
        export = self.root / "modules" / "M-002" / "F-002.md"
        export.parent.mkdir(parents=True)
        export.write_text(PLAN.replace("F-001", "F-002").replace("M-001", "M-002"), encoding="utf-8")
        base = ["update", self.progress, "F-002"]
        self.run_cli(*base, "--phase", "plan", "--state", "ready", "--evidence", "已确认契约")
        start = ["--phase", "development", "--state", "in_progress", "--evidence", "已核验上游"]
        self.run_cli(*base, *start, success=False)
        self.write_plan()
        self.update("plan", "ready", "已审核。")
        report = json.loads(self.run_cli("status", self.progress))
        self.assertEqual(report["development_ready"], ["F-001"])
        self.assertEqual(report["development_waiting"], {"F-002": ["F-001"]})
        self.update("development", "done", "查询已交付，测试通过。")
        report = json.loads(self.run_cli("status", self.progress))
        self.assertEqual(report["development_ready"], ["F-002"])
        self.assertEqual(report["development_waiting"], {})
        self.run_cli(*base, *start)
        report = json.loads(self.run_cli("status", self.progress))
        self.assertEqual(report["development_ready"], [])
        self.run_cli("validate", self.progress)

    def test_status_tracks_acceptance_blockers_and_retries(self):
        self.write_review()
        self.init()
        self.write_plan()
        self.update("plan", "ready", "已审核。")
        reason = "待为隔离环境配置测试角色。"
        self.update("acceptance", "blocked", reason, success=False)
        self.update("development", "done", "代码已实现。")
        for state, evidence in (
            ("not_started", ""),
            ("blocked", reason),
            ("failed", "权限回归未通过，等待复验。"),
        ):
            with self.subTest(state=state):
                if evidence:
                    self.update("acceptance", state, evidence)
                report = json.loads(self.run_cli("status", self.progress))
                self.assertEqual(
                    report["acceptance_pending"], {"F-001": {"state": state, "evidence": evidence}},
                )
        self.update("acceptance", "passed", "联测和权限回归通过。")
        report = json.loads(self.run_cli("status", self.progress))
        self.assertEqual(report["acceptance_pending"], {})


if __name__ == "__main__":
    unittest.main()
