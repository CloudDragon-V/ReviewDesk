"""生成入口边界测试 GEN001–GEN025；只运行本地扫描、静态分析与输入校验。"""

import ast
import copy
import unittest

from reviewdesk import generation_workflow
from reviewdesk import intent_precompile as intent
from reviewdesk.models import SourceFile


class GenerationBoundaryInputTests(unittest.TestCase):
    """独立覆盖词法、容量、上下文选择及未保存草稿的风险分区。"""

    @staticmethod
    def required_context_fixture():
        return {
            "需求.py": "## 返回中文问候 ##\ndef greeting():\n    return None\n",
            "active.py": "# 当前未含需求的编辑文件\ndef render(value):\n    return str(value)\n",
        }

    def test_GEN001_unicode_offsets_across_adjacent_crlf_blocks(self):
        """场景：中文路径含表情和组合字符且末行无换行；操作：扫描相邻 CRLF 需求；期望：字符区间逐字对应原文且编号不同。"""
        prefix = '标题 = "🧪e\u0301"\r\n'
        first = "## 读取用户𠮷的记录 ##\r\n"
        second = "## 保留表情🧪与组合字符e\u0301 ##"
        source = prefix + first + second
        blocks = intent.scan_requirements({"业务/用户.py": source})
        self.assertEqual(2, len(blocks))
        self.assertEqual((2, 2, 3, 3), (
            blocks[0]["start_line"], blocks[0]["end_line"],
            blocks[1]["start_line"], blocks[1]["end_line"],
        ))
        self.assertEqual((len(prefix), len(prefix + first)),
                         (blocks[0]["offset"], blocks[1]["offset"]))
        self.assertEqual([first, second], [source[b["offset"]:b["end_offset"]] for b in blocks])
        self.assertEqual(len(source), blocks[1]["end_offset"])
        self.assertNotEqual(blocks[0]["id"], blocks[1]["id"])

    def test_GEN002_carriage_return_only_mask_retains_physical_lines(self):
        """场景：旧式文件仅以 CR 换行；操作：扫描并掩码函数内多行需求；期望：行号正确、CR 不变且语法可编译。"""
        source = "def run():\r    ##\r    # 返回一条记录\r    ##\r\rresult = 1\r"
        blocks = intent.scan_requirements({"legacy.py": source})
        masked = intent.mask_requirements({"legacy.py": source}, blocks)["legacy.py"]
        self.assertEqual((2, 4), (blocks[0]["start_line"], blocks[0]["end_line"]))
        self.assertEqual(source.count("\r"), masked.count("\r"))
        self.assertNotIn("\n", masked)
        self.assertTrue(masked.endswith("\r\rresult = 1\r"))
        compile(masked, "legacy.py", "exec")

    def test_GEN003_escaped_newline_string_cannot_open_requirement(self):
        """场景：普通字符串用反斜杠跨行并含整行伪标记；操作：扫描后续真实需求；期望：只返回字符串外的任务。"""
        source = 'message = "prefix\\\n## 字符串伪需求 ##\\\nsuffix"\n## 真正任务 ##\n'
        ast.parse(source)
        blocks = intent.scan_requirements({"strings.py": source})
        self.assertEqual(["真正任务"], [b["text"] for b in blocks])
        self.assertEqual(4, blocks[0]["start_line"])

    def test_GEN004_fstring_expression_comment_is_not_a_task(self):
        """场景：多行 f-string 的插值表达式内含注释标记；操作：扫描含后续独立任务的源码；期望：不把插值内部注释发给生成器。"""
        source = 'message = f"""{(\n## 插值内部伪任务 ##\n42\n)}"""\n## 外部任务 ##\n'
        ast.parse(source)
        blocks = intent.scan_requirements({"formatted.py": source})
        self.assertEqual(["外部任务"], [b["text"] for b in blocks])

    def test_GEN005_unfinished_string_does_not_hide_prior_valid_block(self):
        """场景：已有完整需求后继续输入未闭合三引号；操作：扫描草稿；期望：保留先前可信任务且不猜测字符串内的标记。"""
        source = '## 已完成输入的需求 ##\nmessage = """\n## 尚在字符串内 ##\n'
        blocks = intent.scan_requirements({"draft.py": source})
        self.assertEqual(["已完成输入的需求"], [b["text"] for b in blocks])
        self.assertEqual("## 已完成输入的需求 ##\n", blocks[0]["raw"])

    def test_GEN006_nested_expression_mask_does_not_inject_statement(self):
        """场景：多层列表表达式内部放置整行需求注释；操作：扫描并掩码；期望：保留表达式合法性及原有常量结构，不注入 pass 语句。"""
        source = "values = ([\n    [\n        ## 为这里补充过滤条件 ##\n        1, 2,\n    ]\n])\n"
        original_tree = ast.dump(ast.parse(source), include_attributes=False)
        blocks = intent.scan_requirements({"nested.py": source})
        self.assertFalse(blocks[0]["statement_position"])
        masked = intent.mask_requirements({"nested.py": source})["nested.py"]
        self.assertEqual(original_tree, ast.dump(ast.parse(masked), include_attributes=False))
        self.assertNotIn("pass", masked)

    def test_GEN007_inline_marker_inside_multiline_body_is_plain_text(self):
        """场景：多行需求正文引用一个单行需求示例；操作：扫描并掩码外层块；期望：只产生一个任务并保留引用文本，不递归拆分。"""
        source = "##\n# 请识别以下示例而不是单独执行它：\n## 示例任务 ##\n# 示例结束\n##\n"
        blocks = intent.scan_requirements({"quoted_request.py": source})
        self.assertEqual(1, len(blocks))
        self.assertIn("示例任务 ##", blocks[0]["text"])
        self.assertEqual((1, 5), (blocks[0]["start_line"], blocks[0]["end_line"]))
        self.assertEqual([], intent.scan_requirements(intent.mask_requirements({"quoted_request.py": source})))

    def test_GEN008_unicode_whitespace_only_inline_body_is_rejected(self):
        """场景：单行任务正文只有制表符和中文全角空格；操作：扫描已闭合标记；期望：报空需求而非生成无指令任务。"""
        with self.assertRaisesRegex(ValueError, "不能为空"):
            intent.scan_requirements({"empty.py": "## \t\u3000 ##\n"})

    def test_GEN009_multiline_comment_only_body_is_rejected(self):
        """场景：多行块含空行及只有井号的注释行；操作：扫描完整开闭标记；期望：剥离注释后为空时拒绝。"""
        source = "##\n#\n\n# \t\u3000\n##\n"
        with self.assertRaisesRegex(ValueError, "不能为空"):
            intent.scan_requirements({"empty_comments.py": source})

    def test_GEN010_requirement_exact_character_limit_accepts_multibyte_text(self):
        """场景：中文需求正文恰好八千字符但 UTF-8 字节更多；操作：扫描；期望：按需求字符上限接受且不截断正文。"""
        body = "界" * 8000
        blocks = intent.scan_requirements({"limit.py": "## " + body + " ##\n"})
        self.assertEqual(1, len(blocks))
        self.assertEqual(body, blocks[0]["text"])

    def test_GEN011_requirement_one_character_over_limit_is_rejected(self):
        """场景：中文多行正文比八千字符上限多一字符；操作：扫描；期望：明确拒绝，不静默截短后继续生成。"""
        source = "##\n# " + "界" * 8001 + "\n##\n"
        with self.assertRaisesRegex(ValueError, "单个需求块超过"):
            intent.scan_requirements({"over_limit.py": source})

    def test_GEN012_block_limit_is_shared_across_files_and_accepts_32(self):
        """场景：两个文件各有十六个同文需求；操作：一次扫描；期望：三十二项全部保留，位置不同的任务标识不碰撞。"""
        files = {"first.py": "## 保留相同正文的独立任务 ##\n" * 16,
                 "second.py": "## 保留相同正文的独立任务 ##\n" * 16}
        blocks = intent.scan_requirements(files)
        self.assertEqual(32, len(blocks))
        self.assertEqual(32, len({b["id"] for b in blocks}))
        self.assertEqual({"first.py", "second.py"}, {b["path"] for b in blocks})

    def test_GEN013_33rd_block_in_another_file_rejects_whole_scan(self):
        """场景：首文件已有三十二项、另一文件新增一项；操作：扫描快照；期望：按全项目上限拒绝且输入快照未被改写。"""
        files = {"first.py": "## 处理记录 ##\n" * 32, "second.py": "## 再处理一项 ##\n"}
        before = dict(files)
        with self.assertRaisesRegex(ValueError, "最多处理 32"):
            intent.scan_requirements(files)
        self.assertEqual(before, files)

    def test_GEN014_source_at_utf8_byte_limit_is_accepted(self):
        """场景：中文注释使文件恰好达到 256 KiB；操作：扫描末尾有效需求；期望：按 UTF-8 字节临界接受且定位完整。"""
        marker = "\n## 处理最后一行 ##\n"
        remaining = 256 * 1024 - len(("#" + marker).encode("utf-8"))
        source = "#" + "界" * (remaining // 3) + "x" * (remaining % 3) + marker
        self.assertEqual(256 * 1024, len(source.encode("utf-8")))
        blocks = intent.scan_requirements({"byte_limit.py": source})
        self.assertEqual(["处理最后一行"], [b["text"] for b in blocks])
        self.assertEqual(2, blocks[0]["start_line"])

    def test_GEN015_source_one_utf8_byte_over_limit_is_rejected(self):
        """场景：中文文件字符数远小于上限但编码后超出一字节；操作：扫描；期望：按字节容量拒绝，避免多字节绕过限制。"""
        remaining = 256 * 1024
        source = "#" + "界" * (remaining // 3) + "x" * (remaining % 3)
        self.assertEqual(256 * 1024 + 1, len(source.encode("utf-8")))
        self.assertLess(len(source), 256 * 1024)
        with self.assertRaisesRegex(ValueError, "单文件"):
            intent.scan_requirements({"too_many_bytes.py": source})

    def test_GEN016_unpaired_surrogate_draft_is_rejected_cleanly(self):
        """场景：编辑草稿包含孤立 Unicode 代理字符；操作：扫描需求；期望：返回可解释的 ValueError，不泄漏编码器异常。"""
        with self.assertRaisesRegex(ValueError, "无效 Unicode"):
            intent.scan_requirements({"surrogate.py": "## 保存\ud800记录 ##\n"})

    def test_GEN017_mask_rejects_same_length_edited_requirement(self):
        """场景：扫描后将正文替换成等长的新意图；操作：携旧块调用掩码；期望：拒绝过期元数据，不能只信行号和长度。"""
        old = {"draft.py": "## 返回红色 ##\n"}
        blocks = intent.scan_requirements(old)
        changed = {"draft.py": "## 返回蓝色 ##\n"}
        before = copy.deepcopy(blocks)
        with self.assertRaisesRegex(ValueError, "当前源码不一致"):
            intent.mask_requirements(changed, blocks)
        self.assertEqual(before, blocks)
        self.assertEqual("## 返回蓝色 ##\n", changed["draft.py"])

    def test_GEN018_mask_supports_tab_indented_nested_suites(self):
        """场景：类方法以制表符缩进且需求是唯一函数体；操作：掩码；期望：占位处缩进正确，类方法结构与后续代码可继续静态分析。"""
        source = "class Worker:\n\tdef run(self):\n\t\t## 实现处理函数 ##\n\nAFTER = 7\n"
        masked = intent.mask_requirements({"tabs.py": source})["tabs.py"]
        tree = ast.parse(masked)
        self.assertIsInstance(tree.body[0], ast.ClassDef)
        self.assertIsInstance(tree.body[0].body[0].body[0], ast.Pass)
        self.assertEqual(3, tree.body[0].body[0].body[0].lineno)
        self.assertTrue(masked.endswith("\n\nAFTER = 7\n"))
        self.assertEqual(source.count("\n"), masked.count("\n"))

    def test_GEN019_required_context_accepts_exact_reported_budget(self):
        """场景：需求文件和活动文件均为必选；操作：用宽预算测得字符数后以精确值重选；期望：完整保留两文件且预算统计一致。"""
        files = self.required_context_fixture()
        blocks = intent.scan_requirements(files)
        roomy = intent.select_context(files, blocks, budget=24000, active_path="active.py")
        exact = intent.select_context(files, blocks, budget=roomy["context_chars"], active_path="active.py")
        self.assertEqual(files, exact["files"])
        self.assertEqual([], exact["omitted_files"])
        self.assertEqual(roomy["context_chars"], exact["context_chars"])

    def test_GEN020_required_context_one_character_short_never_truncates(self):
        """场景：预算只比完整必选上下文少一字符；操作：重新选择；期望：明确报预算不足，不能静默截断活动文件或任务。"""
        files = self.required_context_fixture()
        before = copy.deepcopy(files)
        blocks = intent.scan_requirements(files)
        roomy = intent.select_context(files, blocks, budget=24000, active_path="active.py")
        with self.assertRaisesRegex(ValueError, "预算不足"):
            intent.select_context(files, blocks, budget=roomy["context_chars"] - 1, active_path="active.py")
        self.assertEqual(before, files)

    def test_GEN021_optional_file_crosses_budget_as_a_whole(self):
        """场景：仅一个额外文件占最后一段预算；操作：分别给恰好容纳与少一字符的预算；期望：额外文件整份纳入或整份省略。"""
        files = {"required.py": "## 返回一条记录 ##\n", "optional.py": "VALUE = '完整的额外内容'\n"}
        blocks = intent.scan_requirements(files)
        full = intent.select_context(files, blocks, budget=24000)
        exact = intent.select_context(files, blocks, budget=full["context_chars"])
        tight = intent.select_context(files, blocks, budget=full["context_chars"] - 1)
        self.assertEqual(files, exact["files"])
        self.assertEqual({"required.py": files["required.py"]}, tight["files"])
        self.assertEqual(["optional.py"], tight["omitted_files"])
        self.assertLessEqual(tight["context_chars"], full["context_chars"] - 1)

    def test_GEN022_resolved_dependency_precedes_short_unrelated_file(self):
        """场景：预算只够一个依赖模块或更短的无关文件；操作：选择包含真实静态调用的上下文；期望：优先保留调用依赖而非短文件。"""
        files = {
            "entry.py": "from helper import calculate\n## 调整输出展示 ##\ndef main():\n    return calculate(2)\n",
            "a_unrelated.py": "x = 1\n",
            "helper.py": "def calculate(value):\n    return value * 2\n",
        }
        blocks = intent.scan_requirements(files)
        full = intent.select_context(files, blocks, budget=24000)
        budget = full["context_chars"] - len(files["a_unrelated.py"])
        selected = intent.select_context(files, blocks, budget=budget)
        self.assertEqual({"entry.py", "helper.py"}, set(selected["files"]))
        self.assertEqual(["a_unrelated.py"], selected["omitted_files"])
        self.assertEqual(files["helper.py"], selected["files"]["helper.py"])

    def test_GEN023_context_rejects_moved_block_even_when_text_unchanged(self):
        """场景：扫描后只在文件前插入空行，正文不变；操作：用旧位置选择上下文；期望：拒绝过期定位，要求重新扫描。"""
        files = {"moved.py": "## 处理文件 ##\n"}
        blocks = intent.scan_requirements(files)
        with self.assertRaisesRegex(ValueError, "需求块已变化"):
            intent.select_context({"moved.py": "\n" + files["moved.py"]}, blocks)

    def test_GEN024_incomplete_draft_annotation_preserves_editor_saveability(self):
        """场景：编辑器保存尚未闭合的需求草稿；操作：为版本附加生成状态；期望：记录可修复错误而不抛异常，并保留既有静态事实。"""
        source = SourceFile("draft.py", "def value():\n    return 1\n##\n# 继续输入中的需求\n")
        program = {"symbols": [{"id": "existing-symbol"}], "custom_fact": {"keep": True}}
        before = copy.deepcopy(program)
        intent.annotate_program(program, [source])
        self.assertEqual("invalid_requirements", program["generation_state"]["status"])
        self.assertIsNone(program["generation_state"]["pending"])
        self.assertIn("未闭合", program["generation_state"]["message"])
        self.assertEqual(before["symbols"], program["symbols"])
        self.assertEqual(before["custom_fact"], program["custom_fact"])
        self.assertIn("修正", program["generation_memory"])

    def test_GEN025_draft_cannot_delete_protected_configuration_line(self):
        """场景：未保存草稿删除原来受保护的密钥配置行；操作：运行生成前草稿脱敏校验；期望：拒绝合并并要求先单独保存敏感区域。"""
        original = 'API_KEY = "boundary-fixture-secret-25"\n## 生成读取接口 ##\n'
        draft = "## 生成读取接口 ##\n"
        self.assertNotIn("boundary-fixture-secret-25", generation_workflow._safe(original))
        with self.assertRaisesRegex(ValueError, "改动了敏感配置"):
            generation_workflow._check_draft_redaction(original, draft)


if __name__ == "__main__":
    unittest.main()
