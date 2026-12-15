"""HTTP adapter for the framework-independent kernel."""

from fastapi import HTTPException, Request

from aegis.kernel.service import Kernel


def get_kernel(request: Request) -> Kernel:
    kernel = getattr(request.state, "kernel", None)
    if kernel is None:
        raise HTTPException(503, "A governance database is required")
    return kernel


async def authorize_agent(request, agent_id, action):
    kernel = getattr(request.state, "kernel", None)
    if kernel is not None:
        agent = await kernel.agent(agent_id, action)
        if action != "agent.read" and agent.kind == "subscription":
            raise HTTPException(409, "Manage this assistant from Subscriptions")
        return agent
    # Legacy in-memory adapters are available only without a configured database.
    principal = request.state.principal
    if action != "agent.read" and not principal.is_admin:
        raise HTTPException(403, "Admin role is required")
    return None
