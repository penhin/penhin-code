from penhin.result import Result
from penhin.tools.builtin.plans import read_plan


def run_task(task: str, agent_type: str = "general") -> Result:
    from penhin.orchestration.service import orchestration_service_from_env
    return orchestration_service_from_env().run_job(task, agent_type=agent_type)


def run_verify(
    goal: str,
    plan: str = "",
    plan_slug: str = "",
    changes: str = "",
    test_hint: str = "",
) -> Result:
    from penhin.orchestration.service import orchestration_service_from_env

    plan_content = plan.strip()
    linked_plan_slug = plan_slug.strip()
    if not plan_content and linked_plan_slug:
        plan_content = read_plan(linked_plan_slug) or ""

    sections = [
        "Verify the completed coding work against the request below.",
        f"Goal:\n{goal.strip()}",
    ]
    if plan_content:
        plan_header = f"Plan ({linked_plan_slug}):" if linked_plan_slug else "Plan:"
        sections.append(f"{plan_header}\n{plan_content}")
    elif linked_plan_slug:
        sections.append(f"Associated plan slug could not be loaded:\n{linked_plan_slug}")
    if changes:
        sections.append(f"Changes:\n{changes.strip()}")
    if test_hint:
        sections.append(f"Suggested checks:\n{test_hint.strip()}")

    sections.append(
        "Return a concise verdict with checks run, failures, residual risks, "
        "and recommended next actions. Do not modify files."
    )
    return orchestration_service_from_env().run_job("\n\n".join(sections), agent_type="verification")
