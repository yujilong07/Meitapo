"""ChatService: the supervisor's and the reviewer's rounds, and the check from the outside."""

from __future__ import annotations

import builtins
import json
import logging
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from meitapo.agent import facts, guided, plan as taskplan, structured, supervisor
from meitapo.agent.changes import ChangeError
from meitapo.app.chat.models import Chat, CheckResult, Message, ToolCall
from meitapo.app.chat.notes import MAX_REVIEWS, REVIEW_REQUESTS
from meitapo.app.chat.support import _closed, _entered, _listing, _manifests, _project_root, _read_text
from meitapo.app.reviewer import ReviewerError

if TYPE_CHECKING:
    from meitapo.app.chat.service import ChatService


log = logging.getLogger(__name__)


async def _reply_of(self: ChatService, chat: Chat, answer: Message, request: str) -> guided.Waiting | None:
    """What words that end a step do: wait on the user (a question in words, in place
        of ask_user), or go on with the work (it says so and called nothing: it stopped).
        None when unknown or not asked: an answer, as before.

        One short request, only where it can matter: words with a question mark, or words
        in a chat that works on files (a project's, or one where tools ran; a call the user
        refused did nothing). A plain answer in a plain chat costs nothing extra: a small
        model judged one "going on" after a refused list_dir (Qwen3 1.7B)."""
    base_url = self._base_url()
    if answer.status != "done" or answer.kind or base_url is None or not answer.content.strip():
        return None
    works = bool(chat.project) or any(
        c.status != "rejected" for m in chat.messages if m is not answer for c in m.tool_calls
    )
    if not (guided.may_ask(answer.content) or works):
        return None
    async with self._client_factory() as client:
        try:
            reply = await guided.read_reply(client, base_url, request, answer.content)
        except (guided.GuidedError, httpx.HTTPError):
            return None
    if self._policy is None:
        reply = replace(reply, goes_on=False)  # no tools: words are all it has
    return reply


async def _supervise(
    self: ChatService, chat: Chat, answer: Message, touched: dict[Path, str | None], repair: str = ""
) -> supervisor.Review | None:
    """Review the task's work with a fresh context (agent/supervisor.py). A review that
        passes, or could not be made, is shown and not sent to the model; one that blocks
        is returned for the caller to hand back. `repair`: the command of the check that
        showed the problem, when the task is a repair."""
    policy = self._policy_for(chat.id)
    base_url = self._base_url()
    if policy is None or base_url is None:
        return None
    top = policy.base or policy.home
    changed = [supervisor.Changed(path, policy.show(path), before) for path, before in touched.items()]
    root = policy.base or _project_root(next(iter(touched)), policy.home)
    asked = [m.content for m in chat.messages if m.role == "user" and m.content.strip()]
    requests = asked[:1] + asked[1:][-(REVIEW_REQUESTS - 1) :] if len(asked) > REVIEW_REQUESTS else asked
    plan = taskplan.latest(self._current(chat))
    terms = await self._contract(chat, answer, asked[-1] if asked else "", show=False)
    items = terms.done_when if terms is not None else ()
    message, unseen = supervisor.prompt(
        requests, self._rules.get(chat.id, ""), changed, _listing(root) if root else [], answer.content, top,
        supervisor.budget(self._context()), plan=taskplan.render(plan) if plan else "", contract=items,
        repair=repair,
    )  # fmt: skip
    before = self._stage(chat, "reviewing")
    by: dict[str, str] = {}  # who reviewed, for the note: a stronger model, or none said
    session = self._reviewer() if self._reviewer is not None else nullcontext(None)
    try:
        try:
            helper = await _entered(session)
        except ReviewerError as exc:  # the main model runs again: it reviews instead
            log.warning("the reviewer did not start: %s", exc)
            helper, session, by = None, nullcontext(None), {"reviewer_failed": str(exc)[:200]}
        try:
            if helper is not None:
                by = {"reviewer": helper.name}
                if helper.context != self._context():
                    message, unseen = supervisor.prompt(
                        requests, self._rules.get(chat.id, ""), changed, _listing(root) if root else [],
                        answer.content, top, supervisor.budget(helper.context),
                        plan=taskplan.render(plan) if plan else "", contract=items, repair=repair,
                    )  # fmt: skip
            url = helper.base_url if helper is not None else base_url
            async with self._client_factory() as client:
                parsed = frozenset(c.shown for c in changed if supervisor.parses(c.path))
                texts = {c.shown: text for c in changed if (text := _read_text(c.path)) is not None}
                found = await supervisor.review(
                    client, url, message, unseen, self._language, parsed, texts, contract=items
                )
        finally:
            await _closed(session)
        task = self._running
        if task is not None and task.chat_id == chat.id:
            task.reviewed = True  # attempted is not reviewed; only a usable verdict counts
            self.tasks.save()
            self._publish_tasks()
    except (structured.StructuredError, httpx.HTTPError) as exc:
        # Said, never a silent pass: the result was not reviewed.
        self._add_note(chat, answer, Message(
            role="note", kind="supervisor", detail={"failed": str(exc)[:200], **by},
        ))  # fmt: skip
        return None
    finally:
        self._stage(chat, before)
    found.by = by.get("reviewer", "")
    if not found.blocking:
        self._add_note(chat, answer, Message(
            role="note", kind="supervisor",
            detail={"review": json.dumps(found.view(), ensure_ascii=False), **by},
        ))  # fmt: skip
    return found


