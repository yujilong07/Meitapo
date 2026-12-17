"""Everything that goes to the model is masked and noted (decision 120).

`redact.hide` takes the obvious secrets out of a text: a private key, a token of a known make, a password in
an address, a value set to a name that says it is a secret. What it hides it names, by kind (`[hidden: token]`),
and never keeps. `tomodel.Gate` applies it to every request to the model and writes down what was sent and what
was hidden or withheld, without the secrets themselves.
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path

import httpx
import pytest
from scripted import call, run_task, sse, words

from meitapo import redact, tomodel
from meitapo.agent import structured
from meitapo.agent.changes import ChangeLog
from meitapo.agent.tools import Toolbox
from meitapo.agent.workspace import Policy, Workspace

GITHUB = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
AWS = "AKIA" + "IOSFODNN7EXAMPLQ"
STRIPE = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"
JWT = "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
KEY_BLOCK = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\nAAAA\n-----END OPENSSH PRIVATE KEY-----"


def hidden(text: str) -> str:
    return redact.hide(text)[0]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        (f"token is {GITHUB} ok", "token"),
        (f"key {AWS} here", "token"),
        (f"STRIPE={STRIPE}", "token"),
        (f"jwt {JWT}", "token"),
        ("slack xoxb-123456789012-abcdefghijkl", "token"),
        ("curl -H 'Authorization: Bearer abcdef0123456789abcdef' https://x", "token"),
        (f"before\n{KEY_BLOCK}\nafter", "private key"),
        ("connect to postgres://app:hunter2pw@db:5432/shop", "password"),
        ("DB_PASSWORD=hunter2pw", "password"),
        ('"password": "hunter2pw"', "password"),
        ("password = 'hunter2pw'", "password"),
        ("export SECRET_KEY=abcdef123456", "secret"),
        ("API_TOKEN=abcdef123456 PORT=80", "token"),
        ("mysql --password hunter2pw -u root", "password"),
        ('github_token = "abcdef123456"', "token"),
    ],
)
def test_an_obvious_secret_is_hidden_and_named_by_its_kind(text: str, kind: str):
    out, found = redact.hide(text)
    assert f"[hidden: {kind}]" in out and sum(found.values()) == 1
    for secret in (GITHUB, AWS, STRIPE, JWT, "hunter2pw", "abcdef123456", "abcdef0123456789abcdef", "b3BlbnNz", "xoxb-"):
        assert secret not in out


def test_the_words_around_a_secret_stay_so_the_text_is_still_read():
    assert hidden("connect to postgres://app:hunter2pw@db:5432/shop now") == "connect to postgres://app:[hidden: password]@db:5432/shop now"
    assert hidden('{"password": "hunter2pw", "user": "app"}') == '{"password": "[hidden: password]", "user": "app"}'
    assert hidden("DB_PASSWORD=hunter2pw\nPORT=8080") == "DB_PASSWORD=[hidden: password]\nPORT=8080"


@pytest.mark.parametrize(
    "text",
    [
        "DB_PASSWORD=change-me",  # what a sample says
        "API_TOKEN=your-token-here",
        "SECRET_KEY=<generate one>",
        "TOKEN=${GITHUB_TOKEN}",
        "password = get_password()",
        "password = request.form['password']",
        'password = os.environ["PASSWORD"]',
        "token: string;",
        "def check(password: str, token: Optional[str] = None):",
        'password = ""',
        "PASSWORD_FILE=/run/secrets/db_password",
        "password: required",
        'secret = "xxxxxxxx"',
        "TOKEN=short",
        "a password is asked for, then a token",
        "postgres://app@db:5432/shop",  # no password in the address
        "see https://example.com/docs#token-auth",
        "ghp_ is the prefix GitHub gives",
    ],
)
def test_what_only_looks_like_a_secret_is_left(text: str):
    assert redact.hide(text) == (text, {})


def test_hiding_twice_is_hiding_once_so_a_history_is_the_same_each_step():
    text = f"DB_PASSWORD=hunter2pw and {GITHUB} and {KEY_BLOCK} and postgres://u:pw12345@h/d"
    once = hidden(text)
    assert hidden(once) == once and once == hidden(text)  # the model's prompt cache keys on the same text each time


def test_a_value_the_app_knows_is_a_secret_is_hidden_wherever_it_is_written():
    out, found = redact.hide("the server said: bad login qwertyuiop12345 for app", known=("qwertyuiop12345", "short"))
    assert out == "the server said: bad login [hidden: secret] for app" and found == {"secret": 1}
    assert redact.hide("a short word here", known=("short",))[0] == "a short word here"  # too short to be a secret


def test_a_text_of_a_megabyte_is_hidden_fast_enough_for_every_step():
    import time

    text = ("def f(x):\n    return x + 1  # a line of code with name = value and password handling\n" * 12000)[:1_000_000]
    started = time.perf_counter()
    redact.hide(text)
    assert time.perf_counter() - started < 1.0


# -- the gate ------------------------------------------------------------------------------------------


def gate(tmp_path: Path, known=()) -> tomodel.Gate:
    return tomodel.Gate(tmp_path / "sent.jsonl", known=lambda: known)


def payload(*messages: dict) -> dict:
    return {"messages": list(messages), "stream": True, "max_tokens": 100}


def test_a_request_goes_out_with_its_messages_hidden_and_the_original_is_untouched(tmp_path: Path):
    original = payload(
        {"role": "system", "content": "You help."},
        {"role": "tool", "tool_call_id": "c1", "content": f"API_TOKEN={GITHUB}"},
        {"role": "assistant", "content": "I saw it.", "tool_calls": [{"function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "user", "content": [{"type": "text", "text": f"see {KEY_BLOCK}"}]},
    )
    kept = json.dumps(original)
    sent = gate(tmp_path).outgoing(original, "step", "chat1")
    assert json.dumps(original) == kept  # the chat's own history is not changed
    assert GITHUB not in json.dumps(sent) and "b3BlbnNz" not in json.dumps(sent)
    assert sent["messages"][1]["content"] == "API_TOKEN=[hidden: token]"
    assert sent["messages"][0] == original["messages"][0] and sent["stream"] is True and sent["max_tokens"] == 100
    assert sent["messages"][2]["tool_calls"] == original["messages"][2]["tool_calls"]
    assert sent["messages"][3]["content"][0]["text"] == "see [hidden: private key]"


def test_each_request_is_written_down_with_what_was_hidden_and_never_the_secret(tmp_path: Path):
    g = gate(tmp_path)
    g.outgoing(payload({"role": "user", "content": "hello"}), "step", "chat1")
    g.outgoing(payload({"role": "tool", "content": f"{GITHUB} and DB_PASSWORD=hunter2pw"}), "question", "chat1")
    lines = [json.loads(line) for line in (tmp_path / "sent.jsonl").read_text().splitlines()]
    assert [(e["kind"], e["purpose"], e["chat"], e["messages"], e["hidden"]) for e in lines] == [
        ("sent", "step", "chat1", 1, {}), ("sent", "question", "chat1", 1, {"token": 1, "password": 1}),
    ]
    assert lines[0]["chars"] == 5 and isinstance(lines[0]["at"], float)
    text = (tmp_path / "sent.jsonl").read_text()
    assert GITHUB not in text and "hunter2pw" not in text


def test_the_stand_ins_left_in_a_cut_text_are_counted_by_kind():
    text = redact.hide(f"{GITHUB} then {KEY_BLOCK} and DB_PASSWORD=hunter2pw {AWS}")[0]
    assert redact.count_hidden(text) == {"token": 2, "private_key": 1, "password": 1}
    assert redact.count_hidden(text[text.index("then") :]) == {"private_key": 1, "password": 1, "token": 1}
    assert redact.count_hidden("nothing [hidden: other] here") == {}


def test_what_would_be_sent_can_be_seen_without_sending_it(tmp_path: Path):
    g = gate(tmp_path, known=("zebra-value-1",))
    text, found = g.shown(f"DB_PASSWORD=hunter2pw {GITHUB} zebra-value-1")
    assert text == "DB_PASSWORD=[hidden: password] [hidden: token] [hidden: secret]"
    assert found == {"password": 1, "token": 1, "secret": 1}
    assert g.entries() == []  # nothing was sent: a note is of what went


def test_a_refusal_to_show_a_file_is_written_down_by_its_name(tmp_path: Path):
    g = gate(tmp_path)
    g.withheld("read", "~/project/.env", "chat1")
    [entry] = g.entries()
    assert (entry["kind"], entry["what"], entry["path"], entry["chat"]) == ("withheld", "read", "~/project/.env", "chat1")


def test_the_entries_come_newest_first_and_can_be_only_those_where_something_was_kept_back(tmp_path: Path):
    g = gate(tmp_path)
    g.outgoing(payload({"role": "user", "content": "one"}), "step")
    g.outgoing(payload({"role": "tool", "content": f"{GITHUB}"}), "step")
    g.withheld("read", "~/p/.env")
    g.outgoing(payload({"role": "user", "content": "four"}), "step")
    assert [e["kind"] for e in g.entries()] == ["sent", "withheld", "sent", "sent"]
    protected = g.entries(only_protected=True)
    assert [e["kind"] for e in protected] == ["withheld", "sent"] and protected[1]["hidden"] == {"token": 1}
    assert len(g.entries(limit=2)) == 2


def test_the_known_secrets_of_the_app_are_hidden_too(tmp_path: Path):
    sent = gate(tmp_path, known=("brave-key-0123456789",)).outgoing(
        payload({"role": "tool", "content": "request failed for key brave-key-0123456789"}), "step"
    )
    assert sent["messages"][0]["content"] == "request failed for key [hidden: secret]"


def test_the_file_is_kept_small_by_starting_a_new_one(tmp_path: Path):
    g = tomodel.Gate(tmp_path / "sent.jsonl", limit=2000)
    for number in range(60):
        g.outgoing(payload({"role": "user", "content": f"message {number}"}), "step")
    assert (tmp_path / "sent.jsonl").stat().st_size <= 2000 + 400 and (tmp_path / "sent.1.jsonl").exists()
    assert g.entries(limit=5)[0]["messages"] == 1  # the newest are read first, from both files


def test_a_gate_with_no_file_still_hides_and_keeps_nothing():
    g = tomodel.Gate(None)
    sent = g.outgoing(payload({"role": "tool", "content": GITHUB}), "step")
    assert GITHUB not in json.dumps(sent) and g.entries() == []


def test_a_file_that_cannot_be_written_does_not_stop_the_request(tmp_path: Path):
    blocked = tmp_path / "nope"
    blocked.write_text("a file where a folder is needed")
    sent = tomodel.Gate(blocked / "sent.jsonl").outgoing(payload({"role": "tool", "content": GITHUB}), "step")
    assert GITHUB not in json.dumps(sent)  # hiding comes first; the note is the part that may fail


# -- every request to the model passes the gate -----------------------------------------------------------


def test_every_place_that_asks_the_model_goes_through_the_gate():
    """A new request that forgets the gate would send what the others hide: found here, not in a log."""
    root = Path(__file__).parent.parent / "src" / "meitapo"
    asking = [p for p in root.rglob("*.py") if "/v1/chat/completions" in p.read_text()]
    assert {p.name for p in asking} >= {"stream.py", "service.py", "structured.py", "explainer.py"}  # the chat package: the steps, and the naming
    for path in asking:
        tree = ast.parse(path.read_text())
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "outgoing"]
        posts = path.read_text().count("/v1/chat/completions")
        assert len(calls) >= posts, f"{path.name}: {posts} requests, {len(calls)} through the gate"


# -- the paths a request takes --------------------------------------------------------------------------


@pytest.fixture
def noted(tmp_path: Path):
    """The app's gate, writing to a file of this test; the default (no file) is put back after."""
    made = tomodel.Gate(tmp_path / "sent.jsonl")
    tomodel.configure(made)
    yield made
    tomodel.configure(tomodel.Gate(None))


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project").mkdir(parents=True)
    (home / "project" / "settings.py").write_text(f'TOKEN = "{GITHUB}"\nDEBUG = True\n')
    (home / "project" / ".env").write_text("A=1\n")
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def test_a_secret_in_a_file_the_model_reads_is_hidden_in_every_request_and_the_file_is_as_it_was(home: Path, tmp_path: Path, noted):
    steps = [
        sse(call("read_file", {"path": "~/project/settings.py"})),
        sse(call("edit_file", {"path": "~/project/settings.py", "old_text": "DEBUG = True", "new_text": "DEBUG = False"})),
        words("Готово: DEBUG вимкнено."),
    ]
    chat, model = run_task(home, tmp_path, "вимкни DEBUG у ~/project/settings.py", steps)
    assert GITHUB not in json.dumps(model.requests) and "[hidden: token]" in json.dumps(model.requests)
    assert (home / "project" / "settings.py").read_text() == f'TOKEN = "{GITHUB}"\nDEBUG = False\n'  # only the line asked
    seen = noted.entries(only_protected=True)
    assert seen and all(set(e["hidden"]) == {"token"} for e in seen if e["kind"] == "sent")  # as often as it is in the request
    assert GITHUB not in (tmp_path / "sent.jsonl").read_text()


