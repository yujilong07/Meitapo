"""What the app says to the model, and the limits of the loop: the notes, the pushes and their numbers."""

from __future__ import annotations



DELTA_INTERVAL = 0.05  # batch streamed text into UI events at most 20 times a second


TITLE_LENGTH = 48


MAX_STEPS = 200


# When a step's context passes this share of the model's context, a checkpoint goes into
# the chat: everything before it is sent short (earlier tasks clipped, the task's older
# steps a line each); the request and the latest steps stay whole. One rebuild of the
# prompt cache, not one per step (see `history`).
SHORTEN_AT = 0.7


# A new checkpoint only once this share of the context was added since the last one: when
# what stays whole is itself large, shortening again at every step gains nothing and makes
# the server read the whole prompt again each time (DeskFlow: a checkpoint per step).
SHORTEN_GAIN = 0.2


# Past this share a checkpoint goes in whatever was gained: the next reply needs room (a
# file written whole), or it is cut at the end of the context.
SHORTEN_ALWAYS = 0.85


KEEP_WHOLE = 2  # latest messages of the task kept whole when it is shortened (the rest: a line each)


# Behind a checkpoint, an earlier task's request and last words are clipped to these. The
# chat's first request stays whole: it usually sets the work (a spec).
EARLIER_REQUEST = 1500


NO_STEPS = "[Meitapo] No tool was called for that request: nothing was written or run."


# A finished task whose last reply announced more work and called no tool: its words are
# not sent back (they read as work done), this is.
ANNOUNCED = "[Meitapo] The last reply for that request announced more work and called no tool: that work was not done."


# In a chat that works on files, a finished task's last words, as a quote in its facts.
EARLIER_REPLY = "[Meitapo] The reply that ended it, quoted (only the steps above were done):\n> {words}"


# A call cut off at the end of the context: its arguments are incomplete, so it is not run.
CUT_CALL = (
    "Not run: your reply reached the end of the context before this call was complete, so nothing was done. "
    "A long file is better written as several smaller files."
)


# A command a rule of the user's refuses (agent/permissions.py). A fact and the way on: the
# same command will be refused again, so it never says "try again".
RULE_DENIED = (
    "Not run: the user's rule `{rule}` forbids this command, so it is never run here. Do the step another "
    "way, or say in your answer what you could not do and why."
)


CUT_ROOM = " The earlier steps are shortened now, to make room."  # said only when they were


LOOP_CALL = (
    "Not run: this call's arguments started repeating the same text over and over, so the reply was cut "
    "there and nothing was done. Write each part once."
)


# A streamed text is checked for going round (agent/loops.py) each LOOP_EVERY characters it grows.
LOOP_EVERY = 256


EARLIER_WORDS = 1200


SHORTENED = (
    "[Meitapo] Note from the app: the earlier steps of this task are shortened to one line each to fit your "
    "context. Files are as those steps left them: read a file again before you change it. Go on with the task."
)


REPEAT_PROBE = 80  # characters compared to spot an answer copied from earlier in the chat


# The longest last words: a safety net for a model that never stops (loops are cut sooner,
# `looping`). ~3,000 words; past it the answer is marked cut, never left running.
WORDS_MAX_TOKENS = 4096


# Calls one step may make. Qwen3 1.7B once wrote 725 calls in one step (read_file with
# start_line 1, 2, 3, ...) until the context ran out: 15 minutes for nothing. The stream
# stops at the first call past the limit; the calls before it run.
MAX_STEP_CALLS = 8


MAX_FAILURES = 3  # failed tool calls in a row before the model is told so; one more and it must answer or ask


MAX_REPEATS = 2  # repeated calls before the model is told to take another step; one more ends the tools (the first


# gets the earlier result back: a model often looks at results again to pick another one)
STUCK = (
    "[Meitapo] Note from the app: {reason}. Do not try the same again. Now either reply in words (say "
    "what you did, what works and what is left) or call ask_user with one precise question. Say only "
    "what the results above show; if a step failed, say that it failed and why."
)


STUCK_FAILURE = "\nThe last failed step gave: {output}"


STUCK_REVIEW = "\nThe last review found: {output}"


# A review that blocks goes back to the model; a new reviewer looks at the result. Rounds
# per task, as Delegatus's default review budget; then the words say what is left.
MAX_REVIEWS = 3


