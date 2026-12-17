"""ChatService: the guided check, the debug loop and the trial run of a project."""

from __future__ import annotations

import asyncio
import json
import re
import shlex
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from meitapo import running
from meitapo.agent import facts, guided, launch, permissions, sandbox, supervisor, toolchains, trial
from meitapo.agent.workspace import PathError, Policy
from meitapo.app import project_files
from meitapo.app.chat.calls import _known_facts, _tail
from meitapo.app.chat.models import Chat, CheckResult, CommandView, Message, ToolCall, _id
from meitapo.app.chat.notes import SHRINK_FROM, TRIAL_SKIPPED, UNCHECKED, _not_allowed
from meitapo.app.chat.support import (
    _changed_check,
    _diagnosis_files,
    _with_sample,
    _failed,
    _inside,
    _listing,
    _read_text,
    _served_before,
)

if TYPE_CHECKING:
    from meitapo.app.chat.service import ChatService


async def _guided(self: ChatService, chat: Chat, answer: Message, request: str) -> CheckResult:
    """Create files step by step, the app leading (see agent/guided.py)."""
    policy = self._policy_for(chat.id)
    base_url = self._base_url()
    if policy is None or base_url is None:
        raise guided.GuidedError("no model or tools")
    async with self._client_factory() as client:
        # The model writing the files is told the instructions too (how the project is
        # built, its style); the app's own reading of the request stays on the words.
        rules = self._rules.get(chat.id, "")
        brief = f"{request}\n\n{rules}" if rules else request
        try:
            plan = await guided.make_plan(client, base_url, brief, str(policy.home), self._language)
        except httpx.HTTPError as exc:
            raise guided.GuidedError(str(exc)) from exc
        plan = guided.settle_folder(plan, request, str(policy.home))  # the folder the user named
        answer.content = guided.outline(plan)
        self._publish_message(chat, answer)
        # Before the first file: the user sees what will count as done, and can change it.
        await self._contract(chat, answer, request)
        written: dict[str, str] = {}
        for file in plan.files:
            content = await self._guided_write(chat, answer, client, base_url, brief, plan, file, written)
            if content is not None:
                written[file.path] = content
        result = await self._guided_check(chat, answer, client, base_url, request, plan, written)
    result.answer.status = "done"
    self._save(chat)
    self._publish_message(chat, result.answer)
    return result


async def _tool(self: ChatService, chat: Chat, answer: Message, name: str, **arguments: str) -> ToolCall:
    """Add a tool call the app itself makes, and run it (with the usual approval)."""
    call = ToolCall(id=_id(), name=name, arguments=json.dumps(arguments, ensure_ascii=False), app=True)
    answer.tool_calls.append(call)
    await self._run_one(chat, answer, call)
    return call


async def _guided_write(
    self: ChatService, chat: Chat, answer: Message, client: httpx.AsyncClient, base_url: str, request: str,
    plan: guided.Plan, file: guided.PlannedFile, written: dict[str, str],
) -> str | None:  # fmt: skip
    """Write one planned file: generate, check, repair, then the approval card.
        Returns the content if it was written."""
    path = guided.target_path(plan, file)
    call = ToolCall(id=_id(), name="write_file", arguments=json.dumps({"path": path}, ensure_ascii=False), app=True)
    answer.tool_calls.append(call)
    self._publish_message(chat, answer)  # a "writing..." card while the model works
    try:
        content = await guided.write_file(client, base_url, request, plan, file, written)
        for _ in range(guided.REPAIRS):
            problem = guided.problems(file.path, content)
            if problem is None:
                break
            content = await guided.repair_file(client, base_url, file, content, problem)
    except guided.GuidedError as exc:
        self._finish(chat, answer, call, "error", f"Error: {exc}.")  # never left "writing..."
        raise
    call.arguments = json.dumps({"path": path, "content": content}, ensure_ascii=False)
    await self._run_one(chat, answer, call)
    return content if call.status == "done" else None


