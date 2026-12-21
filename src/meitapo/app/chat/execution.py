"""ChatService: running the tools the model called: commands, hooks, MCP, writes."""

from __future__ import annotations

import asyncio
import builtins
import json
import os
import re
import shlex
import threading
import time
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any, TYPE_CHECKING

from meitapo import running
from meitapo.agent import facts, guard, guided, hooks as userhooks, mcp, permissions, sandbox, serving, staging, toolchains, web
from meitapo.agent.changes import Change, ChangeError, ChangeLog, ChangeView, view as _view
from meitapo.agent.tools import QUOTED, Command, Toolbox, applied_message, run_command
from meitapo.app.chat.models import (
    AccessView,
    Chat,
    CheckResult,
    CommandView,
    McpView,
    Message,
    ToolCall,
    WebView,
    _id,
)
from meitapo.app.chat.notes import (
    HOOK_END,
    HOOK_REFUSED,
    RULE_DENIED,
    STOPPED,
    STOP_WAIT,
    KEPT_OUT,
    NO_SERVICES,
    NOT_ENTERED,
    OTHER_NAME,
    READ_ONLY,
    STALE,
    UNRECORDED,
    WRITES,
    _not_allowed,
)
from meitapo.app.chat.support import _language_code, _listing

if TYPE_CHECKING:
    from meitapo.app.chat.service import ChatService


async def _run_tools(self: ChatService, chat: Chat, answer: Message) -> None:
    for call in list(answer.tool_calls):  # a copy: hooks add steps of the app's among them
        await self._run_one(chat, answer, call)


async def _run_one(self: ChatService, chat: Chat, answer: Message, call: ToolCall) -> None:
    """Run one tool call; if the user presses stop, record what was left undone."""
    self._doing(chat, call)
    try:
        await self._run_tool(chat, answer, call)
    except asyncio.CancelledError:
        if call.change and call.change.status == "pending":
            self.changes.reject(call.change.id)
            call.change = self._change_card(chat, self.changes.get(call.change.id))
        if call.access and call.access.status == "pending":
            call.access = call.access.model_copy(update={"status": "denied"})
        if call.command and call.command.status == "pending":
            call.command = call.command.model_copy(update={"status": "rejected"})
        if call.mcp and call.mcp.status in ("pending", "running"):
            call.mcp = call.mcp.model_copy(update={"status": "rejected"})
        self._cut_short(chat, answer, call)
        raise
    if call.name in WRITES and call.status == "done" and call.change is not None:
        await self._after_write(chat, answer, call)


async def _after_write(self: ChatService, chat: Chat, answer: Message, call: ToolCall) -> None:
    """The user's `after_write` hooks for the file written, shown after the write; a
        failure is told to the model in their result (the file stays written)."""
    try:
        path = Path(self.changes.get(call.change.id).path)  # type: ignore[union-attr]
    except ChangeError:
        return
    policy = self._policy_for(chat.id)
    shown = policy.show(path) if policy is not None else str(path)
    after = call
    for hook in userhooks.after_write(self._hooks(), path):
        after = (await self._run_hook(chat, answer, hook, userhooks.command_line(hook, path), after, shown))[0]


