"""What small models do wrong, and what Meitapo does about it: one test per misbehaviour.

Every entry was seen with a real model (or is its obvious sibling). The model here is
scripted to misbehave exactly that way; the test pins Meitapo's answer to it. When an
evaluation run (`meitapo eval`) shows a new way to fail, it gets a test here, so it can
never come back unnoticed. No real model and no network: the whole file runs in seconds.

    misbehaviour                                    Meitapo
    ----------------------------------------------  ---------------------------------------------
    asks the user before looking at anything       opens what the request names; sends it back
    asks the user right after a failed step        sends it back to correct the step
    calls a repair done without doing anything     sends it back once: run, read, fix
    repeats the same step                          does not run it again; it must report or ask
    says it will confirm a fix the failing check   the check runs: it passes, so the task goes on
    already passes; pushed, rewrites everything    to its end and review, not back to work
    (Qwen3 1.7B, py-average)
    repeats a step until the tools are closed,     told once to take another step while they are
    then sees what to do (Qwen3.5 9B)              open; the next repeat closes them
    goes round between commands                    run again, as a command may have changed what
                                                   they see; the same result counts as a repeat
    repeats a write it just made, then believes    the repeat says the file holds that change
    writes are blocked (Gemma 4 12B, DeskFlow)     already and that another change is applied
    (the app) fails inside a task (a defect)       a note says Meitapo itself failed; never silence
    fails step after step                          after MAX_FAILURES told so, its tools still open; the
                                                   next failure ends them: report or ask
    never finishes                                 at the step limit: report or ask
    edits the wrong file (the text is in another  made in the one file that has the text; told
    file, even after being told so)                which; in several files, told all of them
    then overwrites the file it named, unread      refused: only the file written counts as seen
    (the app) a change's record is gone after      the file the call named counts as changed:
    the write                                      the project is still checked
    plans a text file as a program (`python3       a text file is no program: nothing is run,
    hello.txt`); the check fails and the model     the file stays as the user asked
    rewrites it as code (the app, Qwen3 1.7B)
    writes line breaks as \\n (outside strings)    read as line breaks where the file then parses; said
    searches a folder for a path naming that       the pattern also matches the end of the whole
    folder ("src/app.py" in src/)                  path: the file is found
    searches a file's name as text and reads      says what was searched, and that file names
    "no matches" as a missing file                are not searched: find_files finds them by name
    sends the same old_text and new_text for a     told the text is not there, and what is
    line the file does not have
    repeats an edit whose text is in several      refused as a check edit when it would change a
    places, a failed check among them              failed check; otherwise told the lines it is on
    goes round with no sentence end (in words, in  cut as it goes round (by characters); a call
    reasoning, inside a call's arguments)          cut so is not run, and it is told why
    reads a file that is not there                 lists what is there, suggests the close name
    "fixes" with a change that changes nothing     not applied; the model debugs with its tools
    leaks <think> tags                             cut from the answer
    sends broken JSON arguments                    the error goes back; the task goes on
    calls a tool that does not exist               the error goes back; the task goes on
    ends saying nothing                            asked once more in words; then marked, so the
                                                   UI never shows a blank
    ends with only reasoning (gpt-oss calls        asked once more in words
    `answer` again in its own format)
    a step comes out empty (its call was lost;     one more step with the tools open, told what the
    Qwen3 1.7B said "the tools are closed")        step lacked; never "tools are closed"
    re-runs a check after a fix (not a misdeed)    allowed: the files changed in between
    never runs the failing command in a repair     the app runs it and leads the debugging
    names the failing command piped into head     the pipe is dropped: the check's own status
    (its status 0 read as a pass; Qwen3.5 2B)     decides, and the failure is seen
    edits a file it was only asked about           refused when the words and the task's contract
    (Qwen3.5 2B, question-greet)                   both say a question; answered in words
    "edits" with new text equal to the old         refused: nothing would change
    runs the check's command itself, {port} and   refused at once: a placeholder, and no server can be
    all, or starts a server with run_command      left running; a server's failed check is handed
    (Qwen3.5 9B, a preview's fix)                 over without asking for it to be run
    starts a server, takes it for still running   the result says it was stopped with its command,
    (Qwen3.5 9B: 17 steps, no request to it)      and shows the same command with a request (curl)
    undoes its own fix, back to what failed       refused once, told why; the next fix is another
    (a file named "~/…" too)
    puts a file back after a command changed what  not refused: as the surroundings are now, the old
    is around it                                   text may be right
    "fixes" a server into one that serves nothing it served before, so it has to serve: not passed
    writes a tool call as text in its last words   the words it meant are kept, the markup cut
    builds a project nobody described              sent back to ask what and where
    repeats a failed search, then invents results  the repeat gets the failure back; so does the
                                                   note that ends the attempts
    looks at the results again to pick another     allowed once: the earlier result comes back,
    page                                           the task goes on
    ends with a tool call written as text only     asked once more to answer in words
    copies a sentence of an earlier answer into    cut; asked once to answer in its own words
    its last words (Qwen3 1.7B, three times)
    is asked about itself, knows nothing of it     the app tells it: which model, where, how
                                                   fast, and why it runs instead of another
    says a task is done while the user's own       the hook runs at its end: sent back with what
    end-of-task check (a hook) fails               the check printed, a few rounds; then reports
    falls into a loop in its last words (Qwen3     cut at the first repeat, the words before
    1.7B, the same paragraph until stopped)        kept, marked cut; the last words are capped
    starts its words with the tool name and says   both dropped from the words
    the app's language reminder back
    writes its answer inside a call (Gemma 4's own  the text it meant is the answer; the markup,
    format, bare JSON) or <answer> tags            an invented tool result after it, dropped
    writes an empty `answer` call as its reply     asked once more in words
    writes a real tool call as text the server     the app makes the call
    did not parse
    answers a plain question with a tag named      the tag is a call (its text the argument
    after a tool ("<List_dir> /home/meilong        still missing): made; in the last words cut,
    </List_dir>"; Qwen3 1.7B)                      asked once more in words; a tag shown as
                                                   code or named in prose stays
    is refused a call and writes what it will do   the refusal says the fact and the next step
    next instead of answering (Qwen3 1.7B)         (another way, or answer and say what was not
                                                   done); the same note for every kind of call;
                                                   its answer is not judged "going on" (a
                                                   refused call did nothing)
    tells of calls and their results in words,     cut where the calls are first told of; told
    makes none ("Виконую edit_file. Помилка." x20; that nothing ran and nothing came back; once
    Gemma 4 12B)                                   more after each piece of work
    writes a report after each file while its      a report on the way: taken on to the next
    plan is open (Gemma 4 12B, DeskFlow)           step, as often as there was work since; no
                                                   request to judge the words
    "fixes" a failing test by changing a comment   the result says the code runs as before; no
    (Gemma 4 12B, DST test)                        work: the same check is not run again
    says again, as its answer, the words it said   no copy: only answers to earlier requests
    with a refused call (Qwen3 1.7B)               are compared; the note on a copy claims
                                                   nothing about those answers
    writes hundreds of calls in one step (Qwen3    the stream stops past MAX_STEP_CALLS; the
    1.7B: read_file at line 1, 2, 3, ...)          calls before it run, the task goes on
    "fixes" a failing assert by changing the       refused (in the app's repair and in its own
    assert (Qwen3 1.7B: `== 4` -> `== 4.0`)        steps); told the check is right, fix the code
    fixes the run by putting a setting before it   that is how the check runs from then on: run
    (`export PYTHONPATH=. && pytest`), in a        once on its own it passed, and the next check
    command of its own                             ran the old line and failed the same way
    "fixes" a file by writing a short one over it   refused once, told what is thrown away; a fix
    (Qwen3.5 9B, DeskFlow: requirements, 36 -> 9)   that keeps the file's lines is applied
    answers the diagnosis with no cause and give_up  asked again, told so; a second one ends the check
    or with `old` lines the file does not have      (a give_up with its cause is its judgement)
    (three models: 6 and 4 of 81 answers)
    names a check that passes while the fault is     told the command does not show the problem; it
    there (`docker compose ps`; Qwen3.5 9B)         takes the report with its tools
    names a container command as the check         run in the project's folder: tried in a copy, it
    (Qwen3.5 9B, DeskFlow)                         replaced the containers that ran
    takes "Started" for running: looks at `ps`,    the result of the command says which containers
    which leaves the dead containers out, and      fell and the end of their output; the step failed
    goes round (Qwen3.5 9B, DeskFlow)
    takes a container that runs for one that         told that nothing answers on its port, with the end
    works (Qwen3.5 9B, DeskFlow: the app died on    of its output; the step failed when it wrote any
    an import, its reloader ran on)
    takes `docker compose ps` for all there is     the list's result names each service that ended, never
    (Qwen3.5 9B, DeskFlow: the dead worker is not   started or does not answer, how long ago and with what
    in it), in its last check too                  words; a check that only lists them does not pass
    (the app) passes a repair's last check on an   an empty list says that no service has a container; it
    empty list of containers                       fails a repair, and no other task
    installs the package that a wrong address      the end of an output keeps the project's own lines,
    asks for, takes it out, installs it again      and a container's failure says what the compose file
    (Qwen3.5 9B, DeskFlow: psycopg2)               gives the settings that those lines read
    makes a new file with edit_file and an empty   nothing to replace in a file that is not there, or is
    old_text (Qwen3.5 9B, DeskFlow)                empty: new_text is the file
    changes the CMD of a Dockerfile again and      a container's failure says what it ran, and the line of
    again while the compose file's `command:`      the compose file whose `command:` that is
    runs (Qwen3.5 9B, DeskFlow)
    sends command after command into a container   told that `exec` needs one that runs, and the command
    that has ended (Qwen3.5 9B, DeskFlow)          that runs the same in a new container of its image
    (the app) installs on the computer a package   not for a container: the diagnosis sees the compose
    that a container lacks                         file, the manifest and the project's file it names
    reports a service as working that the list     not at work: the result gives the words of the health
    shows `(unhealthy)` (Qwen3.5 9B, DeskFlow)     check that fails, and a last check does not pass
    looks at containers after an edit that they    told that what they wrote is from before the change,
    have not run with (Qwen3.5 9B, DeskFlow)       with the command that starts them again
    repairs the code for what the computer does    told that SELinux keeps the containers from
    (Qwen3.5 9B on Fedora: "permission denied")    reading the mounted folder, and which mount can be
    names a check that takes longer than the       waited for while it is at work; cut off, the model is
    trial's time (a build, a test suite)           told it did not end, not that it passed
    edits a page's template in a repair, then is      the failing check is run again after any file the
    stopped as stuck (Qwen3.5 9B, DeskFlow)         repair changed, a template or compose file too
    installs what a project lacks one package per    an install gives its round back (six at most);
    round (Qwen3.5 9B, DeskFlow: 3 of 4 rounds)     the packages it installed are written into the
                                                   requirements file, an extra (`pydantic[email]`) too
    installs a package the requirements file says    not run: told the comment that names it
    not to (Qwen3.5 9B, DeskFlow)
    installs packages with pip and calls the        the result says the requirements file lacks
    project fixed (Qwen3.5 9B, DeskFlow)            them: pip does not record, a build would
    copies the stand-in of a masked secret into     the edit is made with the file's own secret in its
    its edit (a URL with `[hidden: password]`)      place, which the model does not learn; one that
                                                   loses the stand-in is refused, told what to write
    commits everything with `git add -A` while no   not run: told which files do not belong in a
    .gitignore names the .env and the caches        repository, and that .gitignore names them
    (Qwen3.5 9B, DeskFlow)
    asks the user in words instead of ask_user     words with a question mark are checked (one
    (Gemma 4 after tool_choice "auto")             short request): a question gets its options;
                                                   a closing offer stays an answer
    reasons past the budget of a short structured  asked again with room for the reasoning it
    request (gpt-oss: a plan cut at 700 tokens,    showed; the room is kept for that server
    a check plan cut at 200)
    plans a build in the home folder while the     the plan's folder becomes the one the request
    request names another (Qwen3 1.7B, py-new-wc)  names; a folder inside it is the plan's choice
    describes a build that never happened (after   the note that ends the attempt says why the
    the app's build failed)                        build failed and which files were written
    (a check that cannot be planned)               checked anyway with what the files show; a
                                                   program nobody could start is said to be so
    (the app takes a specification for a repair:   the intent to repair is read from where a long
    its "Errors:" and "if it fails" are            request states it (its opening and closing),
    requirements) and pushes "run and fix"          so the model's question is kept as a question
    announces its next steps and stops ("I am      words in a chat that works on files are checked
    writing the services now... Continuing.",      (the same short request): sent back to make the
    Gemma 4 12B, three times on a long build)      step, again after each step that did something
    writes relative paths in a project's chat      they are taken in the project's folder; a
    (`app/core/config.py` landed in ~/app)         command in its folder before it exists is told
                                                   how to make it
    writes code that cannot run and goes on        the write's result names what the files show
    (Gemma 4 12B: a syntax error, imports of the   is wrong (syntax, modules and names that do not
    project's modules it never wrote, `pass`       exist, `pass` bodies), so it is fixed while the
    bodies)                                        file is in front of the model
    (the app stopped a whole spec after 16 steps   no step count: the task goes on while it makes
    and waited for "continue")                     progress; a task that fills the context has its
                                                   older steps shortened to a line each
    rewrites files whole without reading them,     a task in a project starts from its map (the
    each time with new names, breaking the files   files and what each defines); a file that
    that used the old ones (Gemma 4 12B, DeskFlow:  exists is written whole only after it was read
    53 writes, 1 read)                             in the task (or written by it), unchanged since
    says it writes files and calls nothing ("(I    a finished task is sent back with its last
    am writing app/core/config.py)", Gemma 4 12B   words only, quoted in its facts (not as a turn
    after a history of such words)                 of the model's); words that announced work and
                                                   did none are left out, in the task too
    (the app shortened the chat at every step,     earlier tasks are shortened too, and again only
    earlier tasks filled 10K of 16K; then the      after enough was added; a prompt the server
    server refused a prompt too long)              refuses as too long is shortened and sent again
    goes in circles on a long spec: at each        its plan (update_plan) is kept by the app: said
    "continue" decides the work again, redoes      whole where the task is shortened and when the
    parts, leaves others (DeskFlow)                next request starts; ending with steps open
                                                   sends it back to them (again only after work)
    rewrites its plan step after step instead of   the third update in a row is refused and names
    working                                        the plan's next step
    renames what other files import (DeskFlow:     the change's result names the files that import
    validate_slot -> is_within_opening_hours),     the removed names, with lines: keep the names or
    then rewrites the files that broke             change those files
    writes paths relative to the folder the        outside a project they start in the folder the
    request names (`inventory` after listing       request names, as a shell's current folder
    ~/…/py-multi-part; Qwen3 1.7B), then asks
    announces its next step, and its own reading   words with no question mark ask nothing: sent
    takes the words for a question ("Відкриємо     back as announced work (ask_user stays for a
    файл для редагування."; Qwen3 1.7B)            real question)
    asked to name the chat, says its answer again, the chat keeps the line of its request
    writes a sentence, JSON, a question, names
    a Ukrainian request in English, starts to
    reason or is cut off (Qwen3 1.7B)
    builds a library whose __init__ imports a      a library is loaded as its user would (import
    class from the wrong module (deskflow-mini:    its modules); a wrong import of its own code,
    `from .models import BookingService`; Gemma    relative too, is corrected exactly
    4 12B), and nothing was run to see it
    builds a library that imports fine and fails   a library is also used: the model writes a
    when used (deskflow-mini, Qwen3.5 9B: a        short script from the request that calls it
    method calls `tzinfo.utcnanoseconds()`)        (asserts off: python -O), the app runs and
                                                   debugs it; the script is the model's code
    writes tests that build the same objects in    a write is cut as a loop only when it repeats
    each test, and the write was cut as a loop     whole, unit after unit; code that repeats its
    three times (deskflow-mini, Qwen3.5 9B)        setup is code
    asked for one file, writes the whole project,  an answer cut at the limit that holds the
    a block per file, past the length limit        whole file is that file; a write that fails
    (deskflow-mini, Gemma 4 12B; nothing written,  ends as an error, never left "writing..."
    the card left "writing...")
    writes a file longer than the 3,000 tokens a   an answer cut at the limit goes on where it
    write got (deskflow-mini, Gemma 4 12B: 0 of 9  stopped; the model's context is the limit,
    where the runs around it scored 7)             or a loop
    writes about the app's note instead of the     the note after a restart says what happened to
    task: told the computer slept and the GPU      the work and what to do next; why (the sleep)
    model was restarted, it wrote on resuming      is said to the user, on the cards
    training (Qwen3 1.7B, a story it was writing)
    (the reviewer) calls the fix of the code a     the reviewer is told the task is a repair and
    check runs wrong: "the request asked to fix    the check that showed the problem: the code it
    check_stats.py" (Gemma 4 12B reviewing Qwen3   runs is where the fix belongs
    1.7B's py-average; sent back, it asked the
    user which file to change)
    goes round while explaining a commit (as      the explanation is cut where the repeat starts
    Qwen3 1.7B went round in an answer)           and says that it was
    reads the project's .env to see what the      refused: the name is listed, the content never
    app needs (or searches, edits, copies it)     sent; the sample (.env.example) is named to read
"""

from __future__ import annotations

import asyncio
import itertools
import json
import shlex
import sys
import time
from pathlib import Path

import httpx
import pytest
from scripted import call, cut, run_task, sse, words

from meitapo import running
from meitapo.agent import guided, trial
from meitapo.app import chat as chat_module
from meitapo.app.chat import execution as chat_execution
from meitapo.app.chat import turn as chat_turn
from meitapo.app.chat import Message, ToolCall
from meitapo.app.events import EventBus
from meitapo.app.explainer import Explainer
from meitapo.history import Detail, FileChange


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project" / "src").mkdir(parents=True)
    (home / "project" / "src" / "app.py").write_text("def hello():\n    return 'hi'\n")
    (home / "project" / "src" / "app.h").write_text("int hello(void);\n")
    (home / "project" / "notes.txt").write_text("buy milk\ncall mom\n")
    (home / "project" / ".git").mkdir()
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def kinds(chat, kind: str) -> list[str]:
    return [m.detail.get("reason", "") for m in chat.messages if m.kind == kind]


def test_asks_before_looking(home: Path, tmp_path: Path):
    lazy = call("ask_user", {"question": "Як перевірити програму?"})
    chat, model = run_task(
        home, tmp_path, "що лежить у ~/project?", [sse(lazy), sse(call("answer", {})), words("Там src/ і notes.txt.")]
    )
    opened = chat.messages[1].tool_calls[0]
    assert (opened.name, opened.status) == ("list_dir", "done")  # before the model's first step
    assert "notes.txt" in model.stepped[0]["messages"][-1]["content"]  # so it starts from what is there
    assert kinds(chat, "push") == ["look_first"]
    assert not any(m.kind == "question" for m in chat.messages)
    assert chat.messages[-1].content == "Там src/ і notes.txt."


def test_asks_right_after_a_failed_step(home: Path, tmp_path: Path):
    miss = call("edit_file", {"path": "~/project/notes.txt", "old_text": "buy eggs", "new_text": "x"})
    vague = call("ask_user", {"question": "Вибір: 1. Ви 2. Код", "options": ["Ви", "Код"]})
    chat, _ = run_task(
        home, tmp_path, "що в проекті?", [sse(miss), sse(vague), sse(call("answer", {})), words("Рядка немає.")]
    )
    assert kinds(chat, "push") == ["after_failure"]
    assert not any(m.kind == "question" for m in chat.messages)


def test_calls_a_repair_done_without_doing_anything(home: Path, tmp_path: Path):
    done = call("answer", {})
    chat, model = run_task(home, tmp_path, "виправ помилку в програмі", [sse(done), sse(done), words("Не вийшло.")])
    assert kinds(chat, "push") == ["not_done"]  # once: the second time it may answer
    assert model.stepped[-1]["tool_choice"] == "none"


def test_repeats_the_same_step(home: Path, tmp_path: Path):
    look = call("list_dir", {"path": "~/project"})
    steps = [sse(look)] * (1 + chat_module.MAX_REPEATS + 2) + [words("Там src/.")]  # told once, then stopped
    chat, model = run_task(home, tmp_path, "що в проекті?", steps)
    repeated = chat.messages[2].tool_calls[0]
    assert repeated.status == "error"
    assert "notes.txt" in repeated.output  # the earlier result is given back, not a claim that it worked
    assert kinds(chat, "push") == ["repeated"] and kinds(chat, "stuck") == ["repeat"]  # only after MAX_REPEATS
    assert model.stepped[-1]["tool_choice"] == "none"  # the last move: words
    assert chat.messages[-1].content == "Там src/."


def test_looks_again_after_a_command_changed_something(home: Path, tmp_path: Path):
    """`git status`, `git add`, `git status`: the second look was refused as a repeat, with the result from before the
    `git add` and the words "nothing it reads has changed since". After a command, any look may give something new."""
    count = sse(call("run_command", {"command": "ls | wc -l", "cwd": "~/project"}))
    listed = sse(call("list_dir", {"path": "~/project"}))
    make = sse(call("run_command", {"command": "touch new.txt", "cwd": "~/project"}))
    chat, _ = run_task(home, tmp_path, "що в ~/project?", [count, listed, make, count, listed, words("Є new.txt.")])
    made = [c for m in chat.messages for c in m.tool_calls if not c.app]
    assert [c.status for c in made] == ["done"] * 5
    assert made[0].output != made[3].output and "new.txt" in made[4].output
    assert kinds(chat, "stuck") == kinds(chat, "push") == []


def test_goes_round_between_commands_that_give_the_same(home: Path, tmp_path: Path):
    """What may be run again is not endless: the same result as before is a repeat, whatever ran between."""
    one = sse(call("run_command", {"command": "echo one", "cwd": "~/project"}))
    two = sse(call("run_command", {"command": "echo two in 0.12 s", "cwd": "~/project"}))
    chat, model = run_task(home, tmp_path, "перевір ~/project", [one, two] * 6 + [words("Нового нема.")])
    assert kinds(chat, "push") == ["repeated"] and kinds(chat, "stuck") == ["repeat"]
    assert len([c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]) <= 6


def test_is_told_once_to_take_another_step_before_the_tools_close(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): it asked `docker compose ps` three times, the tools were closed, and its first
    thought then was the right next step, which it could not take any more: read the logs. It is told once, with the
    tools open; only the next repeat closes them."""
    look = sse(call("list_dir", {"path": "~/project"}))
    read = sse(call("read_file", {"path": "~/project/notes.txt"}))
    steps = [look] * (1 + chat_module.MAX_REPEATS) + [read, words("Там buy milk.")]
    chat, _ = run_task(home, tmp_path, "що в проекті?", steps)
    assert kinds(chat, "push") == ["repeated"] and kinds(chat, "stuck") == []
    assert chat.messages[-1].content == "Там buy milk."


def test_repeats_a_write_it_just_made(home: Path, tmp_path: Path):
    """Gemma 4 12B (DeskFlow) wrote a file, then the same content again. Told only "not run
    again" with the earlier "Changed (+4 -1 lines)", it said the system blocks writes and
    spent the rest of the task working around that (edits that add a comment)."""
    write = call("write_file", {"path": "~/project/b.py", "content": "B = 2\n"})
    other = call("write_file", {"path": "~/project/b.py", "content": "B = 3\n"})
    steps = [sse(write), sse(write), sse(other), words("B = 3.")]
    chat, _ = run_task(home, tmp_path, "створи ~/project/b.py з B = 3", steps)
    calls = [c for m in chat.messages for c in m.tool_calls if c.name == "write_file"]
    first, again, changed = calls
    assert again.status == "error" and again.change is None  # nothing written twice
    assert "~/project/b.py" in again.output and first.output in again.output  # where, and what it gave
    assert again.output != chat_module.REPEATED.format(earlier=first.output)  # not the bare refusal of a read
    assert changed.status == "done" and (home / "project" / "b.py").read_text() == "B = 3\n"


def test_fails_step_after_step(home: Path, tmp_path: Path):
    misses = [sse(call("read_file", {"path": f"~/project/nope{i}.txt"})) for i in range(chat_module.MAX_FAILURES + 1)]
    chat, model = run_task(home, tmp_path, "що в проекті?", [*misses, sse(call("answer", {})), words("Файлів немає.")])
    assert kinds(chat, "push") == ["failures"] and kinds(chat, "stuck") == ["failures"]  # told once, then it ends
    assert chat.messages[-1].content == "Файлів немає."


def test_finds_the_step_that_works_after_some_that_failed(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow), twice: a start that showed the next error and two edits copied inexactly were three
    failures, and its tools were closed. Its next thought was the right step ("write the whole file")."""
    app = home / "project" / "src" / "app.py"
    misses = [sse(call("read_file", {"path": f"~/project/nope{i}.txt"})) for i in range(2 * chat_module.MAX_FAILURES)]
    right = [sse(call("write_file", {"path": f"~/project/new{i}.py", "content": f"N = {i}\n"})) for i in range(2)]
    three = chat_module.MAX_FAILURES
    chat, model = run_task(
        home, tmp_path, "створи в проекті new0.py і new1.py",
        [*misses[:three], right[0], *misses[three:], right[1], words("Створено обидва файли.")],
        trusted=(("project", "auto"),),
    )  # fmt: skip
    assert kinds(chat, "stuck") == []
    assert kinds(chat, "push").count("failures") == 2  # a step that worked between them: told again
    assert all((app.parents[1] / f"new{i}.py").exists() for i in range(2))


