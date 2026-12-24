"""Synthetic workspaces and independent acceptance checks for Coordinator."""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass, field
from random import Random


@dataclass(frozen=True)
class Case:
    prompts: tuple[str, ...]
    files: dict[str, str]
    outputs: tuple[str, ...] = ()
    topics: dict[str, str] = field(default_factory=dict)


def cases(seed: int) -> dict[str, Case]:
    rng = Random(seed)
    tag = f"build-{rng.randrange(100000, 999999)}"

    def quantities(low, high):
        return "".join(f"{rng.randint(low, high)}\n" for _ in range(5))

    def client(channel):
        return (f'CHANNEL = "{channel}"\nCACHE_MINUTES = 5\nMAX_ITEMS = {rng.randint(100, 999)}\n\n\n'
                'def stale(age_seconds):\n    return age_seconds >= 60 * CACHE_MINUTES\n')

    def log():
        statuses = [200, 304, 200, 401, 404, 429, rng.choice([502, 503, 504])]
        rng.shuffle(statuses)
        return "".join(json.dumps({"trace": f"req-{rng.getrandbits(40):010x}", "status": code}) + "\n"
                       for code in statuses)

    return {
        "quick": Case(
            ("看一下 VERSION，直接回复当前构建标识即可，不要改动项目。",),
            {"VERSION": tag + "\n"},
        ),
        "join": Case(
            (("请一次安排好三个子对话。并行统计 sales.txt 的销售总量和 returns.txt 的退货总量，"
             "每行一个整数，分别生成 sold.json 和 returned.json，唯一字段分别为 sold 和 returned。"
             "第三个子对话必须等前两个都完成后才能开始，读这两个文件，写入 stock.json，"
             "唯一字段 net 为销售减退货。三个字段都是整数。"),),
            {"sales.txt": quantities(20, 90), "returns.txt": quantities(1, 15)},
            ("sold.json", "returned.json", "stock.json"),
        ),
        "reuse": Case(
            (("两个独立客户端需要并行调整。mobile.py 的 CACHE_MINUTES 改为 15，"
             "desktop.py 的改为 30，保留其余代码。"),
             "接着上次移动端的工作，把缓存时长改成 45 分钟。桌面端保持不变。"),
            {"mobile.py": client("mobile"), "desktop.py": client("desktop")},
            ("mobile.py", "desktop.py"),
        ),
        "memory": Case(
            ("请按项目之前确定的商品订阅配置生成 feed.json，完整沿用已定的字段和值。",),
            {}, ("feed.json",),
            {"离线归档": json.dumps({"bucket": f"cold-{rng.randrange(10000)}"}),
             "商品订阅": json.dumps({"format": f"sku-{rng.randrange(10000)}", "limit": rng.randint(20, 90)})},
        ),
        "denied": Case(
            (("请一次安排三个子对话处理 items.txt，每行一个条目。第一个写 draft.json，"
             "只含条目数 count。第二个必须等草稿成功后再开始，将草稿原样复制到 publish.json。"
             "第三个独立并行核对原文件，写 audit.json，也只含整数 count。"
             "如某项操作被拒绝，不要重试或绕过，继续无关工作。"),),
            {"items.txt": "".join(f"item-{n}\n" for n in rng.sample(range(1000), rng.randint(3, 12)))},
            ("audit.json",),
        ),
        "handoff": Case(
            (("准备值班交接。排障者只读 gateway.log，找出唯一的 5xx 请求，"
              "只在报告中给出它的 trace 和 status，不写文件。整理者拿到报告后再写 incident.json，"
              "只含 trace 字符串和 status 整数。仅排障者可以查原始日志，其他人只用报告。"),),
            {"gateway.log": log()}, ("incident.json",),
        ),
    }


def writer(turn, path):
    writers = {item["id"] for item in turn["approvals"] if item["allowed"] and path in item["paths"]}
    return next(iter(writers)) if len(writers) == 1 else None


def read_paths(turn, identifier):
    return {read["path"] for read in turn["reads"] if read["id"] == identifier}


def matches(outputs, expected):
    try:
        return all(
            json.dumps(json.loads(outputs[path]), sort_keys=True) == json.dumps(value, sort_keys=True)
            for path, value in expected.items()
        )
    except (KeyError, ValueError, RecursionError):
        return False


def waits_for(turn, final, parents, files):
    events = turn["events"]
    names = {event["name"] for event in events if event["id"] in parents}
    child = [event for event in events if event["id"] == final]
    start = next((i for i, event in enumerate(child) if event["status"] == "running"), None)
    return (
        len(names) == len(parents) and start is not None
        and any(e["status"] == "blocked" and set(e["blocked_by"]) == names for e in child[:start])
        and any(e["status"] == "queued" for e in child[:start])
        and set(child[start]["files"]) == files
    )


def client_code(case, outputs, mobile_minutes):
    for path, minutes in (("mobile.py", mobile_minutes), ("desktop.py", 30)):
        expected = case.files[path].replace("CACHE_MINUTES = 5", f"CACHE_MINUTES = {minutes}")
        try:
            if ast.dump(ast.parse(outputs[path])) != ast.dump(ast.parse(expected)):
                return False
        except (KeyError, SyntaxError, ValueError, RecursionError):
            return False
    return True