async def _usage_script(
    self: ChatService, chat: Chat, answer: Message, client: httpx.AsyncClient, base_url: str, request: str,
    plan: guided.Plan, chain: toolchains.Toolchain, written: dict[str, str],
) -> bool:  # fmt: skip
    """Write a library's usage script (guided.usage_script) as a card like any write.
        False only when the user said no; a script the model could not write is said on
        its card, and the library stays checked by loading it."""
    path = guided.target_path(plan, guided.PlannedFile(chain.usage, "a script that uses the library"))
    call = ToolCall(id=_id(), name="write_file", arguments=json.dumps({"path": path}, ensure_ascii=False), app=True)
    answer.tool_calls.append(call)
    self._publish_message(chat, answer)  # a "writing..." card while the model works
    contract = self._contract_shown(chat)
    command = chain.use.replace("{python}", "python").replace("{file}", chain.usage)
    try:
        script = await guided.usage_script(
            client, base_url, request, contract.done_when if contract else (), written, chain.usage, command
        )  # fmt: skip
    except (guided.GuidedError, httpx.HTTPError) as exc:
        self._finish(chat, answer, call, "error", f"Error: {exc}.")
        return True
    if not script.strip():
        self._finish(chat, answer, call, "error", "Error: the model wrote no script.")
        return True
    call.arguments = json.dumps({"path": path, "content": script}, ensure_ascii=False)
    await self._run_one(chat, answer, call)
    if call.status == "done":
        written[chain.usage] = script
    return call.status != "rejected"


async def _guided_check(
    self: ChatService, chat: Chat, answer: Message, client: httpx.AsyncClient, base_url: str, request: str,
    plan: guided.Plan, written: dict[str, str], *, ran: bool = False,
) -> CheckResult:  # fmt: skip
    """The task's check stage: see `_check_and_debug`."""
    before = self._stage(chat, "checking")
    try:
        return await self._check_and_debug(chat, answer, client, base_url, request, plan, written, ran=ran)
    finally:
        self._stage(chat, before)