# A program the check could not start: said, so "it works" is never claimed unseen.
UNCHECKED = (
    "[Meitapo] Note from the app: the program was not started: no command to start it is known. Its "
    "dependencies and static checks passed; whether it runs is not checked. Do not say that it runs."
)


UNREACHED = (
    "[Meitapo] Note from the app: the check passes now: the project starts and the pages it opened answer. It did "
    "not make these requests of the report: {requests}. Look at the code that answers them and fix what is wrong there."
)


# Said before the model's first step, when the command it named to show the problem passed with nothing changed.
NOT_SHOWN = (
    "[Meitapo] Note from the app: {how}, so it does not show the problem of the request, and nothing is fixed yet. "
    "Look for the problem with the tools: read the files the request is about and run what it says fails."
)


NOT_SHOWN_HOW = {
    "passed": "`{command}` ran without an error and nothing was changed",
    "unfinished": "the check with `{command}` did not come to an end (a step was still at work when its time was up, "
    "its result says which) and nothing was changed",
}


TRIAL_SKIPPED = (
    "[Meitapo] Note from the app: the trial run was skipped because the project could not be copied safely. "
    "No code was executed, so do not claim the program was run or verified."
)


# A repeated call is not run again; the model gets the earlier result back, so it cannot
# take the refusal itself for a result ("already done above" read as "it worked"). Both say
# why nothing ran and that another call runs: Gemma 4 read the bare refusal of a write as
# "the system blocks writes" and spent the task working around it (adding comments).
REPEATED = (
    "Not run again: this exact call was already made above, and no step since then changed what it looks at. "
    "A different call runs as usual. What it gave:\n{earlier}"
)


# Facts: pip leaves the requirements file as it was, and a build that installs from it lacks the package.
UNRECORDED = (
    "\n[Meitapo] pip does not record what it installs: {manifest} does not list {packages}, so the next install "
    "from it (a container's build, another machine) will not have it. Add the line to {manifest} with edit_file."
)


# A fact, when a command failed on a write the sandbox refused (agent/sandbox.py): where it may write, and that a tool's
# own folder can often be set. Never said of a command that ran without a sandbox.
READ_ONLY = (
    "\n[Meitapo] The command ran in a sandbox that lets it write only in the project's folders and in ~/.cache; the "
    "place named above is outside them. A tool that keeps its settings or its cache elsewhere often has a setting "
    "for that folder (an environment variable or an option): point it at a folder inside the project's or ~/.cache."
)


# A fact about the computer that no file of the project shows (Fedora, RHEL): without it "permission denied" and "no
# module named" read as faults of the code.
KEPT_OUT = (
    "\nSELinux on this computer keeps the containers from reading folders mounted in them: {where}. What they say about a "
    "file or a module they cannot open there comes from that. A mount that ends in `:z` is readable: in the compose file, "
    "`.:{example}:z` in place of `.:{example}`. A line that names no folder of the computer (`- {example}/cache`) stays as it is."
)


# Said of a list of containers that is empty.
NO_SERVICES = "\n[Meitapo] No service of the compose file has a container now: `{compose} up -d --build` makes and starts them."


# Said of `docker exec` and `docker compose exec`, when what they were to run in does not run. The engine says no more than that.
NOT_ENTERED = (
    "\n[Meitapo] `exec` runs a command inside a container that is running, and {name} is not: it {how}. "
    "`{command}` runs it in a new container of the same image."
)


# And when it runs, but has another name there: compose goes by the service's, the engine by the container's.
OTHER_NAME = "\n[Meitapo] The container {name} is running, {service}: `{command}` goes into it."


# A container that does not work, looked at after a change of a file: its output is older, so it says nothing of the change.
STALE = "\nWhat {names} wrote is from before the last change of {file}. `{command}` starts {names} again with the change."


REPEATED_WRITE = (
    "Not written again: this exact change was already applied above, so {path} holds it now and writing "
    "it again would change nothing. Writing is not blocked: a change with other content is applied as "
    "usual. What the change gave then:\n{earlier}"
)


# An edit that would change the check that failed: refused, with the facts.
CHECK_EDIT = (
    "Not changed: this edit changes the check that failed (`{line}`). Changing a check makes it pass "
    "without fixing anything. The check is right; fix the code it calls so it gives what the check expects."
)


