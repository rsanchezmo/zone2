"""The z2 agent: coaching instructions, the tools over z2's data, and the guides it
loads when a question needs them."""

import asyncio
import dataclasses
import logging
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from pydantic_ai import (
    Agent, AgentRunResult, DeferredToolRequests, DeferredToolResults, FunctionToolset, ModelMessage, ModelRequest,
    ModelResponse, RunContext, TextPart, ToolDenied, ToolReturnPart, UserPromptPart, capture_run_messages,
)
from pydantic_ai.agent import EventStreamHandler
from pydantic_ai.capabilities import Capability
from pydantic_ai.direct import model_request
from pydantic_ai.models import Model, ModelRequestParameters, infer_model
from pydantic_ai.settings import ModelSettings
from pydantic_ai.workspaces import LocalWorkspaceBackend
from pydantic_ai_harness import Skills

from backend.agent import conversations, notes, usage
from backend.agent.coverage import coverage_tools
from backend.agent.tools import (
    AgentDeps, app_tools, gear_tools, history_tools, memory_tools, read_tools, workout_tools, write_tools,
)
from backend.config import settings
from backend.services import plans

logger = logging.getLogger(__name__)

HERE = Path(__file__).parent
INSTRUCTIONS = (HERE / "instructions.md").read_text()

Output = str | DeferredToolRequests
_turn_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def turn_lock(conversation_id: str) -> asyncio.Lock:
    """Held while a turn of the conversation runs; turns take it one after another."""
    return _turn_locks[conversation_id]
LOCAL_PROVIDERS = ("ollama",)
# A reply someone waits for thinks briefly: Luna's default (medium) effort made a turn up to three
# times slower, most of it reasoning, for answers no better on the questions tried
QUICK = ModelSettings(thinking="low")


def _now_and_page(ctx: RunContext[AgentDeps]) -> str:
    today = ctx.deps.z2.clock.today()
    lines = [f"Today is {today:%A} {today.isoformat()}."]
    if ctx.deps.first_name:
        lines.append(f"The athlete's first name is {ctx.deps.first_name}: use it, or the name your notes say "
                     "they prefer, now and then, not in every message.")
    if ctx.deps.page:
        lines.append(f"The user is looking at: {ctx.deps.page}.")
    if ctx.deps.earlier:
        lines.append(ctx.deps.earlier)
    return "\n\n".join(lines)


async def _athlete_notes(ctx: RunContext[AgentDeps]) -> str | None:
    kept = await notes.athlete_notes(ctx.deps.db)
    if not kept:
        return None
    lines = "\n".join(f"- [{n['id']}] ({n['topic'] or 'note'}) {n['note']}" for n in kept)
    return f"Your notes on the athlete (ids for `forget`):\n{lines}"


async def _active_plans(ctx: RunContext[AgentDeps]) -> str | None:
    """A line per active plan, so the model knows to read its agreements in plan_detail."""
    active = await plans.list_plans(ctx.deps.db, include_done=False)
    if not active:
        return None
    lines = "\n".join(f"- plan {p['id']}: {p['name']}, {p['start_date']} to {p['end_date']}"
                      + (f", goal {p['goal']}" if p.get("goal") else "") for p in active)
    return f"Active plans; plan_detail has each one's agreements, checkpoints and log:\n{lines}"


def _strava_connection(ctx: RunContext[AgentDeps]) -> str | None:
    """Only while Strava is disconnected: what z2 holds is all there is, and how to connect it."""
    z2 = ctx.deps.z2
    if z2.strava_endpoint.connected:
        return None
    count = z2.strava_activities_cache.count_cached_activities()
    held = f"the {count} activities synced before are all there is" if count else "z2 has no activities yet"
    return ("Strava isn't connected to z2: no new activities arrive and sync_now can't fetch any, and "
            f"{held}. When a question depends on their activities, say so and tell them to connect it with "
            "Connect Strava, on the banner at the top of every page.")


def _garmin_connection(ctx: RunContext[AgentDeps]) -> str | None:
    """Only while Garmin isn't connected: what that leaves out, and where to connect it."""
    if ctx.deps.z2.garmin_client.configured:
        return None
    return ("Garmin Connect isn't connected: no new sleep, HRV, readiness, body battery or stress arrive, and "
            "nothing goes to the watch. When they ask about those, say so and that they connect Garmin on the "
            "Profile page.")


async def _first_name(z2) -> str | None:
    """From the cached Strava profile; a turn goes on without it when Strava can't answer."""
    try:
        profile = await asyncio.to_thread(z2.strava_user_cache.get_athlete_profile)
    except Exception:
        return None
    return (profile or {}).get("firstname") or None


ON_DEMAND: dict[str, tuple[FunctionToolset[AgentDeps], str]] = {
    "gear": (gear_tools, "Shoes and bikes: km on each, when they were used, retiring a pair, which to race in."),
    "history": (history_tools, "Years and streaks: a year's totals against another year, all-time totals per "
                               "sport, the longest and current streaks."),
    "workouts": (workout_tools, "The workout library: save a new workout, change or delete a saved one (each "
                                "needs the athlete's approval)."),
    "coverage": (coverage_tools, "Street coverage and routes: km run per city, district or H3 hex; saved loops and "
                                 "Garmin courses; plan a loop over new streets, save it or send it to the watch; "
                                 "add a city."),
}
"""Capabilities whose tools the model loads when a question needs them."""