async def _run_hook(
    self: ChatService, chat: Chat, answer: Message, hook: userhooks.Hook, line: str | None, next_to: ToolCall | None,
    about: str = "", before: bool = False,
) -> tuple[ToolCall, bool, str]:
    """Run one hook as a step of the app's, beside `next_to` (after it, or `before`;
        None: after the last step). `line` None: the file's name cannot be passed safely.
        Returns its step, whether it failed, and what the model is told."""
    policy = self._policy_for(chat.id)
    folder = Path(hook.folder)
    shown = policy.show(folder) if policy is not None else hook.folder
    call = ToolCall(
        id=_id(), name=userhooks.TOOL, app=True, approved="always",
        arguments=json.dumps({"event": hook.event, "command": line or hook.command}, ensure_ascii=False),
        detail={"event": hook.event, "match": hook.match, "about": about},
        command=CommandView(command=line or hook.command, cwd=shown),
    )  # fmt: skip
    if next_to is None:
        answer.tool_calls.append(call)
    else:
        at = next(i for i, c in enumerate(answer.tool_calls) if c is next_to)
        answer.tool_calls.insert(at if before else at + 1, call)
    skipped = "unsafe_name" if line is None else "no_folder" if not folder.is_dir() else ""
    if skipped:  # nothing to fix in the work: the step says why it did not run (the UI, by code)
        why = {
            "unsafe_name": f"the name of {about} holds a character the shell would expand",
            "no_folder": f"its folder {shown} does not exist",
        }[skipped]
        said = f"The user's check `{line or hook.command}` did not run: {why}."
        call.detail = {**call.detail, "skipped": skipped}
        call.command = call.command.model_copy(update={"status": "done"})  # type: ignore[union-attr]
        self._finish(chat, answer, call, "error", said)
        return call, False, said
    assert line is not None
    # The user's check runs in the same sandbox as the commands: it runs what the model
    # wrote (a test suite, a linter plugin), though the user set the check (decision 93).
    found = await asyncio.to_thread(self._sandbox_result)
    confinement = sandbox.confine(found, policy, folder) if policy is not None else None
    call.command = call.command.model_copy(update=self._sandbox_state(found))  # type: ignore[union-attr]
    try:
        code, output = await self._execute(
            chat, answer, call, Command(command=line, cwd=folder, shown_cwd=shown, confinement=confinement),
            timeout=userhooks.TIMEOUT,
        )
    except asyncio.CancelledError:
        self._cut_short(chat, answer, call)
        raise
    said = userhooks.result(hook, line, code, output, about)
    bad = userhooks.failed(code)
    self._finish(chat, answer, call, "error" if bad else "done", said)
    return call, bad, said


def _sandbox_result(self: ChatService) -> sandbox.Probe:
    """Whether commands run in a sandbox here: probed at the first command, then kept
        (the probe starts bubblewrap once). Called off the event loop."""
    if self._sandbox_found is None:
        self._sandbox_found = self._probe_sandbox()
    return self._sandbox_found


def _change_card(self: ChatService, chat: Chat, change: Change) -> ChangeView:
    """What the card of a file change shows: the change, and why it is asked about when its
        folder would not ask (a file that runs code by itself, agent/guard.py)."""
    policy = self._policy_for(chat.id)
    asked = policy is not None and policy.asked_for_code(Path(change.path))
    return _view(change, (guard.RUNS_CODE,) if asked else ())


def _sandbox_state(found: sandbox.Probe) -> dict[str, Any]:
    """What a card says about the sandbox its command runs in (CommandView's fields)."""
    return {"sandbox": "on" if found.program else "off", "sandbox_code": "" if found.note is None else found.note.code}


# A server a command started, asked in the same command: what a 9B model did not write in seventeen steps.
_REQUEST_EXAMPLE = (
    ". For example: `{command} & sleep 5; curl -s -i http://127.0.0.1:{port}/; kill $!` starts it, waits, asks "
    "for a page and stops it, and the output holds the server's log and the page's answer"
)


def _plain(command: str) -> bool:
    """One command, with no pipe, no list and no background marker of its own (outside quotes): the example
    can follow it."""
    return not re.search(r"[&;|\n]", QUOTED.sub("", command))


FELL_CHARS = 2000  # of the output of the containers that fell, shared among them: a diagnosis reads the last 3000
HEALTH_CHECK = "`healthcheck:` in the compose file, or HEALTHCHECK in its Dockerfile"  # where a container has it from
RAN_CHARS = 200  # of the command that one ran