def test_the_stand_in_is_never_written_into_a_file_so_a_secret_is_not_replaced_by_its_name(home: Path, tmp_path: Path):
    box = Toolbox(
        Policy(home=home, trusted=(Workspace(path=str(home / "project"), access="auto"),), base=home / "project"),
        ChangeLog(tmp_path / "changes"), "chat1",
    )
    original = (home / "project" / "settings.py").read_text()
    whole = box.run("write_file", json.dumps({"path": "~/project/settings.py", "content": 'TOKEN = "[hidden: token]"\n'}))
    assert whole.failed and "stands for a secret" in whole.output and "edit_file" in whole.output
    new = box.run("edit_file", json.dumps({"path": "~/project/settings.py", "old_text": "DEBUG", "new_text": "[hidden: password]"}))
    assert new.failed and "stand" in new.output
    old = box.run("edit_file", json.dumps({"path": "~/project/settings.py", "old_text": 'TOKEN = "[hidden: token]"', "new_text": "X"}))
    assert old.failed and "stand-in" in old.output
    assert (home / "project" / "settings.py").read_text() == original


def _box(home: Path, tmp_path: Path) -> Toolbox:
    policy = Policy(home=home, trusted=(Workspace(path=str(home / "project"), access="auto"),), base=home / "project")
    return Toolbox(policy, ChangeLog(tmp_path / "changes"), "chat1")


