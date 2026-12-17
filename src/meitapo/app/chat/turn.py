"""ChatService: one turn of the agent loop, from the user's message to the end of the task."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from meitapo.agent import guided, instructions, plan as taskplan, workflows
from meitapo.agent.tools import CONTROL_TOOLS
from meitapo.app.chat.calls import _RUNS, _json_call, _spoken
from meitapo.app.chat.models import Chat, Message, _now
from meitapo.app.chat.notes import (
    CHECK_EDIT,
    CONTRACT_EDITED,
    CUT_CALL,
    CUT_ROOM,
    EARLIER_CHARS,
    LOOP_CALL,
    MAX_FAILURES,
    MAX_HANDOFFS,
    MAX_REPEATS,
    MAX_STEPS,
    NO_CHANGE_ASKED,
    NUDGE,
    PLAN_REPORTS,
    PLAN_UPDATES,
    PUSH,
    PUSHES,
    PUSH_LIMITS,
    REPEATED,
    REPEATED_WRITE,
    WRITES,
)
from meitapo.app.chat.support import _build_failure, _build_request, _clip, _news, _normalized, _parses

if TYPE_CHECKING:
    from meitapo.app.chat.service import ChatService


log = logging.getLogger(__name__)


# -- the agent loop -----------------------------------------------------------

async def _in_words(
    self: ChatService, chat: Chat, answer: Message, thinking: bool, pushed: dict[str, int]
) -> Message:  # fmt: skip
    """The last words of a task, never a blank. No words to show (only a tool call written as text, cut by `_clean`;
        a call in the model's own format that the server dropped, as gpt-oss calls `answer` again; reasoning
        alone): asked once more, in words, then marked, so the interface says so."""

    def blank() -> bool:
        return answer.status == "done" and not answer.content.strip() and not answer.tool_calls

    if blank() and pushed.get("words_only", 0) < PUSH_LIMITS["words_only"]:
        pushed["words_only"] = 1
        self._add_note(chat, answer, Message(
            role="note", kind="push", detail={"reason": "words_only"}, content=PUSH.format(reason=PUSHES["words_only"]),
        ))  # fmt: skip
        answer = self._next_answer(chat)
        await self._stream(chat, answer, thinking, watch_repeats=False, choice="none")
    if blank():
        answer.kind = "no_answer"
        self._save(chat)
        self._publish_message(chat, answer)
    return answer


async def _turn(self: ChatService, chat: Chat, answer: Message, thinking: bool, *, resumed: bool = False) -> None:
    """One task, app-led. Each step the model must make one tool call (grammar-enforced):
        a tool, or a control action (answer, ask_user, build_project; see agent/tools.py).
        The app watches for no progress (the same call again, failures in a row, the step
        limit); then the model may only answer or ask the user. Before the final words, a
        project whose code changed is checked like a built one (install, static check,
        trial run, debug loop). So every request ends in a result, an honest report, or a
        precise question: never a silent stop.

        A resumed task (it was stopped, or Meitapo closed) goes straight to the model's steps:
        what it did before stays in the chat, and the files it changed are checked and
        reviewed at the end as if this run had changed them."""
    nudged = False  # reminded once about a repeated answer
    request = next((m.content for m in reversed(chat.messages) if m.role == "user"), "")
    request = self._placed(chat, request)
    self._starts.pop(chat.id, None)
    if not chat.project and (folder := self._named_folder(chat, request)) is not None:
        self._starts[chat.id] = folder  # relative paths start in the folder the request is about
    if not resumed:
        self._seen[chat.id] = {}  # a new task: what earlier tasks read is a line in the history now
        self._contracts.pop(chat.id, None)  # a new request: a new contract when its work starts
        self._contract_edits.pop(chat.id, None)
    # A resumed one keeps what it read before the stop in this session (each is checked
    # against the file as it is now); after Meitapo closed it reads again.
    self._seen.setdefault(chat.id, {})
    self._rules[chat.id] = self._read_rules(chat)
    self._mcp[chat.id] = {}  # filled in the `try`: a stop while servers start ends the task as stopped
    if not resumed:
        self._carry_plan(chat)  # carried when it first started
    done: dict[str, str] = {}  # calls made since the files last changed, and what they gave
    gave: dict[str, str] = {}  # every call made since the code last changed, and what it gave (`_news`)
    written: dict[str, str] = {}  # the keys in `done` of changes that were applied: their file
    failures = 0
    repeats = 0
    last_error = ""  # what the last failed call gave, for the note that ends the attempts
    stuck = ""  # why the model must finish now (a STUCK_REASONS code)
    changed: list[Path] = []  # files the task changed since the last check
    ran = False  # the model ran a command since the last check: the environment may have changed
    handoffs = 0  # unsolved checks handed back to the model
    acted = False  # the model made a tool call of its own in this task
    worked = False  # it changed a file or ran a command
    pushed: dict[str, int] = {}  # PUSHES used so far
    last_failed = False  # the model's last tool call failed
    repro: tuple[Path, str] | None = None  # a repair's folder and the command that shows the problem
    checks: dict[str, list[str]] = {}  # check lines the repair's failure points at (never to change)
    touched: dict[Path, str | None] = {}  # code files the task changed -> their content before it
    reviews = 0  # review rounds so far
    end_rounds = 0  # rounds of the user's task_end hooks so far
    plan_updates = 0  # update_plan calls in a row, with no other step between
    plan_armed = True  # a plan_open push may come: none yet, or work was done since the last
    plan_marked, plan_reports = 0, 0  # steps marked done; reports since one last was
    if resumed:
        prior_work = self._earlier_work(chat, changed, touched)
        acted, worked, repro, checks = prior_work.acted, prior_work.worked, prior_work.repro, prior_work.checks
        handoffs, reviews, end_rounds = prior_work.handoffs, prior_work.reviews, prior_work.end_rounds
    # A fix of a preview whose question the user answers: the model takes the answer (it may be "no"), and
    # what it changes is checked the preview's way. The app does not go on with the fix by itself.
    known = self._known_check(chat)
    answering = known is not None and self._answers_a_question(chat, known)
    if known and answering and repro is None and (folder := self._project_folder(chat)):
        repro = (folder, known.check)
    try:
        self._mcp[chat.id] = await self._mcp_tools()
        if resumed:
            pass  # the steps that open a task ran when it started
        elif self._policy is not None and self._wants_build(chat, request):
            try:
                result = await self._guided(chat, answer, request)
            except guided.GuidedError:
                # No usable plan: the general loop below takes the task.
                answer.content, answer.tool_calls, answer.status = "", [], "streaming"
            else:
                if not result.problem:
                    failure = await self._built(chat, result, changed, touched)
                    if failure:
                        end_rounds += 1  # the user's checks fail: the model fixes it
                        stuck = self._hooks_failed(chat, result.answer, failure, end_rounds)
                    else:  # reviewed like the model's own work; what blocks goes to the model
                        reviews, stuck, blocked = await self._review_round(chat, result.answer, touched, reviews)
                        if not blocked:
                            return
                else:
                    handoffs += 1  # built, but broken: the model debugs it with the tools
                    self._handoff(chat, result)
                answer = self._next_answer(chat)
        elif self._policy is not None:
            looked = await self._look(chat, answer, request)
            if looked:
                answer = self._next_answer(chat)
            check = self._known_check(chat)  # a fix of a preview is a repair whatever was opened
            folder = self._project_folder(chat) if check else self._named_folder(chat, request) if looked else None
            if folder is not None and not answering and (check or guided.wants_repair(request)):
                repair = await self._repair(chat, answer, request, folder, check)
                if repair is None and check:
                    repro = (folder, check.check)  # what the model changes next is checked the preview's way
                    self._app_changes(chat, [], touched)  # the check passed with these: only reviewed
                if repair is None and (check or chat.messages[-1] is not answer):
                    answer = self._next_answer(chat)  # the report is not dealt with: the model takes it
                if repair is not None:
                    command, result = repair
                    repro, worked = (folder, command), result.problem != "services"  # a list of them changed nothing
                    if not result.problem:  # it passes now (or the user said no): the words
                        answer = self._next_answer(chat)
                        await self._stream(chat, answer, thinking, watch_repeats=False, choice="none")
                        answer = await self._in_words(chat, answer, thinking, pushed)
                        if answer.status != "done":
                            return
                        # Then the end of the model's own work: the user's checks, the review.
                        self._app_changes(chat, changed, touched)
                        failure = await self._end_hooks(chat, answer, touched) if touched else ""
                        if failure:
                            end_rounds += 1
                            stuck = self._hooks_failed(chat, answer, failure, end_rounds)
                        else:
                            reviews, stuck, blocked = await self._review_round(
                                chat, answer, touched, reviews, repair=command
                            )
                            if not blocked:
                                return
                    else:
                        handoffs += 1  # the app could not fix it: the model debugs it with the tools
                        checks = await asyncio.to_thread(guided.failed_checks, result.output, folder)
                        # kept on the note, so a resumed task still guards the same check
                        self._handoff(chat, result, repro={
                            "repro": str(folder), "repro_command": command, "checks": json.dumps(checks),
                        })  # fmt: skip
                    answer = self._next_answer(chat)
        for step in range(MAX_STEPS):
            if step:
                self._shorten_if_full(chat)
                if (terms := self._contract_edits.pop(chat.id, None)) is not None:
                    chat.messages.append(Message(
                        role="note", kind="contract", content=CONTRACT_EDITED.format(contract=terms.text()),
                    ))  # fmt: skip
                answer = Message(role="assistant", status="streaming")
                chat.messages.append(answer)
                self._touch(chat)
            final = bool(stuck) or step == MAX_STEPS - 1
            copies = pushed.get("copied", 0) < PUSH_LIMITS["copied"]
            await self._stream(
                chat, answer, thinking, watch_repeats=not nudged, choice="auto" if self._policy else None,
                copies=copies,
            )
            if answer.repeat and answer.detail.get("repeat") == "copied":
                # Words that copy an earlier answer (see the final words below).
                pushed["copied"] = 1
                self._add_note(chat, answer, Message(
                    role="note", kind="push", detail={"reason": "copied"},
                    content=PUSH.format(reason=PUSHES["copied"]),
                ))  # fmt: skip
                continue
            if answer.repeat:
                # Small models copy their own earlier answers (e.g. an old "I have no
                # access" from before tools existed). Cut it, remind them, try once more.
                nudged = True
                chat.messages.append(Message(role="note", content=NUDGE))
                continue
            if answer.status != "done":
                return
            control = next((c for c in answer.tool_calls if c.name in CONTROL_TOOLS), None)
            push = ""
            if answer.kind == "cut" and answer.detail.get("reason") == "loop" and control is None and not answer.tool_calls:
                push = "looped"  # words that went round are not an answer (Qwen3 1.7B, a step's words)
            elif answer.kind == "cut" and answer.detail.get("reason") == "narrated" and not answer.tool_calls:
                push = "narrated"  # calls told in words, none made: nothing it tells happened
            elif (
                control is None and not answer.tool_calls and not answer.content.strip()
                and answer.detail.get("wrote") != "answer"
            ):
                push = "empty_step"  # nothing came out (a lost call): not the end of the work, the tools stay open
            elif control is not None and control.name == "ask_user" and not acted and guided.named_paths(request):
                push = "look_first"  # it names something to look at, and nothing was looked at
            elif control is not None and control.name == "ask_user" and last_failed:
                push = "after_failure"
            elif control is not None and control.name == "build_project" and not guided.names_place(request):
                push = "ask_where"
            elif ((control is None and not answer.tool_calls) or (control is not None and control.name == "answer")) and (
                not worked and guided.wants_repair(request)
            ):
                push = "not_done"
            if push and pushed.get(push, 0) < PUSH_LIMITS[push] and not final:
                pushed[push] = pushed.get(push, 0) + 1
                answer.tool_calls = []  # the call is not made; the note says why
                self._add_note(chat, answer, Message(
                    role="note", kind="push", detail={"reason": push}, content=PUSH.format(reason=PUSHES[push]),
                ))  # fmt: skip
                continue
            if control is not None and control.name == "ask_user":
                return self._question(chat, answer, control)
            if control is not None and control.name == "build_project":
                answer.tool_calls = []
                try:
                    result = await self._guided(chat, answer, _build_request(request, control))
                except guided.GuidedError as exc:
                    # The facts, or the model describes a build that never happened.
                    stuck = "build_failed"
                    self._stuck(chat, stuck, failure=_build_failure(exc, answer))
                    continue
                if not result.problem:
                    failure = await self._built(chat, result, changed, touched)
                    if failure:
                        end_rounds += 1
                        stuck = self._hooks_failed(chat, result.answer, failure, end_rounds) or stuck
                        continue
                    if final:
                        return
                    reviews, blocked_by, blocked = await self._review_round(chat, result.answer, touched, reviews)
                    if not blocked:
                        return
                    stuck = blocked_by or stuck
                    continue
                handoffs += 1
                self._handoff(chat, result)
                continue
            if control is not None or not answer.tool_calls or final:
                # Done, or out of moves: check what changed, then the words.
                if control is not None and control.name == "answer" and not answer.content.strip():
                    answered = _json_call({"name": "answer", "arguments": control.arguments})
                    answer.content = _spoken(answered[1] if answered else {})
                answer.tool_calls = []  # an `answer` call (or a forced end) becomes words
                # First whether the words end the work at all. While its own plan has open
                # steps they are a report on the way, not the end (Gemma 4 12B wrote one
                # after nearly every file of DeskFlow): the task goes on with the next
                # step, as often as work was done since the last report. Only words that
                # may ask the user something are read (a question waits for the user).
                checklist = taskplan.latest(self._current(chat)) or []
                marked = len(checklist) - len(taskplan.open_steps(checklist))
                if marked > plan_marked:  # the plan moved: reports count from here
                    plan_marked, plan_reports = marked, 0
                on_the_way = (
                    bool(taskplan.open_steps(checklist)) and not final and plan_armed and plan_reports < PLAN_REPORTS
                )
                if final or (on_the_way and not guided.may_ask(answer.content)):
                    reply = None
                else:
                    reply = await self._reply_of(chat, answer, request)
                waits = reply is not None and reply.waits
                if on_the_way and not waits:
                    plan_armed, plan_reports = False, plan_reports + 1
                    steps = taskplan.render(checklist, open_only=True)
                    self._add_note(chat, answer, Message(
                        role="note", kind="push", detail={"reason": "plan_open"},
                        content=PUSH.format(reason=PUSHES["plan_open"].format(steps=steps)),
                    ))  # fmt: skip
                    continue
                # "Continuing." with no call has stopped: sent back before anything is checked.
                if reply is not None and reply.goes_on:
                    answer.detail = {**answer.detail, "announced": "1"}  # said work, did none (see _compact)
                checked, verified = False, None
                if reply is not None and reply.goes_on and repro and changed:
                    # A repair: the failing check, run on the changed code, says whether it
                    # is done, not the words. Qwen3 1.7B fixed py-average (PASS), wrote "the
                    # next step is to confirm the fix", was sent back to make a step, and
                    # rewrote the program and its check. Passed: it goes on to the review.
                    verified, changed, checked = await self._verify(chat, answer, request, changed, repro, ran), [], True
                fixed = checked and verified is not None and not verified.problem and not verified.unfinished
                goes_on = reply is not None and reply.goes_on and not fixed
                if goes_on and pushed.get("goes_on", 0) < PUSH_LIMITS["goes_on"]:
                    pushed["goes_on"] = pushed.get("goes_on", 0) + 1
                    self._add_note(chat, answer, Message(
                        role="note", kind="push", detail={"reason": "goes_on"},
                        content=PUSH.format(reason=PUSHES["goes_on"]),
                    ))  # fmt: skip
                    continue
                read = answer
                if not checked:
                    verified = await self._verify(chat, answer, request, changed, repro, ran)
                ran = False
                changed = []  # checked: only later changes need another check
                if verified is not None and self._missed(chat, verified) and not final:
                    continue
                if verified is not None and verified.problem:
                    if not final and handoffs < MAX_HANDOFFS:
                        # The check failed: not done yet. The model debugs it with the tools.
                        handoffs += 1
                        self._handoff(chat, verified)
                        continue
                    self._stuck(chat, "check_failed", verified.answer)  # the words must say so
                if verified is not None:
                    answer = self._next_answer(chat)
                if verified is not None or not answer.content.strip():
                    copies = pushed.get("copied", 0) < PUSH_LIMITS["copied"]
                    await self._stream(chat, answer, thinking, watch_repeats=False, choice="none", copies=copies)
                    if answer.repeat:
                        # It copied an earlier answer (a small model with nothing to say
                        # repeats itself). Cut, said so, once more in its own words.
                        pushed["copied"] = 1
                        self._add_note(chat, answer, Message(
                            role="note", kind="push", detail={"reason": "copied"},
                            content=PUSH.format(reason=PUSHES["copied"]),
                        ))  # fmt: skip
                        answer = self._next_answer(chat)
                        await self._stream(chat, answer, thinking, watch_repeats=False, choice="none")
                answer = await self._in_words(chat, answer, thinking, pushed)
                if answer is not read:  # new last words after the check: read those
                    reply = await self._reply_of(chat, answer, request)
                waits = reply is not None and reply.waits
                if touched and not final and not waits:
                    # The user's checks for the end of a task, before the supervisor: a
                    # failure goes back to the model, a bounded number of times.
                    failure = await self._end_hooks(chat, answer, touched)
                    if failure:
                        end_rounds += 1
                        stuck = self._hooks_failed(chat, answer, failure, end_rounds) or stuck
                        continue
                if not final and not waits:
                    # The supervisor: a fresh look at the work. What blocks goes back to
                    # the model; the next round is a new review of the result.
                    reviews, blocked_by, blocked = await self._review_round(
                        chat, answer, touched, reviews, repair=repro[1] if repro else ""
                    )
                    if blocked:
                        stuck = blocked_by or stuck
                        continue
                self._mark_question(chat, answer, reply)
                return
            cut_off, cut_note = False, CUT_CALL
            # A copy: the app may add a step of its own among them (the task contract).
            for call in list(answer.tool_calls):
                if answer.kind == "cut" and answer.detail.get("reason") == "loop" and not _parses(call.arguments):
                    self._finish(chat, answer, call, "error", LOOP_CALL)
                    failures, last_failed, last_error = failures + 1, True, LOOP_CALL
                    continue
                if answer.kind == "cut" and answer.detail.get("reason") == "length" and not _parses(call.arguments):
                    # Its arguments end where the context ended: running it would only
                    # say "unterminated string", and the model would not know why.
                    if not cut_off:  # the room the next reply needs
                        cut_note = CUT_CALL + (CUT_ROOM if self._shorten_if_full(chat, force=True) else "")
                    self._finish(chat, answer, call, "error", cut_note)
                    failures, last_failed, last_error, cut_off = failures + 1, True, cut_note, True
                    continue
                key = f"{call.name}:{_normalized(call.arguments)}"
                if key in done:
                    before = done[key]
                    said = (
                        REPEATED_WRITE.format(path=written[key], earlier=before)
                        if key in written
                        else REPEATED.format(earlier=before)
                    )
                    self._finish(chat, answer, call, "error", said)
                    repeats += 1
                    continue
                if call.name == taskplan.TOOL:
                    # The checklist: kept by the app, not a step of the work itself.
                    self._update_plan(chat, answer, call, idle=plan_updates >= PLAN_UPDATES)
                    plan_updates += 1
                    done[key] = _clip(call.output, EARLIER_CHARS)
                    if call.status == "error":
                        failures, last_failed, last_error = failures + 1, True, call.output
                    continue
                plan_updates = 0
                acted = True
                line = self._breaks_check(chat, call, repro, checks)
                if line is not None:
                    self._finish(chat, answer, call, "error", CHECK_EDIT.format(line=line))
                    failures, last_failed, last_error = failures + 1, True, CHECK_EDIT.format(line=line)
                    continue
                if call.name in WRITES:
                    terms = await self._contract(chat, answer, request, before=call)
                    if terms is not None and not terms.changes and workflows.mode(request) in ("answer", "analyze", "review"):
                        said = NO_CHANGE_ASKED.format(path=self._shown_path(chat, call))
                        self._finish(chat, answer, call, "error", said)
                        failures, last_failed, last_error = failures + 1, True, said
                        continue
                unread = self._unread(chat, call)
                if unread is not None:
                    self._finish(chat, answer, call, "error", unread)
                    failures, last_failed, last_error = failures + 1, True, unread
                    continue
                await self._run_one(chat, answer, call)
                self._mark_seen(chat, call)
                done[key] = _clip(call.output, EARLIER_CHARS)
                news = _news(call.output)
                repeats += gave.get(key) == news  # allowed again after a command, and nothing came of it
                gave[key] = news
                # An MCP tool acts outside the files (an issue, a page, a database), so
                # it counts as work, and after it the same call may give something new.
                # A change of comments only is no work: the code runs as before.
                coded = call.change is not None and call.change.status == "applied" and not self._cosmetic(call)
                did = (
                    (call.command is not None and call.command.status == "done")
                    or coded
                    or (call.mcp is not None and call.mcp.status == "done")
                )
                worked = worked or did
                ran = ran or (call.command is not None and call.command.status == "done" and call.status == "done")
                failures = failures + 1 if call.status == "error" else 0
                last_failed = call.status == "error"
                if not last_failed:
                    pushed.pop("goes_on", None)  # it did something: the next stop may be pushed again
                    pushed.pop("narrated", None)
                    pushed.pop("empty_step", None)
                    pushed.pop("failures", None)
                if did and not last_failed:
                    plan_armed = True  # work since the last plan_open push (a failed run is none)
                if last_failed:
                    last_error = done[key]
                ended = call.command is not None and call.command.status in ("done", "timeout")
                if ended or (call.mcp is not None and call.mcp.status == "done"):
                    # What it did is not known (`git add`, `mkdir`, a container started): only this very call again
                    # is a repeat. Another one that gives what it gave before counts as one (`gave`).
                    done = {key: done[key]}
                if call.change is not None and call.change.status == "applied":
                    written = {key: call.change.path}
                    # The code changed: running the same check or reading the same file
                    # again is progress now, not a repeat.
                    if coded:
                        done, gave = {key: done[key]}, {}
                    else:  # comments only: what reads give changed, what commands do did not
                        done = {k: v for k, v in done.items() if k.startswith(_RUNS) or k == key}
                    if Path(call.change.path).name in instructions.FILES and chat.project:
                        self._publish_projects()  # the project view shows the file it has now
                    self._record_change(chat, call, changed, touched)
            # Told once with the tools open; the next one of its kind ends them.
            tell = "failures" if failures >= MAX_FAILURES else "repeated" if repeats >= MAX_REPEATS else ""
            if tell and not stuck:
                if pushed.get(tell, 0) < PUSH_LIMITS[tell]:
                    pushed[tell] = pushed.get(tell, 0) + 1
                    failures, repeats = min(failures, MAX_FAILURES - 1), min(repeats, MAX_REPEATS - 1)
                    self._add_note(chat, answer, Message(
                        role="note", kind="push", detail={"reason": tell}, content=PUSH.format(reason=PUSHES[tell]),
                    ))  # fmt: skip
                else:
                    stuck = "failures" if tell == "failures" else "repeat"
            if stuck or step == MAX_STEPS - 2:
                stuck = stuck or "step_limit"
                self._stuck(chat, stuck, failure=last_error if last_failed else "")
    except asyncio.CancelledError:
        # Stopped while it wrote, or while a tool ran after it wrote (a command): the
        # task ends as stopped, never as answered. _stream / _run_one recorded the rest.
        if answer.status in ("streaming", "done"):
            answer.status = "stopped"
    except Exception as exc:
        # A defect of the app, not of the model: the task never stops in silence.
        log.exception("the task in chat %s failed", chat.id)
        error = f"{type(exc).__name__}: {exc}"[:300]
        self._add_note(chat, answer, Message(role="note", kind="app_error", detail={"error": error}))
        raise
    finally:
        self._auto_approve.discard(chat.id)  # "allow everything" lasts one task
        chat.updated = _now()
        self._save(chat)
        self.bus.publish("chats", chats=self.list())