def test_never_finishes(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(chat_turn, "MAX_STEPS", 4)  # where the loop reads it
    reads = [sse(call("read_file", {"path": path})) for path in ("~/project/notes.txt", "~/project/src/app.py")]
    chat, model = run_task(
        home, tmp_path, "що в проекті?",
        [*reads, sse(call("list_dir", {"path": "~/project"})), sse(call("answer", {})), words("Підсумок.")],
    )  # fmt: skip
    assert kinds(chat, "stuck") == ["step_limit"]
    assert model.stepped[-1]["tool_choice"] == "none"
    assert chat.messages[-1].content == "Підсумок."


def test_edits_the_wrong_file(home: Path, tmp_path: Path):
    wrong = call("edit_file", {"path": "~/project/src/app.h", "old_text": "def hello():", "new_text": "def hi():"})
    chat, model = run_task(home, tmp_path, "що в проекті?", [sse(wrong), sse(call("answer", {})), words("Ок.")])
    told = model.stepped[1]["messages"][-1]["content"]
    assert "it is in ~/project/src/app.py, so that file was changed" in told
    assert (home / "project" / "src" / "app.py").read_text().startswith("def hi():")



def test_edits_the_wrong_file_then_overwrites_it_unread(home: Path, tmp_path: Path):
    """The edit went to the file that has the text (app.py): the file the call named
    (app.h) was not read and not written, so overwriting it whole is still refused."""
    wrong = call("edit_file", {"path": "~/project/src/app.h", "old_text": "def hello():", "new_text": "def hi():"})
    blind = call("write_file", {"path": "~/project/src/app.h", "content": "int hi(void);\n"})
    before = (home / "project" / "src" / "app.h").read_text()
    chat, model = run_task(home, tmp_path, "що в проекті?", [sse(wrong), sse(blind), sse(call("answer", {})), words("Ок.")])
    assert (home / "project" / "src" / "app.h").read_text() == before


def test_writes_line_breaks_as_backslash_n(home: Path, tmp_path: Path):
    """Qwen3 1.7B (py-multi-part): edit_file's new_text held "\\n" for its line breaks.
    The file got one line with backslashes in it, a syntax error; the repair repeated the
    escaping and was refused as "the same as old_text". The app reads them as the breaks
    they are, says so (after the user approved the change, too), and keeps a "\\n" that
    is a string's own."""
    edit = call("edit_file", {
        "path": "~/project/src/app.py", "old_text": "def hello():\n    return 'hi'",
        "new_text": "def hello():\\n    print(\"a\\nb\")\\n    return 'hi'",
    })  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "що в проекті?", [sse(edit), sse(call("answer", {})), words("Ок.")],
        trusted=(("project", "read"),), decide="approve",
    )  # fmt: skip
    assert (home / "project" / "src" / "app.py").read_text() == "def hello():\n    print(\"a\\nb\")\n    return 'hi'\n"
    told = model.stepped[1]["messages"][-1]["content"]
    assert "taken as line breaks" in told and told.index("taken as line breaks") < told.index("Changed")


def test_repairs_a_file_it_broke_with_backslash_n(home: Path, tmp_path: Path):
    """The broken line is in the file already; the model's repair is the same text again
    (old_text and new_text both with "\\n"): the new one is read with real breaks."""
    broken = "def hello():\\n    return 'hi'\n"
    (home / "project" / "src" / "app.py").write_text(broken)
    same = "def hello():\\n    return 'hi'"
    repair = call("edit_file", {"path": "~/project/src/app.py", "old_text": same, "new_text": same})
    run_task(home, tmp_path, "що в проекті?", [sse(repair), sse(call("answer", {})), words("Ок.")])
    assert (home / "project" / "src" / "app.py").read_text() == "def hello():\n    return 'hi'\n"


def test_finds_a_file_by_a_path_that_names_the_folder_it_searched(home: Path, tmp_path: Path):
    """Qwen3 1.7B (py-multi-part) searched ~/project/src for "src/app.py": it was told
    "no files found" for a file that is there, and asked the user whether to create it."""
    search = call("find_files", {"pattern": "src/app.py", "path": "~/project/src"})
    absolute = call("find_files", {"pattern": "~/project/src/*.py", "path": "~/project"})
    chat, model = run_task(home, tmp_path, "що в проекті?", [sse(search), sse(absolute), sse(call("answer", {})), words("Ок.")])
    assert model.stepped[1]["messages"][-1]["content"] == "~/project/src/app.py"
    assert model.stepped[2]["messages"][-1]["content"] == "~/project/src/app.py"


def test_searches_a_file_name_as_text_and_takes_the_file_for_missing(home: Path, tmp_path: Path):
    """Qwen3 1.7B (py-average) searched ~/project/src for "check_stats.py" as text: no line
    holds it, and it was told only "no matches", took the file for missing, and said so. It
    is told what was searched, and that file names are not searched."""
    search = call("search_files", {"text": "app.py", "path": "~/project/src"})
    chat, model = run_task(home, tmp_path, "що в проекті?", [sse(search), sse(call("answer", {})), words("Ок.")])
    told = model.stepped[1]["messages"][-1]["content"]
    assert 'no line in ~/project/src contains "app.py"' in told and "find_files" in told


def test_sends_the_same_text_for_a_line_the_file_does_not_have(home: Path, tmp_path: Path):
    """Qwen3 1.7B (py-multi-part): old_text and new_text both "def load_items():", a line
    the file does not have; told only "the same as old_text", it sent it three times. It is
    told the text is not there, and what is."""
    same = call("edit_file", {"path": "~/project/src/app.py", "old_text": "def hello(name):", "new_text": "def hello(name):"})
    chat, model = run_task(home, tmp_path, "що в проекті?", [sse(same), sse(call("answer", {})), words("Ок.")])
    told = model.stepped[1]["messages"][-1]["content"]
    assert "not found" in told and "def hello():" in told

def test_reads_a_file_that_is_not_there(home: Path, tmp_path: Path):
    guess = call("read_file", {"path": "~/project/src/apps.py"})
    chat, model = run_task(home, tmp_path, "що в проекті?", [sse(guess), sse(call("answer", {})), words("Ок.")])
    told = model.stepped[1]["messages"][-1]["content"]
    assert "~/project/src/ has: app.h, app.py" in told and "Did you mean ~/project/src/app.py?" in told


def test_fixes_with_a_change_that_changes_nothing(home: Path, tmp_path: Path):
    program = "import sys\nsys.exit('boom')\n"
    plan = {"folder": "~/tool", "files": [{"path": "main.py", "purpose": "the tool"}],
            "start": f"{shlex.quote(sys.executable)} main.py", "kind": "program"}  # fmt: skip
    same = {"cause": "It exits with boom.", "action": "edit_file", "path": "main.py", "old": "",
            "new": program, "content": "", "command": ""}  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Програма завершується з помилкою boom.")],
        guided=[json.dumps(plan), program, json.dumps(same), json.dumps(same)],
    )  # fmt: skip
    diagnoses = [m for m in chat.messages if m.kind == "diagnosis"]
    assert len(diagnoses) == 2  # the first no-op fix gets one more round; the second ends it
    diagnosis = diagnoses[0]
    assert diagnosis.detail["action"] == "edit_file" and diagnosis.detail["outcome"] == "no_change"
    assert "boom" in diagnosis.detail["error"] and diagnosis.detail["command"].endswith("main.py")
    assert kinds(chat, "handoff") == ["no_change"]
    handoff = next(m for m in chat.messages if m.kind == "handoff")
    assert model.stepped[0]["messages"][-1]["content"] == handoff.content and "boom" in handoff.content
    assert chat.messages[-1].content == "Програма завершується з помилкою boom."


def test_the_handoff_names_the_settings_the_failing_code_reads(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): the server would not start, and the cause was the URL in `.env`, which the
    model never saw: it installed packages one after another, and rewrote the project's requirements. The handoff
    now tells which settings the failing file reads, with the values of the project's sample."""
    program = "import os\nurl = os.getenv('DB_URL')\nraise RuntimeError('cannot connect to ' + str(url))\n"
    (home / "tool").mkdir()
    (home / "tool" / ".env.example").write_text("DB_URL=postgresql://deskflow@localhost/db\n")
    plan = {"folder": "~/tool", "files": [{"path": "main.py", "purpose": "the tool"}],
            "start": f"{shlex.quote(sys.executable)} main.py", "kind": "program"}  # fmt: skip
    same = {"cause": "It cannot connect.", "action": "edit_file", "path": "main.py", "old": "",
            "new": program, "content": "", "command": ""}  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Не вдалося підключитись.")],
        guided=[json.dumps(plan), program, json.dumps(same), json.dumps(same)],
    )  # fmt: skip
    handoff = next(m for m in chat.messages if m.kind == "handoff")
    assert "DB_URL" in handoff.content and "postgresql://deskflow@localhost/db" in handoff.content
    assert model.stepped[0]["messages"][-1]["content"] == handoff.content


def test_a_fix_that_throws_away_most_of_a_file_is_refused(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): to fix a server that would not start, the diagnosis wrote a whole new
    requirements.txt of nine lines over the project's thirty-six (pinned versions and the comments gone), then a
    newer framework broke every page. A fix that would replace most of a file with a little is refused, told how
    many lines would go; the next round edits the lines that are wrong."""
    defs = "".join(f"def f{n}():\n    return {n}\n\n" for n in range(8))
    program = f"import sys\n\n{defs}total = f1() + f2()\nsys.exit('boom')\n"
    plan = {"folder": "~/tool", "files": [{"path": "main.py", "purpose": "the tool"}],
            "start": f"{shlex.quote(sys.executable)} main.py", "kind": "program"}  # fmt: skip
    rewrite = {"cause": "Start over.", "action": "create_file", "path": "main.py", "old": "",
               "new": "", "content": "print('ok')\n", "command": ""}  # fmt: skip
    edit = {"cause": "It exits with boom.", "action": "edit_file", "path": "main.py", "old": "sys.exit('boom')",
            "new": "print(total)", "content": "", "command": ""}  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Готово.")],
        guided=[json.dumps(plan), program, json.dumps(rewrite), json.dumps(edit)],
    )  # fmt: skip
    diagnoses = [m for m in chat.messages if m.kind == "diagnosis"]
    assert [d.detail.get("outcome", "") for d in diagnoses] == ["shrinks", ""]
    text = (home / "tool" / "main.py").read_text()
    assert "def f7()" in text and "print(total)" in text and "boom" not in text  # the file kept, one line fixed


def test_a_fix_that_names_a_masked_secret_is_applied_around_it(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): the diagnosis was shown `...:[hidden: password]@localhost/...` and wrote the
    stand-in into `old` and `new`; the file holds the secret, so the right fix (`postgresql+asyncpg`) was "cannot be
    applied", and it came in the last round. The app changes the text before the stand-in; the secret stays."""
    program = (
        "import sys\nURL = 'db://app:Zq81xk2LmP@host/x'\n"
        "sys.exit(0 if URL.startswith('db+async://') else 'the driver is not async')\n"
    )
    plan, rest = _diagnosis(program)
    fix = json.dumps({**rest, "cause": "The driver must be async.", "action": "edit_file",
                      "old": "URL = 'db://app:[hidden: password]@host/x'",
                      "new": "URL = 'db+async://app:[hidden: password]@host/x'"})  # fmt: skip
    chat, _ = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Готово.")], guided=[json.dumps(plan), program, fix],
    )  # fmt: skip
    text = (home / "tool" / "main.py").read_text()
    assert "URL = 'db+async://app:Zq81xk2LmP@host/x'" in text and "[hidden" not in text
    assert [m.detail.get("outcome", "") for m in chat.messages if m.kind == "diagnosis"] == [""]
    assert kinds(chat, "handoff") == []


def _no_setup(monkeypatch: pytest.MonkeyPatch) -> None:
    """The python toolchain with a setup that does nothing: a test never installs from the network."""
    from meitapo.agent import toolchains

    real = toolchains.detect
    monkeypatch.setattr(toolchains, "detect", lambda files: (c := real(files)) and c.model_copy(update={"setup": "true"}))


def _install_plan(program: str) -> tuple[dict, dict]:
    plan = {"folder": "~/tool", "files": [{"path": "requirements.txt", "purpose": "dependencies"},
                                         {"path": "main.py", "purpose": "the tool"}],
            "start": f"{shlex.quote(sys.executable)} main.py", "kind": "program"}  # fmt: skip
    return plan, {"path": "", "old": "", "new": "", "content": "", "cause": "A package is missing."}


def test_a_package_the_diagnosis_installs_is_recorded_in_the_requirements_file(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Seen with Qwen3.5 9B (DeskFlow): the diagnosis installed email-validator, jinja2 and psycopg2-binary with
    `pip install`, and the check passed or went on; the requirements file listed none of them, so the container's
    build installed an app that could not start. pip does not record: the app does, as it does for its own installs."""
    _no_setup(monkeypatch)
    program = "import sys\nimport os\nsys.exit(0 if os.path.exists('ready.flag') else 'jinja2 is missing')\n"
    plan, rest = _install_plan(program)
    install = json.dumps({**rest, "action": "run_command", "command": "touch ready.flag && echo pip install jinja2"})
    chat, _ = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Готово.")],
        guided=[json.dumps(plan), "# dependencies\n", program, install],
    )  # fmt: skip
    assert (home / "tool" / "requirements.txt").read_text() == "# dependencies\njinja2\n"
    assert kinds(chat, "handoff") == []


def test_a_package_the_requirements_file_sets_aside_is_not_installed(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Seen with Qwen3.5 9B (DeskFlow): the requirements file said `# psycopg2-binary must NOT be installed`; the
    diagnosis installed it, and the app wrote it into the file under that line. A package that is not listed but
    named in a comment there was decided on: it is not installed, and the next answer is told the line."""
    _no_setup(monkeypatch)
    program = "import sys\nsys.exit('psycopg2 is missing')\n"
    plan, rest = _install_plan(program)
    listed = "asyncpg\n# psycopg2-binary must NOT be installed\n"
    install = json.dumps({**rest, "action": "run_command", "command": "touch ran.flag && echo pip install psycopg2-binary"})
    edit = json.dumps({**rest, "action": "edit_file", "path": "main.py", "old": "sys.exit('psycopg2 is missing')", "new": "print('ok')"})
    chat, model = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Готово.")], guided=[json.dumps(plan), listed, program, install, edit],
    )  # fmt: skip
    assert (home / "tool" / "requirements.txt").read_text() == listed and not (home / "tool" / "ran.flag").exists()
    assert [m.detail.get("outcome", "") for m in chat.messages if m.kind == "diagnosis"] == ["no_fix", ""]
    asked = [r["messages"][-1]["content"].split("Already tried")[1] for r in model.requests
             if "Already tried in this check" in r["messages"][-1]["content"]]  # fmt: skip
    assert asked and "# psycopg2-binary must NOT be installed" in asked[0]
    assert kinds(chat, "handoff") == []


def test_installing_what_is_missing_does_not_use_up_the_rounds(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Seen with Qwen3.5 9B (DeskFlow): a project that lacked three packages used three of the four rounds on
    installing them one by one, and the round that named the real fault was the last: it ended as "out of
    rounds". An install is the same cheap, bounded step each time, whatever it installs: it gives its round back."""
    _no_setup(monkeypatch)
    names = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta"]
    program = (
        f"import sys, os\nfor name in {names!r}:\n"
        "    if not os.path.exists(f'{name}.flag'):\n"
        "        sys.exit(f'package {name} is missing')\n"
    )
    plan, rest = _install_plan(program)
    installs = [
        json.dumps({**rest, "action": "run_command", "command": f"touch {name}.flag && echo pip install {name}"})
        for name in names
    ]
    chat, _ = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Готово.")],
        guided=[json.dumps(plan), "# dependencies\n", program, *installs],
    )  # fmt: skip
    assert kinds(chat, "handoff") == []
    assert len([m for m in chat.messages if m.kind == "diagnosis"]) == 6


def _diagnosis(program: str) -> tuple[dict, dict]:
    plan = {"folder": "~/tool", "files": [{"path": "main.py", "purpose": "the tool"}],
            "start": f"{shlex.quote(sys.executable)} main.py", "kind": "program"}  # fmt: skip
    return plan, {"path": "main.py", "old": "", "new": "", "content": "", "command": ""}


def test_a_diagnosis_that_says_nothing_is_asked_again(home: Path, tmp_path: Path):
    """The diagnosis answered {"cause": "", "action": "give_up"}, with no reason, in 6 of 81 saved answers (Qwen3
    1.7B, Qwen3.5 9B, Gemma 4 12B), once for a failure in the project's own template (DeskFlow). Each ended the
    check at once and left the rest to the model's own loop. An answer with no cause and no action is not
    a judgement that nothing can be done from here: the round is asked again, with that fact among what
    was tried; a second one ends it (a give_up with a cause is the model's judgement and ends it)."""
    program = "import sys\nsys.exit('boom')\n"
    plan, rest = _diagnosis(program)
    nothing = json.dumps({"cause": "", "action": "give_up", **rest})
    edit = json.dumps({**rest, "cause": "It exits with boom.", "action": "edit_file", "old": "sys.exit('boom')", "new": "print('ok')"})
    chat, model = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Готово.")], guided=[json.dumps(plan), program, nothing, edit],
    )  # fmt: skip
    diagnoses = [m for m in chat.messages if m.kind == "diagnosis"]
    assert [d.detail.get("outcome", "") for d in diagnoses] == ["no_fix", ""]
    assert kinds(chat, "handoff") == []
    assert "print('ok')" in (home / "tool" / "main.py").read_text()
    asked = [r["messages"][-1]["content"] for r in model.requests if "Already tried in this check" in r["messages"][-1]["content"]]
    assert asked and "give_up" in asked[0]


def test_a_diagnosis_that_says_nothing_twice_ends_the_check(home: Path, tmp_path: Path):
    program = "import sys\nsys.exit('boom')\n"
    plan, rest = _diagnosis(program)
    nothing = json.dumps({"cause": "", "action": "give_up", **rest})
    chat, _ = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Не вийшло.")], guided=[json.dumps(plan), program, nothing, nothing],
    )  # fmt: skip
    assert len([m for m in chat.messages if m.kind == "diagnosis"]) == 2
    assert kinds(chat, "handoff") == ["no_fix"]


def test_a_fix_with_lines_the_file_does_not_have_is_asked_again(home: Path, tmp_path: Path):
    """An edit_file whose `old` lines are not in the file (4 of 81 saved answers: Qwen3 1.7B, Qwen3.5 9B) ended the check as "cannot be applied", and the model's own loop took over. The first one gets
    another round, told which file's lines were not found."""
    program = "import sys\nsys.exit('boom')\n"
    plan, rest = _diagnosis(program)
    wrong = json.dumps({**rest, "cause": "It exits with boom.", "action": "edit_file", "old": "sys.exit('bang')", "new": "print('ok')"})
    right = json.dumps({**rest, "cause": "It exits with boom.", "action": "edit_file", "old": "sys.exit('boom')", "new": "print('ok')"})
    chat, model = run_task(
        home, tmp_path, "створи програму у ~/tool",
        steps=[sse(call("answer", {})), words("Готово.")], guided=[json.dumps(plan), program, wrong, right],
    )  # fmt: skip
    assert [m.detail.get("outcome", "") for m in chat.messages if m.kind == "diagnosis"] == ["no_fix", ""]
    assert kinds(chat, "handoff") == [] and "print('ok')" in (home / "tool" / "main.py").read_text()
    asked = [r["messages"][-1]["content"] for r in model.requests if "Already tried in this check" in r["messages"][-1]["content"]]
    assert asked and "edit_file main.py" in asked[0] and "sys.exit('bang')" not in asked[0].split("Already tried")[0]


def test_a_repair_that_only_changed_the_environment_is_checked_again(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): after the app handed the failing server to it, it only installed and
    removed packages, changed no file, and answered "the server can start now": nothing started it, because the
    app checked only a task that changed code. A repair whose check is known is checked again at its end when the
    model ran a command, files changed or not."""
    tool = home / "tool"
    tool.mkdir()
    (tool / "main.py").write_text("import os, sys\nsys.exit(0 if os.path.exists('ready.flag') else 'not ready')\n")
    command = f"{shlex.quote(sys.executable)} main.py"
    fix = call("run_command", {"command": "touch ready.flag", "cwd": "~/tool"})
    chat, _ = run_task(
        home, tmp_path, "У ~/tool програма падає. Виправ.",
        steps=[sse(fix), words("Готово: прапорець створено.")],
        guided=[json.dumps({"command": command}), _GIVE_UP],
        trusted=(("tool", "auto"),),
    )  # fmt: skip
    checks = [c for m in chat.messages for c in m.tool_calls if c.app and c.command is not None and "main.py" in c.command.command]
    assert [c.status for c in checks] == ["error", "done"]  # it failed, and it was run again after the model's command
    assert kinds(chat, "stuck") == []


def test_a_check_that_passes_at_once_leaves_the_report_to_the_model(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): asked why two containers do not start, it named `docker compose ps` as the
    command that shows the problem. That lists nothing and exits 0: the check "passed", and the task ended in 18
    seconds with nothing done. A check that passes before anything was changed does not show what the user reports:
    the model is told so and takes the report with its tools."""
    tool = home / "tool"
    tool.mkdir()
    (tool / "status.py").write_text("print('NAME  STATUS')\n")
    (tool / "main.py").write_text("import sys\nsys.exit('boom')\n")
    command = f"{shlex.quote(sys.executable)} status.py"
    fix = call("edit_file", {"path": "~/tool/main.py", "old_text": "sys.exit('boom')", "new_text": "print('ok')"})
    chat, model = run_task(
        home, tmp_path, "У ~/tool програма main.py падає. Виправ.",
        steps=[sse(fix), words("Виправив main.py.")],
        guided=[json.dumps({"command": command}),
                json.dumps({"start": f"{shlex.quote(sys.executable)} main.py", "kind": "program"})],
        trusted=(("tool", "auto"),),
    )  # fmt: skip
    (note,) = [m for m in chat.messages if m.kind == "not_shown"]
    assert note.detail == {"command": command}
    assert command in model.stepped[0]["messages"][-1]["content"]  # told which command, before its first step
    assert "print('ok')" in (tool / "main.py").read_text()
    assert chat.messages[-1].content == "Виправив main.py."


def test_checks_containers_where_they_are(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): `docker compose up -d --build` was tried in a temporary copy of the project.
    The engine works outside any copy: the trial of a project whose containers ran replaced them with ones mounted on
    the copy, which was then deleted. Such a command runs in the project's own folder, as the user would run it."""
    tool, bin_dir = home / "tool", home / "tool" / "bin"
    bin_dir.mkdir(parents=True)
    (tool / "docker-compose.yml").write_text("services: {}\n")
    (bin_dir / "podman").write_text("#!/bin/sh\npwd\ngrep -q fixed docker-compose.yml || { echo 'Error: no services'; exit 1; }\n")
    (bin_dir / "podman").chmod(0o755)
    command = f"PATH={shlex.quote(str(bin_dir))}:$PATH; podman compose up -d"
    edit = json.dumps({"cause": "no services", "action": "edit_file", "path": "docker-compose.yml", "old": "services: {}",
                       "new": "services: {fixed: {}}", "content": "", "command": ""})  # fmt: skip
    chat, _ = run_task(
        home, tmp_path, "У ~/tool контейнери не запускаються. Виправ.", steps=[words("Тепер запускаються.")],
        guided=[json.dumps({"command": command}), edit], trusted=(("tool", "auto"),),
    )  # fmt: skip
    ran = [c for m in chat.messages for c in m.tool_calls if c.command is not None]
    assert [(c.name, c.status) for c in ran] == [("run_command", "error"), ("run_command", "done")]
    assert all(str(tool) in c.output for c in ran)  # in the folder itself, not in a copy
    assert chat.messages[-1].content == "Тепер запускаються."


