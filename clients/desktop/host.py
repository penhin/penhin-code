"""Desktop transport for one-shot queries and a retained interactive workspace."""

import asyncio
import base64
import json
import os
import re
import sys
from contextlib import closing, contextmanager, nullcontext, redirect_stdout
from dataclasses import asdict
from importlib.metadata import version
from inspect import signature
from importlib.util import find_spec
from pathlib import Path
from queue import Queue
from threading import Event, RLock, Thread
from time import monotonic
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

from penhin_code import config, interaction, models as model_settings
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
from penhin_code.tools.workspace import Workspace, is_ignored_name, using_workspace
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
protocol_output = sys.stdout
live_job = None


def emit(event_type, **fields):
    # The task and the control reader can acknowledge different updates concurrently.
    with output_lock:
        event = {"type": event_type, **fields}
        print(json.dumps({"job": live_job, "event": event} if live_job is not None else event), file=protocol_output, flush=True)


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


if find_spec("penhin_code.agent.attachments"):
    from penhin_code.agent.attachments import IMAGE_PROVIDERS, configure_images, image_parts, load_attachment
else:
    # One-shot external Code installations can predate shared attachment handling.
    try:
        from penhin_code.agent.history import IMAGE_REF
    except ImportError:  # Remove when all external hosts share the attachment marker.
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


    def configure_images(model, directory):
        if not hasattr(model, "project_user_images"):
            configure_legacy_images(model, directory)
            return

        from penhin.models import InputImage

        def project(text):
            question, _, parts = load_attachment(directory, text)
            return question, tuple(InputImage(raw, mime) for mime, _, raw in parts)

        model.project_user_images = project


def attached(directory, text):
    question, urls, _ = load_attachment(directory, text)
    return question, urls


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


def title_fields(conversation):
    fallback = "已压缩的会话" if getattr(conversation, "compacted", False) else "新会话"
    fields = {"title": (conversation.title or fallback).partition(" [Penhin 图片 ")[0]}
    # An older external package cannot distinguish a manual name from a fallback.
    if source := getattr(conversation, "title_source", None):
        fields["title_source"] = source
    return fields


def capabilities():
    # External PENHIN_PYTHON hosts may predate individual actions. Only advertise
    # features backed by the running package, not just the bundled adapter.
    from penhin_code.coordinator.project import ProjectState
    from penhin_code.skills import load_skill

    available = ["modules"]
    if find_spec("penhin_code.application") is not None:
        available.append("workspace_runtime")
    if find_spec("penhin_code.enhancements"):
        available.append("enhancements")
    if find_spec("penhin_code.suggestions"):
        available.append("editor")
    if find_spec("penhin_code.editor"):
        from penhin_code import editor

        available.append("hints")
        if hasattr(editor, "resolve_issue"):
            available.append("resolve_issue")
        if hasattr(editor, "check_spelling"):
            available.append("spelling")
    if hasattr(Steering, "disposition"):
        available.append("queue")
    for name, method in (("plan", "start_planning"), ("status", "status"), ("compact", "compact"),
                         ("aside", "side_question"), ("history", "switch_checkpoint"),
                         ("generate_title", "generate_title")):
        if hasattr(Session, method):
            available.append(name)
    if hasattr(ProjectState, "open_local"):
        available.append("project")
        if hasattr(interaction, "opening_prompt"):
            available.append("opening_prompt")
        if hasattr(ProjectState, "set_worker_model"):
            available.append("workers")
    if hasattr(load_skill, "prompt"):
        available.append("skills")
    if hasattr(interaction, "verified_result"):
        available.append("resolve")
    if "feedback" in signature(Session.reply_permission).parameters:
        available.append("feedback")
    return available