async def _check_and_debug(
    self: ChatService, chat: Chat, answer: Message, client: httpx.AsyncClient, base_url: str, request: str,
    plan: guided.Plan, written: dict[str, str], *, ran: bool = False,
) -> CheckResult:  # fmt: skip
    """Check the written project the same way for every language, and debug it.

        Each round runs these steps until one fails: install the dependencies (when the
        manifest is new or changed), the toolchain's static check, then a trial run that
        starts the program as its user would and uses it (agent/trial.py). A failure gets
        an exact fix when there is one (install the missing package, correct an import of
        the project's own code); otherwise the model reads it with facts about the project
        and its earlier attempts, states the cause and picks one action. The diagnosis note
        shows all of it: what failed, what Meitapo found itself, what the model saw and
        chose. Stops when everything passes, or unsolved (CheckResult.problem) when the same
        failure comes back, a fix would change nothing or cannot be applied, or FIX_ROUNDS
        run out; the caller then hands the task to the model's own tool loop."""
    policy = self._policy_for(chat.id)
    assert policy is not None
    folder = plan.folder or "~"
    root = policy.locate(folder)
    chain = toolchains.detect([f.path for f in plan.files]) or toolchains.detect(_listing(root))
    start = guided.start_command(plan, chain)
    kind = guided.program_kind(plan, chain)
    seen: set[str] = set()
    setups: set[str] = set()  # manifest contents the setup ran with
    installs: set[str] = set()
    tried: list[str] = []  # the model's earlier attempts and how they ended, for the next diagnosis
    refused = 0  # fixes refused (no change, a changed check, an undone fix): the first gets another round
    before: dict[Path, str] = {}  # each file a fix of this check changed (where it lies) -> its content before
    # Their contents when the check failed, since the surroundings last changed: after an install, a command
    # or another start command, the files as they were may be the right ones.
    failed_states: list[dict[Path, str]] = []
    used = False  # a library's usage script was asked for (once)
    if ran and chain and chain.manifest:  # it has started here: its dependencies are installed
        setups.add(_read_text(root / chain.manifest) or "")
    round_ = -1  # attempts at the failure: a round that installed a package is given back (`gifts`)
    gifts = 0
    for _ in range(guided.FIX_ROUNDS + 1 + guided.MAX_INSTALL_ROUNDS):
        round_ += 1
        failed: ToolCall | None = None
        outcome: trial.TrialResult | None = None
        manifest = _read_text(root / chain.manifest) if chain and chain.manifest else None
        if chain and chain.setup and manifest is not None and manifest not in setups:
            setups.add(manifest)
            call = await self._tool(chat, answer, "run_command", command=toolchains.fill(chain.setup, root, chain), cwd=folder)
            if (ended := _cut_off(answer, call)) is not None:
                return ended
            failed = call if _failed(call) else None
            failed_states.clear()
        if failed is None and chain and chain.check:
            command = toolchains.local_command(toolchains.fill(chain.check, root, chain), root, chain)
            call = await self._tool(chat, answer, "run_command", command=command, cwd=folder)
            if (ended := _cut_off(answer, call)) is not None:
                return ended
            failed = call if _failed(call) else None
        usage = chain.usage if chain and chain.use else ""
        own = [path for path in written if path != usage]
        modules = guided.library_modules(own) if kind == "library" and chain and chain.load else []
        if failed is None and chain and modules:
            # A library has no program to start: it is loaded as its user would load it
            # (deskflow-mini: an __init__ importing a class from the wrong module passed
            # as "done" with nothing run).
            command = toolchains.local_command(toolchains.fill(chain.load, root, chain, modules=", ".join(modules)), root, chain)
            call = await self._tool(chat, answer, "run_command", command=command, cwd=folder)
            if (ended := _cut_off(answer, call)) is not None:
                return ended
            failed = call if _failed(call) else None
        if failed is None and chain and modules and usage and (usage in written or not used):
            # Loading runs none of its functions: it is also used, by a script the model
            # writes from the request (deskflow-mini, Qwen3.5 9B: a method calling an
            # attribute that does not exist imported fine and failed every rule).
            used = True
            if usage not in written and not await self._usage_script(chat, answer, client, base_url, request, plan, chain, written):
                return CheckResult(answer)  # the user said no to the script
            if usage in written:
                command = toolchains.local_command(toolchains.fill(chain.use, root, chain, file=usage), root, chain)
                call = await self._tool(chat, answer, "run_command", command=command, cwd=folder)
                if (ended := _cut_off(answer, call)) is not None:
                    return ended
                failed = call if _failed(call) else None
        if failed is None and start and kind != "library" and trial.works_outside(start):
            # Run where the user would run it: a container engine works outside any copy of the project.
            call = await self._tool(chat, answer, "run_command", command=start, cwd=folder)
            if (ended := _cut_off(answer, call)) is not None:
                return ended
            if not _failed(call):
                return CheckResult(answer)
            asks = running.asks(start)
            if asks is not None and not asks.up and call.command is not None and call.command.exit_code == 0:
                # It lists the containers as they were started: run again after a fix in a file, it would say that the
                # fix did nothing. The model makes the change and starts them with it.
                return CheckResult(answer, "services", start, call.command.output)  # which holds the settings, too
            failed = call
        if failed is None and start and kind != "library":
            if _served_before(chat, start):
                kind = "server"  # it served: passing without serving is not passing
            outcome = await self._trial(chat, answer, start, root, chain, kind)
            if outcome is None:
                return CheckResult(answer)  # the user said no
            if outcome.skipped:
                self._add_note(chat, answer, Message(role="note", kind="unchecked", content=TRIAL_SKIPPED))
                return CheckResult(answer)
            if outcome.unfinished:
                return CheckResult(answer, unfinished=True)
            if outcome.ok:
                if outcome.url:
                    self._remember_start(chat, root, chain, start)
                self._run_hint(chat, answer, folder, root, chain, start, outcome)
                return CheckResult(answer, reached=frozenset(outcome.requests))
        if failed is None and outcome is None:
            if not start and kind != "library":
                self._add_note(chat, answer, Message(role="note", kind="unchecked", content=UNCHECKED))
            return CheckResult(answer)  # everything passed (or there is nothing to run)
        if failed is not None:
            assert failed.command is not None
            command, output = failed.command.command, failed.command.output
            signature = guided.error_signature(output)
        else:
            assert outcome is not None
            command, output, signature = start, outcome.report(), outcome.signature()
        server = outcome is not None and (kind == "server" or outcome.url is not None)
        failed_states.append({path: _read_text(path) or "" for path in before})
        contained = permissions.runs(command, running.PROGRAMS)
        hint = await asyncio.to_thread(facts.settings, output, root, contained)  # for whoever takes over

        # Exact fixes: no model needed. Not for a package a container lacks: installed here, it is not in the container.
        package = toolchains.missing_package(chain, output, root) if chain and chain.install and not contained else None
        if chain and package and package not in installs:
            installs.add(package)
            install = await self._tool(
                chat, answer, "run_command", command=toolchains.install_command(chain, root, package), cwd=folder
            )  # fmt: skip
            if install.status == "done":
                recorded = toolchains.with_package(chain, root, package)
                if recorded is not None:  # pip does not record it: the next install (a container's) must have it
                    await self._tool(chat, answer, "write_file", path=_inside(folder, chain.manifest), content=recorded)
                failed_states.clear()
                round_, gifts = _given_back(round_, gifts)
                continue
            if not _failed(install):
                return CheckResult(answer)  # the user said no, or it timed out
            assert install.command is not None
            command, output, server = install.command.command, install.command.output, False
            signature = guided.error_signature(output)
        fix = await asyncio.to_thread(guided.fix_import, output, root)
        if fix is not None:
            detail = {"names": ", ".join(fix.names), "wrong": fix.wrong, "right": ", ".join(fix.right)}
            self._add_note(chat, answer, Message(role="note", kind="import_fix", detail=detail))
            answer = self._next_answer(chat)
            call = await self._tool(chat, answer, "write_file", path=_inside(folder, fix.path), content=fix.content)
            if call.status != "done":
                return CheckResult(answer)
            written[fix.path] = fix.content
            continue

        if signature in seen:
            return CheckResult(answer, "same_failure", command, output, server=server, settings=hint)
        if round_ == guided.FIX_ROUNDS:
            return CheckResult(answer, "out_of_rounds", command, output, server=server, settings=hint)
        seen.add(signature)
        # The diagnosis shows between the failure and the fix, from the moment the model
        # starts on it (on a slow machine that takes minutes), with what it is given.
        manifest = chain.manifest if chain else ""
        files = await asyncio.to_thread(_diagnosis_files, root, written, output, command, manifest)
        if facts.SAMPLE in hint:  # the failing code reads settings: the sample that holds their values is among the files
            files = _with_sample(root, files)
        known = await asyncio.to_thread(_known_facts, root, output, contained)
        known += hint if hint and hint not in known else ""  # the failure may have been replaced by an install's
        note = Message(role="note", kind="diagnosis", status="streaming", detail={
            "round": str(round_ + 1), "rounds": str(guided.FIX_ROUNDS), "command": command,
            "error": _tail(output, 15), "facts": known.strip(), "files": ", ".join(files), "tried": str(len(tried)),
        })  # fmt: skip
        self._add_note(chat, answer, note)
        try:
            room = max(guided.CONTEXT_BUDGET, min(guided.CONTEXT_MOST, supervisor.budget(self._context()) // 3))
            shown = await asyncio.to_thread(facts.end_of, output, guided.FAILURE_CHARS, root)
            remedy = await guided.think_fix(
                client, base_url, request, command, shown, files, self._language, known, tuple(tried), room
            )
        except (guided.GuidedError, httpx.HTTPError):
            remedy = guided.Remedy(cause="", action="give_up")
        finally:
            note.status = "done"  # also when stopped: no endless "working it out"
            self._publish_message(chat, note)
        if remedy.action == "run_command" and failed is None and command == start:
            if again := guided.in_another_setting(remedy.command, start, root):
                remedy = replace(remedy, action="change_start", command=again)  # so the next check runs it
        note.content = remedy.cause
        target = remedy.command if remedy.action in ("run_command", "change_start") else remedy.path
        note.detail |= {"action": remedy.action, "target": target, "old": remedy.old, "new": remedy.new}
        self._save(chat)
        self._publish_message(chat, note)
        attempt = f"{remedy.action} {target}".strip() + (f" ({remedy.cause})" if remedy.cause else "")
        if remedy.action == "change_start" and remedy.command.strip():
            start = remedy.command.strip()  # the next trial shows it
            failed_states.clear()
            tried.append(f"{attempt}: then `{command}` was replaced")
            answer = self._next_answer(chat)
            continue
        content = self._remedy_content(policy, folder, remedy)
        runs = remedy.action == "run_command" and bool(remedy.command)
        aside = toolchains.set_aside(chain, root, remedy.command) if runs and chain is not None else ""
        if content is None and (aside or not runs):
            note.detail |= {"outcome": "no_fix"}
            self._publish_message(chat, note)
            # A give_up with its cause is the model's judgement. An answer that says nothing, or a fix that cannot
            # be applied, is not: the first gets another round (as a refused fix does), the second ends it.
            if why := f"not run, the project's {chain.manifest} says `{aside}`" if aside and chain else _unusable(remedy):
                refused += 1
                if refused <= 1 and round_ < guided.FIX_ROUNDS - 1:
                    tried.append(f"{attempt}: {why}")
                    seen.discard(signature)
                    answer = self._next_answer(chat)
                    continue
            return CheckResult(answer, "no_fix", command, output, server=server, settings=hint)
        path = _inside(folder, remedy.path)
        if content is not None:
            try:
                located = policy.locate(path)
                current = _read_text(located)
            except PathError:
                located, current = None, None
            checks = guided.failed_checks(output, root)
            checks.pop(usage, None)  # the usage script is the model's code, not the user's check
            line = _changed_check(located, root, content, checks)
            if located is not None:  # else the write is refused
                before.setdefault(located, current or "")
            after = {p: content if p == located else _read_text(p) or "" for p in before}
            undone = any(all(state.get(p, before[p]) == after[p] for p in before) for state in failed_states)
            # Refused: a fix that "passes" by changing the check, a file written out unchanged, and one
            # that puts the files back as they were when the check failed (small models do all three).
            # The first refusal gets another round, told why (the same failure is not a repeat then);
            # the second ends it.
            lost = _shrunk(current, content)
            refusal = (
                "check_edit" if line is not None else "no_change" if content == current else "reverts" if undone
                else "shrinks" if lost else ""
            )  # fmt: skip
            if refusal:
                note.detail |= {"outcome": refusal}
                self._publish_message(chat, note)
                refused += 1
                if refused > 1 or round_ == guided.FIX_ROUNDS - 1:
                    return CheckResult(answer, refusal, command, output, server=server, settings=hint)
                why = {
                    "check_edit": f"it changed the check that failed (`{line}`); the check is right",
                    "no_change": "it changed nothing",
                    "reverts": "it puts the files back as they were when the check failed",
                    "shrinks": f"it replaces {lost[0]} lines of {remedy.path} with {lost[1]}, and the rest would be lost; "
                    "change only the lines that are wrong" if lost else "",
                }[refusal]
                tried.append(f"{attempt}: refused, {why}")
                seen.discard(signature)
                answer = self._next_answer(chat)
                continue
        answer = self._next_answer(chat)
        if content is not None:
            call = await self._tool(chat, answer, "write_file", path=path, content=content)
            if call.status == "done":
                written[remedy.path] = content
        else:
            call = await self._tool(
                chat, answer, "run_command", command=toolchains.local_command(remedy.command, root, chain), cwd=folder
            )  # fmt: skip
            if call.status == "done":
                failed_states.clear()
                if chain is not None:
                    for package in toolchains.unrecorded(chain, root, remedy.command):  # pip does not record
                        recorded = toolchains.with_package(chain, root, package)
                        if recorded is not None:
                            await self._tool(
                                chat, answer, "write_file", path=_inside(folder, chain.manifest), content=recorded
                            )  # fmt: skip
                if toolchains.installs(remedy.command):
                    round_, gifts = _given_back(round_, gifts)
        tried.append(f"{attempt}: {'applied' if call.status == 'done' else 'failed: ' + _tail(call.output, 3)}")
    return CheckResult(answer)


def _cut_off(answer: Message, call: ToolCall) -> CheckResult | None:
    """How the check ends at a step that gave no result: the user said no, or its time ran out. None: it gave one."""
    timed_out = call.command is not None and call.command.status == "timeout"
    return CheckResult(answer, unfinished=timed_out) if timed_out or call.status == "rejected" else None


def _given_back(round_: int, gifts: int) -> tuple[int, int]:
    """An install is no attempt at the failure itself: its round is given back, up to MAX_INSTALL_ROUNDS times."""
    return (round_ - 1, gifts + 1) if gifts < guided.MAX_INSTALL_ROUNDS else (round_, gifts)


async def _trial(
    self: ChatService, chat: Chat, answer: Message, start: str, root: Path, chain: toolchains.Toolchain | None, kind: str
) -> trial.TrialResult | None:
    """A trial run as a command card: it starts a program, so the user approves it
        like any command. None if the user said no."""
    policy = self._policy_for(chat.id)
    assert policy is not None
    call = ToolCall(id=_id(), name="trial_run", arguments=json.dumps({"command": start}, ensure_ascii=False), app=True)
    # It runs the program in a copy, in the sandbox where there is one: only the copy is writable.
    found = await asyncio.to_thread(self._sandbox_result)
    call.command = CommandView(command=start, cwd=policy.show(root), **self._sandbox_state(found))
    answer.tool_calls.append(call)
    self._doing(chat, call)
    stopped = threading.Event()
    try:
        if await self._ask(chat, answer, call) == "reject":
            call.command = call.command.model_copy(update={"status": "rejected"})
            self._finish(chat, answer, call, "rejected", _not_allowed("the trial run"))
            return None
        call.status = "running"
        call.command = call.command.model_copy(update={"status": "running"})
        self._publish_message(chat, answer)
        started = time.monotonic()
        outcome = await asyncio.to_thread(
            trial.trial, start, root, kind, chain.bin if chain else "",
            confine=lambda copy: sandbox.confine(found, policy, copy, project=False), stop=stopped,
        )  # fmt: skip
    except asyncio.CancelledError:
        stopped.set()  # the thread goes on without the task: it must not keep the program going
        call.command = call.command.model_copy(update={"status": "rejected"})
        self._cut_short(chat, answer, call)
        raise
    report = outcome.report()
    seconds = round(time.monotonic() - started, 1)
    update = {"status": "done", "exit_code": 0 if outcome.ok else 1, "output": report, "seconds": seconds}
    call.command = call.command.model_copy(update=update)
    self._finish(chat, answer, call, "done" if outcome.ok else "error", report)
    return outcome


def _remember_start(
    self: ChatService, chat: Chat, root: Path, chain: toolchains.Toolchain | None, start: str
) -> None:  # fmt: skip
    """A server's trial run passed with this command: the project's preview offers it (decision 103).
        Not for a folder of pages (the preview serves those itself, hiding what a bare file server would
        hand out), whatever toolchain its files look like."""
    project = self._project_of(chat)
    policy = self._policy_for(chat.id)
    if project is None or policy is None or (chain is not None and chain.id == "web") or launch.serves_files(start):
        return
    try:
        inside = root.relative_to(project_files.root_of(Path(project[0].path), policy)).as_posix()
    except (PathError, ValueError):
        return  # the program is outside the project's folder
    command = launch.localise(toolchains.local_command(start, root, chain))
    if inside != ".":
        command = f"cd {shlex.quote(inside)} && {command}"
    self.projects.set_start(project[0].id, command)


def _run_hint(
    self: ChatService, chat: Chat, answer: Message, folder: str, root: Path, chain: toolchains.Toolchain | None,
    start: str, outcome: trial.TrialResult,
) -> None:  # fmt: skip
    """After a passing trial: how the user starts the program themselves. A program
        that took its port from $PORT is shown with PORT=8000, so the address is known."""
    command, url = toolchains.local_command(start, root, chain), outcome.url or ""
    if url and (outcome.port_from_env or "{port}" in command):
        if "{port}" not in command:
            command = f"PORT=8000 {command}"
        command, url = command.replace("{port}", "8000"), re.sub(r":\d+$", ":8000", url)
    detail = {"folder": folder, "command": command, "url": url}
    opened = f", then open {url}" if url else ""
    self._add_note(chat, answer, Message(
        role="note", kind="run_hint", detail=detail, content=f"[Meitapo] To run it: cd {folder} && {command}{opened}.",
    ))  # fmt: skip


def _add_note(self: ChatService, chat: Chat, answer: Message, note: Message) -> None:
    """End the current message and show a note after it."""
    answer.status = "done"
    self._publish_message(chat, answer)
    chat.messages.append(note)
    self._touch(chat)


def _next_answer(self: ChatService, chat: Chat) -> Message:
    """A new message for the steps after a note."""
    answer = Message(role="assistant", status="streaming")
    chat.messages.append(answer)
    self._touch(chat)
    return answer


def _shrunk(current: str | None, content: str) -> tuple[int, int] | None:
    """(lines it had, lines it would have) when `content` replaces most of a file that has real content (a
    requirements file of 36 lines by one of 9), else None: small files and rewrites that keep the body are no
    loss. Blank lines are not counted."""
    if current is None:
        return None
    before, after = (sum(1 for line in text.splitlines() if line.strip()) for text in (current, content))
    return (before, after) if before >= SHRINK_FROM and after * 2 < before else None


def _unusable(remedy: guided.Remedy) -> str:
    """Why an answer of the diagnosis gives nothing to apply when the model made no judgement ("" for
        a give_up with its cause)."""
    if remedy.action == "give_up":
        return "" if remedy.cause.strip() else "it gave no cause and no action"
    if remedy.action == "edit_file" and remedy.old.strip():
        return f"the lines in `old` are not in {remedy.path} exactly once; copy them as the file has them"
    return "it could not be applied"


def _remedy_content(policy: Policy, folder: str, remedy: guided.Remedy) -> str | None:
    """The file content a remedy asks for, or None: a replacement of a few lines
        (`old` -> `new`), or a whole file for a file that does not exist yet."""
    if remedy.action not in ("edit_file", "create_file") or not remedy.path:
        return None
    try:
        current = _read_text(policy.locate(_inside(folder, remedy.path)))
    except PathError:
        return None
    if remedy.action == "create_file" or current is None:
        body = remedy.content or remedy.new
        return guided.strip_fences(body, remedy.path) if body.strip() else None
    if remedy.old.strip():
        return guided.apply_edit(current, remedy.old, remedy.new)
    if remedy.new.strip():
        return guided.strip_fences(remedy.new, remedy.path)  # no `old`: the model rewrote the file
    return None
