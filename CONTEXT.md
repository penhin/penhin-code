# Penhin Code

Penhin Code is a local coding host built around the Penhin agent core.

## Language

**Penhin**:
The reusable agent core that owns execution, durable conversations, and plugin composition.
_Avoid_: Coding CLI

**Coding Host**:
The application that gives Penhin a coding identity, workspace access, permission policy, and terminal interaction. It owns the public extension contracts and admission policy for its coding workflows.
_Avoid_: Second agent core

**Enhancement**:
An optional user-facing capability, such as voice input, that improves a complete workflow. The host determines its presentation; an enhancement is not necessarily one plugin or one package.
_Avoid_: Plugin package, host resource

**Enhancement Module**:
An independently installable implementation of an optional enhancement, with its own package dependencies. Choosing to install it does not activate its workflow; official maintenance does not imply default inclusion.
_Avoid_: Built-in feature, enabled capability

**Plugin**:
A bundle of extension behavior with its own identity and Penhin-managed lifetime. It may serve a particular application or domain; reuse depends on compatible public contracts and host admission.
_Avoid_: Enhancement, universally compatible extension

**Contract Fixture**:
A test implementation used to verify Penhin's extension contracts, including package discovery and lifecycle. It is not an enhancement offered to users.
_Avoid_: Delivered feature, product plugin

**Host Capability**:
A resource access contract provided by the host for one extension invocation, such as editing the current draft or recording audio. It supports an enhancement's implementation rather than naming the user-facing feature.
_Avoid_: Enhancement, installed plugin

**Host Admission**:
The host's decision about which extension sources and implementations it permits. Admission is separate from technical compatibility, user activation, and permission for a particular operation.
_Avoid_: Discovery, compatibility check, tool approval

**PluginRuntime**:
The Penhin-owned lifetime boundary for the plugins active in a host.
_Avoid_: Plugin manager, plugin loader

**Plugin Command**:
A user-triggered local operation contributed by a Plugin, with access to its declared host capabilities.
_Avoid_: Model tool, submitted prompt

**Draft**:
The user's ordinary editable text before submission, separate from credential, selection, and question inputs.
_Avoid_: Session message, tool result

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
