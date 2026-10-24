# Penhin Code

Penhin Code is a local coding host built around the Penhin agent core.

## Language

**Penhin**:
The reusable agent core that owns execution, durable conversations, and plugin composition.
_Avoid_: Coding CLI

**Coding Host**:
The application that gives Penhin a coding identity, workspace capabilities, permission policy, and terminal interaction.
_Avoid_: Second agent core

**Plugin**:
A separately installed, explicitly activated Penhin capability with its own identity and lifecycle.
_Avoid_: Penhin Code extension, add-on

**PluginRuntime**:
The Penhin-owned lifetime boundary for the plugins active in a host.
_Avoid_: Plugin manager, plugin loader

**Session**:
A durable Penhin conversation, including pending requests and completed tool results.
_Avoid_: Job, task tracker

**Planning Dialogue**:
The coding host's conversation for clarifying requirements and obtaining approval of one complete plan.
_Avoid_: Tool permission, task tracker

**Clarification**:
A request for user information whose answer grants neither implementation approval nor tool permission.
_Avoid_: Approval

**Tool Invocation**:
One execution governed by the host's current policy and recorded by Penhin.
_Avoid_: Tool Effect, Tool Outcome

**Read Snapshot**:
File evidence used to detect changes between inspection and a proposed edit.
_Avoid_: File lock, backup