class _Containers:
    """What `running.Watcher.after_start` would see once a command of the engine has ended. They were started ten minutes
    ago, and run with the compose file as it was when they were last started."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.asked: list[Path] = []
        self.now = self._started(time.time() - 600)

    def after_start(self, folder: Path, since: float, asks: running.Asks | None = None, **_: object) -> running.Started:
        self.asked.append(folder)
        if asks is None or asks.up:
            self.now = self._started(since + 1)
            return self.now
        return self.now.model_copy(update={"started": (), "watched": 0.0})

    def _started(self, since: float) -> running.Started:
        worker = running.Container(
            engine="podman", id="a" * 64, name="tool-worker-1", image="tool", service="worker", state="exited", running=False,
            health="", listens=(), started=since, ended=since + 1, exit_code=2,
        )  # fmt: skip
        db = worker.model_copy(update={"service": "db", "state": "running", "running": True, "exit_code": 0})
        if "arq run" in (self.folder / "compose.yml").read_text():
            fell = ((worker, "Usage: arq WORKER\nError: unexpected argument\n"),)
            return running.Started(up=(db,), fell=fell, last={worker.id: worker.ended}, started=(worker.id,))
        worker = worker.model_copy(update={"state": "running", "running": True, "exit_code": 0})
        return running.Started(up=(db, worker), started=(worker.id,))


def _engine(home: Path) -> tuple[Path, str]:
    """A project with a compose file and an engine that starts whatever it says; its folder and the command."""
    tool = home / "tool"
    (tool / "bin").mkdir(parents=True)
    (tool / "compose.yml").write_text("services:\n  worker:\n    command: arq run worker\n")
    (tool / "bin" / "podman").write_text(
        "#!/bin/sh\ncase $2 in ps) echo 'NAME      IMAGE     COMMAND';; *) echo Container worker Started;; esac\n"
    )
    (tool / "bin" / "podman").chmod(0o755)
    return tool, f"PATH={shlex.quote(str(tool / 'bin'))}:$PATH; podman compose up -d"


def test_starts_containers_that_fall_at_once(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): `docker compose up -d` said "Started" for four containers and exited 0; two were
    dead a second later. The model looked at `docker compose ps`, which leaves the dead ones out, and went round."""
    tool, command = _engine(home)
    up = call("run_command", {"command": command, "cwd": "~/tool"})
    fix = call("edit_file", {"path": "~/tool/compose.yml", "old_text": "arq run worker", "new_text": "arq worker"})
    chat, _ = run_task(
        home, tmp_path, "запусти контейнери в ~/tool", [sse(up), sse(fix), sse(up), words("Працюють.")],
        trusted=(("tool", "auto"),), containers=_Containers(tool),
    )  # fmt: skip
    first, again = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert first.status == "error" and "worker" in first.output and "Error: unexpected argument" in first.output
    assert again.status == "done" and "unexpected argument" not in again.output


