"""Each task starts from the same repository. Never copy the oracle into that repository."""

from evals.solo.repository import TASKS as ORIGINAL, Task

READ = ("tests/test_read_inspection.py",)
CONFIG = ("tests/test_config.py",)
WORKSPACE = ("tests/test_tools.py::test_workspace_tool",)

TASKS = {
    **ORIGINAL,
    # Keep the read contracts. The old snapshot's unrelated Bash tests depend on a POSIX shell.
    "blank": Task(ORIGINAL["blank"].prompt, READ + (
        "tests/test_tools.py::test_read_output_is_bounded_and_can_continue_by_offset",
        "tests/test_tools.py::test_read_continuation_uses_original_snapshot_after_file_changes",
    )),
    # The historical interactive module picker has a timing-dependent terminal test.
    "locale": Task(ORIGINAL["locale"].prompt, CONFIG + (
        "tests/test_language.py::test_language_defaults_to_english_and_persists_without_replacing_settings",
        "tests/test_language.py::test_existing_router_and_completer_follow_language_switch",
        "tests/test_language.py::test_language_picker_only_offers_english_and_chinese_and_cancels",
    )),
    "preferences": Task(
        "用户用记事本保存 config.json 后偏好消失。让 load_config 识别 UTF-8 签名，保留未知键，"
        "无法解码或不是对象时返回独立的默认配置，读取不能改写原文件。", CONFIG),
    "paths": Task(
        "插件把 pathlib 路径放进 Result 的 data 和 meta 时无法导出。让两种导出方式都把嵌套的 "
        "PurePath 按 str(path) 序列化。支持列表、元组、字典值，不改变源对象和错误码。",
        ("tests/test_result.py",)),
    "queries": Task(
        "给文件工具 read 和 run_read 的 query 增加字符串列表，按任一字面量匹配，"
        "保留单字符串和行号格式，空列表或空词报 invalid_tool_input。", READ,
        "调用方有时会传重复或重叠的词。每行只显示一次，按行号排列，limit 按匹配行计算。补回归并验证。"),
    "lineends": Task(
        "用 read 拿到的多行文本编辑 Windows 文件时报找不到片段。让 run_edit_batch 能用 LF "
        "匹配统一 CRLF 的文件，预览和写入保持一致，新增行沿用原换行，保留末尾无换行和旧快照保护。",
        ("tests/test_tools.py::test_edit_batch_rejects_a_stale_snapshot_without_changing_any_target",
         "tests/test_coding_workflows.py::test_preview_represents_newline_only_changes")),
    "reedit": Task(
        "连续改同一个文件不想每次都重读。run_edit_batch 成功后在每个 change_set 条目中返回新 "
        "snapshot_id，创建和修改都支持。它可以立即续读和作为下一次编辑的基准，外部改写后再编辑必须失败。",
        ("tests/test_tools.py::test_edit_batch_applies_related_snapshot_validated_changes_atomically",
         "tests/test_tools.py::test_edit_batch_rejects_a_stale_snapshot_without_changing_any_target")),
    "searchbase": Task(
        "对单个文本文件用 run_read 搜索命中后，在 data 返回同一版本的 snapshot_id，"
        "可用于续读及编辑。目录搜索和未命中不带该字段。保持缓存失效和旧快照保护。", READ),
    "cache": Task(
        "两个消费者共用 ToolResultCache，调用方改动返回的 data 后，后续命中也被污染了。"
        "重构缓存，隔离写入时和每次读取时的可变 data、meta，包括嵌套值。保留命中标志和失效判断。", READ),
    "discovery": Task(
        "重构 SkillLoader。单次 list_skills 或 metadata 对每份 SKILL.md 最多读一次，"
        "避免同一结果混入两个版本。保留原有接口和覆盖顺序，下次调用必须能看见磁盘变化。",
        ("tests/test_skills.py",)),
    "dirty": Task(
        "工作区状态把新目录下的多个文件只算成一个。修复 git_dirty_files_count 和 workspace_info，"
        "递归计入未跟踪文件，尊重 .gitignore，文件名带换行也只计一次，非 Git 目录仍返回 None。", WORKSPACE),
    "choices": Task(
        "扩展 InputRequest.create，让一次性可迭代的 Choice 也能用于显示和回复。"
        "创建后原列表的改动不能改变请求，原有元组输入的 ID 和线格式必须稳定。",
        ("tests/test_ux_questions.py",),
        "再检查歧义。重复的选项 key 或两个不同选项共用同一非空 action 都要在创建时抛 ValueError。"
        "多个空 action 合法，保留本地化显示和旧 ID。补测试并验证。"),
    "hints": Task(
        "让 workspace_info 的 test_command_hint 与实际项目一致。有 pytest.ini 或 pyproject.toml 时"
        "优先使用已存在的 .venv/Scripts/python.exe，其次 .venv/bin/python，均无则 python。"
        "统一拼接 -m pytest -q，输出相对路径和正斜杠。没有项目标志时返回原来的短横线。", WORKSPACE),
    "preview": Task(
        "工具输入卡片正好八行时也会丢掉最后一个字符并显示省略号。修复 tool_preview，"
        "恰好达到行数或字符上限时原样显示，真的超出时才用省略号，保留两种上限及敏感字段遮盖。",
        ("tests/test_ui.py::test_tool_call_card_redacts_sensitive_input_and_bounds_oversized_values",
         "tests/test_ui.py::test_tool_call_card_degrades_for_unrenderable_input")),
    "summary": Task(
        "执行汇报把某些没有可靠退出码的命令也算作通过。修复 cli.outputs.report_text 的英文和中文统计。"
        "只计入 state 为 completed 或缺少 state 且退出码为整数 0 的记录。超时、取消、"
        "test_pipeline 为真或布尔退出码一律排除。保持原有统计格式，保留后台数量，不显示命令原文。",
        ("tests/test_cli_outputs.py::test_finished_turn_has_a_compact_report_without_claiming_success",)),
    "reset": Task(
        "在 config 增加 forget_model_selection(provider)，一次写入清掉指定服务商的已选模型和推理级别。"
        "保留 active_provider、其它服务商和未知配置。没有记录时不写入。", CONFIG,
        "旧文件中两个映射之一可能损坏。只从合法字典中删除指定项，另一字段的原值要保留。"
        "返回布尔值表示是否确实删除，补回归并运行。"),
    "order": Task(
        "目录搜索并行执行时结果顺序不稳定。让 run_read(query=...) 先按工作区相对路径的 POSIX 文本升序，"
        "同文件按行号数值升序，再截取 limit。不能只对先完成的那批排序。保持字面量搜索和忽略规则。", READ),
}
