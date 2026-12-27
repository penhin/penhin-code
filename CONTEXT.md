# Penhin Code domain language

## Coding and coordination

| Term | Meaning |
| --- | --- |
| Penhin | The reusable core for model and tool execution, request budgets, provider protocols, durable conversations and plugin lifecycles. |
| Coding Host | Penhin Code manages workspace tools, permissions, coding sessions, task coordination and execution reports for all entry points. |
| Entry Point | The desktop, terminal or JSON adapter that translates user input into Coding Host operations and presents the results. |
| Session | A durable conversation with checkpoints, completed results and pending requests. |
| Solo | A user works directly with one coding session. |
| Coordinator | The main conversation that delegates work, routes follow-ups and reports results to the user. |
| Worker | An agent carrying out an assignment in a child session. The session can outlive the worker. |
| Task Plan | A group of assignments with owners, dependencies, required edits and checks. |
| Handoff | Acceptance of a worker’s submission after the host verifies the declared conditions. Dependent tasks wait for all required handoffs. |
| Planning Dialogue | A conversation in which the user reviews a proposed plan before implementation. |
| Clarification | A request for information. The answer grants no tool permission. |
| Tool Invocation | A single call governed by the host’s current policy and recorded by Penhin. |
| Account Usage | A point-in-time balance or quota window reported by a provider. Code keeps local request totals separately. |
| Read Snapshot | Evidence of the file version inspected before an edit. |

## Extensions

| Term | Meaning |
| --- | --- |
| Enhancement | An optional workflow available to users, such as voice input. |
| Enhancement Module | An installable implementation of an enhancement. Activation is a separate step. |
| Plugin | Extension behavior with its own identity and a lifecycle managed by Penhin’s `PluginRuntime`. |
| Plugin Command | A user-triggered local operation contributed by a plugin. |
| Host Capability | Access to a host resource for one invocation, such as editing a draft or recording audio. |
| Host Admission | The host’s decision to accept an extension source or implementation. Each tool call still follows the current permission policy. |
| Draft | The user’s editable, unsent text in the ordinary input field. |
| Contract Fixture | A test implementation used to verify discovery, behavior and lifecycle. |