def _edit(box: Toolbox, name: str, old: str, new: str):
    return box.run("edit_file", json.dumps({"path": f"~/project/{name}", "old_text": old, "new_text": new}))


def test_an_edit_written_with_the_stand_in_keeps_the_secret_where_it_is(home: Path, tmp_path: Path):
    """Seen with Qwen3.5 9B (DeskFlow), 9 of 14 refused edits: it changed the line it was shown, stand-in and all, and left
    the stand-in where it was. The edit says exactly what to do: the app knows what it hid there, and the model does not
    learn it."""
    box, compose = _box(home, tmp_path), home / "project" / "compose.yml"
    compose.write_text(
        "app:\n  - URL=postgresql://app:hunter2pw@db/one\n  - DB_PASSWORD=firstpw99\n"
        "worker:\n  - URL=postgresql://app:otherpw77@db/two\n  command: ark\n"
    )
    seen = tomodel.current().shown(compose.read_text())[0]
    assert "hunter2pw" not in seen and "otherpw77" not in seen

    first = "  - URL=postgresql://app:[hidden: password]@db/one\n  - DB_PASSWORD=[hidden: password]\n"
    assert first in seen
    done = _edit(box, "compose.yml", first, first.replace("postgresql:", "postgresql+asyncpg:").replace("  - DB_", "  - KEPT=1\n  - DB_"))
    assert not done.failed and "hunter2pw" not in done.output and "firstpw99" not in done.output
    done = _edit(box, "compose.yml", "[hidden: password]@db/two\n  command: ark", "[hidden: password]@db/two\n  command: arq")
    assert not done.failed
    assert compose.read_text() == (
        "app:\n  - URL=postgresql+asyncpg://app:hunter2pw@db/one\n  - KEPT=1\n  - DB_PASSWORD=firstpw99\n"
        "worker:\n  - URL=postgresql://app:otherpw77@db/two\n  command: arq\n"
    )


