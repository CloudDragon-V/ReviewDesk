"""GEN026–GEN060：合成模型响应的离线生成方案边界测试，不调用模型。"""

import copy
import unittest

from reviewdesk import intent_precompile as intent


class GenerationProposalBoundaryTests(unittest.TestCase):
    """直接经过真实路径、替换、编译和容量校验，不替换产品校验函数。"""

    def setUp(self):
        self.files = {"main.py": "## 返回常量42 ##\ndef answer():\n    return 0\n"}

    def replacement(self, path="main.py", old=None, new="def answer():\n    return 42\n"):
        """构造显式合成替换响应，不冒充任何真实模型返回。"""
        return {"path": path, "old": self.files[path] if old is None else old,
                "new": new, "reason": "合成边界数据：完成常量需求。", "action": "replace"}

    @staticmethod
    def creation(path, new="VALUE = 42\n"):
        """构造独立的新文件操作。"""
        return {"path": path, "old": "", "new": new,
                "reason": "合成边界数据：新增模块。", "action": "create"}

    @staticmethod
    def response(*edits, summary="合成生成方案"):
        """只提供协议字段，便于每项测试明确修改一个边界。"""
        return {"summary": summary, "edits": list(edits)}

    def reject_unchanged(self, files, response, message, **kwargs):
        """拒绝失败输入时也验证原始快照和响应均未被部分修改。"""
        original = copy.deepcopy((files, response))
        with self.assertRaisesRegex(ValueError, message):
            intent.make_proposal(files, response, **kwargs)
        self.assertEqual(original, (files, response))

    @staticmethod
    def comment_bytes(length):
        """生成指定 UTF-8 字节数的合法注释，避免构造大量 AST 节点。"""
        return "#" + "x" * (length - 2) + "\n"

    def test_GEN026_summary_exactly_8000_characters_is_preserved(self):
        """场景：摘要恰为8000字；操作：生成有效方案；期望：接受且完整保留摘要。"""
        summary = "边" * 8000
        result = intent.make_proposal(self.files, self.response(self.replacement(), summary=summary))
        self.assertEqual(summary, result["summary"])
        self.assertEqual("def answer():\n    return 42\n", result["edits"][0]["after"])

    def test_GEN027_summary_one_character_over_limit_is_rejected(self):
        """场景：摘要比上限多1字；操作：提交有效改动；期望：摘要校验拒绝且输入不变。"""
        self.reject_unchanged(self.files, self.response(self.replacement(), summary="边" * 8001), "summary")

    def test_GEN028_unicode_whitespace_summary_is_rejected(self):
        """场景：摘要只有全角空格及换行；操作：提交方案；期望：不把空白当有效摘要。"""
        self.reject_unchanged(self.files, self.response(self.replacement(), summary="\u3000\n\t"), "summary")

    def test_GEN029_edits_tuple_is_not_accepted_as_json_array(self):
        """场景：edits是元组而非数组；操作：直接提交响应；期望：按协议拒绝。"""
        candidate = {"summary": "合成非数组响应", "edits": (self.replacement(),)}
        self.reject_unchanged(self.files, candidate, "文件改动")

    def test_GEN030_missing_reason_rejects_entire_response(self):
        """场景：后一改动缺少reason；操作：与有效替换一起提交；期望：整份方案拒绝。"""
        malformed = self.creation("helper.py")
        del malformed["reason"]
        self.reject_unchanged(self.files, self.response(self.replacement(), malformed), "reason")

    def test_GEN031_boolean_new_is_not_coerced_to_source(self):
        """场景：new错误地为布尔值；操作：提交创建操作；期望：拒绝而非转为源码字符串。"""
        malformed = self.creation("helper.py", new=True)
        self.reject_unchanged(self.files, self.response(self.replacement(), malformed), "字符串")

    def test_GEN032_action_case_is_not_silently_normalized(self):
        """场景：action使用大写CREATE；操作：提交创建请求；期望：拒绝不明确的操作枚举。"""
        malformed = self.creation("helper.py")
        malformed["action"] = "CREATE"
        self.reject_unchanged(self.files, self.response(self.replacement(), malformed), "action")

    def test_GEN033_exactly_40_disjoint_replacements_merge_once(self):
        """场景：40个互不重叠的修改；操作：同文件批量替换；期望：上限可用且汇总为单文件。"""
        lines = [f"value_{i:02d} = {i}\n" for i in range(40)]
        files = {"many.py": "".join(lines)}
        edits = [self.replacement("many.py", old=line, new=line.replace(" = ", " = -")) for line in lines]
        result = intent.make_proposal(files, self.response(*edits))
        self.assertEqual(40, intent.MAX_EDITS)
        self.assertEqual(1, len(result["edits"]))
        self.assertEqual("".join(line.replace(" = ", " = -") for line in lines), result["edits"][0]["after"])
        self.assertEqual("".join(lines), files["many.py"])

    def test_GEN034_41_replacements_are_rejected_before_any_merge(self):
        """场景：41个分别合法的修改；操作：一次提交；期望：超过条目上限且不产生局部改动。"""
        lines = [f"value_{i:02d} = {i}\n" for i in range(41)]
        files = {"many.py": "".join(lines)}
        edits = [self.replacement("many.py", old=line, new=line.replace(" = ", " = -")) for line in lines]
        self.reject_unchanged(files, self.response(*edits), "1 至 40")

    def test_GEN035_top_level_await_is_rejected_by_real_compile(self):
        """场景：生成顶层await；操作：替换主文件；期望：编译拒绝，不能只通过AST解析就接受。"""
        edit = self.replacement(new="await missing_function()\n")
        self.reject_unchanged(self.files, self.response(edit), "编译检查失败.*main.py:1")

    def test_GEN036_drive_relative_create_path_is_rejected(self):
        """场景：路径为C:helper.py驱动器相对形式；操作：新建模块；期望：禁止隐式越出项目。"""
        self.reject_unchanged(self.files, self.response(self.replacement(), self.creation("C:helper.py")), "相对路径")

    def test_GEN037_windows_extended_unc_path_is_rejected(self):
        """场景：路径带Windows设备UNC前缀；操作：新建文件；期望：拒绝特殊绝对路径。"""
        edit = self.creation("\\\\?\\UNC\\server\\share\\helper.py")
        self.reject_unchanged(self.files, self.response(self.replacement(), edit), "相对路径")

    def test_GEN038_decomposed_unicode_path_cannot_be_silently_renamed(self):
        """场景：新文件路径使用分解重音字符；操作：提交NFD路径；期望：拒绝非规范路径。"""
        edit = self.creation("cafe\u0301.py")
        self.reject_unchanged(self.files, self.response(self.replacement(), edit), "规范")

    def test_GEN039_nested_hidden_directory_remains_excluded(self):
        """场景：正常包内含隐藏缓存目录；操作：创建pkg/.cache模块；期望：导入过滤仍拒绝。"""
        edit = self.creation("pkg/.cache/generated.py")
        self.reject_unchanged(self.files, self.response(self.replacement(), edit), "隐藏")

    def test_GEN040_superscript_windows_device_name_is_reserved(self):
        """场景：COM上标1设备名看似普通Python文件；操作：新建；期望：按Windows保留名拒绝。"""
        edit = self.creation("pkg/COM\u00b9.py")
        self.reject_unchanged(self.files, self.response(self.replacement(), edit), "有效的 Python")

    def test_GEN041_empty_allowed_context_rejects_existing_file_replace(self):
        """场景：允许发送路径为空；操作：先新建再修改已有文件；期望：越权替换使全方案失败。"""
        candidate = self.response(self.creation("helper.py"), self.replacement())
        self.reject_unchanged(self.files, candidate, "本次发送的源码内", allowed_paths=set())

    def test_GEN042_old_indentation_must_match_exactly(self):
        """场景：old少了函数体缩进；操作：替换整行；期望：拒绝模糊或忽略空白匹配。"""
        files = {"main.py": "def f():\n    return 1\n"}
        edit = self.replacement(old="\nreturn 1\n", new="\n    return 2\n")
        self.reject_unchanged(files, self.response(edit), "精确出现一次")

    def test_GEN043_old_lf_does_not_match_crlf_snapshot(self):
        """场景：快照为CRLF而old为LF；操作：整文件替换；期望：不自动改换行后匹配。"""
        files = {"main.py": "def f():\r\n    return 1\r\n"}
        edit = self.replacement(old="def f():\n    return 1\n", new="def f():\n    return 2\n")
        self.reject_unchanged(files, self.response(edit), "精确出现一次")

    def test_GEN044_overlapping_occurrences_are_still_ambiguous(self):
        """场景：aaaa中的aaa有两个重叠命中；操作：替换子串；期望：拒绝歧义而非仅数非重叠次数。"""
        files = {"main.py": "value = 'aaaa'\n"}
        edit = self.replacement(old="aaa", new="bbb")
        self.reject_unchanged(files, self.response(edit), "精确出现一次")

    def test_GEN045_later_edit_cannot_depend_on_generated_text(self):
        """场景：第二个old仅存在于第一步new；操作：提交链式替换；期望：都以原始快照校验并拒绝。"""
        files = {"main.py": "value = 1\n"}
        first = self.replacement(old="value = 1", new="value = 2")
        second = self.replacement(old="value = 2", new="value = 3")
        self.reject_unchanged(files, self.response(first, second), "精确出现一次")

    def test_GEN046_contained_replacement_ranges_conflict(self):
        """场景：整行修改包含另一处表达式修改；操作：一起提交；期望：检测包含型区间重叠。"""
        files = {"main.py": "value = 10 + 20\n"}
        outer = self.replacement(old=files["main.py"], new="value = 30\n")
        inner = self.replacement(old="10 + 20", new="40")
        self.reject_unchanged(files, self.response(outer, inner), "重叠")

    def test_GEN047_adjacent_out_of_order_edits_use_original_offsets(self):
        """场景：相邻修改倒序提交且新文本变长；操作：合并；期望：不误判重叠且保留正确位置。"""
        files = {"main.py": "first = 1\nsecond = 2\n"}
        first = self.replacement(old="first = 1\n", new="first = 123456\n")
        second = self.replacement(old="second = 2\n", new="second = -987654\n")
        response = self.response(second, first)
        original = copy.deepcopy((files, response))
        result = intent.make_proposal(files, response)
        self.assertEqual("first = 123456\nsecond = -987654\n", result["edits"][0]["after"])
        self.assertEqual(original, (files, response))

    def test_GEN048_multibyte_prefix_does_not_shift_replacement_offsets(self):
        """场景：源码前部有中文和emoji；操作：替换其后两处字面量；期望：按字符位置准确合并。"""
        files = {"main.py": "# 中文🙂前缀\nleft = '甲'\nright = '乙'\n"}
        edits = [self.replacement(old="'甲'", new="'甲甲🙂'"), self.replacement(old="'乙'", new="'终'")]
        result = intent.make_proposal(files, self.response(*edits))
        self.assertEqual("# 中文🙂前缀\nleft = '甲甲🙂'\nright = '终'\n", result["edits"][0]["after"])

    def test_GEN049_duplicate_replace_operation_is_not_applied_twice(self):
        """场景：模型重复返回同一替换；操作：提交两个完全相同编辑；期望：拒绝重叠而非重复应用。"""
        edit = self.replacement()
        self.reject_unchanged(self.files, self.response(edit, copy.deepcopy(edit)), "重叠")

    def test_GEN050_create_then_replace_new_file_is_rejected(self):
        """场景：模型先创建再替换新文件；操作：提交依赖式文件编辑；期望：替换须命中原快照。"""
        create = self.creation("helper.py")
        replace = self.replacement("helper.py", old="VALUE = 42\n", new="VALUE = 43\n")
        self.reject_unchanged(self.files, self.response(self.replacement(), create, replace), "源码内")

    def test_GEN051_empty_new_can_delete_a_unique_obsolete_statement(self):
        """场景：唯一的废弃赋值需删除；操作：new为空但old有效；期望：允许删除片段且余下源码可编译。"""
        files = {"main.py": "obsolete = 1\nkept = 2\n"}
        result = intent.make_proposal(files, self.response(self.replacement(old="obsolete = 1\n", new="")))
        self.assertEqual("kept = 2\n", result["edits"][0]["after"])
        self.assertEqual("replace", result["edits"][0]["action"])

    def test_GEN052_created_unicode_file_at_exact_byte_limit_is_preserved(self):
        """场景：含中文新文件恰为256KiB；操作：创建；期望：按UTF-8字节上限接受且不截断。"""
        remaining = intent.MAX_FILE_BYTES - 2
        content = "#" + "中" * (remaining // 3) + "x" * (remaining % 3) + "\n"
        self.assertEqual(256 * 1024, len(content.encode("utf-8")))
        result = intent.make_proposal(self.files, self.response(self.replacement(), self.creation("large.py", content)))
        created = next(e for e in result["edits"] if e["path"] == "large.py")
        self.assertEqual(content, created["after"])

    def test_GEN053_created_unicode_file_one_byte_over_limit_is_rejected(self):
        """场景：字符数未超限但UTF-8多1字节；操作：创建中文文件；期望：实际字节限制拒绝。"""
        remaining = intent.MAX_FILE_BYTES - 1
        content = "#" + "中" * (remaining // 3) + "x" * (remaining % 3) + "\n"
        self.assertLess(len(content), intent.MAX_FILE_BYTES)
        self.assertEqual(intent.MAX_FILE_BYTES + 1, len(content.encode("utf-8")))
        self.reject_unchanged(self.files, self.response(self.replacement(), self.creation("large.py", content)), "单文件")

    def test_GEN054_small_replacement_cannot_overflow_large_existing_file(self):
        """场景：原文件已到256KiB；操作：只把一字替换成二字；期望：合并后容量仍须重新校验。"""
        prefix = "value = 1\n"
        content = prefix + self.comment_bytes(intent.MAX_FILE_BYTES - len(prefix))
        files = {"main.py": content}
        edit = self.replacement(old="value = 1", new="value = 10")
        self.reject_unchanged(files, self.response(edit), "单文件")

    def test_GEN055_project_at_exact_8_mib_accepts_new_file(self):
        """场景：创建后项目恰为8MiB；操作：添加最后一份注释模块；期望：边界接受且内容完整。"""
        chunk = self.comment_bytes(intent.MAX_FILE_BYTES)
        files = {f"part_{i:02d}.py": chunk for i in range(31)}
        files["anchor.py"] = "#\n"
        content = self.comment_bytes(intent.MAX_FILE_BYTES - 2)
        self.assertEqual(8 * 1024 * 1024, sum(len(v.encode()) for v in files.values()) + len(content.encode()))
        result = intent.make_proposal(files, self.response(self.creation("last.py", content)))
        self.assertEqual(content, result["edits"][0]["after"])

    def test_GEN056_project_one_byte_over_8_mib_rejects_new_file(self):
        """场景：每个文件均合规但总量多1字节；操作：添加模块；期望：整份方案因总容量被拒绝。"""
        chunk = self.comment_bytes(intent.MAX_FILE_BYTES)
        files = {f"part_{i:02d}.py": chunk for i in range(31)}
        files["anchor.py"] = "#\n"
        content = self.comment_bytes(intent.MAX_FILE_BYTES - 1)
        self.assertEqual(intent.MAX_TOTAL_BYTES + 1, sum(len(v.encode()) for v in files.values()) + len(content.encode()))
        self.reject_unchanged(files, self.response(self.creation("last.py", content)), "项目 8 MiB")

    def test_GEN057_creation_reaching_1500_files_is_accepted(self):
        """场景：已有1499个小文件；操作：新增第1500个文件；期望：实际文件数上限可用。"""
        files = {f"part_{i:04d}.py": "# fixture\n" for i in range(1499)}
        self.assertEqual(1500, intent.MAX_FILES)
        result = intent.make_proposal(files, self.response(self.creation("last.py")))
        self.assertEqual(["last.py"], [edit["path"] for edit in result["edits"]])
        self.assertEqual(1499, len(files))

    def test_GEN058_creation_of_1501st_file_is_rejected(self):
        """场景：已有1500个文件；操作：再新建一个；期望：合并后文件数超限且原快照保持。"""
        files = {f"part_{i:04d}.py": "# fixture\n" for i in range(1500)}
        self.reject_unchanged(files, self.response(self.creation("overflow.py")), "1 至 1500")

    def test_GEN059_unedited_file_with_pending_requirement_blocks_proposal(self):
        """场景：两文件都有需求但仅改一个；操作：生成局部方案；期望：检查全部快照并拒绝遗漏需求。"""
        files = {**self.files, "second.py": "## 返回第二个值 ##\ndef other():\n    return 0\n"}
        self.reject_unchanged(files, self.response(self.replacement()), "未实现需求块：second.py:1")

    def test_GEN060_coordinated_create_rename_and_caller_update_resolve(self):
        """场景：跨文件改名并新增辅助模块；操作：同时更新调用方；期望：需求清空且静态调用指向新接口。"""
        files = {
            "main.py": "from service import old_value\n## 改用新接口 ##\ndef main():\n    return old_value()\n",
            "service.py": "## 从新辅助模块取数 ##\ndef old_value():\n    return 1\n",
        }
        edits = [
            self.replacement("service.py", old=files["service.py"],
                             new="from helper import seed\ndef new_value():\n    return seed() + 1\n"),
            self.creation("helper.py", "def seed():\n    return 41\n"),
            self.replacement("main.py", old=files["main.py"],
                             new="from service import new_value\ndef main():\n    return new_value()\n"),
        ]
        original = copy.deepcopy(files)
        result = intent.make_proposal(files, self.response(*edits), allowed_paths=set(files))
        after = files | {edit["path"]: edit["after"] for edit in result["edits"]}
        self.assertEqual([], intent.scan_requirements(after))
        self.assertEqual(2, len(result["requirements"]))
        comparison = intent.compare_programs(files, after)
        program = comparison["program_after"]
        names = {symbol["id"]: symbol["qualified_name"] for symbol in program["symbols"]}
        calls = {(names[call["source"]], names[call["target"]]) for call in program["calls"] if call.get("resolved")}
        self.assertTrue({("main.main", "service.new_value"), ("service.new_value", "helper.seed")}.issubset(calls))
        self.assertFalse(any(symbol["name"] == "old_value" for symbol in program["symbols"]))
        self.assertEqual(original, files)


if __name__ == "__main__":
    unittest.main()
