# Penhin

Penhin is a local coding agent with durable sessions and an explicitly activated Plugin platform.

## Language

**Plugin**:
A separately installed extension that contributes governed capabilities to a Penhin run.
_Avoid_: Extension, add-on

**PluginRuntime**:
The runtime owner of Plugin discovery, activation, and cleanup for one Penhin run.
_Avoid_: Plugin manager, plugin loader

**Plugin Artifact**:
The resolved, reproducible contents of a Plugin source, identified by its digest.
_Avoid_: Package, bundle

**Plugin Contribution**:
A governed tool, command, skill, or hook supplied by a Plugin.
_Avoid_: Resource, extension point

**Plugin Activation**:
The explicit inclusion or immediate removal of a Plugin's Contributions for one Penhin run.
_Avoid_: Automatic routing, implicit loading

**Attachment**:
An opaque user-provided resource whose metadata and content are owned by the core for an input submission.
_Avoid_: File path, upload

**Attachment Session**:
The core-owned lifetime boundary that determines whether an Attachment remains available for an input submission.
_Avoid_: Permanent attachment storage

**Attachment Handle**:
The brokered capability an Input Enricher uses to read an Attachment's content and inspect its metadata without receiving a machine path.
_Avoid_: Attachment file path, raw Attachment object

**Input Event**:
A typed user input and its Attachment references submitted to PluginRuntime for enrichment.
_Avoid_: Raw prompt payload

**Input Enrichment Event**:
The text and event kind that an Input Enricher may observe, excluding core-owned Attachments.
_Avoid_: Attachment-bearing input event

**Input Enricher**:
A Plugin Contribution that may read brokered Attachment Handles and append source-labelled Context Supplements.
_Avoid_: Input mutator, prompt hook

**Context Supplement**:
Source-labelled, untrusted Plugin-produced context preserved separately from user input.
_Avoid_: System prompt content

**Input Submission**:
The immutable input text, ordered Context Supplements, and Plugin generations captured for one model-bound input.
_Avoid_: Mutable prompt

**Session**:
A durable conversation with its pending questions, tool approvals, and completed tool results.
_Avoid_: Job, task tracker

**Tool Invocation**:
One tool execution governed by the active Session's planning and permission rules.
_Avoid_: Tool Effect, Tool Outcome
