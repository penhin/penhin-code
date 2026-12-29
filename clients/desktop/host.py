"""One desktop command per Python process. stdin stays open for task controls."""

import asyncio
import base64
import json
import os
import re
from contextlib import closing, contextmanager, nullcontext
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path
from threading import Event, RLock, Thread
from urllib.parse import urlsplit
from uuid import uuid4

from dotenv import load_dotenv, set_key, unset_key
from penhin import AuthenticationRequired, ToolResult, redact_text, safe_value
from penhin.auth import (
    AuthService, CredentialStoreUnavailable, open_browser, provider_auth,
    provider_auth_ids, provider_display_name, provider_key_name,
)
from penhin.models import model_profiles

# The original Code v0.1.2 predates desktop history, unlike later builds with
# the same distribution version. Report the missing capability on the JSON pipe.
if __name__ == "__main__" and find_spec("penhin_code.agent.history") is None:
    print(json.dumps({"type": "error", "message": "请更新 PENHIN_PYTHON 中的 Penhin Code 以使用桌面会话。"}))
    raise SystemExit(0)

from penhin_code import config, models as model_settings
from penhin_code.agent.history import workspace_conversations
from penhin_code.agent.report import CodingReport
from penhin_code.agent import session as coding_sessions
from penhin_code.agent.session import Session, session_store
from penhin_code.atomic_io import atomic_write_text
from penhin_code.auth import auth_service, credential_store
from penhin_code.interaction import ToolOutcome
from penhin_code.models import (
    ModelManager, configured_model, configured_provider, effective_thinking_level,
    load_environment, model_thinking_levels, provider_base_url_key, setting_source, validate_model,
)
from penhin_code.permissions import configured_permission_mode, normalize_permission_mode
from penhin_code.tools.files import FILE_CHANGES
from penhin_code.tools.outputs import OutputStream
from penhin_code.tools.workspace import is_ignored_name
from penhin_code.usage_history import record_usage, usage_history

try:
    from penhin_code.account_usage import watch_subscription
except ImportError:  # Older external PENHIN_PYTHON installation.
    from penhin_code.subscription import watch_subscription


# PENHIN_PYTHON can select a host older than this embedded script. Remove this
# adapter when the minimum supported external package provides both projections.
try:
    from penhin_code.agent.report import file_facts, match_command
except ImportError:
    from types import SimpleNamespace

    def match_command(recorded, exit_code):
        if recorded and exit_code in (None, recorded["exit_code"]):
            return {key: recorded[key] for key in ("number", "exit_code", "comparison")}
        return dict(exit_code=exit_code, comparison="unknown")

    def file_facts(report, *, final_only):
        changes = report.get("changes")
        if final_only and report.get("status") not in ("complete", "failed", "cancelled", "limit"):
            return None
        if not isinstance(changes, list):
            return None
        rows = []
        for item in changes:
            if not isinstance(item, dict) or item.get("operation") not in ("created", "modified", "deleted"):
                return None
            prior = item.get("preexisting_change")
            rows.append(SimpleNamespace(path=item.get("path"), operation=item["operation"],
                                        preexisting_change=prior if isinstance(prior, bool) else None))
        return rows


# Older external hosts cannot acknowledge committed input. Keep stop available.
Steering = getattr(coding_sessions, "Steering", None)
output_lock = RLock()


def emit(event_type, **fields):
    # The task and the control reader can acknowledge different updates concurrently.
    with output_lock:
        print(json.dumps({"type": event_type, **fields}), flush=True)


def step(call_id, tool, arguments, status):
    arguments = arguments if isinstance(arguments, dict) else {}
    target = ""
    if tool in FILE_CHANGES or tool == "read":
        target = ", ".join(sorted(CodingReport.edit_paths(arguments)))
    elif tool == "bash":
        # Command arguments can contain credentials. Only show the executable.
        match = re.match(r"\s*([\w.-]+)(?:\s|$)", str(arguments.get("command", "")))
        target = match[1] if match else ""
    target = " ".join(redact_text(target).split())[:140]
    return dict(id=call_id, tool=tool, status=status, text=target)


def outcome_status(error, value):
    if error == "permission_denied" and (value is None or isinstance(value, dict) and "user_feedback" in value):
        return "denied"
    if error == "permission_denied" and value == getattr(Steering, "SUPERSEDED", None):
        return "skipped"
    if error == "timeout":
        return "timed_out"
    if error == "cancelled":
        return "cancelled"
    return "error" if error else "done"