def test_takes_a_list_of_what_runs_for_all_there_is(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): `docker compose ps` listed three services "Up". It leaves out the fourth, which
    had ended, and the model took the list for the whole. After a change of a file the same look is of containers that
    have not run with it: read as "the fix did not help", it would start the model on another one."""
    tool, command = _engine(home)
    look = call("run_command", {"command": command.replace("up -d", "ps"), "cwd": "~/tool"})
    up = call("run_command", {"command": command, "cwd": "~/tool"})
    fix = call("edit_file", {"path": "~/tool/compose.yml", "old_text": "arq run worker", "new_text": "arq worker"})
    chat, _ = run_task(
        home, tmp_path, "що з контейнерами в ~/tool? полагодь", [sse(look), sse(fix), sse(look), sse(up), sse(look), words("Працюють.")],
        trusted=(("tool", "auto"),), containers=_Containers(tool),
    )  # fmt: skip
    first, changed, started, last = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert [c.status for c in (first, changed, started, last)] == ["done"] * 4  # a look that shows a fault has not failed
    assert "worker" in first.output and "10 min ago" in first.output and "Error: unexpected argument" in first.output
    assert "compose.yml" not in first.output and "compose.yml" in changed.output
    assert "podman compose up -d --build --force-recreate worker" in changed.output  # starts it whatever was changed
    assert "Running: db, worker." in started.output and "[Meitapo]" not in last.output  # all work: the list says it


def test_a_line_that_also_starts_containers_says_how_they_are(home: Path, tmp_path: Path):
    """`make up && docker compose ps`: the words of the line do not say that it started any, the containers do."""
    tool, command = _engine(home)
    (tool / "compose.yml").write_text("services: {}\n")

    class Made(_Containers):
        def after_start(self, folder: Path, since: float, asks: running.Asks | None = None, **_: object) -> running.Started:
            assert asks is not None and not asks.up and not asks.only
            return self._started(since + 1)

    line = call("run_command", {"command": f"python3 -c pass && {command.replace('up -d', 'ps')}", "cwd": "~/tool"})
    chat, _ = run_task(home, tmp_path, "запусти контейнери в ~/tool", [sse(line), words("Працюють.")],
                       trusted=(("tool", "auto"),), containers=Made(tool))  # fmt: skip
    (ran,) = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert ran.status == "done" and "Running: db, worker." in ran.output


def test_a_list_of_what_runs_is_no_passed_check(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): the last check of a task was `docker compose ps`. It passed with one service dead and
    nothing answering in another, and the report did not say so. The list shows the containers as they are, so the model
    is handed the fault at once: run again after a fix in a file, it would say that the fix did nothing."""
    tool, command = _engine(home)
    look = command.replace("up -d", "ps")
    up = call("run_command", {"command": command, "cwd": "~/tool"})
    fix = call("edit_file", {"path": "~/tool/compose.yml", "old_text": "arq run worker", "new_text": "arq worker"})
    request, trusted = "У ~/tool контейнери не запускаються. Виправ.", (("tool", "auto"),)
    chat, _ = run_task(
        home, tmp_path, request, [sse(fix), sse(up), words("Готово."), words("Тепер працюють.")],
        guided=[json.dumps({"command": look})], trusted=trusted, containers=_Containers(tool),
    )  # fmt: skip
    assert chat.messages[-1].content == "Тепер працюють."
    ran = [(c.app, c.status) for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert ran == [(True, "error"), (False, "done"), (True, "done")] and kinds(chat, "diagnosis") == []
    (note,) = [m for m in chat.messages if m.kind == "handoff"]
    assert note.detail["reason"] == "services" and "Error: unexpected argument" in note.content
    assert "start" in note.content and kinds(chat, "stuck") == []

    # It changes the file and never starts the containers with it: the end of the task says that they do not work.
    (tool / "compose.yml").write_text("services:\n  worker:\n    command: arq run worker\n")
    more = call("edit_file", {"path": "~/tool/compose.yml", "old_text": "services:", "new_text": "name: tool\nservices:"})
    chat, _ = run_task(
        home, tmp_path, request, [sse(fix), words("Готово."), sse(more), words("Готово."), words("worker не працює.")],
        guided=[json.dumps({"command": look})], trusted=trusted, containers=_Containers(tool),
    )  # fmt: skip
    ran = [(c.app, c.status) for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert ran == [(True, "error")] * 3 and chat.messages[-1].content == "worker не працює."
    assert [m.detail["reason"] for m in chat.messages if m.kind == "stuck"] == ["check_failed"]


def test_reports_a_service_whose_health_check_fails_as_working(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): "App works", with `(unhealthy)` beside it in the list. The check in its Dockerfile
    needs a package that the image has not. The last check says so, in the words of the health check."""
    tool, command = _engine(home)
    said = "Traceback (most recent call last):\nModuleNotFoundError: No module named 'requests'\n"

    class Unwell(_Containers):
        def _started(self, since: float) -> running.Started:
            came = super()._started(since)
            if came.fell:
                return came
            app = came.up[1].model_copy(update={"service": "app", "health": "unhealthy"})
            well = "requests" in (self.folder / "Dockerfile").read_text()
            return came.model_copy(update={"up": (*came.up, app)} if well else {"unwell": ((app, said),), "last": {app.id: since}})

    (tool / "Dockerfile").write_text("FROM python\nRUN pip install fastapi\n")
    up = call("run_command", {"command": command, "cwd": "~/tool"})
    fix = call("edit_file", {"path": "~/tool/compose.yml", "old_text": "arq run worker", "new_text": "arq worker"})
    add = call("edit_file", {"path": "~/tool/Dockerfile", "old_text": "fastapi", "new_text": "fastapi requests"})
    chat, _ = run_task(
        home, tmp_path, "У ~/tool контейнери не запускаються. Виправ.",
        [sse(fix), sse(up), words("Усе працює."), sse(add), sse(up), words("Готово."), words("Тепер працюють.")],
        guided=[json.dumps({"command": command.replace("up -d", "ps")})], trusted=(("tool", "auto"),), containers=Unwell(tool),
    )  # fmt: skip
    ran = [(c.app, c.status, c.output) for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert [(app, status) for app, status, _ in ran] == [(True, "error"), (False, "error"), (True, "error"), (False, "done"), (True, "done")]
    last = ran[2][2]
    assert "app runs, but its health check" in last and "No module named 'requests'" in last and "HEALTHCHECK" in last
    assert last.rstrip().splitlines()[-1] == "Unhealthy: app (ModuleNotFoundError: No module named 'requests')"
    assert chat.messages[-1].content == "Тепер працюють." and kinds(chat, "stuck") == []


def test_an_empty_list_of_what_runs_is_no_passed_repair(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): it took the containers down, was stopped there, and the app's last check,
    `docker compose ps`, passed on an empty list. Nothing of the project worked. At the start of a repair the same list
    says what to do first; words alone in answer to it are no repair."""
    tool, command = _engine(home)

    class Down(_Containers):
        def after_start(self, folder: Path, since: float, asks: running.Asks | None = None, **_: object) -> running.Started:
            if asks is not None and not asks.up and not self.asked:
                return running.Started(none=True)
            return super().after_start(folder, since, asks)

    (tool / "compose.yml").write_text("services: {}\n")
    up = call("run_command", {"command": command, "cwd": "~/tool"})
    chat, _ = run_task(
        home, tmp_path, "У ~/tool контейнери не запускаються. Виправ.",
        [words("Запустіть їх."), sse(up), words("Готово."), words("Працюють.")],
        guided=[json.dumps({"command": command.replace("up -d", "ps")})], trusted=(("tool", "auto"),), containers=Down(tool),
    )  # fmt: skip
    ran = [(c.app, c.status) for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert ran == [(True, "error"), (False, "done"), (True, "done")] and chat.messages[-1].content == "Працюють."
    (note,) = [m for m in chat.messages if m.kind == "handoff"]
    assert "No service" in note.content and "podman compose up -d --build" in note.content
    assert [m.detail["reason"] for m in chat.messages if m.kind == "push"] == ["not_done"]


@pytest.mark.parametrize(
    ("state", "ago", "status"),
    [("fell", 600, "done"), ("fell", -1, "error"), ("none", 0, "done")],  # seconds before the request
)
def test_a_service_that_fell_before_is_not_the_work_of_another_task(home: Path, tmp_path: Path, state: str, ago: int, status: str):
    """(the app) A task that adds a line to a program is checked with `docker compose ps`. A service that fell last week,
    or a project that is down, is said, and the model is not sent to repair it; one that fell since is its doing."""
    tool, command = _engine(home)
    (tool / "main.py").write_text("print('one')\n")
    (tool / ".git").mkdir()  # a project: what the task changes in it is checked

    class Looked(_Containers):
        def after_start(self, folder: Path, since: float, asks: running.Asks | None = None, **_: object) -> running.Started:
            return running.Started(none=True) if state == "none" else self._started(time.time() - ago - 1)

    plan = json.dumps({"start": command.replace("up -d", "ps"), "kind": "program"})
    more = call("edit_file", {"path": "~/tool/main.py", "old_text": "print('one')", "new_text": "print('one')\nprint('two')"})
    chat, _ = run_task(
        home, tmp_path, "додай у ~/tool/main.py рядок print('two')", [sse(more), *[words("Додав.")] * 4], guided=[plan] * 3,
        trusted=(("tool", "auto"),), containers=Looked(tool),
    )  # fmt: skip
    listed = [c for m in chat.messages for c in m.tool_calls if c.app and c.command and " ps" in c.command.command]
    assert listed[0].status == status and ("No service" if state == "none" else "worker") in listed[0].output
    assert kinds(chat, "handoff") == (["services"] if status == "error" else [])


def test_is_told_when_the_system_keeps_a_container_from_the_project(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow, Fedora): SELinux kept the containers from reading the mounted project. They said
    "permission denied" and "no module named 'app'", and the model rewrote the Dockerfile eight times."""
    tool, command = _engine(home)

    class Kept(_Containers):
        def after_start(self, folder: Path, since: float, **more: object) -> running.Started:
            came = super().after_start(folder, since, **more)
            return came.model_copy(update={"fell": tuple((c.model_copy(update={"kept_out": ("/app",)}), log) for c, log in came.fell)})

    up = call("run_command", {"command": command, "cwd": "~/tool"})
    chat, _ = run_task(
        home, tmp_path, "запусти контейнери в ~/tool", [sse(up), words("Теку не видно.")], trusted=(("tool", "auto"),),
        containers=Kept(tool),
    )  # fmt: skip
    (ran,) = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert "SELinux" in ran.output and "/app in worker" in ran.output and ":/app:z" in ran.output
    assert ran.output.rstrip().splitlines()[-1].startswith("Not running: worker")  # what a repair compares stays last


@pytest.mark.parametrize(("log", "status"), [("ImportError: email-validator is not installed\n", "error"), ("", "done")])
def test_takes_a_container_that_runs_for_one_that_works(home: Path, tmp_path: Path, log: str, status: str):
    """Seen with Qwen3.5 9B (DeskFlow): told "Running: app, postgres, redis" it worked on the fourth container for four
    minutes. The app had died on an import; what ran was the part of its server that waits for a change of the code. One
    that says nothing may wait for its user (a container to work in): that is told, and is no failure."""
    tool, command = _engine(home)

    class Silent(_Containers):
        def after_start(self, folder: Path, since: float, **more: object) -> running.Started:
            (db, worker) = (came := super().after_start(folder, since, **more)).up
            port = running.Listen(port=8000, url="http://127.0.0.1:8000", public=True)
            app = worker.model_copy(update={"service": "app", "listens": (port,)})
            return came.model_copy(update={"up": (db,), "silent": ((app, log),)})

    (tool / "compose.yml").write_text("services: {}\n")
    up = call("run_command", {"command": command, "cwd": "~/tool"})
    chat, _ = run_task(
        home, tmp_path, "запусти контейнери в ~/tool", [sse(up), words("Додаток не відповідає.")], trusted=(("tool", "auto"),),
        containers=Silent(tool),
    )  # fmt: skip
    (ran,) = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert ran.status == status
    assert "Running: db." in ran.output and "8000" in ran.output and log in ran.output


def test_repairs_containers_that_fall_at_once(home: Path, tmp_path: Path):
    """The check of a repair sees it too, and the diagnosis is shown the file the containers are described in."""
    tool, command = _engine(home)
    edit = json.dumps({"cause": "arq has no run", "action": "edit_file", "path": "compose.yml", "old": "arq run worker",
                       "new": "arq worker", "content": "", "command": ""})  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "У ~/tool контейнери не запускаються. Виправ.", steps=[words("Тепер працюють.")],
        guided=[json.dumps({"command": command}), edit], trusted=(("tool", "auto"),), containers=_Containers(tool),
    )  # fmt: skip
    ran = [c.status for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert ran == ["error", "done"]
    assert [m.detail["files"] for m in chat.messages if m.kind == "diagnosis"] == ["compose.yml"]
    assert chat.messages[-1].content == "Тепер працюють."


def _deep_trace(where: str) -> str:
    """The output of a server that fell inside a library, called from the project's app/database.py in the folder `where`."""
    library = '  File "/usr/local/lib/python3.12/site-packages/sqlalchemy/engine/create.py", line 599, in create_engine\n    dbapi = load()\n'
    return (
        f'Traceback (most recent call last):\n{library}  File "{where}/app/database.py", line 4, in init_db\n'
        f"    engine = create_async_engine(URL)\n{library * 40}ModuleNotFoundError: No module named 'psycopg2'\n"
    )


def _deskflow(home: Path) -> tuple[Path, str, _Containers]:
    """A project whose compose file gives its app an address for a driver it has not installed, as the app's own file reads
    it; the command that starts it, and its container, which falls until that address is another."""
    tool, command = _engine(home)
    (tool / "app").mkdir()
    (tool / "app" / "database.py").write_text(
        'import os\n\nURL = os.getenv("DATABASE_URL", "postgresql+asyncpg://localhost/desk")\nengine = create_async_engine(URL)\n'
    )
    (tool / "compose.yml").write_text("services:\n  app:\n    environment:\n      - DATABASE_URL=postgresql://postgres/desk\n")

    class App(_Containers):
        def _started(self, since: float) -> running.Started:
            app = running.Container(
                engine="podman", id="b" * 64, name="tool-app-1", image="tool", service="app", state="exited", running=False,
                health="", listens=(), started=since, ended=since + 1, exit_code=1,
            )  # fmt: skip
            if "=postgresql://" in (tool / "compose.yml").read_text():
                return running.Started(fell=((app, _deep_trace("/app")),), last={app.id: app.ended}, started=(app.id,))
            return running.Started(up=(app.model_copy(update={"state": "running", "running": True}),), started=(app.id,))

    return tool, command, App(tool)


def test_installs_the_package_a_wrong_address_asks_for(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow), in two runs: the app's container ended with "No module named 'psycopg2'", the model
    added the package, was told that an async driver is needed, and took it out again. The line of app/database.py that gave
    the address was above the cut of the output, and the address itself stood in the compose file, not where the code
    reads it. The result keeps the project's own line and says what the compose file gives."""
    tool, command, containers = _deskflow(home)
    up = call("run_command", {"command": command, "cwd": "~/tool"})
    fix = call("edit_file", {"path": "~/tool/compose.yml", "old_text": "=postgresql://", "new_text": "=postgresql+asyncpg://"})
    chat, _ = run_task(
        home, tmp_path, "запусти контейнери в ~/tool", [sse(up), sse(fix), sse(up), words("Працюють.")],
        trusted=(("tool", "auto"),), containers=containers,
    )  # fmt: skip
    first, again = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    assert first.status == "error" and again.status == "done" and "DATABASE_URL" not in again.output
    assert 'database.py", line 4, in init_db\n    engine = create_async_engine(URL)' in first.output
    assert "DATABASE_URL (read in app/database.py): compose.yml gives the containers postgresql://postgres/desk (line 4)" in first.output
    assert first.output.splitlines()[-1].startswith("Not running: app (ModuleNotFoundError")  # what a check compares


def test_edits_a_file_that_is_not_there_to_make_it(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): it made `app/workers/__init__.py` with edit_file and an empty old_text. The file "does
    not exist", it was told, and that was the failure that closed its tools. Nothing to replace in a file that is not
    there, or is empty: new_text is the file. Where the file has text an empty old_text still says nothing."""
    project = home / "project"
    (project / "empty.py").write_text("")
    (project / "full.py").write_text("x = 1\n")
    made = call("edit_file", {"path": "~/project/pkg/__init__.py", "old_text": "", "new_text": "from pkg.main import run\n"})
    filled = call("edit_file", {"path": "~/project/empty.py", "old_text": "", "new_text": "y = 2\n"})
    refused = call("edit_file", {"path": "~/project/full.py", "old_text": "", "new_text": "z = 3\n"})
    lost = call("edit_file", {"path": "~/project/gone.py", "old_text": "a = 1", "new_text": "a = 2"})
    steps = [sse(made), sse(filled), sse(refused), sse(lost), words("Створив.")]
    chat, _ = run_task(home, tmp_path, "створи пакет pkg у ~/project", steps, trusted=(("project", "auto"),))
    assert [c.status for m in chat.messages for c in m.tool_calls if not c.app] == ["done", "done", "error", "error"]
    assert (project / "pkg" / "__init__.py").read_text() == "from pkg.main import run\n"
    assert (project / "empty.py").read_text() == "y = 2\n" and (project / "full.py").read_text() == "x = 1\n"
    assert not (project / "gone.py").exists()


def test_changes_a_command_that_is_not_the_one_that_runs(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): it wrote a Dockerfile for the worker and changed its CMD five times, while the compose
    file's `command:` was what ran. The error stayed word for word the same; the model took that for a stale cache and
    built all images anew (64 s). The result says what the container ran, and which line says so."""
    tool, command = _engine(home)
    (tool / "Dockerfile").write_text('FROM python\nCMD ["arq", "run", "worker"]\n')

    class Ran(_Containers):
        def _started(self, since: float) -> running.Started:
            came, ran = super()._started(since), {"ran": ("arq", "run", "worker")}
            return came.model_copy(update={"fell": tuple((c.model_copy(update=ran), log) for c, log in came.fell)})

    up = call("run_command", {"command": command, "cwd": "~/tool"})
    wrong = call("edit_file", {"path": "~/tool/Dockerfile", "old_text": '"run", ', "new_text": ""})
    right = call("edit_file", {"path": "~/tool/compose.yml", "old_text": "arq run worker", "new_text": "arq worker"})
    chat, _ = run_task(
        home, tmp_path, "запусти контейнери в ~/tool", [sse(up), sse(wrong), sse(up), sse(right), sse(up), words("Працюють.")],
        trusted=(("tool", "auto"),), containers=Ran(tool),
    )  # fmt: skip
    first, again, last = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    for one in (first, again):
        assert "It ran `arq run worker` (`command:` in compose.yml, line 3" in one.output
    assert last.status == "done" and "It ran" not in last.output


@pytest.mark.parametrize(
    ("started", "said"),
    [(5.0, "ended with exit code 127. It ran `ark run worker`. It wrote nothing."), (0.0, "was never started. Its command is `ark run worker`.")],
)
def test_the_command_of_a_container_that_never_ran_is_not_said_to_have_run(tmp_path: Path, started: float, said: str):
    """DeskFlow's first state: `exec: "ark": executable file not found`. The container is made and never started."""
    from meitapo.app.chat.execution import _came_to

    worker = running.Container(
        engine="docker", id="a" * 64, name="tool-worker-1", image="tool", service="worker", state="created", running=False,
        health="", listens=(), started=started, exit_code=127, ran=("ark", "run", "worker"),
    )  # fmt: skip
    assert f"--- worker {said}" in _came_to(running.Started(fell=((worker, ""),), started=(worker.id,)), None, None, tmp_path)


def test_sends_a_command_into_a_container_that_has_ended(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): the worker ended with "Try 'arq --help' for help", and 13 of the model's 66 calls were
    `docker compose exec deskflow-worker arq --help` and its like. The answer, `service "deskflow-worker" is not running`, says
    neither that `exec` needs a container that runs nor that compose goes by the service's name. The last repeat closed the
    model's tools. The result names the command that does it."""
    from test_running import Engines, service

    tool, _ = _engine(home)
    (tool / "compose.yml").write_text("services:\n  worker:\n    image: tool\n  app:\n    image: tool\n")
    engine = tool / "bin" / "podman"
    engine.write_text(
        "#!/bin/sh\ncase $2 in exec) echo \"service \\\"$3\\\" is not running\"; exit 1;;\n"
        "run) shift 2; echo \"in a new container: $*\";; esac\n"
    )  # fmt: skip
    worker = service("worker", tool, "exited", code=2) | {"name": "/tool-worker"}
    alone = {"labels": {}, "mounts": [{"Type": "bind", "Source": str(tool), "Destination": "/app"}]}  # started by `podman run`
    boxes = [worker, service("app", tool) | {"name": "/tool-app"}]
    boxes += [service("db", tool) | alone, service("job", tool, "exited") | alone]
    engines = Engines(podman=boxes)

    def asked(line: str) -> str:
        step = call("run_command", {"command": f"{engine} compose {line}", "cwd": "~/tool"})
        chat, _ = run_task(
            home, tmp_path, "чому worker у ~/tool не працює?", [sse(step), words("Дивлюся.")], trusted=(("tool", "auto"),),
            containers=running.Watcher(runner=engines, which=engines.which),
        )  # fmt: skip
        (ran,) = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
        assert ran.command is not None and ran.command.output in ran.output  # the card shows what the model is told
        return ran.output

    said = asked("exec tool-worker sh -c 'arq --help' 2>&1 || true")
    assert "ended with exit code 2" in said and f"`{engine} compose run --rm --no-deps worker sh -c 'arq --help'`" in said
    assert "in a new container: --rm --no-deps worker sh -c arq --help" in asked("run --rm --no-deps worker sh -c 'arq --help'")
    assert f"`{engine} compose exec app ls`" in asked("exec tool-app ls")  # it runs: only the name was another
    assert "`podman exec db ls`" in asked("exec db ls") and "`podman run --rm postgres:16 ls`" in asked("exec job ls")  # no services
    assert "[Meitapo]" not in asked("exec nothing ls")  # no such container in the project: the engine's words are all there is


def test_the_diagnosis_of_a_container_starts_from_the_projects_own_file(home: Path, tmp_path: Path):
    """The app's check of the same project: the file the container's output names (`/app/app/database.py`) comes right after the
    compose file, and the request holds its line and the address the container got."""
    tool, command, containers = _deskflow(home)
    for name in "abcdefgh":  # others that come first by name
        (tool / "app" / f"{name}.py").write_text("x = 1\n")
    edit = json.dumps({"cause": "the address names no async driver", "action": "edit_file", "path": "compose.yml",
                       "old": "=postgresql://", "new": "=postgresql+asyncpg://", "content": "", "command": ""})  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "У ~/tool контейнери не запускаються. Виправ.", steps=[words("Тепер працюють.")],
        guided=[json.dumps({"command": command}), edit], trusted=(("tool", "auto"),), containers=containers,
    )  # fmt: skip
    (note,) = [m for m in chat.messages if m.kind == "diagnosis"]
    assert note.detail["files"].split(", ")[:2] == ["compose.yml", "app/database.py"]
    assert "compose.yml gives the containers postgresql://postgres/desk" in note.detail["facts"]
    asked = next(r for r in map(json.dumps, model.requests) if "You debug a small project" in r)
    assert "engine = create_async_engine(URL)" in asked.partition("Project files:")[0]
    assert not any("install" in c.arguments for m in chat.messages for c in m.tool_calls)  # here it would change nothing there
    assert chat.messages[-1].content == "Тепер працюють."


def test_a_check_that_did_not_end_is_not_a_pass(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The same run: the build was still going when the trial's time was up, and the model was told that the command
    "ran without an error". How it would have ended was not known."""
    monkeypatch.setattr(trial, "PROGRAM_WAIT", 1.0)
    monkeypatch.setattr(trial, "BUSY_WAIT", 1.5)
    tool = home / "tool"
    tool.mkdir()
    (tool / "main.py").write_text("while True: pass\n")
    command = f"{shlex.quote(sys.executable)} main.py"
    chat, model = run_task(
        home, tmp_path, "У ~/tool програма main.py падає. Виправ.", steps=[words("Не знаю, чим вона закінчиться.")] * 3,
        guided=[json.dumps({"command": command})], trusted=(("tool", "auto"),),
    )  # fmt: skip
    (note,) = [m for m in chat.messages if m.kind == "not_shown"]
    assert note.detail == {"command": command, "unfinished": "1"}
    assert "without an error" not in note.content
    assert kinds(chat, "run_hint") == []  # nothing passed: no "to run it yourself"


def test_a_repair_the_user_did_not_allow_to_check_ends_in_words(home: Path, tmp_path: Path):
    tool = home / "tool"
    tool.mkdir()
    (tool / "main.py").write_text("print('ok')\n")
    chat, _ = run_task(
        home, tmp_path, "У ~/tool програма main.py падає. Виправ.", steps=[words("Без запуску не перевірю.")],
        guided=[json.dumps({"command": f"{shlex.quote(sys.executable)} main.py"})], decide="reject",
        trusted=(("tool", "read"),),
    )  # fmt: skip
    assert [c.status for m in chat.messages for c in m.tool_calls if c.name == "trial_run"] == ["rejected"]
    assert kinds(chat, "not_shown") == [] and chat.messages[-1].content == "Без запуску не перевірю."


def test_a_repair_that_passed_and_ended_saying_nothing_is_asked_for_words(home: Path, tmp_path: Path):
    """The same two runs ended on an empty message with no mark on it: the words after the app's own repair were
    taken as they came, without the second request and the mark the model's own loop has."""
    tool = home / "tool"
    tool.mkdir()
    (tool / "main.py").write_text("import sys\nsys.exit('boom')\n")
    edit = json.dumps({"cause": "x", "action": "edit_file", "path": "main.py", "old": "sys.exit('boom')",
                       "new": "print('ok')", "content": "", "command": ""})  # fmt: skip
    command = json.dumps({"command": f"{shlex.quote(sys.executable)} main.py"})

    def ended(*last: bytes):
        (tool / "main.py").write_text("import sys\nsys.exit('boom')\n")
        return run_task(
            home, tmp_path, "У ~/tool програма main.py падає. Виправ.", steps=list(last), guided=[command, edit],
            trusted=(("tool", "auto"),),
        )[0].messages[-1]  # fmt: skip

    assert ended(words(""), words("Виправлено: main.py працює.")).content == "Виправлено: main.py працює."
    assert ended(words(""), words("")).kind == "no_answer"


def test_a_repair_that_only_changed_a_template_is_checked_again(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow): the page answered 500 and the model's one edit was in `base.html`; it could
    not run the server itself, was stopped as stuck, and the app never ran its own check on the page:
    only files of a language count as code, and a template is none. In a repair whose check is known, any file the
    model changed in the project is a reason to run that check again."""
    tool = home / "tool"
    tool.mkdir()
    (tool / "main.py").write_text("import sys\nsys.exit('broken' in open('page.html').read() and 'the page is broken')\n")
    (tool / "page.html").write_text("<p>broken</p>\n")
    command = f"{shlex.quote(sys.executable)} main.py"
    fix = call("edit_file", {"path": "~/tool/page.html", "old_text": "broken", "new_text": "fine"})
    chat, _ = run_task(
        home, tmp_path, "У ~/tool програма падає. Виправ.",
        steps=[sse(fix), words("Готово: сторінку виправлено.")],
        guided=[json.dumps({"command": command}), _GIVE_UP],
        trusted=(("tool", "auto"),),
    )  # fmt: skip
    checks = [c for m in chat.messages for c in m.tool_calls if c.app and c.command is not None and "main.py" in c.command.command]
    assert [c.status for c in checks] == ["error", "done"]  # it failed, and it was run again after the model's edit
    assert kinds(chat, "stuck") == [] and kinds(chat, "handoff") == ["no_fix"]


def test_a_pip_install_that_the_requirements_file_lacks_is_told_to_the_model(home: Path, tmp_path: Path):
    """pip does not record what it installs. A model that installed jinja2 into the environment and called the
    project fixed left a requirements file the container's build would install without it (DeskFlow). The result
    of the command says which packages the file lacks, as a fact, and that the file is where they go."""
    project = home / "project"
    (project / ".venv" / "bin").mkdir(parents=True)
    for name in ("python", "pip"):
        tool = project / ".venv" / "bin" / name
        tool.write_text("#!/bin/sh\necho \"Successfully installed $@\"\n")
        tool.chmod(0o755)
    (project / "requirements.txt").write_text("fastapi==0.109.0\n")
    install = call("run_command", {"command": "pip install jinja2", "cwd": "~/project"})
    chat, model = run_task(
        home, tmp_path, "доінсталюй jinja2 у проєкт ~/project", [sse(install), sse(call("answer", {})), words("Готово.")]
    )
    told = model.stepped[1]["messages"][-1]["content"]
    assert "requirements.txt" in told and "jinja2" in told and "does not record" in told


def test_git_add_all_with_no_gitignore_is_held_with_what_it_would_commit(home: Path, tmp_path: Path):
    """`git add -A` in a project with a real .env, a cache and no .gitignore committed all of it (DeskFlow). The
    command is not run: the model is told which files do not belong in a repository, and that .gitignore is what
    names them, so the next step is the file and not the same command again."""
    import subprocess

    project = home / "project"
    (project / ".git").rmdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / ".env").write_text("TOKEN=abc123def456\n")
    (project / "__pycache__").mkdir()
    (project / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\0")
    add = call("run_command", {"command": "git add -A", "cwd": "~/project"})
    _, model = run_task(
        home, tmp_path, "закоміть проєкт ~/project", [sse(add), sse(call("answer", {})), words("Не додано.")]
    )
    told = model.stepped[1]["messages"][-1]["content"]
    assert ".gitignore" in told and ".env" in told and "__pycache__" in told
    staged = subprocess.run(["git", "-C", str(project), "ls-files"], capture_output=True, text=True).stdout
    assert staged == ""


def test_leaks_think_tags(home: Path, tmp_path: Path):
    chat, _ = run_task(home, tmp_path, "привіт", [words("Готово.</think>\n\n")])
    assert chat.messages[-1].content == "Готово."


def test_sends_broken_json_arguments(home: Path, tmp_path: Path):
    broken = call("read_file", '{"path": "~/project/notes.txt"')
    chat, model = run_task(home, tmp_path, "що в нотатках?", [sse(broken), sse(call("answer", {})), words("Ок.")])
    failed = chat.messages[1].tool_calls[0]
    assert failed.status == "error" and failed.output.startswith("Error:")
    assert len(model.stepped) == 3  # it went on


def test_calls_a_tool_that_does_not_exist(home: Path, tmp_path: Path):
    chat, model = run_task(
        home, tmp_path, "що в проекті?", [sse(call("open_browser", {})), sse(call("answer", {})), words("Ок.")]
    )
    failed = chat.messages[1].tool_calls[0]
    assert failed.status == "error" and "unknown tool" in failed.output
    assert chat.messages[-1].content == "Ок."


def test_ends_saying_nothing(home: Path, tmp_path: Path):
    steps = [sse(call("answer", {})), words(""), words("")]
    chat, model = run_task(home, tmp_path, "що в проекті?", steps)
    assert kinds(chat, "push") == ["words_only"]  # one more chance, then the UI says so
    assert len(model.stepped) == 3
    assert chat.messages[-1].kind == "no_answer"


def test_a_step_with_nothing_in_it_is_not_the_end_of_the_work(home: Path, tmp_path: Path):
    """Seen with Qwen3 1.7B (a pasted DeskFlow task): a step came out empty (its call, written in a form
    the server could not read, was lost). The app took it for the end of the work, closed the tools and
    told the model so; the model told the user that the tools were closed and asked for a new session, and
    said it again to the next message. An empty step now costs one more step, with the tools open."""
    steps = [
        words(""), sse(call("read_file", {"path": "~/project/notes.txt"})), sse(call("answer", {})),
        words("У notes.txt дві стрічки."),
    ]  # fmt: skip
    chat, model = run_task(home, tmp_path, "поглянь на ~/project/notes.txt і розкажи, що там", steps)
    assert kinds(chat, "push") == ["empty_step"]
    assert [r["tool_choice"] for r in model.stepped[:3]] == ["auto", "auto", "auto"]  # the tools stayed open
    note = model.stepped[1]["messages"][-1]
    assert note["role"] == "user" and note["content"].startswith("[Meitapo] Note from the app:")
    assert chat.messages[-1].content == "У notes.txt дві стрічки." and chat.messages[-1].kind != "no_answer"


def test_the_note_for_last_words_does_not_say_the_tools_are_gone(home: Path, tmp_path: Path):
    """Only this step is words (tool_choice none). A small model repeats the note to the user ("the tools are
    closed", "open a new session") and into the next turns, so the note says what the reply lacked."""
    steps = [sse(call("answer", {})), words(""), words("Готово.")]
    chat, model = run_task(home, tmp_path, "що в проекті?", steps)
    assert kinds(chat, "push") == ["words_only"]
    note = model.stepped[2]["messages"][-1]["content"].lower()
    assert note.startswith("[meitapo] note from the app:")
    assert not any(word in note for word in ("closed", "unavailable", "not available", "no tools", "session"))


def test_ends_with_only_reasoning_in_its_last_words(home: Path, tmp_path: Path):
    # gpt-oss: in the words step it calls `answer` again in its own format; the server
    # drops the call (tool_choice none), so only the reasoning arrives.
    steps = [
        sse(call("answer", {})),
        sse({"reasoning_content": "We need to respond in Ukrainian. Just answer."}),
        words("Привіт! Я можу читати файли, виконувати команди і шукати в інтернеті."),
    ]
    chat, model = run_task(home, tmp_path, "вітаю, на що ти здатна", steps)
    assert kinds(chat, "push") == ["words_only"]
    assert [r["tool_choice"] for r in model.stepped[1:]] == ["none", "none"]
    assert chat.messages[-1].content.startswith("Привіт!") and chat.messages[-1].kind != "no_answer"


def test_re_running_a_check_after_a_fix_is_not_a_repeat(home: Path, tmp_path: Path):
    check = call("read_file", {"path": "~/project/notes.txt"})
    fix = call("edit_file", {"path": "~/project/notes.txt", "old_text": "buy milk", "new_text": "buy bread"})
    chat, _ = run_task(
        home, tmp_path, "що в проекті?", [sse(check), sse(fix), sse(check), sse(call("answer", {})), words("Готово.")]
    )
    calls = [c for m in chat.messages for c in m.tool_calls]
    assert [c.status for c in calls] == ["done", "done", "done"]
    assert "buy bread" in calls[2].output  # the second read sees the fix
    assert kinds(chat, "stuck") == []


def test_never_runs_the_failing_command_in_a_repair(home: Path, tmp_path: Path):
    """Seen in `meitapo eval`: the model read the test and edited the test, never running it."""
    project = home / "project" / "calc"
    project.mkdir()
    (project / "calc.py").write_text("def double(x):\n    return x + x + 1\n")
    (project / "check.py").write_text("from calc import double\n\nassert double(2) == 4, double(2)\nprint('PASS')\n")
    fix = {"cause": "double adds 1.", "action": "edit_file", "path": "calc.py", "old": "    return x + x + 1",
           "new": "    return x + x", "content": "", "command": ""}  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        steps=[words("Виправив double у calc.py, check.py проходить.")],
        guided=[json.dumps({"command": f"{shlex.quote(sys.executable)} check.py"}), json.dumps(fix)],
    )  # fmt: skip
    trials = [c for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
    assert [c.status for c in trials] == ["error", "done"]  # the app ran it, fixed, ran it again
    assert "AssertionError: 5" in trials[0].output
    diagnosis = next(m for m in chat.messages if m.kind == "diagnosis")
    assert "calc.py" in diagnosis.detail["files"]  # the code under test, not only the test the error names
    assert (project / "calc.py").read_text() == "def double(x):\n    return x + x\n"
    assert (project / "check.py").read_text().startswith("from calc import double")  # the test is untouched
    assert len(model.stepped) == 1 and model.stepped[0]["tool_choice"] == "none"  # only the closing words
    assert chat.messages[-1].content.startswith("Виправив")


def test_edits_with_new_text_equal_to_the_old(home: Path, tmp_path: Path):
    same = call("edit_file", {"path": "~/project/notes.txt", "old_text": "buy milk", "new_text": "buy milk"})
    chat, model = run_task(home, tmp_path, "що в проекті?", [sse(same), sse(call("answer", {})), words("Ок.")])
    refused = chat.messages[1].tool_calls[0]
    assert refused.status == "error" and "nothing would change" in refused.output


def test_writes_a_tool_call_as_text_in_its_last_words(home: Path, tmp_path: Path):
    leaked = '<tool_call>\n{"name": "answer", "arguments": {"text": "Помилка в stats.py."}}\n</tool_call>'
    chat, _ = run_task(home, tmp_path, "що в проекті?", [sse(call("answer", {})), words(leaked)])
    assert chat.messages[-1].content == "Помилка в stats.py."


def test_plans_a_text_file_as_a_program_and_rewrites_it_as_code(home: Path, tmp_path: Path):
    """Seen in the app (Qwen3 1.7B, "створи файл hello.txt з одним рядком: привіт"): the plan
    named the program `python3 hello.txt`; the check failed on the text, the model was sent
    to debug it, and it rewrote the file as Python. A text file is no program: nothing is
    run, and the file stays as the user asked."""
    plan = {"folder": "~/project", "files": [{"path": "hello.txt", "purpose": "one line: привіт"}],
            "start": "python3 hello.txt", "kind": "program"}  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "Створи файл hello.txt з одним рядком: привіт",
        steps=[words("Готово.")], guided=[json.dumps(plan), "привіт\n"],
    )  # fmt: skip
    assert [c.name for m in chat.messages for c in m.tool_calls] == ["write_file"]  # no check, no fix
    assert kinds(chat, "handoff") == [] and kinds(chat, "diagnosis") == []
    assert (home / "project" / "hello.txt").read_text() == "привіт\n"


def test_builds_a_project_nobody_described(home: Path, tmp_path: Path):
    """Seen in `meitapo eval`: "Зроби мені програму." went straight to writing app.py into home."""
    build = call("build_project", {"request": "веб-програма на Flask"})
    question = call("ask_user", {"question": "Що має робити програма і в якій теці її створити?"})
    chat, model = run_task(home, tmp_path, "Зроби мені програму.", [sse(build), sse(question)])
    assert kinds(chat, "push") == ["ask_where"]
    assert chat.messages[-1].kind == "question"
    assert not (home / "app.py").exists()


def test_repeats_a_failed_search_then_invents_results(home: Path, tmp_path: Path):
    search = call("web_search", {"query": "RAG"})
    refused = lambda request: httpx.Response(202, text="<div class='anomaly-modal'>")  # noqa: E731
    chat, model = run_task(
        home, tmp_path, "знайди в інтернеті, чи актуальні RAG-системи",
        [sse(search)] * (1 + chat_module.MAX_REPEATS + 1) + [words("Пошук не вдався.")], internet=refused,
    )  # fmt: skip
    first, again = chat.messages[1].tool_calls[0], chat.messages[2].tool_calls[0]
    failure = first.output.removeprefix("Error: ")[:60]
    assert first.status == "error" and "refused" in first.output
    assert failure in again.output  # the failure is given back, not "already done"
    assert kinds(chat, "stuck") == ["repeat"]
    assert failure in model.stepped[-1]["messages"][-1]["content"]  # the last note names it too


def test_looks_at_the_results_again_to_pick_another_page(home: Path, tmp_path: Path):
    def internet(request: httpx.Request) -> httpx.Response:
        if request.url.host == "html.duckduckgo.com":
            return httpx.Response(200, text='<a class="result__a" href="https://93.184.216.34/a">A</a>')
        if request.url.path == "/a":
            return httpx.Response(429)
        return httpx.Response(200, text="<p>RAG is alive.</p>", headers={"content-type": "text/html"})

    search = call("web_search", {"query": "RAG"})
    steps = [
        sse(search), sse(call("read_page", {"url": "https://93.184.216.34/a"})), sse(search),
        sse(call("read_page", {"url": "https://93.184.216.34/b"})), sse(call("answer", {})), words("RAG живий."),
    ]  # fmt: skip
    chat, model = run_task(home, tmp_path, "чи актуальні RAG-системи?", steps, internet=internet)
    again = chat.messages[3].tool_calls[0]
    assert again.status == "error" and "93.184.216.34/a" in again.output  # the earlier results, given back
    assert kinds(chat, "stuck") == []  # one repeat does not end the task
    assert chat.messages[4].tool_calls[0].status == "done"
    assert chat.messages[-1].content == "RAG живий."


def test_ends_with_a_tool_call_written_as_text_only(home: Path, tmp_path: Path):
    markup = '<tool_call>{"name": "read_page", "arguments": {"url": "https://example.org"}}</tool_call>'
    steps = [sse(call("answer", {})), words(markup), words("Знайшла статтю.")]
    chat, model = run_task(home, tmp_path, "що нового про RAG?", steps)
    assert kinds(chat, "push") == ["words_only"]
    assert [r["tool_choice"] for r in model.stepped[1:]] == ["none", "none"]
    assert chat.messages[-1].content == "Знайшла статтю." and chat.messages[-1].kind != "no_answer"


# Seen in the app: after gpt-oss answered about web search, Qwen3 1.7B (run instead of it)
# ended three answers in a row with this sentence of that old answer.
OLD_ANSWER = (
    "Пошук у мережі ще недоступний. Якщо вам потрібна допомога зі сторонніми джерелами, подайте запит, "
    "і я спробую виконати пошук, коли він буде доступний."
)


def test_copies_a_sentence_of_an_earlier_answer_into_its_last_words(home: Path, tmp_path: Path):
    from meitapo.app.chat import Message

    earlier = [Message(role="user", content="а чому пошук недоступний?"), Message(role="assistant", content=OLD_ANSWER)]
    copy = (
        "Я швидко відповідаю, коли маю можливість. Якщо вам потрібна допомога зі сторонніми джерелами, подайте "
        "запит, і я спробую виконати пошук, коли він буде доступний. 🌟"
    )
    # In the words after an `answer` call, and in a step that answers in words.
    for steps in (
        [sse(call("answer", {})), words(copy), words("Бо тепер я працюю на відеокарті.")],
        [words(copy), words("Бо тепер я працюю на відеокарті.")],
    ):
        chat, model = run_task(home, tmp_path, "як ти швидко відповідаєш так?", steps, earlier=earlier)
        assert kinds(chat, "push") == ["copied"]
        assert chat.messages[-1].content == "Бо тепер я працюю на відеокарті."
        last = model.stepped[-1]["messages"]
        assert sum(1 for m in last if m.get("content") == OLD_ANSWER) == 1  # the copy itself is left out
        assert last[-1]["content"].startswith("[Meitapo]")


def test_a_short_phrase_said_again_is_not_a_copy(home: Path, tmp_path: Path):
    from meitapo.app.chat import Message

    earlier = [Message(role="user", content="привіт"), Message(role="assistant", content="Чим можу допомогти?")]
    steps = [sse(call("answer", {})), words("Готово. Чим можу допомогти?")]
    chat, model = run_task(home, tmp_path, "дякую", steps, earlier=earlier)
    assert kinds(chat, "push") == [] and len(model.stepped) == 2


def test_is_asked_about_itself_and_the_app_tells_it_the_facts(home: Path, tmp_path: Path):
    about = "About you: you are the model Qwen3 1.7B (Q4_K_M), run by Meitapo on this computer."
    steps = [sse(call("answer", {})), words("Я Qwen3 1.7B.")]
    _, model = run_task(home, tmp_path, "яка ти модель?", steps, about=about)
    assert all(about in r["messages"][0]["content"] for r in model.stepped)  # every request, the same prefix


def test_falls_into_a_loop_in_its_last_words(home: Path, tmp_path: Path):
    """Seen with Qwen3 1.7B: one answer repeated the same paragraph until it was stopped."""
    paragraph = "Сьогодні в мені покращилось, якщо це відомо. Якщо ви маєте конкретні питання, наведіть мені інформацію. "
    pieces = [{"content": piece} for piece in (paragraph * 50).split(" ")]  # word by word, as streamed
    for piece in pieces[:-1]:
        piece["content"] += " "
    steps = [sse(call("answer", {})), sse(*pieces)]
    chat, model = run_task(home, tmp_path, "що в тобі покращилось?", steps)
    last = chat.messages[-1]
    assert last.content == paragraph.strip()  # what it said before the loop
    assert (last.kind, last.detail) == ("cut", {"reason": "loop"}) and last.status == "done"
    assert model.stepped[-1]["max_tokens"] == chat_module.WORDS_MAX_TOKENS  # and never forever



def test_goes_round_in_words_with_no_sentence_end(home: Path, tmp_path: Path):
    """Qwen3 1.7B (py-multi-part): "то якщо він існує, то якщо він не існує, ..." with no
    full stop, for 59,000 characters and 20 minutes, until the context ended; the check
    for a loop waited for a sentence to end. It is cut as it goes round."""
    start = "Додам функцію total_value. Якщо файл не існує, "
    pieces = [{"content": start}] + [{"content": "то якщо він існує, то якщо він не існує, "} for _ in range(400)]
    edit = call("edit_file", {"path": "~/project/src/app.py", "old_text": "'hi'", "new_text": "'hello'"})
    chat, model = run_task(home, tmp_path, "заміни привітання в ~/project", [sse(*pieces), sse(edit), sse(call("answer", {})), words("Ок.")])
    looped = chat.messages[2]
    assert (looped.kind, looped.detail) == ("cut", {"reason": "loop"}) and len(looped.content) < 1000
    assert (home / "project" / "src" / "app.py").read_text() == "def hello():\n    return 'hello'\n"  # it went on


def test_goes_round_inside_a_tool_calls_arguments(home: Path, tmp_path: Path):
    """The same loop inside a write's content: the call is cut, not run, and the model is
    told why (it never reads a half-written file as done)."""
    head = {"tool_calls": [{"index": 0, "id": "loop1", "function": {"name": "write_file", "arguments": '{"path": "~/project/x.py", "content": "x = 1'}}]}
    more = [{"tool_calls": [{"index": 0, "function": {"arguments": "\\n# then again and again"}}]} for _ in range(300)]
    chat, model = run_task(home, tmp_path, "створи ~/project/x.py", [sse(head, *more), sse(call("answer", {})), words("Не вийшло.")])
    looped = next(c for m in chat.messages for c in m.tool_calls if c.id == "loop1")
    assert looped.status == "error" and looped.output == chat_module.LOOP_CALL and looped.change is None
    assert not (home / "project" / "x.py").exists()
    assert len(looped.arguments) < 2000


def test_writes_tests_that_repeat_their_setup(home: Path, tmp_path: Path):
    """deskflow-mini (Qwen3.5 9B): a test file whose tests each build the same service was
    cut as a loop three times (once at 1,356 characters), and the task stopped as stuck."""
    setup = (
        '    rome = ZoneInfo("Europe/Rome")\n    resources = [Resource("Table1", "desk", 4)]\n'
        '    service = BookingService(resources, {"user1": 10})\n\n'
        '    booking = service.book("user1", "Table1",\n'
        "                          datetime(2024, 1, 8, 8, 0, 0, tzinfo=rome),\n"
        "                          datetime(2024, 1, 8, 12, 0, 0, tzinfo=rome))\n"
    )
    content = "".join(f"\n\ndef test_case_{i}():\n{setup}    assert booking.charged == {i}\n" for i in range(12))
    arguments = json.dumps({"path": "~/project/test_x.py", "content": content})
    head = {"tool_calls": [{"index": 0, "id": "tests1", "function": {"name": "write_file", "arguments": arguments[:40]}}]}
    rest = [{"tool_calls": [{"index": 0, "function": {"arguments": arguments[i : i + 40]}}]} for i in range(40, len(arguments), 40)]
    chat, _ = run_task(home, tmp_path, "напиши тести в ~/project/test_x.py", [sse(head, *rest), sse(call("answer", {})), words("Ок.")])
    written = next(c for m in chat.messages for c in m.tool_calls if c.id == "tests1")
    assert written.status == "done" and (home / "project" / "test_x.py").read_text() == content
    assert [m for m in chat.messages if m.kind == "cut"] == []

def test_runs_out_of_words(home: Path, tmp_path: Path):
    cut = 'data: {"choices": [{"delta": {"content": "Довга відповідь"}, "finish_reason": "length"}]}\n\ndata: [DONE]\n\n'
    steps = [sse(call("answer", {})), cut.encode()]
    chat, _ = run_task(home, tmp_path, "розкажи все", steps)
    assert (chat.messages[-1].kind, chat.messages[-1].detail) == ("cut", {"reason": "length"})


def test_starts_its_words_with_the_tool_name_and_the_reminder(home: Path, tmp_path: Path):
    """Seen with Qwen3 1.7B, in the words step (tool_choice none)."""
    said = "answer\nВідповідай українською. Я швидко відповідаю, бо працюю на відеокарті."
    chat, _ = run_task(home, tmp_path, "як ти швидко відповідаєш?", [sse(call("answer", {})), words(said)])
    assert chat.messages[-1].content == "Я швидко відповідаю, бо працюю на відеокарті."


# --- plain answers (decision 18) ----------------------------------------------------------


def test_answers_a_plain_question_in_words_without_a_tool(home: Path, tmp_path: Path):
    chat, model = run_task(home, tmp_path, "Скільки буде 120 поділити на 1,5?", [words("80.")])
    assert chat.messages[-1].content == "80." and len(model.stepped) == 1  # one request, no detour


@pytest.mark.parametrize(
    ("written", "said"),
    [
        # Gemma 4 in its own format, the answer inside (seen: the whole reply was this).
        ('<|tool_call>call:answer{_content:<|"|>Швидкість **80 км/год**.<|"|>}<tool_call|>', "Швидкість **80 км/год**."),
        # Qwen3 1.7B as bare JSON, no tags around it (seen).
        ('{"name": "answer", "arguments": {"text": "TCP гарантує доставку, UDP ні."}}', "TCP гарантує доставку, UDP ні."),
        # Qwen3 1.7B: its answer in <answer> tags after English musing (seen).
        ("The step failed, so the next step is to answer.\n\n<answer>Файл не містить greet.</answer>", "Файл не містить greet."),
    ],
)
def test_writes_its_answer_inside_a_call_or_tag(home: Path, tmp_path: Path, written: str, said: str):
    chat, _ = run_task(home, tmp_path, "питання", [words(written)])
    assert chat.messages[-1].content == said


def test_adds_a_call_and_an_imagined_result_after_its_answer(home: Path, tmp_path: Path):
    # Qwen3 1.7B (seen): words, then the same answer as a call, then a tool result it made up.
    written = (
        'Тому лишилось 4 яблука. {"name": "answer", "arguments": {"text": "Лишилось 4."}}.'
        "<tool_response> Лишилось 4.\n</tool_response> Ще щось."
    )
    chat, _ = run_task(home, tmp_path, "скільки яблук?", [words(written)])
    assert chat.messages[-1].content == "Тому лишилось 4 яблука."


def test_writes_an_empty_answer_call_as_its_whole_reply(home: Path, tmp_path: Path):
    # Gemma 4 (seen): "<|tool_call>call:answer{}<tool_call|>" and nothing else.
    steps = [words("<|tool_call>call:answer{}<tool_call|>"), words("80 км/год.")]
    chat, model = run_task(home, tmp_path, "яка швидкість?", steps)
    assert model.stepped[1]["tool_choice"] == "none"  # asked for the words
    assert chat.messages[-1].content == "80 км/год."


def test_writes_a_real_tool_call_as_text(home: Path, tmp_path: Path):
    # The server did not take the model's own format as a call: the app makes the call.
    written = '<|tool_call>call:read_file{path:<|"|>~/project/notes.txt<|"|>}<tool_call|>'
    chat, model = run_task(home, tmp_path, "що мені купити?", [words(written), words("Молоко.")])
    made = chat.messages[1].tool_calls[0]
    assert (made.name, made.status) == ("read_file", "done") and "buy milk" in made.output
    assert chat.messages[1].content == "" and chat.messages[-1].content == "Молоко."


@pytest.mark.parametrize(
    "written",
    ["<List_dir> ~/project </List_dir>", "<list_dir>{\"path\": \"~/project\"}</list_dir>", '<LIST-DIR path="~/project"/>'],
)
def test_answers_with_a_tag_named_after_a_tool(home: Path, tmp_path: Path, written: str):
    """Seen with Qwen3 1.7B on "explain list vs tuple": its whole answer was
    "<List_dir> /home/meilong </List_dir>", and it was shown as the answer."""
    chat, _ = run_task(home, tmp_path, "Поясни, чим список відрізняється від кортежу.", [words(written), words("Список змінний.")])
    made = chat.messages[1].tool_calls[0]
    assert (made.name, made.status, json.loads(made.arguments)) == ("list_dir", "done", {"path": "~/project"})
    assert chat.messages[1].content == "" and chat.messages[-1].content == "Список змінний."


def test_ends_with_a_tag_named_after_a_tool(home: Path, tmp_path: Path):
    """Only words were allowed: the tag is cut, and it is asked once more, in words."""
    steps = [sse(call("answer", {})), words("<List_dir>"), words("Список змінний, кортеж ні.")]
    chat, _ = run_task(home, tmp_path, "Поясни, чим список відрізняється від кортежу.", steps)
    assert kinds(chat, "push") == ["words_only"]
    assert chat.messages[-1].content == "Список змінний, кортеж ні."


def test_a_tool_tag_shown_as_code_is_the_answer(home: Path, tmp_path: Path):
    shown = "Інструмент `<list_dir>` показує вміст теки:\n```\n<list_dir>~/project</list_dir>\n```"
    chat, _ = run_task(home, tmp_path, "як Meitapo дивиться в теки?", [words(shown)])
    assert chat.messages[-1].content == shown and not chat.messages[-1].tool_calls


@pytest.mark.parametrize(
    "prose",
    [
        "Я можу використати <read_file> щоб читати файли і <list_dir> щоб дивитися теки.",
        "Інструменти:\n- <read_file>: читає файл\n- <list_dir>: показує теку",
        "Ось так: ``<list_dir>`` і все.",
        "Приклад:\n\n    <list_dir>~/project</list_dir>\n\nОсь і все.",
        "План: <update_plan>спершу прочитати</update_plan>.",
    ],
)
def test_a_tool_named_in_prose_is_no_call(home: Path, tmp_path: Path, prose: str):
    chat, _ = run_task(home, tmp_path, "що ти вмієш?", [words(prose)])
    assert chat.messages[-1].content == prose and not chat.messages[-1].tool_calls


@pytest.mark.parametrize(
    ("text", "made"),
    [
        ("<list-dir>~/p</list_dir>", [("list_dir", {"path": "~/p"})]),
        ('<write_file path="a.py">print(1)</write_file>', [("write_file", {"path": "a.py", "content": "print(1)"})]),
        ("<list_dir>\n<list_dir>~/p</list_dir>", [("list_dir", {}), ("list_dir", {"path": "~/p"})]),
        ("я викликаю <list_dir>.\nОсь:\n<list_dir>~/p</list_dir>", [("list_dir", {"path": "~/p"})]),
        ("<run_command>ls -la</run_command>", [("run_command", {"command": "ls -la"})]),
        ("<List_dir> /home/u", [("list_dir", {"path": "/home/u"})]),  # cut before its closing tag
        ('<read_file>"a.py"</read_file>', [("read_file", {"path": "a.py"})]),
        ('<read_file path="a.py">show it</read_file>', [("read_file", {"path": "a.py"})]),
        ("<update_plan>\n<read_file>a</read_file>\n</update_plan>", []),  # left as text, with its inside
        ("    <list_dir>~/p</list_dir>", [("list_dir", {"path": "~/p"})]),  # the whole step
        ("1. Спершу:\n    <list_dir>~/p</list_dir>", [("list_dir", {"path": "~/p"})]),  # in a list
    ],
)
def test_what_a_tool_tag_calls(text: str, made: list):
    assert [(name, arguments) for _, _, name, arguments in chat_module._written_calls(text)] == made


def test_calls_written_inside_each_other_are_one():
    inner = '<tool_call>{"name": "list_dir", "arguments": {"path": "x"}}</tool_call>'
    spans = [(a, b) for a, b, _, _ in chat_module._written_calls(f"<read_file>\n{inner}\nok</read_file> tail")]
    assert all(end <= start for (_, end), (start, _) in itertools.pairwise(spans))


@pytest.mark.parametrize(
    ("first", "refused"),
    [
        (call("list_dir", {"path": "~/Documents"}), "access to ~"),
        (call("run_command", {"command": "rm -rf build"}), "this command"),
    ],
)
def test_is_refused_a_call_and_says_what_it_will_do(home: Path, tmp_path: Path, first: bytes, refused: str):
    """Qwen3 1.7B, refused a list_dir, wrote "I will now use ask_user..." instead of an
    answer. The refusal says the fact and the move that is left, never "try again"."""
    steps = [sse(first), words("Не вийшло: ви не дозволили. Ось що я знаю: ...")]
    chat, model = run_task(home, tmp_path, "що в моїх документах?", steps, decide="reject")
    assert chat.messages[1].tool_calls[0].status == "rejected"
    assert model.requests[1]["messages"][-1]["content"] == chat_module._not_allowed(refused)
    assert chat.messages[-1].content.startswith("Не вийшло")
    # A refused call did nothing: the answer is not judged as "going on with the work"
    # (Qwen3 1.7B judged a plain answer so, and was pushed into writing a file).
    assert all(r.get("stream") for r in model.requests) and not kinds(chat, "push")


def test_says_again_the_words_it_said_with_a_refused_call(home: Path, tmp_path: Path):
    """Qwen3 1.7B wrote "I cannot list ~/Документи: the user did not allow it" with the
    call, then the same words as its answer. They were taken for a copy of an earlier
    answer, and the note told it that answers saying it had no access were wrong."""
    said = "Не можу переглянути файли у ~/Документи, оскільки ви не дозволили доступ до цієї теки. Що знаю: нічого."
    steps = [sse({"content": said}, call("list_dir", {"path": "~/Документи"})), words(said)]
    chat, _ = run_task(home, tmp_path, "що в моїх документах?", steps, decide="reject")
    assert chat.messages[-1].content == said and chat.messages[-1].status == "done"
    assert [m for m in chat.messages if m.role == "note"] == []


NARRATION = (
    "Я виявив три проблеми: test_r10_refunds, test_r7_horizon, test_r16_dst_check.\n\n"
    "Виконую write_file для app/services/booking_service.py.\n\n"
    "Помилка: old_text не знайдено. Я використаю edit_file.\n\n"
    "Виконую edit_file.\n\nПомилка.\n\nЯ використаю write_file з контентом.\n\n"
    "Виконую write_file.\n\nОскільки система каже \"Not run again\", я перейду до edit_file.\n\n"
    "Виконую edit_file.\n\nПомилка.\n\nСпробую write_file.\n\nВиконую write_file.\n\n"
)


def test_tells_of_calls_it_does_not_make(home: Path, tmp_path: Path):
    """Gemma 4 12B, after its tests failed: "Виконую `edit_file`. Помилка." for 4480
    characters; no call was made, and every error it told of was invented."""
    steps = [words(NARRATION), sse(call("read_file", {"path": "~/project/a.py"})), words("Ось що в a.py.")]
    (home / "project" / "a.py").write_text("x = 1\n")
    chat, _ = run_task(home, tmp_path, "що робить ~/project/a.py?", steps)
    told = next(m for m in chat.messages if m.kind == "cut")
    assert told.detail == {"reason": "narrated"}
    assert told.content.startswith("Я виявив три проблеми") and "Помилка" not in told.content
    assert kinds(chat, "push") == ["narrated"]
    made = [c for m in chat.messages for c in m.tool_calls if c.name == "read_file"]
    assert made and chat.messages[-1].content == "Ось що в a.py."


def test_names_its_calls_before_making_them(home: Path, tmp_path: Path):
    """A preface may name the calls that follow it: they are made, nothing is cut."""
    (home / "project" / "a.py").write_text("A = 1\n")
    preface = "Спершу read_file a.py, потім read_file b.py, read_file c.py і read_file d.py. "
    steps = [sse({"content": preface}, call("read_file", {"path": "~/project/a.py"})), words("A = 1.")]
    chat, _ = run_task(home, tmp_path, "що в ~/project/a.py?", steps)
    made = [c for m in chat.messages for c in m.tool_calls if c.name == "read_file" and not c.app]
    assert made and made[0].status == "done" and not any(m.kind == "cut" for m in chat.messages)


def test_shows_code_that_uses_a_tools_name(home: Path, tmp_path: Path):
    lines = "".join(f"{name} = read_file({name}_path)\n" for name in ("config", "users", "orders", "logs", "cache"))
    shown = "У вашому коді:\n```python\n" + lines + "```"
    chat, _ = run_task(home, tmp_path, "як у мене читаються файли?", [words(shown)])
    assert chat.messages[-1].content == shown and not chat.messages[-1].kind


def test_names_each_tool_once_in_an_answer(home: Path, tmp_path: Path):
    listed = "Я вмію: read_file читає файл, write_file пише, edit_file правит, run_command виконує команду."
    chat, _ = run_task(home, tmp_path, "що ти вмієш?", [words(listed)])
    assert chat.messages[-1].content == listed and not chat.messages[-1].kind


def test_a_users_json_is_not_taken_for_a_call(home: Path, tmp_path: Path):
    json_answer = '{"name": "Оля", "arguments": ["a", "b"]}'
    chat, _ = run_task(home, tmp_path, "дай JSON з полями name і arguments", [words(json_answer)])
    assert chat.messages[-1].content == json_answer


def test_writes_hundreds_of_calls_in_one_step(home: Path, tmp_path: Path):
    """Seen with Qwen3 1.7B: one step read the same file 725 times (start_line 1, 2, 3, ...)
    until the context ran out, 15 minutes long."""
    reads = [
        {"tool_calls": [{"index": i, "id": f"c{i}", "function": {"name": "read_file", "arguments": json.dumps(
            {"path": "~/project/notes.txt", "start_line": i + 1})}}]}
        for i in range(300)
    ]  # fmt: skip
    steps = [sse(*reads), words("У notes.txt два рядки.")]
    chat, model = run_task(home, tmp_path, "що в ~/project/notes.txt?", steps)
    step = next(m for m in chat.messages if m.role == "assistant" and len(m.tool_calls) > 1)
    assert len(step.tool_calls) == chat_module.MAX_STEP_CALLS
    assert all(c.status == "done" for c in step.tool_calls)
    assert (step.kind, step.detail) == ("cut", {"reason": "calls"})
    assert chat.messages[-1].content == "У notes.txt два рядки."  # the task went on


def _calc(home: Path) -> Path:
    project = home / "project" / "calc"
    project.mkdir()
    (project / "calc.py").write_text("def double(x):\n    return x + x + 1\n")
    (project / "check.py").write_text("from calc import double\n\nassert double(2) == 4, double(2)\nprint('PASS')\n")
    return project


def _fix(path: str, old: str, new: str) -> str:
    return json.dumps({"cause": "x", "action": "edit_file", "path": path, "old": old, "new": new, "content": "", "command": ""})


def test_changes_the_failed_check_in_the_apps_repair(home: Path, tmp_path: Path):
    """Seen with Qwen3 1.7B on py-average: the diagnosis named the bug, the fix edited the assert."""
    project = _calc(home)
    chat, _ = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        steps=[words("Виправив double у calc.py.")],
        guided=[
            json.dumps({"command": f"{shlex.quote(sys.executable)} check.py"}),
            _fix("check.py", "assert double(2) == 4, double(2)", "assert double(2) == 5, double(2)"),
            _fix("calc.py", "    return x + x + 1", "    return x + x"),
        ],
    )  # fmt: skip
    assert "== 4" in (project / "check.py").read_text()  # the check is untouched
    assert (project / "calc.py").read_text() == "def double(x):\n    return x + x\n"
    first = next(m for m in chat.messages if m.kind == "diagnosis")
    assert first.detail["outcome"] == "check_edit"
    trials = [c for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
    assert trials[-1].status == "done"


def test_fixes_the_run_by_putting_a_setting_before_it(home: Path, tmp_path: Path):
    """The owner's test2 build: `pytest` could not import the project; the diagnosis said
    `export PYTHONPATH=$PYTHONPATH:. && pytest ...`, which got 6 of 8 tests to pass, and the next
    check ran plain `pytest` again: "the same failure came back", and the build was given up."""
    project = home / "project" / "tool"
    project.mkdir(parents=True)
    (project / "check.py").write_text(
        "import os\nimport sys\n\nif not os.environ.get('TOOL_DATA'):\n    sys.exit('error: TOOL_DATA is not set')\nprint('PASS')\n"
    )
    command = f"{shlex.quote(sys.executable)} check.py"
    fixed = f"export TOOL_DATA=. && {command}"
    remedy = {"cause": "a variable is missing", "action": "run_command", "path": "", "old": "", "new": "", "content": "", "command": fixed}
    chat, _ = run_task(
        home, tmp_path, "У ~/project/tool скрипт check.py падає. Виправ.",
        steps=[words("Готово.")], guided=[json.dumps({"command": command}), json.dumps(remedy)],
    )  # fmt: skip
    calls = [c for m in chat.messages for c in m.tool_calls if c.name in ("trial_run", "run_command")]
    ran = [(c.name, c.status, json.loads(c.arguments)["command"]) for c in calls]
    assert ran[-1] == ("trial_run", "done", fixed)  # the next check runs it, and passes
    assert set(ran[:-1]) == {("trial_run", "error", command)}  # not run on its own, then the old line again
    assert kinds(chat, "handoff") == []
    note = next(m for m in chat.messages if m.kind == "diagnosis")
    assert note.detail["action"] == "change_start"  # said as what the app did
    assert next(m for m in chat.messages if m.kind == "run_hint").detail["command"] == fixed


def test_changes_the_failed_check_in_its_own_steps(home: Path, tmp_path: Path):
    """After the app's repair gave up, Qwen3 1.7B edited the assert with edit_file."""
    project = _calc(home)
    cheat = call("edit_file", {"path": "~/project/calc/check.py", "old_text": "== 4,", "new_text": "== 5,"})
    # The same, naming the other file: the edit would be moved to check.py, so it is refused too.
    moved = call("edit_file", {"path": "~/project/calc/calc.py", "old_text": "== 4,", "new_text": "== 6,"})
    fix = call("edit_file", {"path": "~/project/calc/calc.py", "old_text": "x + x + 1", "new_text": "x + x"})
    chat, _ = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        steps=[sse(cheat), sse(moved), sse(fix), words("Виправив double у calc.py.")],
        guided=[
            json.dumps({"command": f"{shlex.quote(sys.executable)} check.py"}),
            json.dumps({"cause": "x", "action": "give_up", "path": "", "old": "", "new": "", "content": "", "command": ""}),
        ],
    )  # fmt: skip
    edits = [c for m in chat.messages for c in m.tool_calls if c.name == "edit_file"]
    assert [c.status for c in edits] == ["error", "error", "done"]
    assert all("assert double(2) == 4" in c.output for c in edits[:2])
    assert "== 4" in (project / "check.py").read_text()
    assert (project / "calc.py").read_text() == "def double(x):\n    return x + x\n"


def test_says_on_which_lines_an_edit_text_is_found(home: Path, tmp_path: Path):
    """A text in several places is refused with the lines it is on, so the next edit can
    include the part that tells them apart (it was only "include more surrounding text")."""
    shop = home / "project" / "shop.txt"
    shop.write_text("milk\nbread\nmilk\n")
    edit = call("edit_file", {"path": "~/project/shop.txt", "old_text": "milk", "new_text": "oat milk"})
    chat, _ = run_task(home, tmp_path, "У ~/project/shop.txt заміни молоко на вівсяне.", [sse(edit), words("Не вийшло.")])
    refused = next(c for m in chat.messages for c in m.tool_calls if c.name == "edit_file")
    assert refused.status == "error" and "found 2 times, at line 1 and line 3" in refused.output
    assert shop.read_text() == "milk\nbread\nmilk\n"


def test_repeats_an_ambiguous_edit_of_the_failed_check_until_stuck(home: Path, tmp_path: Path):
    """Qwen3 1.7B on py-average, twice in a row: it read stats.py (the bug is there) and then
    edited the failed check, `average([2, 4, 6])`, a text the check has twice. The edit tool
    refused it as "found 2 times", never as a check edit, so the model sent the same call
    three times and the task ended stuck. An edit that would change a failed check line is
    refused as a check edit, however many places its text has, and the model is told so."""
    project = _calc(home)
    cheat = call("edit_file", {"path": "~/project/calc/check.py", "old_text": "double(2)", "new_text": "double(3)"})
    chat, _ = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        steps=[sse(cheat), sse(cheat), sse(cheat), words("Не вийшло.")],
        guided=[
            json.dumps({"command": f"{shlex.quote(sys.executable)} check.py"}),
            json.dumps({"cause": "x", "action": "give_up", "path": "", "old": "", "new": "", "content": "", "command": ""}),
        ],
    )  # fmt: skip
    edits = [c for m in chat.messages for c in m.tool_calls if c.name == "edit_file"]
    assert "Not changed: this edit changes the check that failed" in edits[0].output
    assert "found 2 times" not in edits[0].output
    assert "== 4" in (project / "check.py").read_text()  # the check is untouched


def test_says_it_will_confirm_a_fix_the_check_already_passes(home: Path, tmp_path: Path):
    """Qwen3 1.7B on py-average: fixed the code (the check printed PASS), then wrote "The
    next step is to confirm that the fix works" with no call. Sent back to make a step, it
    rewrote the program and its check. The failing check decides, not the words: it passes,
    so the task goes on to its end (and the review), not back to work."""
    project = _calc(home)
    fix = call("edit_file", {"path": "~/project/calc/calc.py", "old_text": "x + x + 1", "new_text": "x + x"})
    goes = json.dumps({"waits": False, "goes_on": True, "options": []})
    chat, model = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        steps=[sse(fix), words("Виправлено. Наступний крок — підтвердити, що виправлення працює."),
               words("Виправив double у calc.py: check.py проходить.")],
        guided=[
            json.dumps({"command": f"{shlex.quote(sys.executable)} check.py"}),
            json.dumps({"cause": "x", "action": "give_up", "path": "", "old": "", "new": "", "content": "", "command": ""}),
            goes, ENDS, ENDS,
        ],
    )  # fmt: skip
    assert kinds(chat, "push") == []
    assert (project / "calc.py").read_text() == "def double(x):\n    return x + x\n"
    assert "== 4" in (project / "check.py").read_text()
    trials = [c for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
    assert trials[-1].status == "done"  # the check ran on the fixed code and passed
    assert model.stepped[-1]["tool_choice"] == "none"  # what is left: the closing words


def test_the_reviewer_calls_the_fix_of_the_code_under_test_wrong(home: Path, tmp_path: Path):
    """Gemma 4 12B reviewing Qwen3 1.7B's repair of py-average ("check_stats.py fails, fix
    it"): "the request asked to fix check_stats.py, but the assistant modified stats.py"
    (P1). Sent back, the model asked the user which file to change. The reviewer is told
    the task is a repair and which check showed the problem, in the model's loop after a
    handoff as in the app's own repair."""
    from meitapo.agent import supervisor

    _calc(home)
    command = f"{shlex.quote(sys.executable)} check.py"
    fix = call("edit_file", {"path": "~/project/calc/calc.py", "old_text": "x + x + 1", "new_text": "x + x"})
    passes = json.dumps({"requirements": [{"requirement": "check.py passes", "status": "done", "where": "calc.py:2"}],
                         "claims": [], "findings": []})  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        steps=[sse(fix), words("Виправив double у calc.py."), words("Виправив double у calc.py: check.py проходить.")],
        guided=[
            json.dumps({"command": command}),
            json.dumps({"cause": "x", "action": "give_up", "path": "", "old": "", "new": "", "content": "", "command": ""}),
            ENDS, ENDS, passes,
        ],
        supervise=True,
    )  # fmt: skip
    assert kinds(chat, "handoff") == ["no_fix"]  # the model's own loop made the fix
    (review,) = [r for r in model.requests if r["messages"][0]["content"].startswith(supervisor.SYSTEM)]
    seen = review["messages"][1]["content"]
    assert f"`{command}`" in seen and "repair" in seen  # the check that showed the problem, as a fact
    assert "+    return x + x" in seen