EARLIER_CHARS = 600  # of the earlier result repeated back


# Why the app ends the attempts: the code is data for the UI, the text is for the model.
STUCK_REASONS = {
    "repeat": "the same step was tried again",
    "failures": "several steps in a row failed",
    "step_limit": "the step limit is reached",
    "build_failed": "building the project failed",
    "check_failed": "the check still fails after your own fixes",
    "review_failed": "the review still finds problems after the rounds of fixes it allows",
    "hook_failed": "the user's checks still fail after the rounds of fixes they allow",
}


HOOK_REFUSED = "Not run: {said}\n\nFix what it reports, then run the command again."


HOOK_END = (
    "The work is not finished: the user's checks for the end of a task failed.\n\n{failure}\n\n"
    "Fix what they report. They run again when you finish."
)


# Pushed back to work once per task (kind "push", detail reason): small models take the
# easy way out, asking the user or declaring it done before looking at anything.
PUSHES = {
    "look_first": "you asked the user before looking at what the request names. First use the tools: read "
    "the files, run the command the request names and read its output. Ask the user only for a decision "
    "that the files and commands cannot answer",
    "not_done": "the request asks to fix something, and nothing has been changed or run yet. Run the failing "
    "command, read the error, fix the cause, then run it again. If it truly cannot be fixed, say why",
    "after_failure": "your last step failed, and its result says why. Correct the step and try again (for a "
    "file, use the path and text the result names). Ask the user only for a decision only they can make",
    "ask_where": "the user has not said what to build or where. Call ask_user with one question that gets what "
    "is missing: what the program should do, and in which folder",
    # Short and plain: a small model repeats explanations ("the call was not shown") to the user, and
    # "tools are closed" (Qwen3 1.7B) was told to the user as the state of the session, turn after turn.
    # Facts: what the reply lacked, and what to write; not what the app did to the tools.
    "words_only": "your last reply had no words for the user. Write the answer to the user now, in plain "
    "words, from what the steps above found. Say what was found and done, not what you will do next",
    # Facts: the step held nothing, so nothing ran (a call the server could not read is lost, as is a
    # call written as text that is no known tool).
    "empty_step": "your last step had no words and no tool call, so nothing ran. Make the next step now "
    "with a tool call. Reply in words when the whole request is done",
    "copied": "that repeated an earlier answer word for word. Answer the user's last message itself, in new "
    "words",
    # Facts: the repeats gave nothing new. Told with the tools open: Qwen3.5 9B saw its next step (the logs of the
    # containers) only when the tools were closed.
    "repeated": "the same steps were made again and gave nothing new. Their results are above: say to yourself what "
    "they show, then make a different step that follows from it. Reply in words if nothing is left to do",
    # Facts: they failed, and each result says why. Told with the tools open, for the same reason.
    "failures": "the last steps failed one after another, and the result of each says why. Say to yourself what the last "
    "one says, then make a different step that takes it into account. If only the user can help, call ask_user",
    # Facts first: the words said the work goes on, and no tool ran, so none was done.
    "goes_on": "your reply says you are going on with the work, but it called no tool, so nothing more was "
    "done. Make the next step now with a tool call (write_file, edit_file, run_command, ...). Reply in words "
    "when the whole request is done; call ask_user only for a decision only the user can make",
    # Facts: the words went round and were cut; nothing was done by them.
    "looped": "your reply went round, repeating the same words, and was cut there; it did nothing. Make the "
    "next step now with a tool call, or answer the user in a few plain words",
    # Facts: the calls its words told of were never made, so what they say came back did not.
    "narrated": "your reply told of tool calls in words and made none: nothing ran, nothing changed, and "
    "no result came back, so what it says happened did not happen. Make the next step now as one real tool "
    "call",
    # Facts: which steps of its plan are open, and that only update_plan changes it (Gemma 4
    # 12B, its last step done, wrote the plan with [x] in words, and it stayed open).
    "plan_open": "your plan has steps not marked done:\n{steps}\nA step that is done is marked done only by "
    "calling update_plan (a plan written in words changes nothing). A step that is not done: do it now with a "
    "tool call. A step that cannot be done: reply in words and say which one and why",
}