A, B = "A_PASSWORD=[hidden: password]", "B_PASSWORD=[hidden: password]"
URL = "URL=postgresql://app:[hidden: password]@db/x"


@pytest.mark.parametrize(
    ("text", "old", "new"),
    [
        ("A_PASSWORD=firstpw99\nB_PASSWORD=otherpw77\n", f"{A}\n{B}", f"{B}\n{A}"),  # the two lines change places
        ("A_PASSWORD=firstpw99\nB_PASSWORD=otherpw77\n", f"{A}\n{B}", f"DB_{A}\nDB_{B}"),
        (  # the two parts change places, and their lines with a secret read the same
            "app:\nURL=postgresql://app:firstpw99@db/x\njob:\nURL=postgresql://app:otherpw77@db/x\n",
            f"app:\n{URL}\njob:\n{URL}", f"job:\n{URL}\napp:\n{URL}",
        ),
    ],
)  # fmt: skip
def test_two_secrets_are_never_mixed_up(home: Path, tmp_path: Path, text: str, old: str, new: str):
    """Their stand-ins are the same words: put back by their order alone, each would end up in the other's line."""
    box, file = _box(home, tmp_path), home / "project" / "settings.ini"
    file.write_text(text)
    done = _edit(box, "settings.ini", old, new)
    assert done.failed and "one secret" in done.output and "firstpw99" not in done.output
    assert file.read_text() == text

    same = text.replace("otherpw77", "firstpw99")  # one secret in both places: there is nothing to mix up
    file.write_text(same)
    assert not _edit(box, "settings.ini", old, new).failed
    assert file.read_text() == new.replace("[hidden: password]", "firstpw99") + "\n"