def build_agent(model: str | Model | None = None) -> Agent[AgentDeps, Output]:
    return Agent(
        model or settings.agent_model,
        deps_type=AgentDeps,
        output_type=[str, DeferredToolRequests],
        instructions=[INSTRUCTIONS, _athlete_notes, _active_plans, _now_and_page, _strava_connection,
                      _garmin_connection],
        toolsets=[read_tools, memory_tools, app_tools, write_tools],
        capabilities=[
            # Its own workspace, so the guides are readable without giving the run any file access
            Skills("guides", workspace=LocalWorkspaceBackend(HERE)),
            # Asked about now and then, so their tools cost nothing until a turn loads them
            *(Capability(id=id, toolsets=[toolset], description=description, defer_loading=True)
              for id, (toolset, description) in ON_DEMAND.items()),
        ],
        defer_model_check=True,
    )


# What a write waiting for a yes answers the model asked for the words its turn left out
AWAITING_YES = "Not run yet: the athlete sees it as a card beside your message, and it runs on their yes."
WRITE_YOUR_MESSAGE = ("Your writes wait for the athlete's yes. Write your message for this turn now, as your "
                      "instructions say: they read it beside the cards.")


def _said(messages: list[ModelMessage]) -> bool:
    return any(isinstance(m, ModelResponse) and isinstance(p, TextPart) and p.content.strip()
               for m in messages for p in m.parts)


async def _words_for_writes(result: AgentRunResult[Output], model: str | Model,
                            model_settings: ModelSettings | None) -> None:
    """Give a turn that stopped for a yes without a word its words. The model writes its message
    once its tools have answered, and a write waiting for a yes hasn't, so one more request
    without tools answers the writes with AWAITING_YES; its text joins the response that asked for
    them, as if written with them, and is stored with the turn."""
    assert isinstance(result.output, DeferredToolRequests)
    messages = result.all_messages()
    asking = next(m for m in reversed(messages) if isinstance(m, ModelResponse))
    instructions = next((m.instructions for m in reversed(messages)
                         if isinstance(m, ModelRequest) and m.instructions is not None), None)
    waiting = [ToolReturnPart(c.tool_name, AWAITING_YES, tool_call_id=c.tool_call_id) for c in result.output.approvals]
    # The writes' answers join those of the reads the same response asked for, if they came back
    answered = messages[-1].parts if isinstance(messages[-1], ModelRequest) else []
    history = messages[:-1] if answered else messages
    ask = ModelRequest(parts=[*answered, *waiting, UserPromptPart(WRITE_YOUR_MESSAGE)], instructions=instructions)
    target = model if isinstance(model, Model) else infer_model(model)
    params = ModelRequestParameters(allow_text_output=True)
    response = await model_request(target, target.prepare_messages([*history, ask], params),
                                   model_settings=model_settings, model_request_parameters=params)
    result.usage.incr(response.usage)
    result.usage.requests += 1
    if words := "".join(p.content for p in response.parts if isinstance(p, TextPart)).strip():
        asking.parts = [TextPart(words), *asking.parts]


async def run_turn(
    agent: Agent[AgentDeps, Output],
    deps: AgentDeps,
    conversation_id: str,
    *,
    prompt: str | None = None,
    approvals: DeferredToolResults | None = None,
    model: str | Model | None = None,
    surface: str,
    record: bool = True,
    on_events: EventStreamHandler[AgentDeps] | None = None,
    model_settings: ModelSettings | None = QUICK,
) -> AgentRunResult[Output]:
    """One turn of a stored conversation: a new message, or the answers to the writes it
    asked approval for. The model sees the current session only (see conversations.SESSION_GAP);
    the whole conversation stays stored. Records what the turn cost. `on_events`
    sees the run as it happens: tool calls, their results, and the reply as it is written.
    `model_settings` None leaves the model's own reasoning effort, for a turn nobody waits for."""
    # Turns of one conversation run one after another: each continues from what the last one stored
    async with turn_lock(conversation_id):
        turn = await conversations.begin(deps.db, conversation_id, prompt=prompt is not None,
                                         approvals=approvals is not None)
        # A new message while writes wait for a yes is a no to them, in the same session
        if turn.waiting:
            approvals = DeferredToolResults(approvals={
                c.tool_call_id: ToolDenied("Not answered: the conversation moved on.") for c in turn.waiting
            })
        if turn.earlier is not None:
            deps = dataclasses.replace(deps, earlier=turn.earlier)
        if deps.first_name is None and deps.z2 is not None:
            deps = dataclasses.replace(deps, first_name=await _first_name(deps.z2))
        with capture_run_messages() as messages:
            try:
                result = await agent.run(
                    prompt, message_history=turn.history, deferred_tool_results=approvals, deps=deps, model=model,
                    model_settings=model_settings, event_stream_handler=on_events,
                )
            except Exception:
                # Keep what ran before the failure (an approved write and its result), so it
                # never shows as pending again and a second yes can't repeat it
                if messages:
                    await conversations.save(deps.db, turn, messages)
                raise
        if isinstance(result.output, DeferredToolRequests) and not _said(result.new_messages()):
            try:
                await _words_for_writes(result, model or agent.model, model_settings)
            except Exception:
                logger.exception("The words for a turn waiting for a yes failed")
        await conversations.save(deps.db, turn, result.all_messages())
    if record:
        spent = result.usage
        # A local model costs nothing; genai-prices just has no price for it
        if spent.cost is None and result.response.provider_name in LOCAL_PROVIDERS:
            spent = dataclasses.replace(spent, cost=Decimal(0))
        await usage.record(
            deps.db, conversation_id=conversation_id, surface=surface,
            model=result.response.model_name or str(model or settings.agent_model), usage=spent,
        )
    return result