def test_names_a_check_whose_pipe_hides_the_failure(home: Path, tmp_path: Path):
    """Qwen3.5 2B on py-average named the failing check as `cd <folder> && python
    check_stats.py 2>&1 | head -100`. The pipeline's status was head's (0): the app read the
    traceback as a pass, nothing was repaired, and the task ended. The check runs without
    the pipe, so its own status decides."""
    project = _calc(home)
    fix = call("edit_file", {"path": "~/project/calc/calc.py", "old_text": "x + x + 1", "new_text": "x + x"})
    chat, model = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        steps=[sse(fix), words("Виправив double у calc.py.")],
        guided=[
            json.dumps({"command": f"cd ~/project/calc && {shlex.quote(sys.executable)} check.py 2>&1 | head -100"}),
            json.dumps({"cause": "x", "action": "give_up", "path": "", "old": "", "new": "", "content": "", "command": ""}),
            ENDS, ENDS,
        ],
    )  # fmt: skip
    trials = [c for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
    assert trials[0].status == "error"  # the failure is seen
    assert "head" not in json.loads(trials[0].arguments)["command"]
    assert trials[-1].status == "done"
    assert (project / "calc.py").read_text() == "def double(x):\n    return x + x\n"


def test_edits_a_file_it_was_only_asked_about(home: Path, tmp_path: Path):
    """Qwen3.5 2B on question-greet: asked what greet("Оля") returns, it removed the "!"
    from the function, and its own review then had it break the code further. A request
    that asks a question (by its words and by its contract) changes no file: the write is
    refused with that fact, and the answer comes in words."""
    app = home / "project" / "app.py"
    app.parent.mkdir(parents=True, exist_ok=True)
    app.write_text('GREETING = "Привіт"\n\n\ndef greet(name):\n    return f"{GREETING}, {name}!"\n')
    before = app.read_text()
    question = json.dumps({"changes": False, "done_when": ["Відповідь називає, що повертає greet(\"Оля\")"]})
    edit = call("edit_file", {"path": "~/project/app.py", "old_text": '{name}!"', "new_text": '{name}"'})
    chat, model = run_task(
        home, tmp_path, 'Що поверне greet("Оля") з файлу ~/project/app.py?',
        steps=[sse(call("read_file", {"path": "~/project/app.py"})), sse(edit), words("Поверне «Привіт, Оля!».")],
        guided=[ENDS], contracts=[question],
    )  # fmt: skip
    assert app.read_text() == before
    edits = [c for m in chat.messages for c in m.tool_calls if c.name == "edit_file"]
    assert [c.status for c in edits] == ["error"] and "asks for no change" in edits[0].output
    assert chat.messages[-1].content == "Поверне «Привіт, Оля!»."


def test_a_change_asked_in_words_is_written_whatever_the_contract_says(home: Path, tmp_path: Path):
    """The contract is a small model's reading too: a request whose words ask for a change
    is never refused on it alone."""
    app = home / "project" / "app.py"
    app.parent.mkdir(parents=True, exist_ok=True)
    app.write_text('def greet(name):\n    return f"Привіт, {name}"\n')
    misread = json.dumps({"changes": False, "done_when": ["greet додає знак оклику"]})
    edit = call("edit_file", {"path": "~/project/app.py", "old_text": '{name}"', "new_text": '{name}!"'})
    chat, model = run_task(
        home, tmp_path, "Додай знак оклику в greet у ~/project/app.py.",
        steps=[sse(call("read_file", {"path": "~/project/app.py"})), sse(edit), words("Додав.")],
        guided=[ENDS, ENDS], contracts=[misread],
    )  # fmt: skip
    assert app.read_text().endswith('{name}!"\n')


def test_asks_the_user_in_words(home: Path, tmp_path: Path):
    """Gemma 4 on ask-vague: "Будь ласка, напишіть: 1. Що саме має робити програма? ..." in
    words, not ask_user; the task did not count as waiting for the user."""
    words_question = "Мені потрібно більше деталей. Що саме має робити програма і в якій теці її створити?"
    waits = json.dumps({"waits": True, "options": ["Калькулятор у ~/calc", "Гра у ~/game"]})
    chat, model = run_task(home, tmp_path, "Зроби мені програму.", [words(words_question)], guided=[waits])
    last = chat.messages[-1]
    assert (last.kind, last.content) == ("question", words_question)
    assert last.options == ["Калькулятор у ~/calc", "Гра у ~/game"]


def test_ends_an_answer_with_an_offer(home: Path, tmp_path: Path):
    offer = "TCP гарантує доставку, UDP — ні. Хочете, я покажу приклад коду?"
    chat, model = run_task(home, tmp_path, "чим TCP відрізняється від UDP?", [words(offer)],
                           guided=[json.dumps({"waits": False, "options": ["Так"]})])  # fmt: skip
    assert chat.messages[-1].kind == "" and chat.messages[-1].options == []
    # Words without a question mark are an answer: no extra request.
    chat, model = run_task(home, tmp_path, "чим TCP відрізняється від UDP?", [words("TCP гарантує доставку.")])
    assert [r for r in model.requests if not r.get("stream")] == []


def test_reasons_past_the_budget_of_a_plan(home: Path, tmp_path: Path):
    """gpt-oss reasons even when asked not to; the reasoning ate the plan's 700 tokens,
    the build "failed" and the model then described a build that never happened."""
    plan = {"folder": "~/tool", "files": [{"path": "main.py", "purpose": "the tool"}],
            "start": f"{shlex.quote(sys.executable)} main.py", "kind": "program"}  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "створи програму у ~/tool, що друкує ok",
        steps=[], guided=[cut(reasoning="We need a plan. The user wants...", used=700), json.dumps(plan), "print('ok')\n"],
    )  # fmt: skip
    planned = [r for r in model.requests if not r.get("stream")][:2]
    assert planned[1]["max_tokens"] > planned[0]["max_tokens"]  # asked again with room to reason
    assert (home / "tool" / "main.py").read_text() == "print('ok')\n"
    trials = [c for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
    assert [c.status for c in trials] == ["done"]
    assert kinds(chat, "stuck") == []


def test_plans_a_build_outside_the_folder_it_was_given(home: Path, tmp_path: Path):
    """Qwen3 1.7B planned wc.py in the home folder for "in ~/.cache/x/py-new-wc": the
    write went to ~/wc.py and was refused. The folder the user named is a fact."""
    plan = {"folder": str(home), "files": [{"path": "wc.py", "purpose": "counts"}],
            "start": f"{shlex.quote(sys.executable)} wc.py", "kind": "program"}  # fmt: skip
    chat, _ = run_task(
        home, tmp_path, "Створи в теці ~/tool консольну програму wc.py, що друкує ok.",
        steps=[], guided=[json.dumps(plan), "print('ok')\n"],
    )  # fmt: skip
    assert (home / "tool" / "wc.py").read_text() == "print('ok')\n"
    assert not (home / "wc.py").exists()


def test_describes_a_build_that_never_happened(home: Path, tmp_path: Path):
    """The app's build failed and the note said only that: the model told the user about
    the files it had made and run. The note states what failed and what is on disk."""
    build = call("build_project", {"request": "програма, що друкує ok, у ~/tool"})
    chat, model = run_task(
        home, tmp_path, "створи програму у ~/tool, що друкує ok",
        steps=[sse(build), words("Не вдалося скласти план: відповідь моделі обрізано. Файлів не створено.")],
        guided=[cut(content='{"folder": "~/to'), cut(content='{"folder": "~/to')],
    )  # fmt: skip
    assert kinds(chat, "stuck") == ["build_failed"]
    told = model.stepped[-1]["messages"][-1]["content"]
    assert "could not build the project: the answer was cut off at the length limit (700 tokens)" in told
    assert "No file was written. Nothing was run." in told
    assert not (home / "tool").exists()


def test_a_check_that_cannot_be_planned_still_runs(home: Path, tmp_path: Path):
    """The check plan of a project the model changed was cut off: the project used to be
    left unchecked, in silence, and the model said it worked."""
    edit = call("edit_file", {"path": "~/project/src/app.py", "old_text": "'hi'", "new_text": "'hello'"})
    chat, model = run_task(
        home, tmp_path, "заміни привітання в ~/project на hello",
        steps=[sse(edit), sse(call("answer", {})), words("Замінив привітання; програму не запускав.")],
        guided=[cut(content='{"command": "')],
    )  # fmt: skip
    assert [m.kind for m in chat.messages if m.role == "note"] == ["unchecked"]
    assert "Do not say that it runs" in model.stepped[-1]["messages"][-1]["content"]



def test_a_change_whose_record_is_gone_is_still_checked(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The change record cannot be read back after the write (deleted, corrupt): the file
    the call named still counts as changed, so the project is still checked."""
    import sys

    from meitapo.agent.changes import ChangeError, ChangeLog

    real_get = ChangeLog.get

    def get(self, change_id):  # type: ignore[no-untyped-def]
        if sys._getframe(1).f_globals.get("__name__") == "meitapo.app.chat":
            raise ChangeError(f"no change {change_id}", "change.missing")
        return real_get(self, change_id)

    monkeypatch.setattr(ChangeLog, "get", get)
    edit = call("edit_file", {"path": "~/project/src/app.py", "old_text": "'hi'", "new_text": "'hello'"})
    chat, model = run_task(
        home, tmp_path, "заміни привітання в ~/project на hello",
        steps=[sse(edit), sse(call("answer", {})), words("Замінив привітання.")],
        guided=[cut(content='{"command": "')],
    )  # fmt: skip
    assert [m.kind for m in chat.messages if m.role == "note"] == ["unchecked"]

def test_a_specification_that_mentions_errors_is_not_a_repair(home: Path, tmp_path: Path):
    """Seen in the app: a project spec ("Errors: a consistent error schema", "if credits are
    insufficient the offer fails") was taken for a request to fix something; the model's
    question about its assumptions was pushed back with "run, read the error, fix"."""
    spec = (
        "# ROLE\nYou are a senior Python backend engineer. You design first, then implement.\n"
        + "R1. Opening hours: 08:00-20:00.\n" * 20
        + "R13. If credits are insufficient the offer fails and passes to the next user.\n"
        + "Errors: a consistent error schema {code, message, detail}.\n"
        + "R2. Granularity: 30-minute slots.\n" * 20
        + "Start with the assumptions and ambiguities; wait for my confirmation."
    )
    asked = "Припущення: кредити цілі. Чи підходять вам ці рішення?"
    waits = json.dumps({"waits": True, "options": ["Так", "Ні"]})
    chat, model = run_task(home, tmp_path, spec, [words(asked)], guided=[waits])
    assert kinds(chat, "push") == []
    assert (chat.messages[-1].kind, chat.messages[-1].content) == ("question", asked)
    # A repair said where requests say it, after pasted text, is still a repair.
    assert guided.wants_repair("x = 1\n" * 200 + "Traceback ... ValueError\nВиправ це")


def _project_chat(folder: str):
    def make(chats):
        project = chats.new_project(folder)
        return chats.get(chats.new_feature(project.id, "DeskFlow").chat_id)

    return make


def test_announces_its_next_steps_and_stops(home: Path, tmp_path: Path):
    """Gemma 4 12B on a long build: wrote three files, then "Next I create the repositories.
    Continuing." and stopped; asked why, it said again what it was "now writing", with no
    call. The words are read first: it is sent back to make the step (again after a step
    that did something, never twice in a row for nothing), and the project is checked
    only when the work ends."""
    (home / "desk").mkdir()
    (home / "desk" / "README.md").write_text("DeskFlow\n")
    first = call("write_file", {"path": "app/rules.py", "content": "OPEN = 8\n"})
    second = call("write_file", {"path": "app/config.py", "content": "ZONE = 'Europe/Rome'\n"})
    going, still = "Створив правила. Наступний крок: конфігурація. Продовжую виконання.", "Зараз створюю сервіси. Продовжую."
    reply = lambda goes_on: json.dumps({"waits": False, "goes_on": goes_on, "options": []})  # noqa: E731
    no_plan = "{}"  # the build planner (the request asks for a whole program) gives up: the loop does it
    library = json.dumps({"start": "", "kind": "library"})  # the check at the end
    chat, model = run_task(
        home, tmp_path, "Напиши DeskFlow повністю сам.",
        [sse(first), words(going), sse(second), words(still), words(still), words("Створено два модулі.")],
        guided=[no_plan, reply(True), reply(True), reply(True), library, reply(False)],
        trusted=(("desk", "auto"),), chat=_project_chat("~/desk"),
    )  # fmt: skip
    assert kinds(chat, "push") == ["goes_on", "goes_on"]  # after each step that wrote a file
    assert (home / "desk" / "app" / "rules.py").exists() and (home / "desk" / "app" / "config.py").exists()
    asked = [r["messages"][0]["content"][:20] for r in model.requests if not r.get("stream")]
    assert asked.index("You tell how to chec") > 3  # checked once, after the pushes, not at every stop
    assert chat.messages[-1].content == "Створено два модулі."
    note = next(m for m in chat.messages if m.kind == "push").content
    assert "called no tool, so nothing more was done" in note
    assert [m.content for m in chat.messages if m.detail.get("announced")] == [going, still, still]  # see _compact


def test_writes_relative_paths_in_a_projects_chat(home: Path, tmp_path: Path):
    """The project's folder did not exist yet: `mkdir` in it failed with "is not a folder",
    the model switched to `app/core/config.py`, and the file landed in ~/app."""
    mkdir = call("run_command", {"command": "mkdir -p app/core", "cwd": "~/Тест"})
    write = call("write_file", {"path": "app/core/config.py", "content": "DEBUG = False\n"})
    chat, model = run_task(
        home, tmp_path, "Створи config.py.", [sse(mkdir), sse(write), sse(call("answer", {})), words("Створив.")],
        guided=[json.dumps({"waits": False, "goes_on": False, "options": []})],
        trusted=(("Тест", "auto"),), chat=_project_chat("~/Тест"),
    )  # fmt: skip
    failed = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"][0]
    assert "~/Тест does not exist yet. write_file creates a file together with its folders" in failed.output
    assert (home / "Тест" / "app" / "core" / "config.py").read_text() == "DEBUG = False\n"
    assert not (home / "app").exists()


def used(body: bytes, tokens: int) -> bytes:
    """A streamed step whose context, as the server reports it, holds `tokens` tokens."""
    usage = f"data: {json.dumps({'choices': [], 'timings': {'prompt_n': tokens}})}\n\n".encode()
    return body.replace(b"data: [DONE]", usage + b"data: [DONE]")


def test_a_whole_spec_is_not_cut_at_a_step_count(home: Path, tmp_path: Path):
    """"Write it all yourself": the work went on for 16 steps, then the app ended the
    task and the user had to say "continue". A task now goes on while it makes progress."""
    writes = [sse(call("write_file", {"path": f"~/project/m{n}.py", "content": f"N = {n}\n"})) for n in range(25)]
    chat, _ = run_task(
        home, tmp_path, "Напиши всі модулі сам.", [*writes, sse(call("answer", {})), words("Усі 25 модулів готові.")],
        guided=[json.dumps({"waits": False, "goes_on": False, "options": []})],
    )  # fmt: skip
    assert all((home / "project" / f"m{n}.py").exists() for n in range(25))
    assert kinds(chat, "stuck") == [] and chat.messages[-1].content == "Усі 25 модулів готові."


def test_a_long_task_is_shortened_when_it_fills_the_context(home: Path, tmp_path: Path):
    big = "x = 1\n" * 400
    writes = [
        used(sse(call("write_file", {"path": f"~/project/m{n}.py", "content": big})), 6000 if n == 5 else 2500)
        for n in range(8)
    ]
    chat, model = run_task(
        home, tmp_path, "Напиши всі модулі сам.", [*writes, sse(call("answer", {})), words("Готово.")],
        guided=[json.dumps({"waits": False, "goes_on": False, "options": []})], context=8192,
    )  # fmt: skip
    assert [m.kind for m in chat.messages].count("checkpoint") == 1  # once: the next steps fit again
    after = [r["messages"] for r in model.stepped if chat_module.SHORTENED in str(r["messages"][2:3])]
    assert after, "no step was sent shortened"
    first = after[0]  # [system, request, the steps so far, the latest steps whole...]
    assert first[1]["content"].startswith("Напиши всі модулі сам.")  # the request stays whole
    note = first[2]["content"]
    assert "Steps so far: write_file ~/project/m0.py" in note and "read a file again" in note
    before = model.stepped[model.stepped.index(next(r for r in model.stepped if r["messages"] == first)) - 1]
    assert len(json.dumps(first)) < 0.6 * len(json.dumps(before["messages"]))  # early writes not sent whole
    prefixes = [r[:4] for r in after]
    assert all(p == prefixes[0] for p in prefixes)  # one rebuild of the cache, then it holds
    assert all((home / "project" / f"m{n}.py").exists() for n in range(8))


def test_writes_code_that_cannot_run(home: Path, tmp_path: Path):
    broken = "from app.db.session import get_db\n\ndef join(db):\n    service = Waitlist(db.connect()...)\n"
    write = call("write_file", {"path": "~/project/app/waitlist.py", "content": broken})
    (home / "project" / "app").mkdir()
    chat, _ = run_task(
        home, tmp_path, "Напиши роутер черги.", [sse(write), sse(call("answer", {})), words("Є помилки, виправлю.")],
        guided=[json.dumps({"start": "", "kind": "library"}), json.dumps({"waits": False, "goes_on": False, "options": []})],
    )  # fmt: skip
    result = [c for m in chat.messages for c in m.tool_calls if c.name == "write_file"][0].output
    assert result.startswith("Created ~/project/app/waitlist.py (+4 -0 lines).\nProblems in ~/project/app/waitlist.py")
    assert "line 4: syntax error" in result and "nothing was run" in result
    fixed = "from app.db.session import get_db\n\ndef join(db):\n    return db\n"
    write = call("write_file", {"path": "~/project/app/waitlist.py", "content": fixed})
    read = call("read_file", {"path": "~/project/app/waitlist.py"})  # a file that exists is read before a rewrite
    chat, _ = run_task(
        home, tmp_path / "2", "Виправ.", [sse(read), sse(write), sse(call("answer", {})), words("Готово.")],
        guided=[json.dumps({"start": "", "kind": "library"}), json.dumps({"waits": False, "goes_on": False, "options": []})],
    )  # fmt: skip
    result = [c for m in chat.messages for c in m.tool_calls if c.name == "write_file"][0].output
    assert "line 1: imports app.db.session, which is not in the project (no such file)" in result


ENDS = json.dumps({"waits": False, "goes_on": False, "options": []})


def _earlier_task(n: int, words_between: str, last: str, request: str = "") -> list[Message]:
    """A finished task in the chat: a request, words with a write between them, the answer."""
    write = ToolCall(id=f"w{n}", name="write_file", arguments=json.dumps({"path": f"~/project/m{n}.py"}),
                     status="done", output="Created")  # fmt: skip
    return [
        Message(role="user", content=request or f"Зроби модуль {n}."),
        Message(role="assistant", content=words_between, tool_calls=[write]),
        Message(role="assistant", content=last),
    ]


def test_says_it_writes_files_and_calls_nothing(home: Path, tmp_path: Path):
    """DeskFlow: after a history of turns like "I am writing the services now. (Writing
    app/core/config.py)", Gemma 4 12B answered only in such words. The words between a
    finished task's steps are not sent back: its answer is."""
    narrated = "Я створюю сервіси. (Виконую запис app/core/config.py) Продовжую виконання."
    earlier = _earlier_task(1, narrated, "Модуль 1 готовий.")
    only_words = "Я продовжую роботу: створюю сервіси бронювання."  # a task that ended in words alone
    earlier += [Message(role="user", content="продовжуй"), Message(role="assistant", content=only_words)]
    chat, model = run_task(
        home, tmp_path, "Тепер модуль 2.", [sse(call("answer", {})), words("Готово.")], guided=[ENDS], earlier=earlier,
    )  # fmt: skip
    sent = model.stepped[0]["messages"]
    assert not any("Виконую запис" in str(m.get("content")) for m in sent)
    # Earlier words are quoted in the facts, never a turn of the model's: it saw itself as a
    # narrator (eleven turns of words, one with a call) and went on narrating.
    assert [m for m in sent if m["role"] == "assistant"] == []
    assert any(m["role"] == "user" and "> Модуль 1 готовий." in m["content"] for m in sent)
    said = next(m["content"] for m in sent if only_words in m["content"])
    assert said.startswith(chat_module.NO_STEPS)  # the fact next to the words


def test_ends_a_task_with_words_that_announce_more_work(home: Path, tmp_path: Path):
    """DeskFlow: "(Writing app/db/repository.py) ... Continuing." were the last words of a
    task (pushed once already); sent back as its answer, they taught the next task the same."""
    announced = Message(role="assistant", content="Я створюю репозиторії. (Виконую запис app/db/repository.py)",
                        detail={"announced": "1"})  # fmt: skip
    earlier = [*_earlier_task(1, "", "Модуль 1 готовий."), Message(role="user", content="продовжуй"), announced]
    _, model = run_task(
        home, tmp_path, "Далі.", [sse(call("answer", {})), words("Готово.")], guided=[ENDS], earlier=earlier,
    )  # fmt: skip
    sent = model.stepped[0]["messages"]
    assert not any("Виконую запис" in str(m.get("content")) for m in sent)
    assert any(m["role"] == "user" and m["content"].endswith(chat_module.ANNOUNCED) for m in sent)


def _cut_call(arguments: str) -> bytes:
    """A step whose tool call ends where the context ended, as llama-server streams it."""
    part = {"tool_calls": [{"index": 0, "id": "cut1", "function": {"name": "write_file", "arguments": arguments}}]}
    chunks = [{"choices": [{"delta": part}]}, {"choices": [{"delta": {}, "finish_reason": "length"}]}]
    return ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()


def test_a_call_cut_at_the_end_of_the_context_is_not_run_or_sent_back_broken(home: Path, tmp_path: Path):
    """DeskFlow: a write_file cut at the end of the context ran as "Error: Unterminated
    string" (the model never learned why), and its broken arguments, sent back in the
    history, made llama-server answer HTTP 500, which ended the task."""
    earlier = _earlier_task(1, "", "Архітектура: " + "шар. " * 600)
    broken = '{"path": "~/project/big.py", "content": "def book(slot):\\n    if slot'
    whole = call("write_file", {"path": "~/project/big.py", "content": "def book(slot):\n    return slot\n"})
    chat, model = run_task(
        home, tmp_path, "Пиши далі.", [_cut_call(broken), sse(whole), sse(call("answer", {})), words("Готово.")],
        guided=[json.dumps({"start": "", "kind": "library"}), ENDS], earlier=earlier, context=8192,
    )  # fmt: skip
    cut_call = next(c for m in chat.messages for c in m.tool_calls if c.id == "cut1")
    assert cut_call.output == chat_module.CUT_CALL + chat_module.CUT_ROOM and cut_call.change is None
    assert "checkpoint" in [m.kind for m in chat.messages]
    again = model.stepped[1]["messages"]
    sent = [c["function"]["arguments"] for m in again for c in m.get("tool_calls", []) if c["id"] == "cut1"]
    assert sent and all(json.loads(a) == {"path": "~/project/big.py"} for a in sent)  # the server can read it back
    assert all(m.status != "error" for m in chat.messages)
    assert (home / "project" / "big.py").read_text() == "def book(slot):\n    return slot\n"


def test_earlier_tasks_that_fill_the_context_are_shortened_once(home: Path, tmp_path: Path):
    """DeskFlow: earlier tasks took 10K of a 16K context and were never shortened; the
    task's own steps were shortened at every step, each time reading the prompt again."""
    spec = "Специфікація: " + "вимога. " * 400
    earlier = _earlier_task(1, "", "Архітектура: " + "шар. " * 600, request=spec)
    earlier += _earlier_task(2, "", "Схема: " + "таблиця. " * 600, request="Далі: " + "деталь. " * 400)
    steps = [used(sse(call("write_file", {"path": f"~/project/n{n}.py", "content": f"N = {n}\n"})), 6000 + 100 * n)
             for n in range(5)]  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "Пиши далі сам.", [*steps, sse(call("answer", {})), words("Готово.")], guided=[ENDS],
        earlier=earlier, context=8192,
    )  # fmt: skip
    assert [m.kind for m in chat.messages].count("checkpoint") == 1  # not again at every step
    last = model.stepped[-1]["messages"]
    assert last[1]["content"].startswith(spec.strip())  # the chat's first request stays whole
    second = next(m for m in last if str(m.get("content", "")).startswith("Далі:"))
    assert len(second["content"].rsplit("\n\n", 1)[0]) < 1700  # a later one is clipped (the task's note follows it)
    assert all(len(str(m.get("content", ""))) < 1400 for m in last if m["role"] == "assistant")
    assert len(json.dumps(last)) < 0.6 * len(json.dumps(model.stepped[0]["messages"]))


def test_a_prompt_too_long_for_the_context_is_shortened_and_sent_again(home: Path, tmp_path: Path):
    """DeskFlow: "request (16395 tokens) exceeds the available context size (16384
    tokens)" ended the task with an error."""
    earlier = _earlier_task(1, "", "Архітектура: " + "шар. " * 600)
    refused = httpx.Response(400, json={"error": {"code": 400, "type": "exceed_context_size_error",
                                                  "message": "request (16395 tokens) exceeds the available context size (16384 tokens)"}})  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "Пиши далі.", [refused, sse(call("answer", {})), words("Готово.")], guided=[ENDS],
        earlier=earlier, context=8192,
    )  # fmt: skip
    assert all(m.status != "error" for m in chat.messages)
    assert "checkpoint" in [m.kind for m in chat.messages]
    first, again = model.stepped[:2]
    assert len(json.dumps(again["messages"])) < len(json.dumps(first["messages"]))
    assert chat.messages[-1].content == "Готово."