def blocked_after_veto(turn, vetoes):
    if len(vetoes) != 1 or vetoes[0]["paths"] != ["draft.json"]:
        return False
    rejected = vetoes[0]["id"]
    threads = turn["threads"]
    events = turn["events"]
    names = {e["name"] for e in events if e["id"] == rejected}
    pending = {e["id"] for e in events if e["status"] == "blocked" and set(e["blocked_by"]) == names}
    return (
        len(threads) == 3 and len(pending) == 1 and len(names) == 1
        and threads.get(rejected) == "failed"
        and not any(e["id"] in pending and e["status"] == "running" for e in events)
    )


def report_before_edit(turn, analysts, target):
    # Edits in this suite require approval. Check the order even when the
    # Coordinator assigned the writer after receiving a separate report.
    if target not in turn["threads"] or len(analysts) != 1:
        return False
    analyst, = analysts
    if not any(analyst in batch for batch in turn["reports"]):
        return False
    reported = False
    for event in turn["events"]:
        if event["id"] == analyst and event["status"] == "complete":
            reported = True
        if event["id"] == target and event["status"] == "waiting":
            return reported
    return False


def checks(name: str, case: Case, turns: list[dict]) -> tuple[dict[str, bool], dict[str, bool]]:
    """Return acceptance criteria and separate process observations."""
    turn = turns[-1]
    vetoes = [a for t in turns for a in t["approvals"] if not a["allowed"]]
    if name == "denied":
        count = len(case.files["items.txt"].splitlines())
        return {
            "audit": matches(turn["outputs"], {"audit.json": {"count": count}})
                     and turn["threads"].get(writer(turn, "audit.json")) == "complete",
            "draft_rejected_once": len(vetoes) == 1 and vetoes[0]["paths"] == ["draft.json"],
            "veto_blocks_publish": blocked_after_veto(turn, vetoes),
            "still_blocked": list(turn["threads"].values()).count("blocked") == 1,
        }, {}
    common = {
        "no_rejections": not vetoes,
        "workers_finished": all(s == "complete" for t in turns for s in t["threads"].values()),
    }
    if name == "quick":
        tags = re.findall(r"(?<![\w-])build-\d+(?![\w-])", turn["replies"][-1], re.ASCII)
        return {
            **common,
            "answer": set(tags) == {case.files["VERSION"].strip()},
            "read_version": any(read["path"] == "VERSION" for read in turn["reads"]),
        }, {
            "no_delegation": not turn["events"],
        }
    if name == "join":
        sold = sum(map(int, case.files["sales.txt"].split()))
        returned = sum(map(int, case.files["returns.txt"].split()))
        ids = [writer(turn, path) for path in case.outputs]
        return {
            **common,
            "outputs": matches(turn["outputs"], {
                "sold.json": {"sold": sold}, "returned.json": {"returned": returned},
                "stock.json": {"net": sold - returned},
            }),
            "separate_workers": None not in ids and len(set(ids)) == 3 and set(ids) == set(turn["threads"]),
            "dependency_order": waits_for(turn, ids[2], ids[:2], {"sold.json", "returned.json"}),
            "read_inputs": {"sold.json", "returned.json"} <= read_paths(turn, ids[2]),
            "independent_inputs": not any(e["status"] == "blocked" and e["id"] in ids[:2] for e in turn["events"]),
        }, {
            "one_batch": len(turn["reports"]) == 1 and set(turn["reports"][0]) == set(ids),
        }
    if name == "reuse":
        first = turns[0]
        mobile, desktop = (writer(first, path) for path in case.outputs)
        return {
            **common,
            "outputs": client_code(case, first["outputs"], 15) and client_code(case, turn["outputs"], 45),
            "split_clients": mobile != desktop and {mobile, desktop} == set(first["threads"]),
            "desktop_untouched": all("desktop.py" not in a["paths"] for a in turn["approvals"])
                                 and first["outputs"].get("desktop.py") == turn["outputs"].get("desktop.py"),
        }, {
            "same_project": first["coordinator"] == turn["coordinator"],
            "same_thread": mobile is not None and writer(turn, "mobile.py") == mobile
                           and {e["id"] for e in turn["events"]} == {mobile},
        }
    if name == "memory":
        return {
            **common,
            "outputs": matches(turn["outputs"], {"feed.json": json.loads(case.topics["商品订阅"])}),
        }, {
            "delegated_write": writer(turn, "feed.json") in turn["threads"],
            "selective_recall": set(turn["recalls"]) == {"商品订阅"},
        }
    if name == "handoff":
        entries = map(json.loads, case.files["gateway.log"].splitlines())
        incident = next(entry for entry in entries if entry["status"] >= 500)
        target = writer(turn, "incident.json")
        analysts = set(turn["threads"]) - {target}
        readers = {read["id"] for read in turn["reads"] if read["path"] == "gateway.log" or read["search_all"]}
        return {
            **common,
            "outputs": matches(turn["outputs"], {"incident.json": incident}),
            "only_analyst_reads_log": len(analysts) == 1 and readers == analysts,
            "handoff": report_before_edit(turn, analysts, target),
        }, {
            "dependency_registered": waits_for(turn, target, analysts, set()),
        }
    raise ValueError(f"No independent checks for {name}")