# goes_on: again after each step that did something (a long build stops more than once).
PUSH_LIMITS = {
    "look_first": 1, "not_done": 1, "after_failure": 2, "ask_where": 1, "words_only": 1, "copied": 1, "goes_on": 1,
    "looped": 1, "narrated": 1, "empty_step": 1, "repeated": 1,
    "failures": 1,  # again after a step that worked
}  # fmt: skip


# plan_open: again only after work was done since the last one (a file changed, a command
# ran and did not fail), and at most PLAN_REPORTS times while no step of the plan is marked
# done (a blocked step ends in an honest report, not in reports for ever).
PLAN_REPORTS = 6


PUSH = "[Meitapo] Note from the app: {reason}."


REVIEW_REQUESTS = 8  # the user's requests the reviewer reads: the chat's first and the latest


MAX_LOOKS = 2  # named folders or files the app opens for the model before its first step


# A file that exists is written whole only when its content is in front of the model: read
# in this task (or written by it), unchanged since. As Claude Code requires a read before a
# write. Gemma 4 12B rewrote DeskFlow's files 53 times and read one: each rewrite invented
# new names, broke the files that used the old ones, and those were rewritten in turn.
UNREAD = (
    "Not written: {path} already exists ({lines} lines) and its content now is not in front of you: it was not "
    "read in this task, or it changed since. It defines: {names}. Read it with read_file first; then change what "
    "is needed (edit_file for a part), keeping the names other files use."
)


OUTLINE_CHARS = 4000  # of the project's map shown at a task's start


# A write when the request only asks a question: both its words and its contract say no
# change was asked (Qwen3.5 2B, asked what greet("Оля") returns, edited the function).
NO_CHANGE_ASKED = (
    "Not written: the request asks a question and asks for no change to {path} (the task's contract above). "
    "Answer it in words from what the files show. If a change would help, say which and offer it; the user "
    "decides."
)


WRITES = ("write_file", "edit_file")


# The user changed the task's contract while it ran: said before the next step (the
# contract's step above is not rewritten, so the prompt cache keeps the history).
CONTRACT_EDITED = "[Meitapo] Note from the app: the user changed the task's contract. {contract}"


GUIDANCE_NOTE = "(Meitapo's working note, not part of the request; do not repeat it: {notes})"


# A plan left with open steps by an earlier task: shown when the next request starts, so a
# "continue" goes on from it instead of deciding the work again (DeskFlow went in circles).
PLAN_CARRIED = (
    "[Meitapo] Note from the app: the plan from earlier in this chat, as it was left:\n{plan}\n"
    "If this request goes on with that work, start from the first step not done and keep the plan up to date "
    "with update_plan. If it is a new request, make a new plan when it has several parts."
)


# Plan updates in a row with no other step between: a model that plans instead of working.
PLAN_UPDATES = 2


PLAN_IDLE = "Not updated: the plan was just updated, and no other step was made since. {next}"


PLAN_NEXT = "Make its next step now with a tool call: {step}"


PLAN_ALL_DONE = "Every step in it is done: if the whole request is done, reply in words."


COMPACT_STEPS = 12  # steps listed for a finished task in the history


MAX_HANDOFFS = 2  # times an unsolved check goes back to the model per task


HANDOFF = (
    "[Meitapo] Note from the app: the automatic check could not finish the job ({reason}). The last "
    "check was `{command}`:\n{output}\n{settings}Work it out yourself with the tools: read the files the error "
    "names, run commands to test ideas, fix the cause with edit_file, then run `{command}` again. When it "
    "passes, reply in words; if you cannot fix it, say what is left, or call ask_user."
)


# A server is not the model's to start: run_command ends with everything it started, and the app's check is no
# tool of the model's. A 9B model ran the check's command with its {port} three times, then started servers
# that hung until the time was up, and tried to call the check.
HANDOFF_SERVER = (
    "[Meitapo] Note from the app: the automatic check could not finish the job ({reason}). The check starts the "
    "program (`{command}`) and uses it as its user would:\n{output}\n{settings}Work it out with the tools: read the files "
    "the error names and fix the cause with edit_file. Do not start the program yourself: run_command cannot "
    "leave a server running, and there is no tool for the check. When the code is changed, reply in words: "
    "Meitapo then starts it and checks again. If you cannot fix it, say what is left, or call ask_user."
)


