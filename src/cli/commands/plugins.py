"""Terminal controls for Penhin's native plugin runtime."""

from penhin import discover_plugins
from penhin_code.cli import ui


def handle_plugin_command(args, context=None):
    action = args[0] if args else "list"
    try:
        if action == "list" and len(args) <= 1:
            ui.print_json({"installed": discover_plugins()})
            return
        if context is None or context.runner is None:
            raise ValueError("No active session")
        runner = context.runner
        if action == "active" and len(args) == 1:
            ui.print_json(
                {
                    "active": [
                        {"name": item.name, "version": item.version}
                        for item in runner.plugins.active
                    ]
                }
            )
        elif action == "activate" and len(args) == 2:
            name = runner.activate_plugin(args[1])
            ui.print_info(f"plugin activated: {name}")
        elif action == "deactivate" and len(args) == 2:
            runner.deactivate_plugin(args[1])
            ui.print_info(f"plugin deactivated: {args[1]}")
        else:
            raise ValueError(
                "Usage: /plugin [list|active|activate <entry-point or module:factory>|deactivate <name>]. Install native Penhin plugins with pip."
            )
    except Exception as error:
        ui.print_error(f"plugin: {error}")