def finished_step(identifier, tool, arguments, error, value, command=None):
    status = outcome_status(error, value)
    entry = step(identifier, tool, arguments, status)
    if tool == "bash" and status not in ("denied", "skipped"):
        outcome = ToolOutcome.from_result(tool, not error, value)
        entry["command"] = match_command(command, outcome.exit_code)
    return entry


class Progress:
    output = None

    def __init__(self, root, model):
        self.root = root
        self.model = model

    def __call__(self, kind, **payload):
        if kind in ("model_usage", "review_usage") and self.model:
            usage = payload["usage"] if kind == "model_usage" else payload["review"].get("usage")
            if usage is not None:
                record_usage(self.root, self.model.provider_id, self.model.model, usage)
        elif kind == "text_delta":
            if not self.output:
                self.output = OutputStream(open(os.devnull, "wb"), "", lambda text: emit("delta", text=redact_text(text)))
            self.output.write(payload["text"].encode("utf-8"))
        elif kind == "assistant_finished":
            self.close()
        elif kind == "steering_applied":
            emit("steering", ids=payload["ids"])
        elif kind in ("tool_started", "tool_finished"):
            call = payload["call"]
            args = call.tool_use_id, call.tool_name, call.tool_input
            event = (step(*args, "running") if kind == "tool_started"
                     else finished_step(*args, payload["error"], payload["detail"]))
            emit("step", **safe_value(event))

    def close(self):
        if self.output:
            self.output.close()
            self.output = None


def endpoint_key(provider):
    # Only API-key adapters with a provider-specific base URL support custom gateways.
    return provider_base_url_key(provider) if provider_key_name(provider) else None


def valid_url(url, *, browser=False):
    if not browser and hasattr(model_settings, "valid_gateway_url"):
        return model_settings.valid_gateway_url(url)
    try:
        parts = urlsplit(url)
        local = parts.hostname in ("localhost", "127.0.0.1", "::1")
        return bool(
            parts.hostname and parts.username is None and parts.port != 0
            and not any(c.isspace() or not c.isprintable() or c == "\\" for c in url)
            and (parts.scheme == "https" or (not browser and local and parts.scheme == "http"))
            and (browser or not any(c in url for c in "?#$"))
        )
    except ValueError:
        return False


class BrowserLogin:
    """Let the provider race the local callback against optional manual input."""

    def __init__(self, stream):
        self.ready = Event()
        self.code = ""
        Thread(target=self._read, args=(stream,), daemon=True).start()

    def _read(self, stream):
        try:
            reply = json.loads(stream.readline() or "{}")
            if isinstance(reply, dict) and reply.get("op") == "auth_code":
                self.code = reply.get("text", "").strip()
        except (OSError, ValueError, AttributeError):
            pass
        finally:
            self.ready.set()

    def notify(self, kind, **payload):
        if kind == "auth_url":
            url = payload["url"]
            if not valid_url(url, browser=True):
                raise ValueError("无效登录地址。")
            emit("auth_url", url=url)
            open_browser(url)

    def prompt(self, kind, message, options=()):
        if kind != "manual_code":
            raise ValueError("不支持此登录方式。")
        self.ready.wait()
        if not self.code:
            raise ValueError("已取消登录。")
        return self.code

    async def prompt_async(self, kind, message, options=()):
        while not self.ready.is_set():
            await asyncio.sleep(0.05)
        return self.prompt(kind, message, options)


def credential_change(setting, provider, command, stream):
    file_store = command.get("backend") == "file" and setting != "logout"
    try:
        service = AuthService(credential_store("file" if file_store else None))
        if setting == "logout":
            service.logout(provider)
            return
        if setting == "login":
            key = command.get("api_key", "").strip()
            if not key or not provider_key_name(provider):
                raise ValueError("请选择支持 API Key 的服务商并输入密钥。")
            service.save_api_key(provider, key)
        else:
            if "oauth" not in provider_auth(provider).methods():
                raise ValueError("该服务商不支持网页登录。")
            if os.getenv(provider_base_url_key(provider) or ""):
                raise ValueError("网页登录前请先恢复该服务商的默认地址。")
            dialog = BrowserLogin(stream)
            try:
                credential = provider_auth(provider).login("oauth", dialog)
            except Exception:
                if dialog.ready.is_set() and not dialog.code:
                    raise ValueError("已取消登录。") from None
                raise ValueError("网页登录未完成，请重试或在终端使用 /login。") from None
            if dialog.ready.is_set() and not dialog.code:
                raise ValueError("已取消登录。")
            service.save(provider, credential)
        if file_store:
            config.set_credential_backend("file")
    except (CredentialStoreUnavailable, OSError):
        raise ValueError("凭据存储不可用，请检查系统密钥环或文件权限。") from None