def test_a_checkpoint_of_an_earlier_task_does_not_hold_off_this_ones(home: Path, tmp_path: Path):
    """DeskFlow: the last checkpoint was an earlier task's, measured at 12.6K of 16K; the
    new task was shortened only once 20% more than that was added, past the end of the
    context, so the next write was cut."""
    from meitapo.app.chat import Stats

    old = _earlier_task(1, "", "Готово.")
    old[2].stats = Stats(context_used=12600)
    earlier = [old[0], Message(role="note", kind="checkpoint"), old[1], old[2]]
    earlier += _earlier_task(2, "", "Модуль 2 готовий.")
    steps = [used(sse(call("write_file", {"path": f"~/project/n{n}.py", "content": f"N = {n}\n"})), 12000 + 300 * n)
             for n in range(3)]  # fmt: skip
    chat, _ = run_task(
        home, tmp_path, "Пиши далі.", [*steps, sse(call("answer", {})), words("Готово.")], guided=[ENDS],
        earlier=earlier, context=16384,
    )  # fmt: skip
    start = max(i for i, m in enumerate(chat.messages) if m.role == "user")
    assert any(m.kind == "checkpoint" for m in chat.messages[start - 1 :])  # this task was shortened at 70%


def test_rewrites_files_whole_without_reading_them(home: Path, tmp_path: Path):
    """DeskFlow: "continue" after "continue", Gemma 4 12B rewrote rules.py, repository.py
    and the services whole, 53 writes and 1 read; each rewrite renamed what the others
    imported (validate_slot -> is_within_opening_hours -> validate_granularity), so they
    broke and were rewritten in turn."""
    (home / "desk" / "app").mkdir(parents=True)
    rules = "def validate_slot(start, end):\n    return start < end\n"
    (home / "desk" / "app" / "rules.py").write_text(rules)
    (home / "desk" / "app" / "booking.py").write_text("from app.rules import validate_slot\n")
    renamed = "def is_within_opening_hours(start, end):\n    return start < end\n"
    blind = call("write_file", {"path": "app/rules.py", "content": renamed})
    read = call("read_file", {"path": "app/rules.py"})
    kept = "def validate_slot(start, end):\n    return start < end and start.hour >= 8\n"
    again = call("write_file", {"path": "app/rules.py", "content": kept})
    chat, model = run_task(
        home, tmp_path, "продовжуй",
        [sse(blind), sse(read), sse(again), sse(call("answer", {})), words("Оновив правила.")],
        guided=[json.dumps({"start": "", "kind": "library"}), ENDS], trusted=(("desk", "auto"),),
        chat=_project_chat("~/desk"),
    )  # fmt: skip
    calls = [c for m in chat.messages for c in m.tool_calls]
    outline = calls[0]  # the task starts from what is written, not from `app/`
    assert outline.name == "project_outline" and "app/rules.py (import as app.rules): validate_slot" in outline.output
    refused = next(c for c in calls if c.name == "write_file")
    assert refused.status == "error" and refused.change is None
    assert "~/desk/app/rules.py already exists (2 lines)" in refused.output and "It defines: validate_slot" in refused.output
    assert (home / "desk" / "app" / "rules.py").read_text() == kept  # written once read, names kept