async def _containers_after(
    self: ChatService, chat: Chat, call: ToolCall, command: str, cwd: Path, project: Path, began: float
) -> tuple[str, bool]:
    """What a command of a container engine, which began at `began` and ended with 0, came to: the facts for its result,
        and whether the step failed by them."""
    assert self._containers is not None and call.command is not None
    asks, folder = running.asks(command), project if cwd.is_relative_to(project) else cwd
    came = await asyncio.to_thread(self._containers.after_start, folder, began - 1, asks=asks, cwd=cwd)
    requests = [m for m in chat.messages if m.role == "user"]
    repair = any(guided.wants_repair(m.content) for m in requests)
    if asks is not None and came.none and _lists_none(call.command.output):
        return NO_SERVICES.format(compose=asks.compose), call.app and repair
    broken, failed = [c for c, _ in (*came.fell, *came.silent, *came.unwell)], came.failed
    if asks is not None and not asks.up and call.app and not repair:
        # A check that lists them. One that fell before the chat began is not the work of this task.
        failed = failed and not all(0 < came.last.get(c.id, 0) < requests[0].created for c in broken)
    elif asks is not None and not asks.up and not call.app:
        # The list showed the model what it asked for, unless another command of the line started them.
        failed = failed and any(c.id in came.started for c in broken)
    return await asyncio.to_thread(_came_to, came, asks, _last_change(self.changes, chat), folder), failed


def _lists_none(output: str) -> bool:
    """A list of containers with none in it: its header at most, and what the engine says beside it."""
    lines = [line for line in output.splitlines() if line.strip() and "level=warning" not in line and not line.startswith(">>>>")]
    return not lines or (len(lines) == 1 and lines[0].startswith(("NAME ", "CONTAINER ID ")))