def test_an_edit_that_does_not_keep_the_stand_in_is_refused_with_what_to_write(home: Path, tmp_path: Path):
    box, sample = _box(home, tmp_path), home / "project" / "settings.ini"
    text = "URL=postgresql://app:hunter2pw@db/x\nURL=postgresql://app:otherpw77@db/x\n"
    sample.write_text(text)
    line = "URL=postgresql://app:[hidden: password]@db/x"
    replaced = _edit(box, "settings.ini", line + "\n" + line, line + "\nURL=postgresql://app:secret@db/x")
    assert replaced.failed and "new_text" in replaced.output  # the secret would be lost
    twice = _edit(box, "settings.ini", line, line.replace("/x", "/y"))
    assert twice.failed and "found 2 times" in twice.output  # which of the two is not known
    other = _edit(box, "settings.ini", line.replace("app", "web"), line)
    assert other.failed and "read" in other.output  # the file has no such line
    assert sample.read_text() == text


def test_a_refusal_to_show_a_secret_file_is_noted_with_its_name(home: Path, tmp_path: Path, noted):
    box = Toolbox(
        Policy(home=home, trusted=(Workspace(path=str(home / "project"), access="auto"),), base=home / "project"),
        ChangeLog(tmp_path / "changes"), "chat1",
    )
    assert box.run("read_file", '{"path": "~/project/.env"}').failed
    assert box.run("write_file", '{"path": "~/project/.env", "content": "A=2"}').failed
    assert [(e["kind"], e["what"], e["path"], e["chat"]) for e in noted.entries()] == [
        ("withheld", "write", "~/project/.env", "chat1"), ("withheld", "read", "~/project/.env", "chat1"),
    ]