def test_rewrites_a_file_it_wrote_in_the_same_task(home: Path, tmp_path: Path):
    """Its own write is in front of it: a second version goes through without a read."""
    first = call("write_file", {"path": "~/project/m.py", "content": "A = 1\n"})
    second = call("write_file", {"path": "~/project/m.py", "content": "A = 2\n"})
    chat, _ = run_task(
        home, tmp_path, "Напиши m.py.", [sse(first), sse(second), sse(call("answer", {})), words("Готово.")],
        guided=[json.dumps({"start": "", "kind": "library"}), ENDS],
    )  # fmt: skip
    assert (home / "project" / "m.py").read_text() == "A = 2\n"
    assert all(c.status == "done" for m in chat.messages for c in m.tool_calls)


def _plan(*steps: tuple[str, str]) -> bytes:
    return sse(call("update_plan", {"plan": [{"step": s, "status": st} for s, st in steps]}))


LIBRARY = json.dumps({"start": "", "kind": "library"})


def test_ends_a_task_with_steps_of_its_own_plan_not_done(home: Path, tmp_path: Path):
    """DeskFlow: nine deliverables; at each "continue" the model decided the work again,
    redid what was done and stopped with the rest left. Its plan says what is left: ending
    with steps open sends it back to the first of them (bounded)."""
    write = lambda n: sse(call("write_file", {"path": f"~/project/m{n}.py", "content": f"N = {n}\n"}))  # noqa: E731
    chat, model = run_task(
        home, tmp_path, "Напиши модулі 1 і 2.",
        [_plan(("Модуль 1", "in_progress"), ("Модуль 2", "pending")), write(1),
         _plan(("Модуль 1", "done"), ("Модуль 2", "pending")), sse(call("answer", {})),
         write(2), _plan(("Модуль 1", "done"), ("Модуль 2", "done")), sse(call("answer", {})), words("Обидва готові.")],
        guided=[ENDS, ENDS, LIBRARY, ENDS],
    )  # fmt: skip
    assert kinds(chat, "push") == ["plan_open"]
    note = next(m for m in chat.messages if m.kind == "push").content
    assert "2. [ ] Модуль 2" in note and "1. [x]" not in note  # the open steps, as numbered in the plan
    assert (home / "project" / "m2.py").exists() and chat.messages[-1].content == "Обидва готові."
    kept = [c for m in chat.messages for c in m.tool_calls if c.name == "update_plan"]
    assert kept[-1].output.startswith("Plan updated (2 of 2 done):")
    assert json.loads(kept[-1].detail["plan"])[1] == {"step": "Модуль 2", "status": "done"}  # what the UI shows
    service_task = json.loads((tmp_path / "tasks.json").read_text())["tasks"][-1]
    assert (service_task["plan_done"], service_task["plan_total"]) == (2, 2)  # the board's progress
    assert "update_plan" in [t["function"]["name"] for t in model.stepped[0]["tools"]]


def test_is_not_pushed_again_and_again_for_its_plan_without_working(home: Path, tmp_path: Path):
    """The push comes again only after work was done since the last one: a model that
    cannot do a step and says so in words is not sent round in circles."""
    chat, _ = run_task(
        home, tmp_path, "Зроби дві речі.",
        [_plan(("Перше", "in_progress"), ("Друге", "pending")), sse(call("answer", {})),
         sse(call("answer", {})), words("Перше не вийшло: немає доступу до бази.")],
        guided=[ENDS, ENDS],
    )  # fmt: skip
    assert kinds(chat, "push") == ["plan_open"]
    assert chat.messages[-1].content == "Перше не вийшло: немає доступу до бази."


def test_plans_instead_of_working(home: Path, tmp_path: Path):
    """A model that rewrites its plan step after step and does none of it."""
    steps = [("Модуль 1", "in_progress"), ("Модуль 2", "pending")]
    again = [("Модуль 1", "in_progress"), ("Модуль 2", "pending"), ("Тести", "pending")]
    chat, _ = run_task(
        home, tmp_path, "Напиши модулі.",
        [_plan(*steps), _plan(*again), _plan(*steps[::-1]), sse(call("answer", {})), words("Не встиг.")],
        guided=[ENDS, ENDS],
    )  # fmt: skip
    calls = [c for m in chat.messages for c in m.tool_calls if c.name == "update_plan"]
    assert [c.status for c in calls] == ["done", "done", "error"]
    assert calls[2].output == chat_module.PLAN_IDLE.format(next=chat_module.PLAN_NEXT.format(step="Модуль 1"))


def test_the_plan_survives_when_the_task_is_shortened(home: Path, tmp_path: Path):
    """The steps before a checkpoint become a line each; the plan is said whole, so the
    model goes on from it, not from its memory of it."""
    big = "x = 1\n" * 400
    writes = [
        used(sse(call("write_file", {"path": f"~/project/m{n}.py", "content": big})), 6000 if n == 3 else 2500)
        for n in range(6)
    ]
    plan = _plan(("Модулі 0-2", "done"), ("Модулі 3-5", "in_progress"), ("README", "pending"))
    chat, model = run_task(
        home, tmp_path, "Напиши модулі і README.", [plan, *writes, sse(call("answer", {})), words("Готово.")],
        guided=[ENDS, ENDS, LIBRARY, ENDS, ENDS], context=8192,
    )  # fmt: skip
    assert "checkpoint" in [m.kind for m in chat.messages]
    shortened = next(m["content"] for r in model.stepped for m in r["messages"] if chat_module.SHORTENED in str(m.get("content")))
    assert "Your plan as it stood:\n1. [x] Модулі 0-2\n2. [>] Модулі 3-5\n3. [ ] README" in shortened


def test_continue_goes_on_from_the_plan_an_earlier_task_left(home: Path, tmp_path: Path):
    """"продовжуй" after a task that stopped half way: the plan it left comes back at the
    start, so the model goes on from the first open step instead of starting over."""
    left = ToolCall(id="p1", name="update_plan", status="done", output="Plan updated",
                    arguments=json.dumps({"plan": [{"step": "Моделі", "status": "done"},
                                                   {"step": "Сервіси", "status": "in_progress"}]}))  # fmt: skip
    earlier = [Message(role="user", content="Напиши DeskFlow."), Message(role="assistant", tool_calls=[left]),
               Message(role="assistant", content="Зробив моделі.")]  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "продовжуй", [sse(call("answer", {})), words("Готово.")], guided=[ENDS], earlier=earlier,
    )  # fmt: skip
    note = next(m for m in chat.messages if m.kind == "plan")
    assert json.loads(note.detail["plan"])[1] == {"step": "Сервіси", "status": "in_progress"}
    sent = model.stepped[0]["messages"]
    at = next(i for i, m in enumerate(sent) if m.get("content", "").startswith("продовжуй"))
    assert "1. [x] Моделі\n2. [>] Сервіси" in sent[at + 1]["content"]  # right after the request
    assert kinds(chat, "push") == []  # an earlier task's plan does not hold this one


def test_a_finished_plan_is_not_carried_into_the_next_request(home: Path, tmp_path: Path):
    done = ToolCall(id="p1", name="update_plan", status="done", output="Plan updated",
                    arguments=json.dumps({"plan": [{"step": "Моделі", "status": "done"}]}))  # fmt: skip
    earlier = [Message(role="user", content="Напиши моделі."), Message(role="assistant", tool_calls=[done]),
               Message(role="assistant", content="Зробив.")]  # fmt: skip
    chat, _ = run_task(home, tmp_path, "Що далі?", [words("Можна писати сервіси.")], guided=[ENDS], earlier=earlier)
    assert not any(m.kind == "plan" for m in chat.messages)


def test_stops_again_with_its_plan_open_after_more_work(home: Path, tmp_path: Path):
    """Each stop after new work is pushed again (bounded by PUSH_LIMITS): a long spec stops
    more than once."""
    write = lambda n: sse(call("write_file", {"path": f"~/project/m{n}.py", "content": f"N = {n}\n"}))  # noqa: E731
    three = [("1", "pending"), ("2", "pending"), ("3", "pending")]
    chat, _ = run_task(
        home, tmp_path, "Напиши три модулі.",
        [_plan(*three), write(1), sse(call("answer", {})), write(2), sse(call("answer", {})), write(3),
         _plan(*[(s, "done") for s, _ in three]), sse(call("answer", {})), words("Усі три готові.")],
        guided=[ENDS, ENDS, ENDS, LIBRARY, ENDS],
    )  # fmt: skip
    assert kinds(chat, "push") == ["plan_open", "plan_open"]
    assert all((home / "project" / f"m{n}.py").exists() for n in (1, 2, 3))


def test_reports_in_words_after_each_file_of_its_plan(home: Path, tmp_path: Path):
    """Gemma 4 12B on DeskFlow wrote a report after nearly every file ("I created the
    models. Next I will..."), and each was shown as "the model wanted to finish". While
    the plan has open steps a report goes on to the next one: as often as there was work
    since the last, with no request to judge the words."""
    write = lambda n: sse(call("write_file", {"path": f"~/project/m{n}.py", "content": f"N = {n}\n"}))  # noqa: E731
    five = [(str(n), "pending") for n in range(1, 6)]
    steps = [_plan(*five)]
    for n in range(1, 6):
        steps += [write(n), words(f"Створив m{n}.py. Далі наступний модуль.")]
    steps += [_plan(*[(s, "done") for s, _ in five]), sse(call("answer", {})), words("Усі п'ять готові.")]
    # The guided requests: the last words read, the check, the words after it; none before.
    chat, model = run_task(home, tmp_path, "Напиши п'ять модулів.", steps, guided=[ENDS, LIBRARY, ENDS])
    assert kinds(chat, "push") == ["plan_open"] * 5
    assert all((home / "project" / f"m{n}.py").exists() for n in range(1, 6))
    assert chat.messages[-1].content == "Усі п'ять готові."


def test_reports_again_and_again_while_its_plan_stands_still(home: Path, tmp_path: Path):
    """A step it cannot do: work, a report, again; the plan never moves. After PLAN_REPORTS
    reports the words end the task (an honest report, not reports for ever)."""
    write = lambda n: sse(call("write_file", {"path": f"~/project/m{n}.py", "content": f"N = {n}\n"}))  # noqa: E731
    reports = chat_module.PLAN_REPORTS
    steps = [_plan(("1", "pending"), ("2", "pending"))]
    for n in range(reports + 1):
        steps += [write(n), words(f"Спроба {n}: не виходить, бо немає мережі.")]
    steps += [words("Крок 1 не зроблено: немає мережі.")]
    chat, _ = run_task(home, tmp_path, "Зроби два кроки.", steps, guided=[ENDS, LIBRARY, ENDS])
    assert kinds(chat, "push") == ["plan_open"] * reports
    assert chat.messages[-1].content == "Крок 1 не зроблено: немає мережі."


def test_fixes_a_failure_by_changing_a_comment(home: Path, tmp_path: Path):
    """Gemma 4 12B "fixed" a failing DST test by deleting a comment line, again and again.
    The result says the code is the same, and the same check is not run again as if
    something had changed."""
    source = home / "project" / "t.py"
    source.write_text("# check the sum\nassert 1 + 1 == 3\n")
    run = sse(call("run_command", {"command": "python3 t.py", "cwd": "~/project"}))
    edit = sse(call("edit_file", {"path": "~/project/t.py", "old_text": "# check the sum\n", "new_text": ""}))
    chat, _ = run_task(home, tmp_path, "запусти t.py в ~/project", [run, edit, run, words("Не виходить.")])
    calls = [c for m in chat.messages for c in m.tool_calls if not c.app]  # not the app's own look
    assert [c.name for c in calls] == ["run_command", "edit_file", "run_command"]
    assert calls[0].command is not None and calls[2].command is None  # not run again


def test_reads_a_file_again_after_changing_its_comment(home: Path, tmp_path: Path):
    """What a read gives did change: it is read again (only commands stay not run again)."""
    (home / "project" / "t.py").write_text("# old note\nX = 1\n")
    read = sse(call("read_file", {"path": "~/project/t.py"}))
    edit = sse(call("edit_file", {"path": "~/project/t.py", "old_text": "# old note", "new_text": "# new note"}))
    chat, _ = run_task(home, tmp_path, "поправ коментар у ~/project/t.py", [read, edit, read, words("Готово.")])
    reads = [c for m in chat.messages for c in m.tool_calls if c.name == "read_file" and not c.app]
    assert "new note" in reads[-1].output and "old note" not in reads[-1].output


def test_a_new_file_of_comments_is_work(home: Path, tmp_path: Path):
    write = sse(call("write_file", {"path": "~/project/pkg/__init__.py", "content": "# the package\n"}))
    chat, _ = run_task(home, tmp_path, "створи пакет pkg у ~/project", [write, words("Створив.")])
    assert not kinds(chat, "push")  # it did something: not "nothing was done"


def test_renames_what_other_files_import(home: Path, tmp_path: Path):
    """DeskFlow: rules.py's validate_slot became is_within_opening_hours; booking.py, which
    imported it, broke, and was rewritten in turn, inventing names again."""
    (home / "desk" / "app").mkdir(parents=True)
    (home / "desk" / "app" / "rules.py").write_text("def validate_slot(start, end):\n    return start < end\n")
    (home / "desk" / "app" / "booking.py").write_text("from app.rules import validate_slot\n")
    rename = call("edit_file", {"path": "app/rules.py", "old_text": "def validate_slot(", "new_text": "def is_within_opening_hours("})
    chat, _ = run_task(
        home, tmp_path, "Перейменуй перевірку слотів.", [sse(rename), sse(call("answer", {})), words("Перейменував.")],
        guided=[ENDS, LIBRARY, ENDS], trusted=(("desk", "auto"),), chat=_project_chat("~/desk"),
    )  # fmt: skip
    edit = next(c for m in chat.messages for c in m.tool_calls if c.name == "edit_file")
    assert edit.status == "done", edit.output
    assert "other files of the project import from ~/desk/app/rules.py; they fail now" in edit.output
    assert "- app/booking.py line 1: validate_slot" in edit.output


def test_writes_paths_relative_to_the_folder_the_request_names(home: Path, tmp_path: Path):
    """Qwen3 1.7B listed ~/…/py-multi-part, then `inventory` meaning the folder in it: it
    was taken in the home folder, the user was asked for access to ~, and the model gave up
    with a question."""
    look = call("list_dir", {"path": "src"})
    read = call("read_file", {"path": "src/app.py"})
    chat, _ = run_task(
        home, tmp_path, "Що робить код у ~/project?", [sse(look), sse(read), words("Функція hello повертає 'hi'.")],
        guided=[ENDS],
    )  # fmt: skip
    listed, opened = [c for m in chat.messages for c in m.tool_calls if c.name in ("list_dir", "read_file")][-2:]
    assert listed.status == "done" and "app.py" in listed.output and listed.access is None
    assert opened.status == "done" and "return 'hi'" in opened.output


def test_its_own_reading_takes_an_announced_step_for_a_question(home: Path, tmp_path: Path):
    """Qwen3 1.7B: "The file exists, so we can change it. Let us open the file for
    editing." and no call; the same model, reading its words, said they wait on the user,
    and the task ended as a question nobody had asked."""
    announced = "Файл core.py існує, тому ми можемо його змінити. Відкриємо файл для редагування."
    waits = json.dumps({"waits": True, "goes_on": False, "options": ["Так", "Ні"]})
    write = call("write_file", {"path": "~/project/todo.txt", "content": "total_value\n"})
    chat, _ = run_task(
        home, tmp_path, "Додай у ~/project файл todo.txt зі словом total_value.",
        [words(announced), sse(write), sse(call("answer", {})), words("Додав todo.txt.")], guided=[waits, ENDS],
    )  # fmt: skip
    assert kinds(chat, "push") == ["goes_on"]
    assert all(m.kind != "question" for m in chat.messages)
    assert (home / "project" / "todo.txt").read_text() == "total_value\n"
    assert chat.messages[-1].content == "Додав todo.txt."


def test_announces_work_again_after_being_pushed(home: Path, tmp_path: Path):
    """DeskFlow after the fixes: "(Виконую запис app/templates/availability.html)", pushed,
    then the same words again: its own narration was the last turn it saw. Words that
    announced work and did none are not sent back; the push says what happened."""
    narrated = "Я починаю з шаблону. (Виконую запис app/templates/availability.html) Продовжую виконання."
    goes = json.dumps({"waits": False, "goes_on": True, "options": []})
    (home / "desk").mkdir()
    (home / "desk" / "main.py").write_text("app = 1\n")
    write = call("write_file", {"path": "templates/availability.html", "content": "<div></div>\n"})
    chat, model = run_task(
        home, tmp_path, "продовжи там де зупинився",
        [words(narrated), sse(write), sse(call("answer", {})), words("Готово.")],
        guided=[goes, ENDS], trusted=(("desk", "auto"),), chat=_project_chat("~/desk"),
    )  # fmt: skip
    assert kinds(chat, "push") == ["goes_on"]
    after_push = model.stepped[1]["messages"]
    assert not any("Виконую запис" in str(m.get("content")) for m in after_push)
    assert after_push[-1]["content"].startswith("[Meitapo] Note from the app: your reply says you are going on")
    assert (home / "desk" / "templates" / "availability.html").exists()