async def _review_round(
    self: ChatService, chat: Chat, answer: Message, touched: dict[Path, str | None], reviews: int, repair: str = ""
) -> tuple[int, str, bool]:
    """The supervisor's round at the end of work that changed code, the model's or the
        app's own (a build, a repair): the same review for both. What blocks goes back to
        the model as a note; after MAX_REVIEWS rounds it must report instead. Returns the
        rounds so far, the stuck reason ("review_failed" or "") and whether the work goes on."""
    if not (self._supervise_on and touched):
        return reviews, "", False
    found = await self._supervise(chat, answer, touched, repair)
    reviews += 1
    if found is None or not found.blocking:
        return reviews, "", False
    review = json.dumps(found.view(), ensure_ascii=False)
    if reviews < MAX_REVIEWS:
        self._add_note(chat, answer, Message(
            role="note", kind="supervisor", content=found.note(), detail={"review": review, "round": str(reviews)},
        ))  # fmt: skip
        return reviews, "", True
    self._add_note(chat, answer, Message(
        role="note", kind="supervisor", detail={"review": review, "round": str(reviews)},
    ))  # fmt: skip
    self._stuck(chat, "review_failed", failure=found.summary())
    return reviews, "review_failed", True


def _app_changes(self: ChatService, chat: Chat, changed: builtins.list[Path], touched: dict[Path, str | None]) -> None:
    """The files the app's own steps changed in this task (a build, a repair's fixes)
        count as the task's changes: to check and review as the model's would be."""
    for message in self._current(chat):
        for call in message.tool_calls:
            if call.app and call.change is not None and call.change.status == "applied":
                try:
                    path = Path(self.changes.get(call.change.id).path)
                except ChangeError:
                    continue
                if path not in changed:
                    self._record_change(chat, call, changed, touched)


def _mark_question(self: ChatService, chat: Chat, answer: Message, reply: guided.Waiting | None) -> None:
    """Last words that wait on the user become the question, with options, so the
        task is known to wait for the user."""
    if reply is None or not reply.waits or answer.kind:
        return
    answer.kind, answer.options = "question", list(reply.options)
    self._save(chat)
    self._publish_message(chat, answer)


def _question(self: ChatService, chat: Chat, answer: Message, call: ToolCall) -> None:
    """The model asks the user: the question becomes the message, with its options as
        buttons; the user's reply continues the task as the next message."""
    try:
        args = json.loads(call.arguments or "{}")
    except ValueError:
        args = {}
    if not isinstance(args, dict):
        args = {}
    answer.tool_calls = []
    answer.kind = "question"
    answer.content = str(args.get("question") or "").strip() or answer.content.strip()
    options = args["options"] if isinstance(args.get("options"), list) else []
    answer.options = [str(o).strip() for o in options if str(o).strip()][:4]
    self._save(chat)
    self._publish_message(chat, answer)


async def _verify(
    self: ChatService, chat: Chat, answer: Message, request: str, changed: builtins.list[Path],
    repro: tuple[Path, str] | None = None, ran: bool = False,
) -> CheckResult | None:
    """Check a project whose code the task changed, the same way a built project is
        checked. A repair is checked with the command that showed its problem, also when no file changed but
        the model ran a command (`ran`: it installed or removed what the program needs). None when
        there is nothing to check: no code changed, or it is not inside a project (no
        manifest, no .git). An unknown toolchain is checked too: the command comes from the
        request or the files, and the trial run needs no recipe."""
    policy = self._policy_for(chat.id)
    base_url = self._base_url()
    code = [p for p in dict.fromkeys(changed) if p.suffix in facts.CODE_SUFFIXES or p.name in _manifests()]
    # The same check, on what the commands or the edits changed: in a repair the failing check says whether a file
    # of any kind (a template, a compose file) fixed it; only a first check of a new change needs a language.
    again = repro is not None and (ran or any(p.is_relative_to(repro[0]) for p in changed))
    if policy is None or base_url is None or not (code or again):
        return None
    root: Path | None
    if repro is not None and (again or any(p.is_relative_to(repro[0]) for p in code)):
        root, command = repro
        relative = [p.relative_to(root).as_posix() for p in code if p.is_relative_to(root)]
        files = [guided.PlannedFile(path, "") for path in relative]
        known = self._known_check(chat)  # a preview's command starts a server
        plan = guided.Plan(folder=policy.show(root), files=files, start=command, kind="server" if known else "program")
        ran = known is not None and known.ran and not any(p.name in _manifests() for p in code)
        async with self._client_factory() as client:
            written = {path: _read_text(root / path) or "" for path in relative}
            return await self._guided_check(chat, answer, client, base_url, request, plan, written, ran=ran)
    root = _project_root(code[0], policy.home)
    if root is None and policy.base is not None and code[0].is_relative_to(policy.base):
        root = policy.base  # a project's chat: its folder is the project, manifest or not
    if root is None:
        return None
    listing = _listing(root)
    relative = [p.relative_to(root).as_posix() for p in code if p.is_relative_to(root)]
    async with self._client_factory() as client:
        try:
            plan = await guided.verify_plan(client, base_url, request, policy.show(root), listing, relative)
        except guided.GuidedError:
            # No plan: checked anyway with what the files show (dependencies, the
            # toolchain's check and start), never left unchecked in silence.
            files = [guided.PlannedFile(path, "") for path in relative]
            plan = guided.Plan(folder=policy.show(root), files=files, start="", kind="program")
        written = {path: _read_text(root / path) or "" for path in relative}
        return await self._guided_check(chat, answer, client, base_url, request, plan, written)
