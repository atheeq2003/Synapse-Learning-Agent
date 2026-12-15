"""The supervisor: one `small` model call that picks a run's route from the request text.

The request is quoted data in the one message. The call has no tools and no tool list, so the
answer can only be read as a route: `agents/core/route.py` checks it against the route table. The
answer cannot set a state, a limit or a tool list.

A refused answer is no route: the run ends unroutable. A call that cannot be made (an open breaker,
a spent budget, a provider error) is a stop: the decision carries it and the run ends with it. A
provider error is reported to the error tracker. A call that was answered is recorded on the run by
the job, as a step, with its cost, and the job logs the route with the run's id.
"""

from typing import Final
from uuid import UUID

from opentelemetry import trace

from synapse.agents.core import route as route_core
from synapse.agents.core.route import RouteDecision
from synapse.agents.core.stops import StopReason
from synapse.agents.job import Router
from synapse.agents.runner import quoted
from synapse.budget.service import BreakerOpenError, BudgetExceededError
from synapse.platform.llm.errors import LlmError, LlmProviderError
from synapse.platform.llm.gateway import LlmGateway, Message
from synapse.platform.telemetry.errors import report_exception

tracer = trace.get_tracer("synapse.agents")

PROMPT_ID: Final = "agent_supervisor@v1"
ROLE: Final = "small"
# The provider's reason for an answer it would not give. The model refused the request.
REFUSED: Final = "refused"


async def decide(gateway: LlmGateway, *, user_id: UUID, request: str) -> RouteDecision:
    """The route for one request. One model call, no tools; charged to the learner."""
    with tracer.start_as_current_span("agents.supervisor"):
        try:
            result = await gateway.generate(
                PROMPT_ID,
                None,
                messages=(Message("user", quoted("request", request)),),
                role=ROLE,
                user_id=user_id,
            )
        except BreakerOpenError:
            return RouteDecision(stop=StopReason.BREAKER_OPEN)
        except BudgetExceededError:
            return RouteDecision(stop=StopReason.BUDGET)
        except LlmError as error:
            if isinstance(error, LlmProviderError) and error.detail == REFUSED:
                return RouteDecision()  # no route: the run is unroutable
            report_exception(error)
            return RouteDecision(stop=StopReason.ERROR)
    return RouteDecision(
        route=route_core.parse_answer(result.text),
        answered=True,
        cost_musd=result.cost_micro_usd,
        input_tokens=result.usage.input_tokens,
        output_tokens=result.usage.output_tokens,
    )


def route_with(gateway: LlmGateway) -> Router:
    """The router a run job calls: the supervisor on this gateway, for the run's learner."""

    async def route(request: str, user_id: UUID) -> RouteDecision:
        return await decide(gateway, user_id=user_id, request=request)

    return route
