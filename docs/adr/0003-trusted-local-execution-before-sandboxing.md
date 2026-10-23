# Prioritize trusted local execution and defer Sandbox delivery

Accepted 2026-10-22. Penhin's current delivery target is a useful local coding
Agent with user-selected, trusted Plugins. Building and validating a production
Sandbox across Linux, WSL2, and Windows is deferred so ordinary coding, process
interaction, recovery, and optional media features can progress independently.
This replaces the mandatory production Plugin isolation prerequisite in the
earlier #32/#43 plans; it does not declare any Sandbox work complete.

Commands and Plugin code run with the host user's available OS access. Plugin
installation, Artifact verification, authorization, and explicit activation
remain in place, including the separately authorized official-media fallback.
Signatures establish origin/integrity, not harmlessness. The broker enforces
and audits requests that go through it; it cannot prevent trusted local Plugin
code from directly accessing host files, credentials, or networks. A subprocess,
virtual environment, worktree, or permission review is not OS isolation.

Retain tool permission checks, core workspace checks, credential handling,
redaction, output bounds, timeouts, and owned-process cancellation. Describe
their actual scope without claiming confinement of arbitrary child code,
aggregate resource quotas, destination-only credential access, or guaranteed
cleanup after the core is killed. Supporting local execution does not authorize
an action that the selected permission policy would otherwise reject.

## Delivery dependencies

Keep #35, #39, #40, #47, #48, #49, #60, #61, and #62 open with the `deferred`
label and remove `ready-for-agent`. Their existing isolation contracts remain
future design references and do not gate the current local release. Revisit
them when untrusted Plugin execution, untrusted repositories, or unattended
use creates a concrete isolation requirement; validate an appropriate external
or built-in boundary before claiming support. A restart of that work must
review the design rather than assume today's experimental backend is final.

| Active issue | Dependency change | Retained delivery contract |
| --- | --- | --- |
| #41 media understanding | Remove #35; retain #34 and #38 | Verified, authorized trusted local Plugin; brokered Attachment Handles; untrusted output and submission failure handling |
| #42 press-to-talk ASR | Remove #35; retain #34 | Explicit capture, trusted local transcription, editable final text, cancellation and normal lifecycle cleanup |
| #52 persistent Bash Process Sessions | Remove #47 | Local start/poll/write/terminate under existing Tool Invocation and permissions; bounded output and owned-process lifecycle |
| #57 terminal resilience | Remove #47; retain #44 | Permissions, runtime identity, robust tool cards and selection navigation; no required Sandbox toggle or isolation claim |
| #59 paired evaluation | Remove #48/#49; retain #46/#51/#52/#53/#56/#57/#58 | Local coding, permission review, credential redaction, recovery, process interaction, and verified outcomes |

Ordinary Git/network operations use host connectivity and existing permission
checks. #48's OS-enforced destination allowlist and #49's secret-withholding
broker guarantee remain deferred, not silently replaced by command parsing or
environment filtering. Existing credential hygiene continues independently.

The remaining active dependency chains (#34 → #38 → #41, #34 → #42, and the
#33/#36/#54/#55/#56/#58 orchestration/recovery work) retain their own acceptance
requirements. Removing a Sandbox blocker does not mark those issues complete.

The code in `penhin/sandbox`, `tools/linux_sandbox`, and
`acceptance/linux_sandbox` remains an opt-in experiment. Its systemd 257+
prerequisite applies to that experiment only. Existing local tool and Plugin
execution must not acquire a dependency on it. The current release does not
require Linux or WSL2 isolation acceptance; those checks remain mandatory for
any future claim that the experimental isolation profile is supported.