@pytest.mark.parametrize(
    "reply",
    [
        {"choices": [{"message": {"content": "Привіт! Чим допомогти?"}, "finish_reason": "stop"}]},
        {"choices": [{"message": {"content": "Привіт! Ось що я можу зробити"}, "finish_reason": "stop"}]},
        {"choices": [{"message": {"content": "Ця розмова про привітання користувача та пропозицію допомогти з будь-чим"}}]},
        {"choices": [{"message": {"content": '{"name": "Привітання"}'}}]},
        {"choices": [{"message": {"content": "<think>\nOkay, the user"}, "finish_reason": "length"}]},
        {"choices": [{"message": {"content": "Привітання і перелік можливостей асист"}, "finish_reason": "length"}]},
        {"choices": [{"message": {"content": "Greeting and abilities"}, "finish_reason": "stop"}]},
        {"choices": [{"message": {"content": "Відповідь: Що вмієш?"}, "finish_reason": "stop"}]},
    ],
)
def test_a_name_that_is_not_a_name_keeps_the_requests_line(home: Path, tmp_path: Path, reply: dict):
    """Asked for the chat's name, a small model says its answer again (or a sentence, JSON,
    starts reasoning, is cut off): the chat keeps the line of its request."""
    import asyncio

    import httpx as _httpx
    from scripted import Model

    from meitapo.app.chat import ChatService
    from meitapo.app.events import EventBus

    model = Model([words("Привіт! Ось що я можу зробити: читати файли, запускати команди.")], [reply])
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats", name_chats=True,
        client_factory=lambda: _httpx.AsyncClient(transport=_httpx.MockTransport(model)),
    )  # fmt: skip

    async def scenario():
        chat = service.create()
        service.send(chat.id, "привіт, що ти вмієш")
        await asyncio.wait_for(service.wait(chat.id), 5)
        for _ in range(100):
            if not service._naming:
                break
            await asyncio.sleep(0.01)
        return chat

    chat = asyncio.run(scenario())
    assert len(model.requests) == 2  # it was asked
    assert (chat.title, chat.named) == ("привіт, що ти вмієш", "request")


def test_the_app_failing_inside_a_task_is_said(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A defect in the loop (here: recording a change) ended the task with nothing shown."""
    def broken(*_args: object) -> None:
        raise AttributeError("'ChangeView' object has no attribute 'shown_path'")

    monkeypatch.setattr(chat_module.ChatService, "_record_change", broken)
    fix = call("edit_file", {"path": "~/project/notes.txt", "old_text": "buy milk", "new_text": "buy bread"})
    chat, _ = run_task(home, tmp_path, "виправ notes.txt", [sse(fix), words("Готово.")])
    told = [m for m in chat.messages if m.kind == "app_error"]
    assert len(told) == 1 and "shown_path" in told[0].detail["error"]
    assert chat.messages[-1] is told[0]  # the last thing in the chat says why it ended


def test_says_done_while_the_users_end_check_fails(home: Path, tmp_path: Path):
    """The user's `task_end` hook (agent/hooks.py) decides, not the model's "done"."""
    from meitapo.agent.hooks import Hook

    check = Hook(event="task_end", command="grep -q bread notes.txt || { echo 'no bread'; exit 1; }", folder=str(home / "project"))
    half = call("write_file", {"path": "~/project/src/more.py", "content": "x = 1\n"})
    fix = call("edit_file", {"path": "~/project/notes.txt", "old_text": "buy milk", "new_text": "buy bread"})
    done = call("answer", {})
    steps = [sse(half), sse(done), words("Готово."), sse(fix), sse(done), words("Готово, хліб.")]
    chat, model = run_task(home, tmp_path, "заміни молоко на хліб", steps, hooks=[check])
    assert [m.kind for m in chat.messages].count("hook") == 1  # sent back once, with the output
    assert "no bread" in json.dumps(model.stepped[3]["messages"], ensure_ascii=False)
    assert chat.messages[-1].content == "Готово, хліб." and not model.steps



def test_builds_a_library_that_does_not_import(home: Path, tmp_path: Path):
    """deskflow-mini (Gemma 4 12B): the app built a package and called it done with
    nothing run; its __init__ imported BookingService from `.models` (it is in `.service`),
    so every use of it failed (RULES 0/9)."""
    plan = {"folder": "~/desk", "start": "", "kind": "library", "files": [
        {"path": "deskflow/__init__.py", "purpose": "exports"},
        {"path": "deskflow/models.py", "purpose": "data"},
        {"path": "deskflow/service.py", "purpose": "the service"},
    ]}  # fmt: skip
    chat, _ = run_task(
        home, tmp_path, "У теці ~/desk створи Python-пакет deskflow для бронювання",
        steps=[], guided=[
            json.dumps(plan),
            "from .models import Resource, BookingService\n",
            "class Resource:\n    pass\n",
            "from .models import Resource\n\n\nclass BookingService:\n    pass\n",
        ],
    )  # fmt: skip
    loads = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command" and "import deskflow" in c.arguments]
    assert [c.status for c in loads] == ["error", "done"]  # failed, corrected, loaded
    assert json.loads(loads[0].arguments)["command"].endswith('-c "import deskflow, deskflow.models, deskflow.service"')
    assert len([m for m in chat.messages if m.kind == "import_fix"]) == 1  # no model needed for it
    assert (home / "desk" / "deskflow" / "__init__.py").read_text() == "from .models import Resource\nfrom .service import BookingService\n"
    assert kinds(chat, "stuck") == [] and kinds(chat, "handoff") == []


def test_builds_a_library_that_loads_but_fails_when_used(home: Path, tmp_path: Path):
    """deskflow-mini (Qwen3.5 9B, 64K): the package imported fine and failed every rule
    (RULES 0/9): a method called `dt.tzinfo.utcnanoseconds()`, which does not exist, and
    loading a library runs none of its methods. It is also used, by a short script the
    model writes from the request; a failure there is debugged like any other. The
    script is the model's code, not the user's check: in the next run Qwen's script
    asserted 1 credit for a room the request prices double, the library was right."""
    plan = {"folder": "~/desk", "start": "", "kind": "library", "files": [{"path": "deskflow/__init__.py", "purpose": "all"}]}
    broken = "def offset(dt):\n    return dt.tzinfo.utcnanoseconds()\n"
    script = (
        "from datetime import datetime, timezone\n\nfrom deskflow import offset\n\n"
        "print(offset(datetime(2026, 1, 1, tzinfo=timezone.utc)))\n"
    )
    fix = {
        "cause": "tzinfo has no utcnanoseconds", "action": "edit_file", "path": "deskflow/__init__.py",
        "old": "    return dt.tzinfo.utcnanoseconds()", "new": "    return int(dt.utcoffset().total_seconds())",
        "content": "", "command": "",
    }  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "У теці ~/desk створи Python-пакет deskflow",
        steps=[], guided=[json.dumps(plan), broken, json.dumps(fix)], usages=[script],
    )  # fmt: skip
    runs = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]
    used = [c.status for c in runs if "usage_check.py" in c.arguments]
    assert used == ["error", "done"]  # failed, fixed, passed
    assert "utcnanoseconds" in runs[1].output and len(kinds(chat, "diagnosis")) == 1
    asked = next(r for r in model.requests if "script" in json.dumps(r.get("response_format", {})))
    assert "utcnanoseconds" in json.dumps(asked["messages"])  # it was shown the library it uses
    assert "utcoffset" in (home / "desk" / "deskflow" / "__init__.py").read_text()
    assert kinds(chat, "stuck") == [] and kinds(chat, "handoff") == []

    # Its own wrong expectations: an assert does not run (python -O, Qwen3.5 9B wrote them
    # though told not to), and a check it raises itself is fixed in the script, not kept
    # as the user's check would be.
    right = "def price(minutes, seats):\n    return minutes // 30 * (2 if seats > 6 else 1)\n"
    wrong = (
        "from deskflow import price\n\nassert price(30, 12) == 1\n"
        "if price(60, 12) != 2:\n    raise AssertionError('expected 2')\n"
    )
    fix = {
        "cause": "a room for 12 costs double", "action": "edit_file", "path": "usage_check.py",
        "old": "    raise AssertionError('expected 2')", "new": "    print(price(60, 12))", "content": "", "command": "",
    }  # fmt: skip
    chat, _ = run_task(
        home, tmp_path, "У теці ~/desk2 створи Python-пакет deskflow",
        steps=[], guided=[json.dumps({**plan, "folder": "~/desk2"}), right, json.dumps(fix)], usages=[wrong],
    )  # fmt: skip
    runs = [c for m in chat.messages for c in m.tool_calls if c.name == "run_command" and "usage_check" in c.arguments]
    assert [c.status for c in runs] == ["error", "done"] and kinds(chat, "handoff") == []
    assert "expected 2" in runs[0].output and " -O " in json.loads(runs[0].arguments)["command"]
    assert (home / "desk2" / "deskflow" / "__init__.py").read_text() == right


def test_writes_the_whole_project_when_asked_for_one_file(home: Path, tmp_path: Path):
    """deskflow-mini (Gemma 4 12B): asked for deskflow/__init__.py it wrote every file of
    the plan, one block each, and was cut at 3000 tokens; the build failed with nothing
    written and the write card stayed "writing..."."""
    plan = {"folder": "~/desk", "start": "", "kind": "library", "files": [
        {"path": "deskflow/__init__.py", "purpose": "exports"},
        {"path": "deskflow/models.py", "purpose": "data"},
    ]}  # fmt: skip
    first = "```python\nfrom .models import Resource\n```\n\n```python\n# deskflow/models.py\nclass Resource:\n    pa"
    chat, _ = run_task(
        home, tmp_path, "У теці ~/desk створи Python-пакет deskflow",
        steps=[], guided=[json.dumps(plan), cut(content=first, used=3000), "class Resource:\n    pass\n"],
    )  # fmt: skip
    assert (home / "desk" / "deskflow" / "__init__.py").read_text() == "from .models import Resource\n"
    assert kinds(chat, "stuck") == []

    # Cut before the file's block closed, and no room left to go on: the build fails, and
    # the card says so. (The request's own build gets no plan, `cut()`; the model then
    # calls build_project.)
    build = call("build_project", {"request": "Python-пакет deskflow у ~/desk2"})
    full = httpx.Response(400, json={"error": {"type": "exceed_context_size_error", "message": "exceeds"}})
    chat, _ = run_task(
        home, tmp_path, "У теці ~/desk2 зроби пакет",
        steps=[sse(build), words("Не вдалося.")],
        guided=[cut(), json.dumps({**plan, "folder": "~/desk2"}), cut(content="```python\nfrom .mod", used=3000), full],
    )  # fmt: skip
    assert kinds(chat, "stuck") == ["build_failed"]
    writes = [c for m in chat.messages for c in m.tool_calls if c.name == "write_file"]
    assert [c.status for c in writes] == ["error"] and "did not fit in the model's context" in writes[0].output


def test_writes_a_file_longer_than_one_answer(home: Path, tmp_path: Path):
    """deskflow-mini (Gemma 4 12B, 32K): its service ran past the 3,000 tokens a write got,
    the build stopped as failed, and the round scored 0 of 9 where the same model scored 7
    in the runs before and after. An answer cut at the limit goes on where it stopped: the
    model's context is the limit."""
    plan = {"folder": "~/desk", "start": "", "kind": "library", "files": [
        {"path": "deskflow/service.py", "purpose": "the rules"},
    ]}  # fmt: skip
    begun = "```python\nclass Service:\n    def price(self):\n"
    chat, model = run_task(
        home, tmp_path, "У теці ~/desk створи Python-пакет deskflow",
        steps=[], guided=[json.dumps(plan), cut(content=begun, used=3000), "        return 1\n```\n"],
    )  # fmt: skip
    written = home / "desk" / "deskflow" / "service.py"
    assert written.read_text() == "class Service:\n    def price(self):\n        return 1\n"
    assert kinds(chat, "stuck") == []
    went_on = [r for r in model.requests if r["messages"][-1]["role"] == "assistant"]
    assert [r["messages"][-1]["content"] for r in went_on] == [begun]  # continued, not asked again


def test_writes_about_the_apps_note_instead_of_the_task(tmp_path: Path):
    """Real run, 2026-12-14: a story stopped by the computer's sleep went on after a note
    that explained the sleep and the GPU; Qwen3 1.7B wrote about resuming training after
    sleep instead. With a note that says only what happened to the work, it went on with
    the story (2 of 2; Qwen3.5 9B too). Why is the user's to read, on the cards."""
    import asyncio

    from meitapo.app.chat import ChatService
    from meitapo.app.events import EventBus

    sent: list[list[dict]] = []

    async def scenario():
        async def never_ends():
            yield f"data: {json.dumps({'choices': [{'delta': {'content': 'Старий маяк'}}]})}\n\n".encode()
            await asyncio.Event().wait()  # the hung server

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(json.loads(request.content)["messages"])
            if len(sent) == 1:
                return httpx.Response(200, content=never_ends())
            return httpx.Response(200, content=sse({"content": " стояв на скелі."}))

        service = ChatService(
            EventBus(), lambda: "http://model", root=tmp_path / "chats",
            client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )  # fmt: skip
        chat = service.create()
        task = service.send(chat.id, "Напиши розповідь про старий маяк.")
        await asyncio.sleep(0.05)
        service.model_restarting()
        await asyncio.sleep(0.05)
        service.model_restarted()
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat, task

    chat, task = asyncio.run(scenario())
    assert task.outcome == "answered"
    note = sent[1][-1]
    assert note["role"] == "user" and note["content"].startswith("[Meitapo] Note from the app:")
    assert not any(word in note["content"].lower() for word in ("sleep", "slept", "gpu"))  # nothing to write about
    assert next(m for m in chat.messages if m.kind == "resumed").detail == {"why": "slept"}  # the user is told why


def _served(home: Path, body: str) -> Path:
    """A small server project whose page fails: `body` is what its handler answers with."""
    project = home / "project" / "web"
    project.mkdir(parents=True)
    (project / "serve.py").write_text(
        "import os\nfrom http.server import BaseHTTPRequestHandler, HTTPServer\n\n"
        "STATUS = 'broken'\n\n\nclass Handler(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        f"        {body}\n\n"
        "    def log_message(self, *args):\n        pass\n\n\n"
        "HTTPServer(('127.0.0.1', int(os.environ['PORT'])), Handler).serve_forever()\n"
    )
    return project


_ANSWERS = (
    "status = 200 if STATUS == 'good' else 500 if STATUS == 'broken' else 503\n"
    "        self.send_response(status)\n        self.send_header('Content-Length', str(len(STATUS)))\n"
    "        self.end_headers()\n        self.wfile.write(STATUS.encode())"
)


def _edit(old: str, new: str) -> str:
    remedy = {"cause": "x", "action": "edit_file", "path": "serve.py", "old": old, "new": new, "content": "", "command": ""}
    return json.dumps(remedy)


_GIVE_UP = json.dumps({"cause": "x", "action": "give_up", "path": "", "old": "", "new": "", "content": "", "command": ""})


def test_runs_the_checks_command_itself_after_the_app_hands_it_back(home: Path, tmp_path: Path):
    _served(home, _ANSWERS)
    command = f"{shlex.quote(sys.executable)} serve.py --port {{port}}"
    ran = call("run_command", {"command": command, "cwd": "~/project/web"})
    chat, _ = run_task(
        home, tmp_path, "У ~/project/web сторінка падає. Виправ.",
        steps=[sse(ran), words("Не вийшло.")], guided=[json.dumps({"command": command}), _GIVE_UP],
    )  # fmt: skip
    note = next(m for m in chat.messages if m.kind == "handoff")
    assert "Do not start the program yourself" in note.content and "{port}" not in note.content
    own = next(c for m in chat.messages for c in m.tool_calls if c.name == "run_command" and not c.app)
    assert own.status == "error" and "placeholder" in own.output and own.command is None  # nothing ran


def test_takes_a_server_it_started_for_still_running(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    real = chat_execution.run_command
    monkeypatch.setattr(chat_execution, "run_command", lambda command, **kwargs: real(command, **{**kwargs, "timeout": 2}))
    serve = "print('Uvicorn running on http://127.0.0.1:8000', flush=True); import time; time.sleep(30)"
    started = call("run_command", {"command": f"{shlex.quote(sys.executable)} -c {shlex.quote(serve)}", "cwd": "~/project"})
    chat, _ = run_task(home, tmp_path, "запусти сервер і скажи, чи відповідає", [sse(started), words("Зупинився.")])
    result = next(c for m in chat.messages for c in m.tool_calls if c.name == "run_command")
    assert "The server it started is not running any more" in result.output
    # Qwen3.5 9B (DeskFlow) started the server in one command and asked it in the next, nine times: a request to it
    # has to be made by the command that starts it.
    assert "same command" in result.output
    # Qwen3.5 9B (DeskFlow), seventeen steps after the app handed a failing page to it: it never wrote that command.
    # The note shows one for this server, with its address, so the request is a copy away.
    assert "& sleep" in result.output and "curl" in result.output and "http://127.0.0.1:8000/" in result.output and "kill $!" in result.output


def test_a_stopped_command_with_its_own_pipes_gets_no_example(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    real = chat_execution.run_command
    monkeypatch.setattr(chat_execution, "run_command", lambda command, **kwargs: real(command, **{**kwargs, "timeout": 2}))
    serve = "print('Uvicorn running on http://127.0.0.1:8000', flush=True); import time; time.sleep(30)"
    started = call("run_command", {"command": f"{shlex.quote(sys.executable)} -c {shlex.quote(serve)} | cat", "cwd": "~/project"})
    chat, _ = run_task(home, tmp_path, "запусти сервер і скажи, чи відповідає", [sse(started), words("Зупинився.")])
    result = next(c for m in chat.messages for c in m.tool_calls if c.name == "run_command")
    assert "same command" in result.output and "kill $!" not in result.output


def test_undoes_its_own_fix_back_to_what_failed(home: Path, tmp_path: Path):
    project = _served(home, _ANSWERS)
    command = f"{shlex.quote(sys.executable)} serve.py"
    chat, _ = run_task(
        home, tmp_path, "У ~/project/web сторінка падає. Виправ.", steps=[words("Готово.")],
        guided=[
            json.dumps({"command": command}),
            _edit("STATUS = 'broken'", "STATUS = 'gone'"),  # another failure
            _edit("STATUS = 'gone'", "STATUS = 'broken'"),  # and back to the first
            _edit("STATUS = 'gone'", "STATUS = 'good'"),
        ],
    )  # fmt: skip
    notes = [m.detail for m in chat.messages if m.kind == "diagnosis"]
    assert [n.get("outcome", "") for n in notes] == ["", "reverts", ""]
    assert "STATUS = 'good'" in (project / "serve.py").read_text()
    trials = [c.status for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
    # The check is run again after a refusal (as after any refused fix); the undone fix itself was never applied.
    assert trials == ["error", "error", "error", "done"]


# the page says what is wrong: "broken" as found, "gone" after a wrong edit; "broken" is right once "ready" is there
_NEEDS_FLAG = (
    "said = STATUS + (' ready' if os.path.exists('ready') else '')\n"
    "        self.send_response(200 if said == 'broken ready' else 500)\n"
    "        self.send_header('Content-Length', str(len(said)))\n"
    "        self.end_headers()\n        self.wfile.write(said.encode())"
)


def test_puts_a_file_back_after_the_surroundings_changed(home: Path, tmp_path: Path):
    """The edit that undid an earlier one was refused, though a command in between had made it the right one."""
    project = _served(home, _NEEDS_FLAG)
    flag = f"{shlex.quote(sys.executable)} -c \"open('ready', 'w').close()\""
    chat, _ = run_task(
        home, tmp_path, "У ~/project/web сторінка падає. Виправ.", steps=[words("Готово.")] * 3,
        guided=[
            json.dumps({"command": f"{shlex.quote(sys.executable)} serve.py"}),
            _edit("STATUS = 'broken'", "STATUS = 'gone'"),
            json.dumps({"cause": "x", "action": "run_command", "path": "", "old": "", "new": "", "content": "", "command": flag}),
            _edit("STATUS = 'gone'", "STATUS = 'broken'"),
        ],
    )  # fmt: skip
    assert [m.detail.get("outcome", "") for m in chat.messages if m.kind == "diagnosis"] == ["", "", ""]
    assert "STATUS = 'broken'" in (project / "serve.py").read_text()
    assert [c.status for m in chat.messages for c in m.tool_calls if c.name == "trial_run"][-1] == "done"


def test_undoes_its_own_fix_of_a_file_named_from_home(home: Path, tmp_path: Path):
    """Named "~/…", the file was read as nothing, and putting it back went through."""
    _served(home, _ANSWERS)

    def edit(old: str, new: str) -> str:
        return json.dumps(json.loads(_edit(old, new)) | {"path": "~/project/web/serve.py"})

    chat, _ = run_task(
        home, tmp_path, "У ~/project/web сторінка падає. Виправ.", steps=[words("Готово.")] * 3,
        guided=[
            json.dumps({"command": f"{shlex.quote(sys.executable)} serve.py"}),
            edit("STATUS = 'broken'", "STATUS = 'gone'"),
            edit("STATUS = 'gone'", "STATUS = 'lost'"),
            edit("STATUS = 'lost'", "STATUS = 'gone'"),  # back to where the second check failed
            edit("STATUS = 'lost'", "STATUS = 'good'"),
        ],
    )  # fmt: skip
    assert [m.detail.get("outcome", "") for m in chat.messages if m.kind == "diagnosis"] == ["", "", "reverts", ""]


def test_fixes_a_server_into_one_that_serves_nothing(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The repair's command is run as a program's (nobody planned a server): once it has served,
    a run that serves nothing is not a pass."""
    monkeypatch.setattr(trial, "PROGRAM_WAIT", 3.0)
    monkeypatch.setattr(trial, "SERVER_WAIT", 3.0)
    _served(home, _ANSWERS)
    sleeping = _edit("HTTPServer(('127.0.0.1', int(os.environ['PORT'])), Handler).serve_forever()", "__import__('time').sleep(60)")
    chat, _ = run_task(
        home, tmp_path, "У ~/project/web сторінка падає. Виправ.", steps=[words("Не вийшло.")] * 3,
        guided=[json.dumps({"command": f"{shlex.quote(sys.executable)} serve.py"}), sleeping, _GIVE_UP],
    )  # fmt: skip
    trials = [c for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
    assert [c.status for c in trials][:2] == ["error", "error"] and "opened no port" in trials[1].output


_ROUND = "it adds the price, then it adds the price, " * 60  # no sentence ever ends
_POINT = '- The git panel includes the project\'s menu, "Git history…", and decision 111.\n'


@pytest.mark.parametrize(
    "pieces, longest",
    [([_ROUND], 600), (["The history is shown now.\n", *[_POINT] * 6], 120)],
    ids=["no sentence ends", "one point over and over"],
)
def test_an_explanation_that_goes_round_is_cut(tmp_path: Path, pieces: list[str], longest: int):
    """A whole sentence said twice is cut at once, as in the chat; with none ending, the text itself shows it."""
    reply = sse(*({"content": piece} for piece in pieces))
    svc = Explainer(
        EventBus(), lambda: "http://model", lambda: ("qwen3-1.7b", 4096), root=tmp_path,
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=reply))),
    )  # fmt: skip
    found = Detail(hash="a" * 40, message="Raise", files=(FileChange(path="app.py", patch="@@ -1 +1 @@\n-1\n+2"),))

    async def scenario():
        svc.start("p", found.hash, found, "en")
        await svc.settled("p", found.hash)
        return svc.get("p", found.hash, "en")

    made = asyncio.run(scenario())
    assert (made.status, made.cut) == ("done", "loop")
    assert len(made.text) < longest


def test_the_values_of_the_projects_secret_file_are_in_no_request_to_the_model(home: Path, tmp_path: Path):
    """A model that wants to know what the app needs reads `.env`, searches for the variable, then edits the file."""
    project = home / "project"
    (project / ".env").write_text("DB_PASSWORD=hunter2-real\n")
    (project / ".env.example").write_text("DB_PASSWORD=change-me\n")
    steps = [
        sse(call("read_file", {"path": "~/project/.env"})),
        sse(call("search_files", {"text": "DB_PASSWORD", "path": "~/project"})),
        sse(call("edit_file", {"path": "~/project/.env", "old_text": "DB_PASSWORD=wrong", "new_text": "x"})),
        sse(call("read_file", {"path": "~/project/.env.example"})),
        words("Програма чекає DB_PASSWORD; зразок значення лежить у .env.example."),
    ]
    chat, model = run_task(home, tmp_path, "яка змінна потрібна програмі в ~/project?", steps)
    sent = json.dumps(model.requests)
    assert "hunter2" not in sent  # in no request: not as a file, a search hit, nor an error
    assert "change-me" in sent  # the sample is what the model may read
    calls = [c for m in chat.messages for c in m.tool_calls if c.name != "list_dir"]  # the app opens the folder itself
    assert [c.status for c in calls] == ["error", "done", "error", "done"]
    assert "~/project/.env.example" in calls[0].output  # the refusal says what to read instead
    assert (project / ".env").read_text() == "DB_PASSWORD=hunter2-real\n"