def _came_to(came: running.Started, asks: running.Asks | None, changed: tuple[str, float] | None, root: Path) -> str:
    """What a command's containers came to, as facts after its output: the ones it started and the services it asks
    about. A list of services that all work needs no word of ours. `changed`: the file the chat changed last, and when;
    `root`: the project, whose own files a container's output may name. The last line names each that does not work with
    the last thing it said: it is what a check compares to tell the same failure from the next one."""

    def names(some: Iterable[running.Container], between: str = ", ") -> str:
        return between.join(sorted(c.service or c.name for c in some))

    broken = (*came.fell, *came.silent, *came.unwell)
    listed = asks is not None and not asks.up and not came.started
    if not (broken or came.finished or (came.up and not listed)):
        return ""
    if asks is None:
        text = f"\n[Meitapo] The containers it started, {came.watched:.0f} s later. Running: {names(came.up) or 'none'}."
    else:
        when = f"{came.watched:.0f} s later" if came.watched >= 3 else "now"  # asking takes a second itself
        none = "" if listed or came.started else "It started no container. "
        text = f"\n[Meitapo] {none}The project's services {when}." + f" Running: {names(came.up)}." * bool(came.up)
    if came.finished:
        text += f" Ended with exit code 0: {names(came.finished)}."
    last: dict[str, list[str]] = {}
    ends = {container.id: facts.end_of(log, FELL_CHARS // len(broken), root) for container, log in broken}
    for container, log in broken:
        name, lines = container.service or container.name, [line.strip() for line in log.splitlines() if line.strip()]
        how, state, ago = _how(container), "Not running", ""
        if (container, log) in came.silent:
            ports = ", ".join(str(one.port) for one in container.listens)
            how, state = f"runs, but nothing in it answers on port {ports}", "Not answering"
        elif (container, log) in came.unwell:
            how, state = f"runs, but its health check fails ({HEALTH_CHECK})", "Unhealthy"
        elif not container.running and container.started and container.ended and container.id not in came.started:
            ago = f", {_ago(time.time() - container.ended)}"
        ran = ""
        if container.ran and state != "Unhealthy":  # it does run; what fails is another command
            file, line = facts.composed_command(root, container.service, container.ran)
            whose = f" (`command:` in {file}, line {line}; it is used in place of a CMD in a Dockerfile)" if file else ""
            verb = "It ran" if container.started else "Its command is"
            ran = f" {verb} `{shlex.join(container.ran)[:RAN_CHARS]}`{whose}."
        said = " It wrote nothing." if container.started else ""
        if lines:
            said = f" {'The check says' if state == 'Unhealthy' else 'The end of its output'}:\n{ends[container.id]}"
        elif container.error:
            said = f" The engine says: {container.error}"
        text += f"\n--- {name} {how}{ago}.{ran}{said}"
        last.setdefault(state, []).append(f"{name} ({(lines[-1] if lines else container.error or how)[:200]})")
    if settings := facts.settings("\n".join(ends.values()), root, contained=True):
        text += f"\n{settings.rstrip()}"
    stale = [c for c, _ in broken if changed and 0 < came.last.get(c.id, 0) < changed[1]]
    if stale and changed and asks is not None:
        again = f"{asks.compose} up -d --build --force-recreate {names(stale, ' ')}"
        text += STALE.format(names=names(stale), file=changed[0], command=again)
    shut = [c for c in (*came.up, *(c for c, _ in broken)) if c.kept_out]
    if shut:
        where = "; ".join(f"{', '.join(c.kept_out)} in {c.service or c.name}" for c in shut)
        text += KEPT_OUT.format(where=where, example=shut[0].kept_out[0])
    return text + ("\n" + ". ".join(f"{state}: {'; '.join(names)}" for state, names in last.items()) if last else "")


def _how(container: running.Container) -> str:
    """What became of a container that does not run."""
    if container.running:
        return "starts again and again"
    return f"ended with exit code {container.exit_code}" if container.started else "was never started"


def _not_entered(asked: running.Enters, container: running.Container) -> str:
    """What to add to the output of a command that did not get into a container: why, and the command that does."""
    service, engine = container.service, container.engine
    compose = asked.compose or f"{engine} compose"

    def line(start: str, name: str) -> str:
        return f"{start} {shlex.join([*asked.options, name])} {shlex.join(asked.words) or '<command>'}"

    if container.state == "running":
        known = f"and its service is {service}" if service else "and is no service of the compose file"
        command = line(f"{compose} exec", service) if service else line(f"{engine} exec", container.name)
        return OTHER_NAME.format(name=container.name, service=known, command=command)
    name = service or container.name
    if service and asked.name != service:
        name += f" ({container.name})"
    command = line(f"{compose} run --rm --no-deps", service) if service else line(f"{engine} run --rm", container.image)
    return NOT_ENTERED.format(name=name, how=_how(container), command=command)


def _ago(seconds: float) -> str:
    for unit, length in (("days", 86400), ("hours", 3600), ("min", 60)):
        if seconds >= 2 * length:
            return f"{seconds / length:.0f} {unit} ago"
    return f"{max(seconds, 0):.0f} s ago"


def _last_change(changes: ChangeLog, chat: Chat) -> tuple[str, float] | None:
    """The file this chat changed last, as its card names it, and when it was written."""
    applied = (
        call.change for message in reversed(chat.messages) for call in reversed(message.tool_calls)
        if call.change is not None and call.change.status == "applied"
    )  # fmt: skip
    change = next(applied, None)
    try:
        return (change.path, os.path.getmtime(changes.get(change.id).path)) if change else None
    except (ChangeError, OSError):
        return None


_READ_ONLY_FAILURE = re.compile(r"read-only file ?system|EROFS", re.IGNORECASE)


def _confined(call: ToolCall) -> bool:
    """The command ran in a sandbox (its card says so)."""
    return call.command is not None and call.command.sandbox == "on"


async def _execute(
    self: ChatService, chat: Chat, answer: Message, call: ToolCall, command: Command, timeout: float | None = None
) -> tuple[int | None, str]:
    """Run a command the user allowed (or set: a hook) on `call`'s card: its output shown
        live, stopped with the task. Returns its exit code (None: timed out) and output."""
    assert call.command is not None
    call.status = "running"
    call.command = call.command.model_copy(update={"status": "running"})
    self._publish_message(chat, answer)
    loop, started = asyncio.get_running_loop(), time.monotonic()

    def live(text: str) -> None:  # the runner's thread: the output so far
        loop.call_soon_threadsafe(self._live_output, chat, answer, call, text)

    stop = threading.Event()
    limit: dict[str, Any] = {"timeout": timeout} if timeout is not None else {}
    if not call.app:
        # A server the model starts is stopped with its command: once it has said where it listens and gone quiet
        # there is nothing to wait for. The app's own commands are not cut short.
        limit["settle"] = serving.announces_server
    job = asyncio.ensure_future(asyncio.to_thread(run_command, command, on_output=live, stop=stop, **limit))
    try:
        code, output = await asyncio.shield(job)
    except asyncio.CancelledError:  # the user pressed stop: the command is stopped too
        stop.set()
        update: dict = {"status": "stopped"}
        try:  # its last lines (the error the user stopped it for), once it is stopped
            update["output"] = (await asyncio.wait_for(job, STOP_WAIT))[1]
        except (TimeoutError, asyncio.CancelledError):
            pass  # the output shown so far stays
        update["seconds"] = round(time.monotonic() - started, 1)
        call.command = call.command.model_copy(update=update)
        raise
    status = "timeout" if code is None else "done"
    seconds = round(time.monotonic() - started, 1)
    call.command = call.command.model_copy(update={"status": status, "exit_code": code, "output": output, "seconds": seconds})
    return code, output


async def _built(
    self: ChatService, chat: Chat, result: CheckResult, changed: builtins.list[Path], touched: dict[Path, str | None]
) -> str:
    """After an app-led build that passed its check: its files count as the task's
        changes (to check and review), then the user's end hooks run.
        What still fails, or "": no model read the build's write hooks, so those that still
        fail (each command's last run: the file as it is now) are said too."""
    latest: dict[str, ToolCall] = {}
    for message in self._current(chat):
        for call in message.tool_calls:
            if call.name == userhooks.TOOL and call.detail.get("event") == "after_write":
                latest[call.arguments] = call
    self._app_changes(chat, changed, touched)
    failures = [
        c.output for c in latest.values()
        if c.status == "error" and c.command is not None and c.command.exit_code is not None
    ]  # fmt: skip
    if touched:
        failures.append(await self._end_hooks(chat, result.answer, touched))
    return "\n\n".join(f for f in failures if f)


def _hooks_failed(self: ChatService, chat: Chat, answer: Message, failure: str, round_: int) -> str:
    """The user's end hooks failed: the task goes back to the model with what they said,
        at most MAX_END_ROUNDS times; then it must report (returns the stuck reason)."""
    if round_ <= userhooks.MAX_END_ROUNDS:
        self._add_note(chat, answer, Message(
            role="note", kind="hook", content=HOOK_END.format(failure=failure), detail={"round": str(round_)},
        ))  # fmt: skip
        return ""
    self._stuck(chat, "hook_failed", after=answer, failure=failure)
    return "hook_failed"


async def _end_hooks(self: ChatService, chat: Chat, answer: Message, touched: Iterable[Path]) -> str:
    """The user's `task_end` hooks for the folders the task changed; what failed, or ""."""
    failures = []
    for hook in userhooks.at_end(self._hooks(), touched):
        _, bad, said = await self._run_hook(chat, answer, hook, userhooks.command_line(hook), None)
        if bad:
            failures.append(said)
    return "\n\n".join(failures)


async def _mcp_tools(self: ChatService) -> dict[str, mcp.McpTool]:
    """The MCP tools a task starts with: of the servers that are ready (waiting a little
        for those starting), by the name the model calls; the first of two that would
        have the same name."""
    if self._mcp_hub is None or self._policy is None:
        return {}
    tools = await asyncio.to_thread(self._mcp_hub.tools)
    found: dict[str, mcp.McpTool] = {}
    for tool in tools:
        found.setdefault(tool.function, tool)
    return found


async def _run_mcp(self: ChatService, chat: Chat, answer: Message, call: ToolCall, tool: mcp.McpTool) -> None:
    """A call to an MCP server's tool: approved by the user (or allowed "always" for
        this tool), run, its result marked as information from a program."""
    assert self._mcp_hub is not None
    try:
        arguments = json.loads(call.arguments or "{}")
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        return self._finish(chat, answer, call, "error", "Error: the arguments must be a JSON object.")
    allowed = self._mcp_hub.allowed(tool)
    call.mcp = McpView(server=tool.server, tool=tool.name, allowed=allowed)
    if not allowed:
        decision = await self._ask(chat, answer, call)
        if decision == "reject":
            call.mcp = call.mcp.model_copy(update={"status": "rejected"})
            return self._finish(chat, answer, call, "rejected", _not_allowed("this call"))
        if decision == "rule":
            self._keep_mcp_tool(tool.server, tool.name)
            call.mcp = call.mcp.model_copy(update={"allowed": True})
    call.status = "running"
    call.mcp = call.mcp.model_copy(update={"status": "running"})
    self._publish_message(chat, answer)
    cancel = threading.Event()
    try:
        result = await asyncio.to_thread(self._mcp_hub.call, tool, arguments, cancel)
    except asyncio.CancelledError:
        cancel.set()  # the server is told the request is cancelled
        raise
    call.mcp = call.mcp.model_copy(update={"status": "error" if result.failed else "done"})
    return self._finish(chat, answer, call, "error" if result.failed else "done", result.text)


def _cut_short(self: ChatService, chat: Chat, answer: Message, call: ToolCall) -> None:
    """A call the task's stop cut short: the model and its card say who stopped it."""
    by = self._stopped_by.get(chat.id, "user")
    if by != "user":
        call.detail = {**call.detail, "stopped_by": by}
    self._finish(chat, answer, call, "rejected", STOPPED[by])


async def _run_tool(self: ChatService, chat: Chat, answer: Message, call: ToolCall) -> None:
    tool = self._mcp.get(chat.id, {}).get(call.name)
    if tool is not None:
        return await self._run_mcp(chat, answer, call, tool)
    if call.name.startswith(mcp.PREFIX):
        names = ", ".join(self._mcp.get(chat.id, {})) or "none"
        return self._finish(
            chat, answer, call, "error",
            f"Error: there is no tool {call.name} in this task. The MCP tools it has: {names}.",
        )  # fmt: skip
    while True:
        policy = self._policy_for(chat.id)
        assert policy is not None
        toolbox = Toolbox(policy, self.changes, chat.id)
        result = await asyncio.to_thread(toolbox.run, call.name, call.arguments)
        if result.access is None:
            break
        folder = result.access.folder
        call.access = AccessView(folder=policy.show(folder), allow_always=result.access.allow_always)
        decision = await self._ask(chat, answer, call)
        if decision == "reject":
            call.access = call.access.model_copy(update={"status": "denied"})
            return self._finish(chat, answer, call, "rejected", _not_allowed(f"access to {call.access.folder}"))
        self._granted.setdefault(chat.id, set()).add(folder)  # "always" covers this chat too
        if decision == "always" and result.access.allow_always:
            self._trust(folder)
            call.access = call.access.model_copy(update={"status": "always"})
        else:
            call.access = call.access.model_copy(update={"status": "once"})
        call.status = "running"
        self._publish_message(chat, answer)

    if result.change is not None:
        call.change = self._change_card(chat, result.change)
        if result.applied:
            call.approved = "folder"
            return self._finish(chat, answer, call, "done", result.output)
        if await self._ask(chat, answer, call) == "reject":
            self.changes.reject(result.change.id)
            call.change = self._change_card(chat, self.changes.get(result.change.id))
            return self._finish(chat, answer, call, "rejected", result.note + _not_allowed("this change"))
        try:
            applied = await asyncio.to_thread(self.changes.apply, result.change.id)
            call.change = self._change_card(chat, applied)
            said = result.note + applied_message(applied, self._policy_for(chat.id))
            return self._finish(chat, answer, call, "done", said)
        except ChangeError as exc:
            try:
                call.change = self._change_card(chat, self.changes.get(result.change.id))
            except ChangeError:
                pass  # the record is gone: the call keeps the change as it was shown
            return self._finish(chat, answer, call, "error", f"Error: {exc}")

    if result.command is not None:
        command = result.command
        original_command = command.command
        project_root = policy.base or policy.start or command.cwd
        chain = toolchains.detect(_listing(project_root))
        if chain is not None:
            command = replace(
                command,
                command=toolchains.local_command(command.command, project_root, chain, cwd=command.cwd),
            )
        # The sandbox the approved command runs in (agent/sandbox.py); shown on its card from
        # the first state, so the user sees what will run before deciding.
        found = await asyncio.to_thread(self._sandbox_result)
        command = replace(command, confinement=sandbox.confine(found, policy, command.cwd))
        call.command = CommandView(command=command.command, cwd=command.shown_cwd, **self._sandbox_state(found))
        rules = tuple(self._command_rules())
        verdict = await asyncio.to_thread(  # its patterns are expanded on disk
            permissions.judge, command.command, command.cwd, rules,
            home=policy.home, reachable=policy.reachable, encloses=policy.encloses,
        )  # fmt: skip
        if verdict.decision == "deny":
            call.command = call.command.model_copy(update={"status": "rejected", "rules": list(verdict.rules)})
            return self._finish(chat, answer, call, "rejected", RULE_DENIED.format(rule=verdict.rules[0]))
        # What `git add` would put in a repository that must not hold it (agent/staging.py): not run, the
        # model is told which files and what names them. Never for the app's own commands.
        if not call.app:
            held = await asyncio.to_thread(staging.keep_out, original_command, command.cwd)
            if held:
                call.command = call.command.model_copy(update={"status": "rejected"})
                return self._finish(chat, answer, call, "rejected", held)
        # The guard: a risk in the words asks the user each time, whatever the rules allow, and
        # no rule is offered for it (a rule would not be kept for it: it would never run unasked).
        risks = guard.assess(command.command)
        if risks:
            verdict = permissions.Verdict("ask")
            call.command = call.command.model_copy(update={"risks": list(risks)})
        # The user's checks for the model's command, before it is asked about or run: a
        # failure refuses it (what the check said is what to fix). The app's own checks
        # are not gated: they only look at the work.
        hooked = () if call.app else self._hooks()
        for hook in userhooks.before_command(hooked, original_command, command.cwd, policy.home):
            _, bad, said = await self._run_hook(
                chat, answer, hook, userhooks.command_line(hook), call, about=original_command, before=True
            )
            if bad:
                call.command = call.command.model_copy(update={"status": "rejected"})
                return self._finish(chat, answer, call, "rejected", HOOK_REFUSED.format(said=said))
        if verdict.decision == "allow":
            call.command = call.command.model_copy(update={"rules": list(verdict.rules)})
        else:
            scopes = [self._rule_scope(chat, place, policy) for place in verdict.places]
            offers = [
                permissions.CommandRule(pattern=pattern, folder=str(scope) if scope else "")
                for pattern, scope in zip(verdict.suggest, scopes, strict=True)
                if permissions.pattern_error(pattern) is None
            ]
            call.command = call.command.model_copy(
                update={
                    "suggest": [rule.pattern for rule in offers],
                    "scopes": [policy.show(Path(rule.folder)) if rule.folder else "" for rule in offers],
                }
            )
            decision = await self._ask(chat, answer, call)
            if decision == "reject":
                call.command = call.command.model_copy(update={"status": "rejected", "suggest": [], "scopes": []})
                return self._finish(chat, answer, call, "rejected", _not_allowed("this command"))
            if decision == "rule" and offers:
                self._keep_rules(offers)
                call.command = call.command.model_copy(update={"rules": [rule.pattern for rule in offers]})
            call.command = call.command.model_copy(update={"suggest": [], "scopes": []})
        began = time.time()
        code, output = await self._execute(chat, answer, call, command)
        said, broken = "", False
        if code == 0 and self._containers is not None and permissions.runs(original_command, running.PROGRAMS):
            said, broken = await self._containers_after(chat, call, original_command, command.cwd, project_root, began)
        if code is not None and self._containers is not None and (line := running.enters(original_command)):
            folder = project_root if command.cwd.is_relative_to(project_root) else command.cwd
            shut = await asyncio.to_thread(self._containers.shut_out, folder, command.cwd, began, line, output)
            said += _not_entered(*shut) if shut else ""
        if said:
            output += said
            call.command = call.command.model_copy(update={"output": output})
        summary = "timed out and was stopped" if code is None else f"exit code {code}"
        if code is None and serving.names_address(output):
            summary = "was stopped" if serving.announces_server(output) else summary
            port = serving.announced_port(output)
            summary += (
                ". The server it started is not running any more: run_command ends all it started, so a request to it "
                "has to be made by the same command (start it in the background, wait, then request it)"
                + _REQUEST_EXAMPLE.format(command=command.command, port=port) * bool(port and _plain(command.command))
            )
        environment = (
            f"Meitapo ran this in the project's {chain.bin.removesuffix('/bin')} environment.\n"
            if chain is not None and command.command != original_command else ""
        )
        refused_write = READ_ONLY if code != 0 and _confined(call) and _READ_ONLY_FAILURE.search(output) else ""
        lacking = toolchains.unrecorded(chain, project_root, original_command) if chain is not None and code == 0 else []
        recorded = UNRECORDED.format(packages=", ".join(lacking), manifest=chain.manifest) if lacking and chain else ""
        return self._finish(
            chat, answer, call, "done" if code == 0 and not broken else "error",
            environment + f"[{summary}]\n{output}" + refused_write + recorded,
        )

    if result.web is not None:
        request = result.web
        call.web = WebView(kind=request.kind, target=request.target)
        if await self._ask(chat, answer, call) == "reject":
            call.web = call.web.model_copy(update={"status": "rejected"})
            what = "search" if request.kind == "search" else "page"
            return self._finish(chat, answer, call, "rejected", _not_allowed(f"this {what}"))
        call.status = "running"
        call.web = call.web.model_copy(update={"status": "running"})
        self._publish_message(chat, answer)
        try:
            with self._web_client() as client:
                output = await asyncio.to_thread(
                    web.run, client, request, key=self._search_key(), language=_language_code(self._language)
                )
        except web.WebError as exc:
            call.web = call.web.model_copy(update={"status": "error"})
            return self._finish(chat, answer, call, "error", f"Error: {exc}")
        call.web = call.web.model_copy(update={"status": "done"})
        return self._finish(chat, answer, call, "done", output)

    call.counts = result.counts
    self._finish(chat, answer, call, "error" if result.failed else "done", result.output)


def _live_output(self: ChatService, chat: Chat, answer: Message, call: ToolCall, text: str) -> None:
    """Show what a running command printed so far (not saved: the end result is). An
        update that comes after the end is dropped: it would replace the whole output."""
    if call.command is None or call.command.status != "running":
        return
    call.command = call.command.model_copy(update={"output": text})
    self._publish_message(chat, answer)
