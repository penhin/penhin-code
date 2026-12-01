"""Browse, install, and explicitly enable optional user enhancements."""

from penhin_code.cli import modules as setup, ui
from penhin_code.cli.i18n import tr
from penhin_code.infrastructure.modules import module_catalog
from penhin_code.runtime.enhancements import discover_enhancements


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


def _select_action(context=None) -> list[str] | None:
    entries = module_status(context)
    name = setup.choose_module(entries)
    if not name:
        return None
    entry = next(entry for entry in entries if entry["id"] == name)
    if entry["available"]:
        action = "disable" if entry["enabled"] else "enable"
        action_label = (
            tr("Disable this module", "停用此模块")
            if entry["enabled"]
            else tr("Enable for this session", "在当前会话启用")
        )
        options = [(action, action_label)]
        if entry["release"] != "installed":
            options.append(
                ("install", tr("Reinstall (restart required)", "重新安装（安装后需重启）"))
            )
        selected = ui.prompt_select(
            setup.selected_module_label(entry),
            tuple(options) + (("", tr("Back", "返回")),),
            group_by_prefix=False,
        )
        if not selected:
            return None
        if selected != "install":
            return [selected, name]
    names, wheels = setup.choose_installation(name)
    if not names:
        return None
    return ["install", *names, *(part for wheel in wheels for part in ("--wheel", str(wheel)))]


def handle_module_command(args, context=None):
    try:
        if not args:
            args = _select_action(context)
            if not args:
                ui.print_info(tr("Returned. Modules unchanged.", "已返回，未更改模块。"))
                return
        action = args[0]
        runner = context.runner if context is not None else None
        if action == "list" and args[1:] in ([], ["--json"]):
            if args[1:] == ["--json"]:
                ui.print_json({"modules": module_status(context)})
            else:
                setup.show_catalog(module_status(context))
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
            setup.main(args)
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