def test_a_narrow_question_hides_the_secrets_in_what_it_is_given(noted):
    sent: list[dict] = []

    def server(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})

    async def go() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
            await structured.ask_json(client, "http://model", [{"role": "user", "content": f"fix: DB_PASSWORD=hunter2pw {GITHUB}"}], 100)

    asyncio.run(go())
    assert "hunter2pw" not in json.dumps(sent) and GITHUB not in json.dumps(sent)
    assert noted.entries()[0]["purpose"] == "question" and noted.entries()[0]["hidden"] == {"password": 1, "token": 1}


def test_a_commit_explained_hides_the_secrets_in_its_diff(tmp_path: Path, noted):
    from meitapo.app.explainer import Explainer
    from meitapo.app.events import EventBus
    from meitapo.history import Detail, FileChange

    seen: list[dict] = []
    reply = (b'data: {"choices":[{"delta":{"content":"It adds a key."}}]}\n\n'
             b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

    def server(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=reply)

    svc = Explainer(
        EventBus(), lambda: "http://model", lambda: ("qwen3-1.7b", 8192), root=tmp_path / "explanations",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(server)),
    )
    found = Detail(hash="a" * 40, message="Add a key", files=(FileChange(path="client.py", patch=f'@@ -0,0 +1 @@\n+KEY = "{GITHUB}"', additions=1, deletions=0),))

    async def go() -> None:
        svc.start("p", found.hash, found, "en")
        await svc.settled("p", found.hash)

    asyncio.run(go())
    assert seen and GITHUB not in json.dumps(seen) and "[hidden: token]" in json.dumps(seen)
    assert noted.entries()[0]["purpose"] == "explain"


# -- the app's wiring --------------------------------------------------------------------------------------


def test_the_values_the_app_knows_are_secrets_are_the_settings_keys_and_the_secret_named_environment(monkeypatch: pytest.MonkeyPatch):
    from meitapo import settings as settings_module
    from meitapo.agent.mcp import McpServer
    from meitapo.app import desktop

    made = settings_module.Settings(
        search_key="brave-key-0123456789", jira=settings_module.JiraSettings(token="jira-token-abcdef12345"),
        mcp_servers=(McpServer(name="gh", command=("npx",), env={"GITHUB_TOKEN": "ghp-server-value-123", "API_URL": "https://api.example.com/v1"}),),
    )
    monkeypatch.setattr(desktop, "load_settings", lambda: made)
    monkeypatch.setattr("os.environ", {"HOME": "/home/x", "STRIPE_SECRET_KEY": "sk-from-the-environment-1", "PATH": "/usr/bin"})
    known = desktop._known_secrets()
    assert set(known) == {"brave-key-0123456789", "jira-token-abcdef12345", "ghp-server-value-123", "sk-from-the-environment-1"}
    assert "https://api.example.com/v1" not in known  # a value that is not named like a secret is an ordinary word


