"""Module browsing, installation, and activation for both terminal entry points."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from penhin_code.cli import ui
from penhin_code.cli.i18n import tr
from penhin_code.infrastructure.modules import (
    install_modules,
    installation_requirements,
    module_catalog,
    module_named,
)

from penhin_code.runtime.enhancements import discover_enhancements


class _ModuleArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # A bad local command must not terminate the interactive command worker.
        raise ValueError(message)

    def _print_message(self, message, file=None) -> None:
        if ui.active_terminal is not None:
            if message:
                ui.print_info(message.rstrip())
        else:
            super()._print_message(message, file)


def _module_label(entry: dict) -> str:
    description = entry["description"]
    if entry["id"] == "voice-input":
        description = tr(description, "将语音转写到草稿")
    elif entry["release"] == "installed":
        description = tr(description, "当前环境中已安装的扩展")
    return f"{entry['id']}  {description}"


def selected_module_label(entry: dict) -> str:
    """Show installation details only after choosing a module."""
    version = entry["installed_version"]
    if entry.get("enabled"):
        state = tr("Enabled", "已启用")
    elif version or entry.get("available"):
        state = tr("Installed", "已安装")
    else:
        state = tr("Not installed", "未安装")
    if version:
        state += f" {version}"
    return f"{entry['id']} · {state}"


def show_catalog(entries: list[dict] | None = None) -> list[dict]:
    if entries is None:
        entries = module_catalog()
    ui.print_list([_module_label(entry) for entry in entries])
    return entries


def choose_module(entries: list[dict] | None = None) -> str:
    if entries is None:
        entries = module_catalog()
    if ui.active_terminal is None and not sys.stdin.isatty():
        show_catalog(entries)
        ui.print_info(
            tr(
                "Install: penhin module install <ID> [--wheel /path/to/package.whl] --yes",
                "安装：penhin module install <ID> [--wheel /path/to/package.whl] --yes",
            )
        )
        return ""
    return ui.prompt_select(
        tr("Modules", "模块"),
        tuple((entry["id"], _module_label(entry)) for entry in entries)
        + (("", tr("Cancel", "取消")),),
        initial_value="",
        group_by_prefix=False,
    )


def choose_installation(name: str) -> tuple[list[str], list[Path]]:
    module = module_named(name)
    if module.requirement:
        return [name], []
    value = ui.prompt_text(
        tr(
            "{name} has no published release. Enter a wheel path (Enter to cancel)",
            "{name} 尚未发布，输入 wheel 路径（回车取消）",
            name=module.id,
        )
    )
    if not value.strip():
        return [], []
    return [name], [Path(value.strip())]


def _install(names, wheels, *, confirmed=False) -> int:
    modules, requirements = installation_requirements(names, wheels)
    ui.print_info(tr("Environment: {path}", "安装环境：{path}", path=sys.prefix))
    ui.print_info(
        tr("Install: {packages}", "将安装：{packages}", packages=", ".join(requirements))
    )
    for module in modules:
        if module.setup_hint:
            hint = module.setup_hint
            if module.id == "voice-input":
                hint = tr(
                    hint,
                    "按语音模块文档准备模型并设置 PENHIN_ASR_MODEL_DIR；"
                    "录音还需要系统 PortAudio 和可用输入设备。",
                )
            ui.print_info(hint)
    if not confirmed:
        if ui.active_terminal is None and not sys.stdin.isatty():
            raise ValueError(
                tr(
                    "Pass --yes for non-interactive installation; "
                    "listing modules needs no confirmation.",
                    "非交互安装请显式传入 --yes；查看模块无需确认。",
                )
            )
        if not ui.prompt_confirm(
            tr("Install these modules and dependencies?", "安装以上模块及依赖？"),
            default=False,
        ):
            ui.print_info(
                tr("Cancelled. No modules installed or enabled.", "已取消，未安装或启用模块。")
            )
            return 0
    ui.print_info(tr("Installing modules and dependencies…", "正在安装模块及依赖…"))
    if ui.active_terminal is not None:
        install_modules(names, wheels, output=ui.print_info)
    else:
        install_modules(names, wheels)
    ui.print_info(
        tr(
            "Modules installed, not yet enabled. Complete setup, then enable in a new process:",
            "模块安装完成，尚未启用。准备好配置后，在新进程中显式启用：",
        )
    )
    ui.print_info(
        "penhin " + " ".join(f"--enable {module.id}" for module in modules)
    )
    return 0


def _choose_and_install(name: str) -> int:
    while True:
        names, wheels = choose_installation(name)
        if not names:
            ui.print_info(tr("No modules installed or enabled.", "未安装或启用任何模块。"))
            return 0
        try:
            return _install(names, wheels)
        except ui.PromptBack:
            if module_named(name).requirement:
                raise
            # The wheel path was the preceding page; let the user revisit it.


def main(argv: list[str] | None = None) -> int:
    parser = _ModuleArgumentParser(
        prog="penhin modules",
        description=tr(
            "Install optional modules; enable them explicitly after installation.",
            "安装可选增强模块；安装后仍须显式启用。",
        ),
    )
    commands = parser.add_subparsers(dest="action")
    listing = commands.add_parser("list", help=tr("List available modules", "列出可选模块"))
    listing.add_argument(
        "--json", action="store_true",
        help=tr("Output the module catalog as JSON", "输出模块目录 JSON"),
    )
    installing = commands.add_parser(
        "install", help=tr("Install modules without enabling them", "安装指定模块，不自动启用")
    )
    installing.add_argument("names", nargs="+", metavar="MODULE")
    installing.add_argument(
        "--wheel",
        action="append",
        default=[],
        type=Path,
        help=tr("Local module wheel; may be repeated", "模块的本地 wheel，可重复"),
    )
    installing.add_argument(
        "--yes", action="store_true",
        help=tr("Confirm installing the modules and dependencies", "确认安装指定的模块及依赖"),
    )
    try:
        args = parser.parse_args(argv)
        if args.action == "list":
            if args.json:
                data = {"modules": module_catalog()}
                if ui.active_terminal is not None:
                    ui.print_json(data)
                else:
                    print(json.dumps(data, ensure_ascii=False))
            else:
                show_catalog()
            return 0
        if args.action == "install":
            return _install(args.names, args.wheel, confirmed=args.yes)
        while True:
            name = choose_module()
            if not name:
                ui.print_info(tr("No modules installed or enabled.", "未安装或启用任何模块。"))
                return 0
            try:
                return _choose_and_install(name)
            except ui.PromptBack:
                continue
    except (EOFError, KeyboardInterrupt):
        ui.print_info(
            tr(
                "Cancelled. No modules enabled; if installation started, "
                "check the package manager output.",
                "已取消。未启用任何模块；若已开始安装，请检查包管理器输出。",
            )
        )
        return 130
    except (ValueError, RuntimeError, OSError) as error:
        ui.print_error(tr("modules: {error}", "模块操作失败：{error}", error=error))
        return 1


def module_status(context=None) -> list[dict]:
    runner = context.runner if context is not None else None
    installed = (
        runner.capability_status()
        if runner is not None
        else [{"name": name, "enabled": False} for name in discover_enhancements()]
    )
    states = {entry["name"]: entry["enabled"] for entry in installed}
    entries = [
        {**entry, "available": entry["id"] in states, "enabled": states.get(entry["id"], False)}
        for entry in module_catalog()
    ]
    catalog_ids = {entry["id"] for entry in entries}
    entries.extend(
        {
            "id": name,
            "title": name,
            "description": "Extension installed in this environment",
            "distribution": None,
            "installed_version": None,
            "release": "installed",
            "available": True,
            "enabled": enabled,
        }
        for name, enabled in states.items()
        if name not in catalog_ids
    )
    return entries


def _browse_modules(context=None) -> None:
    while True:
        entries = module_status(context)
        name = choose_module(entries)
        if not name:
            ui.print_info(tr("Returned. Modules unchanged.", "已返回，未更改模块。"))
            return
        entry = next(entry for entry in entries if entry["id"] == name)
        while True:
            if entry["available"]:
                action = "disable" if entry["enabled"] else "enable"
                action_label = (
                    tr("Disable this module", "停用此模块")
                    if entry["enabled"] else tr("Enable for this session", "在当前会话启用")
                )
                options = [(action, action_label)]
                if entry["release"] != "installed":
                    options.append(("install", tr("Reinstall (restart required)", "重新安装（安装后需重启）")))
                try:
                    selected = ui.prompt_select(
                        selected_module_label(entry),
                        tuple(options) + (("", tr("Back", "返回")),),
                        group_by_prefix=False,
                    )
                except ui.PromptBack:
                    break
                if not selected:
                    break
                if selected != "install":
                    handle_module_command([selected, name], context)
                    return
            try:
                _choose_and_install(name)
                return
            except ui.PromptBack:
                if not entry["available"]:
                    break


def handle_module_command(args, context=None):
    try:
        if not args:
            _browse_modules(context)
            return
        action = args[0]
        runner = context.runner if context is not None else None
        if action == "list" and args[1:] in ([], ["--json"]):
            if args[1:] == ["--json"]:
                ui.print_json({"modules": module_status(context)})
            else:
                show_catalog(module_status(context))
        elif action == "active" and len(args) == 1:
            ui.print_json({"enabled": [entry["id"] for entry in module_status(context) if entry["enabled"]]})
        elif action in {"enable", "disable"} and len(args) == 2:
            if runner is None:
                raise ValueError(tr("No active session", "当前没有活动会话"))
            if action == "enable":
                name = runner.enable_capability(args[1])
                ui.print_info(tr("Module enabled: {name}", "模块已启用：{name}", name=name))
            else:
                runner.disable_capability(args[1])
                ui.print_info(tr("Module disabled: {name}", "模块已停用：{name}", name=args[1]))
        elif action == "install":
            main(args)
        else:
            raise ValueError(
                tr(
                    "Usage: /module [list [--json]|install <ID> [--wheel <path>] "
                    "[--yes]|enable <ID>|disable <ID>|active]",
                    "用法：/module [list [--json]|install <ID> [--wheel <path>] "
                    "[--yes]|enable <ID>|disable <ID>|active]",
                )
            )
    except (EOFError, KeyboardInterrupt):
        ui.print_info(tr("Cancelled.", "已取消。"))
    except SystemExit:
        # argparse --help exits normally outside a session; keep this worker alive.
        return
    except Exception as error:
        ui.print_error(tr("module: {error}", "模块操作失败：{error}", error=error))