def catalog(root):
    store = session_store(root)
    sessions, archived = [], []
    owner = None
    for item in workspace_conversations(store, root, skip_links=True):
        if getattr(item, "coordinator", False) and owner is None and find_spec("penhin_code.application"):
            from penhin_code.application import coordinator_id

            owner = coordinator_id(root)
        lead = owner == item.id and item.coordinator and not item.archived
        if not item.solo and not lead:
            continue
        target = archived if item.archived else sessions
        target.append({
            "id": item.id,
            **({"mode": "coordinator"} if lead else {}),
            **title_fields(item),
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
        "capabilities": capabilities(),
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
    """Expose task facts without the baseline, file contents or tool inputs."""
    task = {"status": report.get("status", "unknown"), "changes": None}
    if "id" in report:
        task["id"] = report["id"]
    elapsed = report.get("elapsed_ms")
    if type(elapsed) is int and 0 <= elapsed < 2**53:
        task["elapsed_ms"] = elapsed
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
    options = {"include_worker_reports": False} if getattr(conversation, "coordinator", False) else {}
    for message in conversation.messages(include_tasks=True, **options):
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
    if getattr(conversation, "coordinator", False):
        # A Coordinator owns the response, while each member owns its file
        # evidence. A Solo report cannot describe the combined workspace.
        for turn in turns:
            turn["task"] = {"scope": "coordinator", "status": "coordinated"}
        if turns:
            turns[-1]["task"]["status"] = conversation.status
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


def view(session, *, cancelled=False, retained=False):
    conversation = session.conversation()
    action = next_action(session)
    request = action.request
    pending = request.to_dict() if request else None
    if request and request.kind == "tool_approval":
        pending.update(
            id=conversation.permission.id, options=[["approve", "允许一次"], ["deny", "拒绝"]],
            **approval_details(conversation.permission.payload),
        )
        if retained and any(choice.action == "permission.allow_session" for choice in request.choices):
            pending["allow_session"] = True
    recovery = None
    if action.status == "interrupted" and (info := session.recovery_info()):
        # Ordinary history still excludes arguments, logs and command bodies.
        recovery = step(info["call_id"], info["tool"], info["arguments"], "interrupted")
        recovery["revision"] = conversation.revision
    return {
        "session": conversation.id, **title_fields(conversation),
        **({"revision": conversation.revision} if retained else {}),
        "planning": session.planning.active, "recovery": recovery,
        "compacted": getattr(conversation, "compacted", False),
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
            or not text.strip() or not isinstance(urgent, bool)
            or (hasattr(Steering, "accepts") and not Steering.accepts(text.strip()))
            or (hasattr(interaction, "parse_shell") and interaction.parse_shell(text.strip()))):
        raise ValueError("无效的任务补充。")
    updates.submit(text, urgent=urgent, identifier=identifier)


@contextmanager
def task_controls(stream, session, updates, *, audio=None):
    """The pipe cannot answer a question, grant permission or start a task."""
    closed = Event()

    def read():
        try:
            while line := stream.readline():
                request = json.loads(line)
                if not isinstance(request, dict):
                    break
                if audio is not None and request == {"op": "finish_audio"}:
                    audio.finish()
                    continue
                if updates is None:
                    break
                operation = request.pop("op", None)
                if operation == "steer":
                    submit_steering(updates, request)
                    if isinstance(stream, ControlStream):
                        stream.steered = True
                elif operation == "withdraw" and not request and isinstance(stream, ControlStream):
                    stream.withdraw = True
                    break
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
            session.cancel(closing=not isinstance(stream, ControlStream))

    with session.steering(updates) if updates else nullcontext():
        Thread(target=read, daemon=True).start()
        try:
            yield
        finally:
            # No control acknowledgment may follow the final result.
            with output_lock:
                closed.set()
                if isinstance(stream, ControlStream):
                    stream.inbox.put("")


def execute(session, command, directory, *, for_session=False):
    action = next_action(session)
    if action.status == "interrupted":
        raise ValueError("上次工具操作结果未知，请先核对该会话。")
    if command["op"] == "run":
        if not action.can_start_task:
            raise ValueError("请先处理待办请求，再发送新消息。")
        if "initial_name" in command:
            session.rename(command["initial_name"].strip())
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
        if for_session:
            return session.reply_permission(command["request"], approved=decision == "approve", for_session=True)
        if "feedback" in command:
            return session.reply_permission(command["request"], approved=False, feedback=command["feedback"])
        return session.reply_permission(command["request"], approved=decision == "approve")
    return session.reply_question(command["request"], command["text"])


def open_conversation(root, identifier, op):
    query = op in ("status", "aside", "history", "generate_title")
    try:
        if query and find_spec("penhin_code.application"):
            from penhin_code.application import open_for_query

            core, saved = open_for_query(root, identifier)
        else:
            core, saved = coding_sessions.open_solo_session(root, identifier)
    except (KeyError, ValueError, OSError):
        if query:
            raise ValueError("请使用当前工作区的有效会话。") from None
        raise ValueError("请使用当前工作区的 Solo 会话。") from None
    if saved.archived and op not in ("read", "restore", "delete"):
        raise ValueError("请先恢复已归档的会话。")
    return core, saved.directory


# Shape of the desktop wire protocol. These are transport checks only.
# Session revalidates the actual state, IDs, tool and permission at execution.
_PROJECT_FIELDS = {
    "opening_prompt": ("language",),
    "project": (), "workers": (), "worker_model": ("provider", "model", "thinking"),
    "remember": ("text", "topic"), "forget": ("topic",),
    "clear_memory": (), "reserve": ("path",), "release_input": ("path",),
}
_MODEL_FIELDS = ("provider", "model", "thinking")
_SESSION_FIELDS = {
    "read": (), "archive": (), "restore": (), "delete": (), "rename": ("text",),
    "run": ("text", "images", "queue", "expected_revision", "initial_name", *_MODEL_FIELDS),
    "continue": ("queue", *_MODEL_FIELDS),
    "reply": ("request", "decision", "text", "feedback", "steering", "queue", *_MODEL_FIELDS),
    "plan": ("initial_name",), "status": (), "history": ("before",),
    "generate_title": _MODEL_FIELDS,
    "rewind": ("revision", "expected_revision"), "fork": ("revision", "expected_revision"),
    "compact": ("text", "expected_revision", *_MODEL_FIELDS), "aside": ("text", *_MODEL_FIELDS),
    "resolve": ("call", "outcome", "text", "expected_revision"),
}


def validate_workspace_request(command):
    op = command["op"]
    if op in _SESSION_FIELDS:
        fields = ("session", *_SESSION_FIELDS[op])
        if op not in ("plan", "run") and "session" not in command:
            raise ValueError("缺少会话编号。")
    elif op in _PROJECT_FIELDS:
        fields = _PROJECT_FIELDS[op]
    elif op in ("list", "skills", "modules"):
        fields = ()
    else:
        raise ValueError("未知操作。")
    if set(command).difference(fields, {"op"}):
        raise ValueError("请一次只提交一个操作。")
    for key in fields:
        if key not in command:
            continue
        value = command[key]
        if key in ("revision", "expected_revision", "before"):
            valid = type(value) is int and 0 <= value < 2**53
        elif key == "queue":
            valid = type(value) is bool
        elif key in ("images", "steering"):
            valid = isinstance(value, list)
        else:
            valid = isinstance(value, str) and (key in ("text", "thinking") or value.strip())
        if not valid:
            raise ValueError("无效的请求字段。")
    if op in ("fork", "rewind") and "revision" not in command:
        raise ValueError("请选择检查点。")
    if "initial_name" in command and ("session" in command or "expected_revision" in command):
        raise ValueError("只能为新会话设置初始名称。")
    if op == "generate_title" and not (command.get("provider") and command.get("model")):
        raise ValueError("请指定服务商与模型。")
    if op == "opening_prompt" and command.get("language") not in ("zh", "en"):
        raise ValueError("请选择草稿语言。")
    if op == "run" and hasattr(interaction, "is_local_command"):
        text = command.get("text", "").strip()
        if interaction.is_local_command(text) or interaction.parse_shell(text):
            raise ValueError("本地命令不能作为模型消息发送。")
    if op == "run" and "expected_revision" in command and not (command.get("session") and command.get("queue")):
        raise ValueError("排队任务需要指定原会话。")
    if op in ("fork", "rewind", "resolve", "compact") and "expected_revision" not in command:
        raise ValueError("请刷新后再试。")
    if op == "resolve" and ("call" not in command or command.get("outcome") not in ("success", "failure")):
        raise ValueError("请指定已核实的调用与结果。")
    if op == "worker_model" and set(command) != {"op"} and not (command.get("model") and command.get("provider")):
        raise ValueError("请同时选择服务商和子任务模型。")
    if op == "reply":
        decision = command.get("decision")
        if not command.get("request") or (decision is None) == ("text" not in command):
            raise ValueError("请指定请求编号，并仅提交审批决定或回答。")
        if decision not in (None, "approve", "deny") or ("feedback" in command and decision != "deny"):
            raise ValueError("无效审批决定。")
    if op in ("rename", "aside", "resolve", "remember", "run") and not command.get("images") and not command.get("text", "").strip():
        raise ValueError("请输入消息或添加图片。")
    if (op in ("reserve", "release_input") and "path" not in command) or (op == "forget" and "topic" not in command):
        raise ValueError("请指定路径或主题。")


def project_settings(root, command):
    from penhin_code.coordinator.project import ProjectState

    state = ProjectState.open_local(root, session_store(root).directory)
    op = command["op"]
    if op == "opening_prompt":
        if state.settings.private_inputs:
            return {"draft": ""}
        return {"draft": interaction.opening_prompt(Workspace(root), command["language"])}
    if op in ("workers", "worker_model"):
        from penhin_code.coordinator.scheduler import saved_workers

        if op == "worker_model":
            selection = (command["provider"], command["model"], command.get("thinking")) if "model" in command else None
            state.set_worker_model(selection)
        return dict(workers=saved_workers(root), worker_model=state.settings.worker_model)
    if op == "remember":
        state.remember(command["text"], topic=command.get("topic", ""))
    elif op == "forget":
        state.forget(command["topic"])
    elif op == "clear_memory":
        state.clear_memory()
    elif op in ("reserve", "release_input"):
        state.restrict(command["path"], release=op == "release_input")
    settings = state.settings
    return dict(notes=settings.notes, topics=settings.topics, private_inputs=list(settings.private_inputs))


def session_action(session, command, progress, *, retained=False):
    op = command["op"]
    if command.get("expected_revision", session.revision) != session.revision:
        raise ValueError("会话已更改，请刷新后再试。")
    if op == "status":
        status = session.status()
        return dict(session=status.session_id, revision=status.revision, status=status.status,
                    permission=status.permission_mode, planning=session.planning.active,
                    estimated_input_tokens=status.estimated_input_tokens,
                    latest_usage=getattr(status, "latest_usage", None),
                    latest_compaction=getattr(status, "latest_compaction", None))
    if op == "history":
        summary = session.history()
        lead = getattr(session.conversation(), "coordinator", False)
        turns, before = ([], None) if lead else session.previous_turns(before=command.get("before"), solo_only=True)
        return dict(session=summary["session"], revision=summary["revision"], prompts=summary["prompts"],
                    count=len(summary["history"]), checkpoints=turns, before=before,
                    revisions=summary["history"], report_batches=summary.get("report_batches", 0))
    if op == "aside":
        snapshot = session.side_question(
            command["text"], on_usage=lambda usage: progress("model_usage", usage=asdict(usage)),
        )
        return dict(session=command["session"], revision=snapshot.revision,
                    truncated=snapshot.truncated, answer=snapshot.answer())
    if op == "generate_title":
        generated = session.generate_title(on_usage=lambda usage: progress("model_usage", usage=asdict(usage)))
        return dict(session=command["session"], revision=session.revision, title=generated)
    if op == "plan":
        if "initial_name" in command:
            session.rename(command["initial_name"].strip())
        session.start_planning()
    elif op == "rename":
        session.rename(command["text"].strip())
    elif op in ("fork", "rewind"):
        session.switch_checkpoint(command["revision"], expected_revision=command["expected_revision"], fork=op == "fork")
    elif op == "compact":
        session.compact(command.get("text"))
    elif op == "resolve":
        session.resolve(command["call"], interaction.verified_result(command["outcome"], command["text"]))
    result = view(session, retained=retained)
    if op == "fork":
        result["forked_from"] = command["session"]
    return result


def model_selection(command):
    provider = command.get("provider") or configured_provider()
    model = command.get("model") or configured_model(provider)
    if command.get("images"):
        if command["op"] != "run" or provider not in IMAGE_PROVIDERS:
            raise ValueError("当前模型无法接收图片，请选择支持图片的模型。")
        tuple(image_parts(command["images"]))
    check_user_endpoint(provider)
    return provider, model, reasoning(provider, model, command.get("thinking"))


def attach_model(model, directory, command):
    if model is None:
        return
    watch_subscription(model, lambda usage: emit("subscription", usage=usage))
    if model.provider_id in IMAGE_PROVIDERS and (command.get("images") or any(directory.glob("*.images"))):
        configure_images(model, directory)


def connect_session(session, command):
    provider, model, thinking = model_selection(command)
    # Re-evaluate credentials and the active endpoint on each user turn, even
    # if a retained session's display still shows the same provider and model.
    session.switch_model(provider, model, thinking_level=thinking, persist=False)
    attach_model(session.model, session.conversation().directory, command)


def task_response(session, command, directory, stream, updates, *, for_session=False, retractable=False):
    if "expected_revision" in command and session.revision != command["expected_revision"]:
        raise ValueError("会话已有变化，请先核对再发送下一项任务。")
    retained = isinstance(stream, ControlStream)
    emit("session", session=session.conversation().id, permission=session.permission_mode,
         can_steer=updates is not None)
    with task_controls(stream, session, updates):
        try:
            result = execute(session, command, directory, for_session=for_session)
        except RuntimeError:
            # A stop already in the pipe can close Session before run() starts.
            if not session.cancellation.cancelled or next_action(session).status == "interrupted":
                raise
            return view(session, cancelled=True, retained=retained)
        cancelled = result.status == "cancelled"
        retracted = (retained and cancelled and retractable and stream.withdraw
                     and not stream.steered and session.retract_unanswered(command["text"]))
        saved = view(session, cancelled=cancelled, retained=retained)
        if retracted:
            saved["retracted"] = True
        if command.get("queue"):
            saved["queue"] = dict(action=Steering.disposition(result.status, session.next_action()),
                                  revision=session.revision)
        if (saved["request"] and updates and updates.pending
                and ("queue" not in saved or saved["queue"]["action"] == "reply")):
            saved["pending_steering"] = list(updates.snapshot())
        return saved


class ControlStream:
    """The input reader gives each command a separate, non-reusable control pipe."""

    def __init__(self):
        self.inbox = Queue()
        self.withdraw = False
        self.steered = False

    def readline(self):
        return self.inbox.get()


_CHAT_OPS = {"run", "read", "continue", "reply", "plan", "compact", "resolve", "rename"}
_MEMBER = {"session", "member"}
_LIVE_FIELDS = {
    "open": set(), "solo": set(), "team": set(),
    "withdraw": {"session", "expected_revision", "text"},
    "report": {"session", "provider", "model"},
    "member": _MEMBER,
    "pause_member": _MEMBER,
    "resume_member": _MEMBER | {"provider", "model"},
    "reply_member": _MEMBER | {"provider", "model", "request"},
    "resolve_member": _MEMBER | {"expected_revision", "call", "text", "outcome"},
    "decide": {"session", "key", "accept"},
}


def validate_live(command):
    if not isinstance(command, dict) or not isinstance(command.get("op"), str):
        raise ValueError("无效的会话请求。")
    op = command["op"]
    if op == "chat":
        action = command.get("action")
        if (set(command) - {"op", "action", "mode", "for_session"}
                or command.get("mode") not in ("solo", "coordinator") or not isinstance(action, dict)
                or action.get("op") not in _CHAT_OPS):
            raise ValueError("无效的对话操作。")
        validate_workspace_request(action)
        if command["mode"] == "coordinator" and not action.get("session"):
            raise ValueError("请先打开协调会话。")
        if "for_session" in command and (type(command["for_session"]) is not bool
                                         or action.get("decision") != "approve"):
            raise ValueError("只有明确同意时可以选择会话授权。")
        return
    if op == "local":
        if set(command) == {"op", "token"} and isinstance(command["token"], str) and command["token"]:
            return
        if (set(command) != {"op", "session", "mode", "text", "language"}
                or command["language"] not in ("zh", "en") or command["mode"] not in ("solo", "coordinator")
                or not all(isinstance(command[k], str) and command[k] for k in ("session", "text"))):
            raise ValueError("无效的本地命令请求。")
        return
    if op in ("capability", "plugin"):
        if command.get("mode") not in ("solo", "coordinator"):
            raise ValueError("无效的会话模式。")
        fields = {"op", "mode", "session"}
        if op == "capability":
            fields.add("action")
            if command.get("action") in ("enable", "disable"):
                fields.add("name")
            elif command.get("action") != "list":
                raise ValueError("无效的能力操作。")
        else:
            fields.update(("registration", "text", "draft"))
            if "record" in command:
                if command["record"] is not True:
                    raise ValueError("录音需要明确授权。")
                command = {k: v for k, v in command.items() if k != "record"}
        if set(command) != fields or any(not isinstance(command[k], str) or (k != "draft" and not command[k])
                                          for k in fields):
            raise ValueError("无效的插件请求。")
        return
    if op == "editor":
        required = {"op", "mode", "session", "language", "expected_revision", "follow_up", "reminders",
                    "provider", "model"}
        if (command.keys() - {"thinking"} != required or command["mode"] not in ("solo", "coordinator")
                or command["language"] not in ("zh", "en") or type(command["expected_revision"]) is not int
                or command["expected_revision"] < 0 or any(type(command[k]) is not bool for k in ("follow_up", "reminders"))
                or not (command["follow_up"] or command["reminders"])
                or not all(isinstance(command[k], str) and command[k] for k in
                           command.keys() - {"expected_revision", "follow_up", "reminders"})):
            raise ValueError("无效的编辑建议请求。")
        return
    fields = _LIVE_FIELDS.get(op)
    if fields is None or not fields <= command.keys():
        raise ValueError("无效的协作操作。")
    optional = {"thinking"} if "provider" in fields else set()
    if op == "reply_member":
        optional.update(("text", "decision", "feedback", "for_session"))
        reply = {key: command[key] for key in ("session", "request", "text", "decision", "feedback") if key in command}
        validate_workspace_request(dict(op="reply", **reply))
        if "for_session" in command and (type(command["for_session"]) is not bool
                                         or command.get("decision") != "approve"):
            raise ValueError("无效的成员授权。")
    if op in ("pause_member", "resume_member"):
        optional.add("expected_revision")
    if "expected_revision" in command and (type(command["expected_revision"]) is not int or command["expected_revision"] < 0):
        raise ValueError("无效的会话检查点。")
    if op == "resolve_member":
        validate_workspace_request(dict(op="resolve", **{k: command[k] for k in fields - {"member"}}))
    if set(command) - fields - optional - {"op"}:
        raise ValueError("请一次只提交一个操作。")
    for key in fields | (optional & command.keys()):
        value = command[key]
        if key == "accept" and type(value) is not bool:
            raise ValueError("请明确选择是否保存。")
        if key not in ("expected_revision", "accept", "for_session") and (
                not isinstance(value, str) or (key != "thinking" and not value.strip())):
            raise ValueError("无效的协作请求字段。")


def team_state(runtime):
    project = runtime.project
    if not project:
        return dict(active_workers=0, workers=[], suggestions=[], can_report=False)
    # Read the count before the pending reports. The scheduler publishes a
    # completion under its worker lock before the count can reach zero.
    active = project.active_count
    members = []
    for info in project.members():
        row = info.brief()
        row["revision"] = info.revision
        row["name"] = redact_text(info.name)
        if info.summary and info.status in ("complete", "failed"):
            row["summary"] = redact_text(info.summary)[:1000]
        members.append(row)
    suggestions = [dict(key=key, topic=topic, text=note)
                   for key, (topic, note, _) in project.state.suggestions.copy().items()]
    return dict(active_workers=active, workers=members, suggestions=suggestions,
                can_report=project.can_report(runtime.lead), owner=runtime.lead.conversation().id)


def member_view(runtime, identifier):
    conversation, action, recovery = runtime.member_snapshot(identifier)
    request = action.request
    pending = request.to_dict() if request else None
    if request and request.kind == "tool_approval":
        pending.update(**approval_details(conversation.permission.payload))
        pending["allow_session"] = any(choice.action == "permission.allow_session" for choice in request.choices)
    interrupted = None
    if recovery:
        interrupted = step(recovery["call_id"], recovery["tool"], recovery["arguments"], "interrupted")
    return dict(id=identifier, revision=action.revision, status=action.status,
                request=pending, recovery=interrupted)


class LocalConfirmation:
    """One preview per connection. Every subsequent command consumes it."""

    def __init__(self):
        self.pending = None

    def dispatch(self, runtime, command, stream):
        pending, self.pending = self.pending, None
        validate_live(command)
        if command["op"] != "local":
            return live_action(runtime, command, stream)
        from penhin import CancellationToken
        from penhin_code.local_shell import prepare_local_command, run_confirmed_command

        if runtime.project and runtime.project.active_count:
            raise ValueError("请先等待当前协作任务结束。")
        if "token" not in command:
            mode = command["mode"]
            session = runtime.select(mode, command["session"])
            prepared = prepare_local_command(session, command["text"], language=command["language"])
            token = uuid4().hex
            self.pending = token, monotonic() + 90, mode, prepared
            return dict(session=prepared.session_id, token=token, preview=prepared.command, **team_state(runtime))
        if not pending or pending[0] != command["token"] or monotonic() >= pending[1]:
            raise ValueError("请重新预览并确认命令。")
        _, _, mode, prepared = pending
        session = runtime.select(mode, prepared.session_id)
        cancellation = CancellationToken()
        def interrupt():
            stream.readline()
            cancellation.cancel()

        Thread(target=interrupt, daemon=True).start()
        result = run_confirmed_command(session, prepared, cancellation)
        return dict(display=result.display, evidence=result.evidence, **team_state(runtime))


def live_action(runtime, command, stream):
    op = command["op"]
    if op == "withdraw":
        session = runtime.solo
        if (not session or command["session"] != session.conversation().id
                or command["expected_revision"] != session.revision
                or not session.retract_unanswered(command["text"])):
            raise ValueError("无法撤回，请核对会话。")
        return dict(**view(session, retained=True), retracted=True, mode="solo", **team_state(runtime))
    if op in ("plugin", "capability"):
        from penhin_code.enhancements import capabilities as manage, invoke_plugin

        session = runtime.select(command["mode"], command["session"])
        if op == "capability":
            result = manage(session, command["action"], command.get("name"))
        else:
            audio = None
            if command.get("record"):
                from penhin_code.audio import Recording

                audio = Recording(lambda active, seconds: emit("recording", session=command["session"],
                                                               active=active, seconds=seconds))
            try:
                with task_controls(stream, session, None, audio=audio):
                    result = invoke_plugin(session, command["text"], command["registration"], command["draft"],
                                           audio=audio)
            except asyncio.CancelledError:
                raise ValueError("插件操作已取消。") from None
        return dict(session=command["session"], **result, **team_state(runtime))
    if op == "editor":
        session = runtime.select(command["mode"], command["session"])
        if session.revision != command["expected_revision"] or not session.can_start_task:
            raise ValueError("会话已更改，请刷新。")
        connect_session(session, command)
        with closing(Progress(runtime.root, session.model)) as progress, task_controls(stream, session, None):
            result = runtime.editor_hints().generate_once(
                session, follow_up=command["follow_up"], reminders=command["reminders"],
                language=command["language"], expected_revision=command["expected_revision"],
                on_usage=lambda usage: progress("model_usage", usage=asdict(usage)),
            )
        return dict(session=command["session"], revision=session.revision, **result, **team_state(runtime))
    if op == "team":
        return team_state(runtime)
    if op == "solo":
        return dict(preferred_solo=runtime.prefer("solo"), **team_state(runtime))
    if op == "chat":
        data = dispatch(command["action"], stream, runtime=runtime, mode=command["mode"],
                        for_session=command.get("for_session", False))
        data.update(mode=command["mode"], **team_state(runtime))
        return data
    session = runtime.coordinator(command.get("session"))
    project = runtime.project
    if session.permission_mode != configured_permission_mode():
        session.set_permission_mode(configured_permission_mode(), persist=False)
    if op in ("report", "reply_member", "resume_member"):
        connect_session(session, command)
    member = command.get("member")
    extra = {}
    if op == "member":
        extra["member_view"] = member_view(runtime, member)
    elif op == "reply_member":
        decision = command.get("decision")
        project.reply_member(member, command["request"], text=command.get("text"),
                             approved=None if decision is None else decision == "approve",
                             feedback=command.get("feedback"), for_session=command.get("for_session", False))
    elif op == "pause_member":
        project.pause_member(member, expected_revision=command.get("expected_revision"))
    elif op == "resume_member":
        project.resume_member(member, expected_revision=command.get("expected_revision"))
    elif op == "resolve_member":
        runtime.resolve_member(member, command["expected_revision"], command["call"], command["outcome"], command["text"])
    elif op == "decide":
        project.state.decide(command["key"], accept=command["accept"])
    elif op == "report":
        with closing(Progress(runtime.root, session.model)) as progress:
            session.on_event = progress
            emit("session", session=command["session"], can_steer=False, permission=session.permission_mode)
            with task_controls(stream, session, None):
                result = project.process_reports(session)
                if result and result.status == "cancelled":
                    extra["cancelled"] = True
    return {**view(session, retained=True), "mode": "coordinator", **team_state(runtime), **extra}


def serve_workspace(reader):
    """Multiplex one serialized application session and out-of-band controls."""
    global live_job
    from penhin_code.application import InteractiveWorkspace

    inbox = Queue()

    def receive():
        stream = None
        try:
            for line in reader:
                packet = json.loads(line)
                job = packet["job"]
                if type(job) is not int or not 0 <= job <= 0xffffffff:
                    break
                if set(packet) == {"job", "command"}:
                    with output_lock:
                        if live_job is not None:
                            break
                        stream = ControlStream()
                        stream.job = job
                    inbox.put((job, packet["command"], stream))
                elif stream and job == stream.job and set(packet) == {"job", "control"}:
                    stream.inbox.put(json.dumps(packet["control"]))
                else:
                    break
        except (ValueError, OSError, TypeError, KeyError):
            pass
        finally:
            if stream:
                stream.inbox.put("")
            inbox.put(None)

    Thread(target=receive, daemon=True).start()
    with closing(InteractiveWorkspace(Path.cwd())) as runtime:
        load_environment(runtime.root)
        confirmation = LocalConfirmation()
        while packet := inbox.get():
            job, command, stream = packet
            with output_lock:
                live_job = job
            try:
                result = dict(type="result", **safe_value(confirmation.dispatch(runtime, command, stream)))
            except (AuthenticationRequired, CredentialStoreUnavailable):
                result = dict(type="error", message="请在模型设置中重新登录。")
            except Exception as error:
                result = dict(type="error", message=redact_text(str(error)) or type(error).__name__)
            finally:
                stream.inbox.put("")
            with output_lock:
                emit(result.pop("type"), **result)
                live_job = None


def dispatch(command, stream, *, runtime=None, mode="solo", for_session=False):
    op = command["op"]
    # Older settings bridges serialized this optional field on every request.
    if "setting" in command and command["setting"] is None and op != "configure":
        command = {key: value for key, value in command.items() if key != "setting"}
    if "steering" in command and (op != "reply" or not isinstance(command["steering"], list)):
        raise ValueError("仅答复当前请求时可以带回待发送的补充。")
    if op == "usage_history":
        # Only the workspace identifier is needed. Never load its .env to read local totals.
        root = Path.cwd().resolve() if command.get("workspace") else None
        return {
            "rows": usage_history(root),
            "provider_names": {p: provider_display_name(p) for p in provider_auth_ids()},
        }
    if op == "release" and set(command) == {"op"}:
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
    if op == "resolve_issue":
        from penhin_code.editor import resolve_issue

        if (set(command) != {"op", "repository", "token"} or not isinstance(command["repository"], str)
                or not isinstance(command["token"], str) or len(command["token"]) > 11):
            raise ValueError("无效的议题请求。")
        return dict(text=resolve_issue(Workspace(root), command["repository"], command["token"]))
    if op == "spelling":
        from penhin_code.editor import check_spelling

        if (set(command) != {"op", "text"} or not isinstance(command["text"], str)
                or len(command["text"]) > 16384):
            raise ValueError("无效的检查范围。")
        return check_spelling(command["text"])
    if op == "hints":
        from penhin_code.editor import editor_hints

        if (set(command) != {"op", "before", "after", "commands"}
                or not isinstance(command["before"], str) or len(command["before"]) > 32768
                or not isinstance(command["after"], str) or len(command["after"]) > 1
                or not isinstance(command["commands"], list) or len(command["commands"]) > 128
                or any(not isinstance(key, str) or len(key) > 128 for key in command["commands"])):
            raise ValueError("无效的补全请求。")
        return dict(hints=editor_hints(Workspace(root), command["before"], command["after"],
                                       commands=command["commands"]))
    validate_workspace_request(command)
    if op == "generate_title" and not hasattr(Session, "generate_title"):
        raise ValueError("请更新 Penhin Code 以生成会话标题。")
    if op in _PROJECT_FIELDS:
        return project_settings(root, command)
    if op == "skills":
        from penhin_code.skills import load_skill

        with using_workspace(Workspace(root)):
            return {"skills": load_skill.list_skills()}
    if op == "modules":
        from penhin_code.modules import discover_enhancements, module_catalog

        return dict(modules=module_catalog(), capabilities=discover_enhancements())
    if not runtime or not runtime.project or not runtime.project.active_count:
        load_environment(root)
    if op == "list":
        return catalog(root)
    if command.get("queue"):
        if not hasattr(Steering, "disposition"):
            raise ValueError("请更新 Penhin Code 以使用任务队列。")
        if "expected_revision" in command and (command.get("images") or not Steering.accepts(command["text"])):
            raise ValueError("只能将普通文本排入队列。")
    retractable = (op == "run" and not command.get("images")
                   and "expected_revision" not in command and not command.get("text", "").startswith("/"))
    if op == "run" and command.get("text", "").startswith("/skill:"):
        from penhin_code.skills import load_skill

        if not hasattr(load_skill, "prompt"):
            raise ValueError("请更新 Penhin Code 以使用工作区技能。")
        with using_workspace(Workspace(root)):
            skill = load_skill.prompt(command["text"])
        if not skill.ok:
            raise ValueError(skill.error)
        command = dict(command, text=skill.message)
    identifier = command.get("session")
    updates = Steering() if hasattr(Steering, "published") else None
    for message in command.get("steering", ()):
        if updates is None:
            raise ValueError("请更新 Penhin Code 以继续处理任务补充。")
        submit_steering(updates, message)
    if runtime is not None:
        if op == "run" and not identifier:
            model_selection(command)
        session = runtime.select(mode, identifier)
        permission = configured_permission_mode()
        if session.permission_mode != permission:
            session.set_permission_mode(permission, persist=False)
        if op in ("run", "reply", "continue", "compact"):
            connect_session(session, command)
        with closing(Progress(root, session.model)) as progress:
            session.on_event = progress
            if op in ("run", "reply", "continue"):
                return task_response(session, command, session.conversation().directory, stream, updates,
                                     for_session=for_session, retractable=retractable)
            if op != "read":
                return session_action(session, command, progress, retained=True)
            return view(session, retained=True)
    with closing(ModelManager()) as manager:
        if op in ("run", "reply", "continue", "aside", "generate_title", "compact"):
            provider, model, level = model_selection(command)
            try:
                manager.switch_provider(provider, model, thinking_level=level)
            except model_settings.ProjectConnectionError:
                raise ValueError(
                    "项目自定义地址不能使用个人凭据。请在设置中保存可信地址，"
                    "或在项目 .env 中直接填写模型、HTTPS 或本机 HTTP 地址和专用密钥。"
                ) from None
        core, directory = open_conversation(root, identifier, op)
        model = manager.current() if manager.available() else None
        attach_model(model, directory, command)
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
            if op not in ("run", "reply", "continue"):
                return session_action(session, command, progress)
            return task_response(session, command, directory, stream, updates)


if __name__ == "__main__":
    try:
        # A dedicated reader may still be blocked on the pipe during interpreter shutdown.
        reader = open(0, encoding="utf-8", closefd=False)
        if sys.argv[2:] == ["--workspace-runtime"]:
            # A plugin's ordinary print must neither become a protocol frame
            # nor put the user's draft in the native host logs.
            with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink):
                serve_workspace(reader)
        else:
            emit("result", **safe_value(dispatch(json.loads(reader.readline()), reader)))
    except (AuthenticationRequired, CredentialStoreUnavailable):
        emit("error", message="无法使用所选模型的凭据。请前往「设置 → 模型」登录，或在终端用 /login 登录。")
    except Exception as error:
        emit("error", message=redact_text(str(error)) or type(error).__name__)