# External PENHIN_PYTHON may still point at an older host paired with Penhin 0.1.2.
# Keep its missing profile until that external pair is no longer supported.
EXTRA_MODELS = {}
if version("penhin") == "0.1.2":
    for account in ("openai", "openai-codex"):
        if not model_thinking_levels(account, "gpt-6.3-astra"):
            EXTRA_MODELS[account, "gpt-6.3-astra"] = ("low", "medium", "high", "xhigh", "max")


def reasoning(provider, model, requested=None):
    levels = EXTRA_MODELS.get((provider, model)) or model_thinking_levels(provider, model)
    try:
        return effective_thinking_level(provider, levels, requested)
    except ValueError:
        raise ValueError("该模型不支持所选的推理级别。") from None


def model_options(provider, selected):
    names = [model for p, model in EXTRA_MODELS if p == provider]
    names.extend(profile.model for profile in model_profiles(provider))
    if selected and selected not in names:
        names.insert(0, selected)
    return [dict(model=m, levels=EXTRA_MODELS.get((provider, m)) or model_thinking_levels(provider, m),
                 thinking=reasoning(provider, m) or "") for m in names]


def configure(command, stream, locked):
    setting = command.get("setting")
    if setting == "permission":
        config.set_permission_mode(normalize_permission_mode(command["permission"]).value)
        return
    provider = command.get("provider")
    if provider not in provider_auth_ids():
        raise ValueError("不支持此服务商。")
    if setting == "model":
        if os.getenv("LLM_PROVIDER") or os.getenv("MODEL_ID"):
            raise ValueError("当前模型由环境变量指定，请先移除 LLM_PROVIDER 和 MODEL_ID。")
        model = command.get("model", "").strip()
        validate_model(provider, model)
        config.set_model_selection(provider, model, reasoning(provider, model, command.get("thinking")))
    elif setting in ("login", "oauth", "logout"):
        credential_change(setting, provider, command, stream)
    elif setting == "base_url":
        key = endpoint_key(provider)
        if not key or key in locked or config.ENV_FILE.is_symlink():
            raise ValueError("该服务商地址不可修改，请检查进程环境或用户配置。")
        url = command["base_url"].strip()
        if url:
            if not valid_url(url):
                raise ValueError("请使用 HTTPS 或本机 HTTP 地址，不含凭据、查询参数或片段。")
            if "oauth" in provider_auth(provider).methods():
                if AuthService(credential_store()).status(provider).get("type") == "oauth":
                    raise ValueError("网页登录仅支持默认地址，请先切换到 API Key。")
            config.CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
            set_key(config.ENV_FILE, key, url)
            os.environ[key] = url
        elif key in os.environ:
            unset_key(config.ENV_FILE, key)
            os.environ.pop(key)
    else:
        raise ValueError("未知设置。")


def settings(locked):
    ids = provider_auth_ids()
    available = True
    try:
        service = AuthService(credential_store())
        statuses = {p: service.status(p) for p in ids}  # Do not refresh OAuth on page load.
    except (CredentialStoreUnavailable, ValueError, OSError):
        available = False
        service = AuthService()
        statuses = {p: service.status(p) for p in ids}
    provider = configured_provider()
    model = configured_model(provider)
    providers = []
    for p, status in statuses.items():
        key = endpoint_key(p)
        url = os.getenv(key, "") if key else ""
        invalid_url = bool(url and not valid_url(url))
        selected = model if provider == p else config.get_provider_model(p)
        providers.append(dict(
            id=p, name=provider_display_name(p), methods=provider_auth(p).methods(),
            configured=status["configured"], source=status.get("source", ""),
            method=status.get("type", ""), expired=status.get("expired", False),
            supports_base_url=bool(key), base_url_locked=key in locked or config.ENV_FILE.is_symlink(),
            base_url="" if invalid_url else url, base_url_invalid=invalid_url,
            models=model_options(p, selected),
        ))
    return dict(
        permission=configured_permission_mode(), provider=provider, model=model,
        thinking=reasoning(provider, model) or "",
        model_locked=bool(os.getenv("LLM_PROVIDER") or os.getenv("MODEL_ID")),
        version=config.get_version(), backend=config.get_credential_backend(),
        store_available=available, providers=providers,
    )