def test_the_notes_are_served_by_the_api_newest_first_and_need_the_token(tmp_path: Path, noted):
    from fastapi.testclient import TestClient

    from meitapo.app.events import EventBus
    from meitapo.app.runtime import ModelRuntime
    from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
    from meitapo.app.chat import ChatService

    bus = EventBus()
    chats = ChatService(bus, lambda: None, root=tmp_path / "chats", policy=lambda: Policy(home=tmp_path), changes=ChangeLog(tmp_path / "changes"), language="English")
    ctx = AppContext(bus=bus, runtime=ModelRuntime(bus), chats=chats, token="secret", port=8765, static_dir=tmp_path / "static", settings_path=tmp_path / "settings.json")
    noted.outgoing(payload({"role": "user", "content": "one"}), "step", "c1")
    noted.outgoing(payload({"role": "tool", "content": GITHUB}), "question")
    noted.withheld("read", "~/p/.env", "c1")
    with TestClient(create_app(ctx), base_url="http://127.0.0.1:8765") as client:
        assert client.get("/api/sent").status_code == 403
        every = client.get("/api/sent", headers={TOKEN_HEADER: "secret"}).json()["entries"]
        assert [e["kind"] for e in every] == ["withheld", "sent", "sent"]
        some = client.get("/api/sent?only_protected=true&limit=1", headers={TOKEN_HEADER: "secret"}).json()["entries"]
        assert [e["kind"] for e in some] == ["withheld"]
        assert GITHUB not in client.get("/api/sent", headers={TOKEN_HEADER: "secret"}).text


# -- the project's own secret files: their values are known secrets ----------------------------------------


def test_the_secret_values_in_a_projects_env_files_are_known_wherever_a_program_prints_them(tmp_path: Path):
    project = tmp_path / "shop"
    (project / "api").mkdir(parents=True)
    (project / ".env").write_text(
        "# the database\nDB_PASSWORD=hunter2-real-pw\nexport API_TOKEN='tok-0123456789abc'\nPORT=8080\nDEBUG=true\n"
        'SECRET_KEY="a key with spaces in it" # kept\nSHORT_TOKEN=abc\nAPP_NAME=Shop Of Things\nMAIL_PASSWORD=change-me\n'
    )
    (project / "api" / ".env.production").write_text("STRIPE_SECRET=live-value-987654321\n")
    (project / ".env.example").write_text("DB_PASSWORD=sample-value-123456\n")  # a sample is not a secret
    (project / "node_modules").mkdir()
    (project / "node_modules" / ".env").write_text("TOKEN=not-the-projects-value\n")
    known = tomodel.ProjectSecrets(lambda: [project])()
    assert set(known) == {"hunter2-real-pw", "tok-0123456789abc", "a key with spaces in it", "live-value-987654321"}


def test_a_value_from_the_projects_env_is_hidden_in_a_request_even_where_no_pattern_would_find_it(tmp_path: Path):
    project = tmp_path / "shop"
    project.mkdir()
    (project / ".env").write_text("DB_PASSWORD=hunter2-real-pw\n")
    g = tomodel.Gate(None, known=tomodel.ProjectSecrets(lambda: [project]))
    sent = g.outgoing(payload({"role": "tool", "content": "FATAL: login failed for hunter2-real-pw on db"}), "step")
    assert sent["messages"][0]["content"] == "FATAL: login failed for [hidden: secret] on db"


def test_a_changed_env_is_read_again_and_a_folder_is_not_searched_at_every_request(tmp_path: Path):
    import os

    project = tmp_path / "shop"
    project.mkdir()
    env = project / ".env"
    env.write_text("API_TOKEN=first-value-123456\n")
    asked = []

    def folders():
        asked.append(1)
        return [project]

    secrets = tomodel.ProjectSecrets(folders, every=60)
    assert secrets() == ["first-value-123456"] and secrets() == ["first-value-123456"] and len(asked) == 1
    env.write_text("API_TOKEN=second-value-12345\n")
    os.utime(env, (1, 1))  # a different time, as an edit has
    fresh = tomodel.ProjectSecrets(folders, every=0)
    assert fresh() == ["second-value-12345"]
