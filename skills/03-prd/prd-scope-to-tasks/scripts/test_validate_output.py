#!/usr/bin/env python3
"""用完整示例及损坏交付验证清单校验器。"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from validate_output import validate


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = (ROOT / "references/example.md").read_text(encoding="utf-8")
FUNCTION_TITLE = "## 本次版本全量功能清单"
TASKS_EXAMPLE, FUNCTION_BODY = EXAMPLE.split(FUNCTION_TITLE, 1)
FUNCTIONS_EXAMPLE = FUNCTION_TITLE + FUNCTION_BODY
EXPORT_DEPENDENCY = "功能依赖：F-002 依赖 F-001（先提供退款异常原因）"
QUERY_ACCEPTANCE = "原有查询范围和权限保持有效"


class OutputValidationTests(unittest.TestCase):
    def test_complete_delivery_with_multiple_stories_and_shared_work(self):
        self.assertEqual(validate(EXAMPLE), [])

    def test_empty_or_header_only_delivery_is_rejected(self):
        for text in ("", "# 版本清单\n", "## 任务拆分清单\n| 用户故事 | 任务描述 | 任务详细说明 | 变更类型 | 人员角色 | 人员 | 预计工时 |\n| --- | --- | --- | --- | --- | --- | --- |\n"):
            with self.subTest(text=text):
                self.assertTrue(validate(text))

    def test_single_deliverable_requires_matching_mode(self):
        tasks, functions = EXAMPLE.split(FUNCTION_TITLE, 1)
        functions = FUNCTION_TITLE + functions
        self.assertTrue(validate(tasks))
        self.assertTrue(validate(functions))
        self.assertEqual(validate(tasks, only="tasks"), [])
        self.assertEqual(validate(functions, only="functions"), [])
        self.assertTrue(validate(EXAMPLE, only="tasks"))

    def test_role_and_change_type_cannot_be_merged(self):
        for before, after in (("| 修改 | 前端 |", "| 修改 | 前端/后端 |"), ("| 新增 | 后端 |", "| 新增/修改 | 后端 |")):
            with self.subTest(after=after):
                self.assertTrue(validate(EXAMPLE.replace(before, after, 1)))

    def test_unassigned_people_and_hours_are_blank_by_default(self):
        filled = EXAMPLE.replace("| 修改 | 前端 | | |", "| 修改 | 前端 | 张三 | 8 |", 1)
        self.assertTrue(validate(filled))
        self.assertEqual(validate(filled, allow_filled_estimates=True), [])

    def test_unresolved_change_type_is_not_a_confirmed_row(self):
        self.assertTrue(validate(EXAMPLE.replace("| 修改 | 前端 |", "| 待确认 | 前端 |", 1)))

    def test_details_need_actual_content_and_acceptance_and_dependencies(self):
        for before, after in (("本次工作内容：现有列表", "范围：现有列表"), ("验收要点：异常原因", "验收要点：；异常原因"), (QUERY_ACCEPTANCE, f"{QUERY_ACCEPTANCE}；依赖项：")):
            with self.subTest(after=after):
                self.assertTrue(validate(EXAMPLE.replace(before, after, 1)))

    def test_missing_function_reference_and_uncovered_scope_are_rejected(self):
        self.assertTrue(validate(EXAMPLE.replace("F-001、F-002", "F-999", 1)))
        self.assertTrue(validate(EXAMPLE.replace("F-002 退款核对结果导出", "F-003 退款核对结果导出", 1)))

    def test_separate_files_detect_omissions_in_both_directions(self):
        functions = FUNCTIONS_EXAMPLE.replace("F-002 退款核对结果导出", "F-003 退款核对结果导出")
        issues = validate(TASKS_EXAMPLE, functions_text=functions)
        self.assertIn("任务引用不存在的功能：F-002", issues)
        self.assertIn("功能没有对应任务：F-003", issues)

    def test_separate_files_detect_inconsistent_function_dependencies(self):
        functions = FUNCTIONS_EXAMPLE.replace(f"；{EXPORT_DEPENDENCY}", "")
        issues = validate(TASKS_EXAMPLE, functions_text=functions)
        self.assertTrue(any("前置关系不一致" in issue for issue in issues))

    def test_separate_files_require_the_respective_lists(self):
        self.assertTrue(validate(FUNCTIONS_EXAMPLE, functions_text=TASKS_EXAMPLE))
        self.assertTrue(validate(EXAMPLE, functions_text=FUNCTIONS_EXAMPLE))

    def test_duplicate_estimation_rows_are_rejected(self):
        self.assertTrue(validate(EXAMPLE.replace("T-002 退款进度查询接口调整", "T-001 退款进度查询接口调整", 1)))
        self.assertTrue(validate(EXAMPLE.replace("F-002 退款核对结果导出", "F-001 退款核对结果导出", 1)))

    def test_missing_or_self_dependencies_are_rejected(self):
        for value in ("T-999", "T-002"):
            with self.subTest(value=value):
                text = EXAMPLE.replace(QUERY_ACCEPTANCE, f"{QUERY_ACCEPTANCE}；依赖项：{value}", 1)
                self.assertTrue(validate(text))

    def test_function_dependencies_are_checked_in_every_linked_task(self):
        text = EXAMPLE.replace(f"；{EXPORT_DEPENDENCY}", "", 1)
        self.assertTrue(any("前置关系不一致" in issue for issue in validate(text)))
        tasks = text.split(FUNCTION_TITLE, 1)[0]
        self.assertTrue(any("前置关系不一致" in issue for issue in validate(tasks, only="tasks")))

    def test_function_dependencies_need_a_related_source_and_known_prerequisite(self):
        for replacement, expected in (
            ("功能依赖：F-003 依赖 F-001", "与本行功能不一致"),
            ("功能依赖：F-002 依赖 F-002", "不能依赖自身"),
            ("功能依赖：F-002 依赖 F-999", "不存在的前置功能"),
            ("功能依赖：无", "无依赖时省略"),
        ):
            with self.subTest(replacement=replacement):
                text = EXAMPLE.replace(EXPORT_DEPENDENCY, replacement)
                self.assertTrue(any(expected in issue for issue in validate(text)))

    def test_function_cycles_are_rejected_in_the_function_list(self):
        functions = FUNCTION_TITLE + EXAMPLE.split(FUNCTION_TITLE, 1)[1]
        text = functions.replace(
            "保留原有查询行为", "保留原有查询行为；功能依赖：F-001 依赖 F-002（先交付导出）"
        )
        self.assertTrue(any("功能依赖存在循环" in issue for issue in validate(text, only="functions")))

    def test_legacy_output_without_function_dependencies_remains_valid(self):
        legacy = EXAMPLE.replace(f"；{EXPORT_DEPENDENCY}", "")
        legacy = legacy.replace(QUERY_ACCEPTANCE, f"{QUERY_ACCEPTANCE}；依赖项：无")
        self.assertEqual(validate(legacy), [])

    def test_existing_function_comparison_cannot_be_omitted(self):
        self.assertTrue(validate(EXAMPLE.replace("现状：支持查看", "说明：支持查看", 1)))
        self.assertTrue(validate(EXAMPLE.replace("本次变化：为客服", "本次变化：；为客服", 1)))

    def test_nonexistent_menu_level_can_be_explicitly_absent(self):
        self.assertEqual(validate(EXAMPLE), [])
        self.assertTrue(validate(EXAMPLE.replace("| 退款管理 | 无 | F-001", "| 退款管理 | | F-001", 1)))

    def test_extra_columns_and_broken_rows_are_rejected(self):
        self.assertTrue(validate(EXAMPLE.replace("| 人员 | 预计工时 |", "| 人员 | 预计工时 | 接口路径 |", 1)))
        self.assertTrue(validate(EXAMPLE.replace("| 修改 | 前端 | | |", "| 修改 | 前端 | |", 1)))

    def test_fenced_example_is_not_mistaken_for_real_delivery(self):
        self.assertTrue(validate("```markdown\n" + EXAMPLE + "\n```"))

    def test_cli_exit_codes_and_single_delivery_flags(self):
        script = ROOT / "scripts/validate_output.py"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "清单.md"
            path.write_text(EXAMPLE, encoding="utf-8")
            good = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            path.write_text(EXAMPLE.split(FUNCTION_TITLE, 1)[0], encoding="utf-8")
            single = subprocess.run([sys.executable, str(script), str(path), "--only", "tasks"], capture_output=True, text=True)
            self.assertEqual(single.returncode, 0, single.stdout + single.stderr)
            path.write_text("", encoding="utf-8")
            bad = subprocess.run([sys.executable, str(script), str(path)], capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
            missing = subprocess.run([sys.executable, str(script), str(path.parent / "不存在.md")], capture_output=True, text=True)
            self.assertEqual(missing.returncode, 2)

    def test_cli_accepts_two_files_and_reports_omissions(self):
        script = ROOT / "scripts/validate_output.py"
        with tempfile.TemporaryDirectory() as directory:
            tasks = Path(directory) / "任务拆分清单.md"
            functions = Path(directory) / "本次版本全量功能清单.md"
            tasks.write_text(TASKS_EXAMPLE, encoding="utf-8")
            functions.write_text(FUNCTIONS_EXAMPLE, encoding="utf-8")
            command = [sys.executable, str(script), str(tasks), str(functions)]
            good = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
            functions.write_text(
                FUNCTIONS_EXAMPLE.replace("F-002 退款核对结果导出", "F-003 退款核对结果导出"),
                encoding="utf-8",
            )
            bad = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
            self.assertIn("任务引用不存在的功能：F-002", bad.stdout)
            self.assertIn("功能没有对应任务：F-003", bad.stdout)


if __name__ == "__main__":
    unittest.main()