def check_user_endpoint(provider):
    # Desktop also validates user-entered URLs. Project addresses are selected
    # and checked with their credentials by the shared connection policy.
    if (url := os.getenv(provider_base_url_key(provider) or "")) and not valid_url(url):
        raise ValueError("服务商地址无效，请在模型设置或环境变量中检查 Base URL。")


IMAGE_REF = re.compile(r"\n\n\[Penhin 图片 ([0-9a-f]{32})\]\Z")
IMAGE_PROVIDERS = ("openai", "openai-codex", "anthropic", "gemini")


def image_parts(images):
    if not isinstance(images, list) or not 1 <= len(images) <= 4:
        raise ValueError("每条消息最多附带 4 张图片。")
    total = 0
    for url in images:
        match = isinstance(url, str) and re.match(r"data:(image/(?:png|jpeg|webp));base64,", url)
        if not match or len(url) > 7_000_000:
            raise ValueError("请选择 5 MiB 以内的 PNG、JPEG 或 WebP 图片。")
        mime, encoded = match[1], url[match.end():]
        try:
            raw = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ValueError("无法解码图片，请重新添加。") from None
        total += len(raw)
        if len(raw) > 5 * 1024**2 or total > 12 * 1024**2:
            raise ValueError("单张图片不能超过 5 MiB，合计不能超过 12 MiB。")
        if not (mime == "image/png" and raw.startswith(b"\x89PNG\r\n\x1a\n")
                or mime == "image/jpeg" and raw.startswith(b"\xff\xd8\xff")
                or mime == "image/webp" and raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"):
            raise ValueError("图片类型与内容不匹配。")
        yield mime, encoded, raw


def load_attachment(directory, text):
    match = IMAGE_REF.search(text)
    if not match:
        return text, [], ()
    path = directory / (match[1] + ".images")
    try:
        from penhin_code.atomic_io import local_state_path

        info = local_state_path(directory, path)
        if info and info.st_size <= 17_000_000:
            images = json.loads(path.read_text(encoding="utf-8"))
            return text[:match.start()], images, tuple(image_parts(images))
    except (ValueError, OSError):
        pass
    # A CLI fork or a partially copied workspace can still display its text.
    return text[:match.start()] + "\n\n[图片不可用]", [], ()


def attached(directory, text):
    question, urls, _ = load_attachment(directory, text)
    return question, urls


def configure_images(model, directory):
    if not hasattr(model, "project_user_images"):
        configure_legacy_images(model, directory)
        return

    from penhin.models import InputImage

    def project(text):
        question, _, parts = load_attachment(directory, text)
        return question, tuple(InputImage(raw, mime) for mime, _, raw in parts)

    model.project_user_images = project


def configure_legacy_images(model, directory):
    """Only older external PENHIN_PYTHON hosts need their own image transport."""
    class ImageClient:
        def __init__(self, client):
            self.client = client

        def __getattr__(self, name):
            attr = getattr(self.client, name)
            if name in ("responses", "messages", "models"):
                return ImageClient(attr)
            if name not in ("stream", "create", "generate_content", "generate_content_stream"):
                return attr

            def send(*args, **kwargs):
                body = kwargs.get("json", kwargs)
                for message in body.get("input", ()):
                    if message.get("role") == "user":
                        part = message["content"][0]
                        part["text"], urls = attached(directory, part["text"])
                        message["content"].extend(dict(type="input_image", image_url=url) for url in urls)
                for message in body.get("messages", ()):
                    if message["role"] == "user" and isinstance(message["content"], str):
                        text, _, parts = load_attachment(directory, message["content"])
                        message["content"] = text
                        if parts:
                            message["content"] = [dict(type="text", text=text)] + [
                                dict(type="image", source=dict(type="base64", media_type=mime, data=data))
                                for mime, data, _ in parts
                            ]
                for message in body.get("contents", ()):
                    if message.role == "user" and message.parts and message.parts[0].text:
                        from google.genai.types import Part
                        part = message.parts[0]
                        part.text, _, parts = load_attachment(directory, part.text)
                        message.parts.extend(Part.from_bytes(data=raw, mime_type=mime)
                                             for mime, _, raw in parts)
                return attr(*args, **kwargs)

            return send

    model.provider.client = ImageClient(model.provider.client)


def title(conversation):
    return (conversation.title or "新会话").partition(" [Penhin 图片 ")[0]


def catalog(root):
    store = session_store(root)
    sessions, archived = [], []
    for item in workspace_conversations(store, root, skip_links=True):
        if not item.solo:
            continue
        target = archived if item.archived else sessions
        target.append({
            "id": item.id,
            "title": title(item),
            "status": item.status,
            "outcome": item.task_result(item.report_id).get("status") if item.status == "pending" else None,
            "updated": item.directory.stat().st_mtime,
        })
    for target in (sessions, archived):
        target.sort(key=lambda item: item["updated"], reverse=True)
    provider = configured_provider()
    model = configured_model(provider)
    models = []
    try:
        service = auth_service()
    except (CredentialStoreUnavailable, ValueError, OSError):
        service = AuthService()
    for p in provider_auth_ids():
        selected = model if provider == p else config.get_provider_model(p)
        endpoint = provider_base_url_key(p)
        local = bool(endpoint and setting_source(endpoint) == "Project env")
        try:
            check_user_endpoint(p)
            scoped = model_settings.provider_connection(p).project_auth
            status = (scoped or service).status(p)
        except (AuthenticationRequired, CredentialStoreUnavailable, ValueError, OSError):
            status = {}
        key = provider_key_name(p)
        if key and status.get("source") == "environment" and setting_source(key) == "Project env":
            local = True
        models.extend(dict(
            provider=p, **option,
            configured=bool(status.get("configured")), method=status.get("type", ""),
            project_auth=local,
        ) for option in model_options(p, selected))
    return {
        "sessions": sessions,
        "archived": archived,
        "permission": configured_permission_mode(),
        "model_locked": bool(os.getenv("LLM_PROVIDER") or os.getenv("MODEL_ID")),
        "provider": provider,
        "model": model,
        "thinking": reasoning(provider, model) or "",
        "models": models,
    }


def record_result(turn, block, arguments, commands):
    name, identifier = block.get("tool_name", ""), block["tool_use_id"]
    if not name:
        return
    result = ToolResult.model_validate_json(block["content"])
    entry = finished_step(identifier, name, arguments, result.error, result.value, commands.get(identifier))
    status = entry["status"]
    turn["blocks"].append(dict(type="step", **entry))
    label = {"read": "读取", "write": "写入", "edit": "编辑", "bash": "运行命令", "ask_user": "提问"}.get(name, name)
    if status != "done":
        label += " · " + {"denied": "已拒绝", "skipped": "已跳过"}.get(status, "失败")
    elif name in FILE_CHANGES:
        outcome = ToolOutcome.from_result(name, not result.error, result.value)
        paths = outcome.edit_paths
        for path in paths:
            # One edit batch has aggregate counts. Never attribute them to each file.
            counts = outcome.line_counts if len(paths) == 1 else None
            files = turn["files"]
            if path in files and counts and files[path]:
                counts = [a + b for a, b in zip(files[path], counts)]
            elif path in files:
                counts = None
            files[path] = counts
    turn["steps"].append((label + " " + entry["text"]).strip())


def report_path(path):
    """Validate a snapshot name from either platform without looking up the file."""
    if not isinstance(path, str) or not path.isprintable() or ":" in path:
        return False
    # A history can move between Windows and WSL. Reject anchored paths,
    # traversal and Windows aliases even when reading on a POSIX host.
    return all(part and not part.endswith((".", " ")) and not is_ignored_name(part.casefold())
               for part in re.split(r"[\\/]", path))


def task_details(report):
    """Expose the file comparison only, without the baseline, file contents or tool inputs."""
    task = {"status": report.get("status", "unknown"), "changes": None}
    if "id" in report:
        task["id"] = report["id"]
    changes = file_facts(report, final_only=True)
    if changes is not None and all(report_path(item.path) for item in changes):
        task["changes"] = [
            dict(path=redact_text(item.path), operation=item.operation, preexisting_change=item.preexisting_change)
            for item in changes
        ]
    return task


def transcript(conversation, current_report):
    """Only user requests, public responses and summaries of completed tools."""
    turns = []
    calls = {}
    for message in conversation.messages(include_tasks=True):
        role, content = message["role"], message["content"]
        if role == "user" and isinstance(content, str):
            if turns and message.get("steering_id"):
                turns[-1]["blocks"].append(dict(type="steering", id=message["steering_id"], text=content))
                continue
            question, images = attached(conversation.directory, content)
            report = conversation.task_result(message.get("report_id"), current_report)
            turns.append(dict(question=question, images=images, text=[], steps=[], blocks=[], files={},
                              task=task_details(report)))
        elif turns and isinstance(content, list):
            for block in content:
                if role == "assistant" and block["type"] == "text":
                    turns[-1]["text"].append(block["text"])
                    turns[-1]["blocks"].append(dict(type="text", text=block["text"]))
                elif role == "assistant" and block["type"] == "tool_use":
                    calls[block["id"]] = block.get("input")
                elif role == "user" and block["type"] == "tool_result":
                    record_result(turns[-1], block, calls.pop(block["tool_use_id"], {}), report.get("commands", {}))
    if turns and (call := conversation.pending_call):
        entry = step(call.tool_use_id, call.tool_name, call.tool_input, conversation.status)
        turns[-1]["blocks"].append(dict(type="step", **entry))
    for turn in turns:
        turn["files"] = [[path, *(counts or (None, None))] for path, counts in turn["files"].items()]
    return turns


def approval_details(payload):
    """Describe the saved invocation without reopening files or exposing tool input."""
    tool, arguments = payload["tool"], payload["arguments"]
    action, paths, command = "tool", [], ""
    if tool == "bash":
        action = "command"
        command = redact_text(arguments["command"])
    elif tool in FILE_CHANGES:
        paths = sorted(CodingReport.edit_paths(arguments))
        if tool == "write":
            action = "create" if arguments.get("snapshot_id") is None else "replace"
        elif arguments.get("creates") and not (arguments.get("path") or arguments.get("edits")):
            action = "create"
        else:
            action = "edit"
    details = dict(tool=tool, action=action, paths=paths, command=command)
    stats = payload.get("preview_stats")
    if tool in FILE_CHANGES and payload.get("preview") and isinstance(stats, dict):
        counts = {key: stats.get(key) for key in ("files", "added", "removed")}
        if (all(type(n) is int and 0 <= n < 2**53 for n in counts.values())
                and 0 < counts["files"] == len(paths)):
            details["preview_stats"] = counts
    return details


def next_action(session):
    if hasattr(session, "next_action"):
        return session.next_action()
    # Remove once all supported PENHIN_PYTHON packages expose Session.next_action.
    from types import SimpleNamespace

    request = session.input_request
    return SimpleNamespace(
        status=session.conversation().status, request=request,
        can_start_task=session.can_start_task, can_continue=session.unfinished and request is None,
    )


def view(session, *, cancelled=False):
    conversation = session.conversation()
    action = next_action(session)
    request = action.request
    pending = request.to_dict() if request else None
    if request and request.kind == "tool_approval":
        # This command ends the process. Only one-shot decisions are available.
        pending.update(
            id=conversation.permission.id, options=[["approve", "允许一次"], ["deny", "拒绝"]],
            **approval_details(conversation.permission.payload),
        )
    return {
        "session": conversation.id, "title": title(conversation),
        "permission": session.permission_mode,
        "turns": transcript(conversation, session.report),
        "status": action.status, "request": pending,
        "cancelled": cancelled,
    }


def submit_steering(updates, message):
    if not isinstance(message, dict):
        raise ValueError("无效的任务补充。")
    identifier, text, urgent = message.get("id"), message.get("text"), message.get("urgent", False)
    if (set(message) - {"id", "text", "urgent"} or not isinstance(identifier, str)
            or not re.fullmatch(r"[a-f0-9]{32}", identifier) or not isinstance(text, str)
            or not text.strip() or not isinstance(urgent, bool)):
        raise ValueError("无效的任务补充。")
    updates.submit(text, urgent=urgent, identifier=identifier)


@contextmanager
def task_controls(stream, session, updates):
    """The pipe cannot answer a question, grant permission or start a task."""
    closed = Event()

    def read():
        try:
            while line := stream.readline():
                request = json.loads(line)
                if not isinstance(request, dict) or updates is None:
                    break
                operation = request.pop("op", None)
                if operation == "steer":
                    submit_steering(updates, request)
                elif (operation == "recall" and set(request) == {"id"}
                      and isinstance(request["id"], str) and re.fullmatch(r"[a-f0-9]{32}", request["id"])):
                    with output_lock:
                        if closed.is_set():
                            return
                        if updates.remove(request["id"]) is not None:
                            emit("recalled", id=request["id"])
                else:
                    break
        except (OSError, ValueError):
            pass
        # Stop on cancel, EOF or a malformed channel.
        if not closed.is_set():
            session.cancel(closing=True)

    with session.steering(updates) if updates else nullcontext():
        Thread(target=read, daemon=True).start()
        try:
            yield
        finally:
            # No control acknowledgment may follow the final result.
            with output_lock:
                closed.set()


def execute(session, command, directory):
    action = next_action(session)
    if action.status == "interrupted":
        raise ValueError("上次工具操作结果未知，请先在终端核对该会话。")
    if command["op"] == "run":
        if not action.can_start_task:
            raise ValueError("请先处理待办请求，再发送新消息。")
        query = command.get("text", "")
        if not command.get("images"):
            return session.run(query)
        identifier = uuid4().hex
        path = directory / (identifier + ".images")
        atomic_write_text(path, json.dumps(command["images"]), 0o600, exclusive=True)
        query = (query if query.strip() else "请查看图片。") + f"\n\n[Penhin 图片 {identifier}]"
        try:
            return session.run(query)
        finally:
            if not any(item["content"] == query for item in session.messages):
                path.unlink(missing_ok=True)
    if command["op"] == "continue":
        if not action.can_continue:
            raise ValueError("当前没有可继续的任务。")
        return session.run()
    decision = command.get("decision")
    if decision is not None:
        return session.reply_permission(command["request"], approved=decision == "approve")
    return session.reply_question(command["request"], command["text"])


def open_conversation(root, identifier, op):
    try:
        core, saved = coding_sessions.open_solo_session(root, identifier)
    except (KeyError, ValueError, OSError):
        raise ValueError("请使用当前工作区的 Solo 会话。") from None
    if saved.archived and op not in ("read", "restore", "delete"):
        raise ValueError("请先恢复已归档的会话。")
    return core, saved.directory


def dispatch(command, stream):
    op = command["op"]
    if "steering" in command and (op != "reply" or not isinstance(command["steering"], list)):
        raise ValueError("仅答复当前请求时可以带回待发送的补充。")
    if op == "usage_history":
        # Only the workspace identifier is needed. Never load its .env to read local totals.
        root = Path.cwd().resolve() if command.get("workspace") else None
        return {
            "rows": usage_history(root),
            "provider_names": {p: provider_display_name(p) for p in provider_auth_ids()},
        }
    if op == "release":
        from urllib.request import Request, urlopen

        request = Request(
            "https://github.com/penhin/penhin-code/releases/download/desktop-latest/desktop.json",
            headers={"Accept": "application/json", "User-Agent": "Penhin-Desktop"},
        )
        with urlopen(request, timeout=8) as response:
            latest = json.loads(response.read(1_000_000)).get("version")
            if not isinstance(latest, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", latest):
                raise ValueError("无效的桌面版本。")
            return {"latest": latest}
    if op in ("settings", "configure"):
        locked = set(os.environ)
        load_dotenv(config.ENV_FILE, override=False)
        if op == "configure":
            configure(command, stream, locked)
        return settings(locked)
    root = Path.cwd().resolve()
    if not hasattr(model_settings, "provider_connection"):
        raise ValueError("请更新 Penhin Code 以使用当前工作区连接设置。")
    if op == "usage":
        from penhin_code.account_usage import account_usage

        load_environment(root, include_project=bool(command.get("workspace")))
        return account_usage(command.get("provider"))
    if not hasattr(coding_sessions, "open_solo_session"):
        raise ValueError("请更新 Penhin Code 以安全读取工作区会话。")
    load_environment(root)
    if op == "list":
        return catalog(root)
    if op not in ("read", "rename", "run", "reply", "continue", "archive", "restore", "delete"):
        raise ValueError("未知操作。")
    identifier = command.get("session")
    if not identifier and op != "run":
        raise ValueError("缺少会话编号。")
    # Reject mixed actions before connecting or loading a writable session.
    decision = command.get("decision")
    if op == "reply":
        if not command.get("request") or (decision is None) == (command.get("text") is None):
            raise ValueError("请指定请求编号，并仅提交审批决定或回答。")
        if decision not in (None, "approve", "deny"):
            raise ValueError("无效审批决定。")
    elif decision is not None or command.get("request") is not None:
        raise ValueError("请使用答复操作处理待办请求。")
    if op == "continue" and command.get("text", "").strip():
        raise ValueError("继续执行时不能提交新消息。")
    if op == "run" and not command.get("images") and not command.get("text", "").strip():
        raise ValueError("请输入消息或添加图片。")
    updates = Steering() if hasattr(Steering, "published") else None
    for message in command.get("steering", ()):
        if updates is None:
            raise ValueError("请更新 Penhin Code 以继续处理任务补充。")
        submit_steering(updates, message)
    with closing(ModelManager()) as manager:
        if op in ("run", "reply", "continue"):
            provider = command.get("provider") or configured_provider()
            model = command.get("model") or configured_model(provider)
            if command.get("images"):
                if op != "run" or provider not in IMAGE_PROVIDERS:
                    raise ValueError("当前模型无法接收图片，请选择支持图片的模型。")
                tuple(image_parts(command["images"]))
            check_user_endpoint(provider)
            try:
                manager.switch_provider(provider, model, thinking_level=reasoning(provider, model, command.get("thinking")))
            except model_settings.ProjectConnectionError:
                raise ValueError(
                    "项目自定义地址不能使用个人凭据。请在设置中保存可信地址，"
                    "或在项目 .env 中直接填写模型、HTTPS 或本机 HTTP 地址和专用密钥。"
                ) from None
        core, directory = open_conversation(root, identifier, op)
        model = manager.current() if manager.available() else None
        if model:
            watch_subscription(model, lambda usage: emit("subscription", usage=usage))
        if model and provider in IMAGE_PROVIDERS and (command.get("images") or any(directory.glob("*.images"))):
            configure_images(model, directory)
        permission = configured_permission_mode()
        # Reuse the host's cross-chunk redaction without saving a second copy of the answer.
        with (
            closing(Progress(root, model)) as progress,
            closing(Session(core, model, permission_mode=permission, on_event=progress)) as session,
        ):
            if op in ("archive", "restore", "delete"):
                try:
                    if op == "delete":
                        session.delete_archived()
                    else:
                        session.set_archived(op == "archive")
                except ValueError:
                    if op == "delete":
                        raise ValueError("只能删除已归档且不含链接或其他文件的空闲会话。") from None
                    raise ValueError("请先处理未完成的任务。") from None
                return catalog(root)
            if op == "rename":
                session.rename(command["text"].strip())
            if op in ("read", "rename"):
                return view(session)
            emit("session", session=core.id, permission=permission, can_steer=updates is not None)
            with task_controls(stream, session, updates):
                try:
                    result = execute(session, command, directory)
                except RuntimeError:
                    # A stop already in the pipe can close Session before run() starts.
                    if not session.cancellation.cancelled or next_action(session).status == "interrupted":
                        raise
                    return view(session, cancelled=True)
                saved = view(session, cancelled=result.status == "cancelled")
                if saved["request"] and updates and updates.pending:
                    saved["pending_steering"] = list(updates.snapshot())
                return saved


if __name__ == "__main__":
    try:
        # A dedicated reader may still be blocked on the pipe during interpreter shutdown.
        reader = open(0, encoding="utf-8", closefd=False)
        emit("result", **safe_value(dispatch(json.loads(reader.readline()), reader)))
    except (AuthenticationRequired, CredentialStoreUnavailable):
        emit("error", message="无法使用所选模型的凭据。请前往「设置 → 模型」登录，或在终端用 /login 登录。")
    except Exception as error:
        emit("error", message=redact_text(str(error)) or type(error).__name__)