# The check lists the containers as they were started: run again after a fix in a file it would say that the fix did nothing.
HANDOFF_SERVICES = (
    "[Meitapo] Note from the app: `{command}` ran, and not all of the project's services work:\n{output}\n{settings}"
    "Work it out with the tools: read the files the errors name and fix the cause with edit_file. A container has a change "
    "once it is started again: `{compose} up -d --build`, and its result says which services work. When all of them do, "
    "reply in words; if you cannot fix it, say what is left, or call ask_user."
)


HANDOFF_REASONS = {
    "same_failure": "the same failure came back after a fix",
    "out_of_rounds": "it ran out of attempts",
    "no_fix": "the model proposed no fix that could be applied",
    "no_change": "the proposed fix would not change anything",
    "check_edit": "the proposed fix changed the check that failed instead of the code it checks",
    "reverts": "the proposed fix only undid an earlier one",
    "shrinks": "the proposed fix would have thrown away most of a file",
    "services": "not all of the project's services work",
}
SHRINK_FROM = 10  # lines with text: a file shorter than this is rewritten freely


NUDGE = (
    "[Meitapo] Note from the app: your reply began like an answer to an earlier request, so it was "
    "stopped. In this chat you can use tools on the user's files and run commands (each one the user "
    "approves). Do the user's last request now."
)


# Said of a command that was running when Meitapo closed: it ran, maybe in part.
INTERRUPTED_RUNNING = (
    "Interrupted while it ran: Meitapo was closed. Its effects may be partial; check the state before going on."
)


# What the model reads when the user said no: the fact, and the move that is left (a small
# model asked for the same again, or said in words that it would ask: Qwen3 1.7B). Answering
# comes first: told to "do the parts that do not need it", Qwen3 1.7B said back "I will
# proceed with the parts..." and called nothing.
NOT_ALLOWED = (
    "The user did not allow {what}. Asking again, or getting the same by another tool, path or "
    "command, will not change that. Answer from what you know and the steps above, and say what "
    "you could not do; only if the rest of the task does not need it, make its next step with a "
    "tool call instead."
)


def _not_allowed(what: str) -> str:
    return NOT_ALLOWED.format(what=what)


STOP_WAIT = 2.0  # seconds a stopped command gets to hand over its last output


RESTART_POLL = 0.1  # seconds between looks at whether the model started again (decision 70)


# A task goes on where it stopped (ChatService.resume): the note before its next step says
# what happened, by what stopped it. Facts only: the calls above say what was done.
RESUMED = {
    "stopped": "The user stopped this task here and now asked to go on with it. Continue the task from where it stopped.",
    "interrupted": "Meitapo was closed while this task ran and is open again. Continue the task from where it stopped.",
    # Why it was started again (the sleep, the GPU) is the user's to read, not the model's:
    # told, Qwen3 1.7B wrote about resuming training after sleep instead of the story it
    # was asked for (decision 70).
    "slept": "[Meitapo] Note from the app: the work above was cut off when the model was started again. "
    "Continue the task from where it stopped.",
}


# What a call cut short by a stop says, by who stopped it: never "the user" when they did not.
STOPPED = {
    "user": "The user stopped the task.",
    # The reason is the user's, on the card (`stopped_by`); told it, the model writes about it.
    "slept": "The task was stopped here.",
}


# Asked once a chat's first request is done (ChatService._name), after the same history,
# so the prompt cache holds: only this note and the name are new tokens.
NAME_ASK = (
    "[Meitapo] Note from the app: the user's list of tasks needs a short name for this conversation. "
    "Their request was: «{request}». Reply with the name only: 2 to 6 words in the language of the "
    "request, saying what it asks for. No label, no quotes, no full stop, no tools."
)


NAME_REQUEST_CHARS = 300  # of the request, quoted in NAME_ASK (the model names it, not its answer)


# Room for a name as long as a title is kept, at a token per character (the worst
# tokenizers on Cyrillic); a reply cut at the limit is not taken.
NAME_TOKENS = TITLE_LENGTH + 16


# Times a task that Meitapo's closing interrupted goes on by itself when Meitapo opens again.
# Bounded: a task that makes the app close (it runs out of memory) must not start forever.
AUTO_RESUMES = 2
