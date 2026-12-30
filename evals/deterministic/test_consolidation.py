"""DETERMINISTIC EVAL — the diamond on the whiteboard: consolidate, but only sometimes.

`consolidation.py` is the second half of the Memory pillar and, like the
retrieval gate, it had no test. It answers "when does a chat become a memory?"
— and the honest answer is "after N exchanges, not after every message", which
is exactly the kind of rule that quietly stops working.

Offline throughout: a ScriptedClient stands in for the summarizer, so these
cases pin the THRESHOLD, the BOOKKEEPING and the FAILURE POSTURE. Whether the
model extracts good facts from a given conversation is a judgment call and lives
in evals/judge/.

Three properties matter more than the rest:
  * below the threshold, it must not call the model AT ALL (cost)
  * a summarizer failure must never mark the log consolidated (data loss)
  * consolidated rows must never be re-read (duplicate facts)
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from evals.helpers import ScriptedClient, response, text_block
from waku.db import connect
from waku.memory.consolidation import SUMMARIZER_PROMPT, consolidate_if_due, kept_if_due
from waku.memory.episodic.store import SqliteEpisodeStore
from waku.memory.semantic.store import SqliteFactStore

DISTILLED = json.dumps({
    "facts": [{"subject": "Alex", "content": "Alex prefers morning meetings."},
              {"subject": "acme demo", "content": "The Acme demo is on Friday."}],
    "episode": "Planned the Acme demo with Alex.",
})


@pytest.fixture
def memory(tmp_path):
    """A real sqlite home — consolidation is mostly bookkeeping, and bookkeeping
    is exactly what an in-memory fake would fail to catch."""
    conn = connect(tmp_path)
    return SimpleNamespace(
        conn=conn,
        facts=SqliteFactStore(conn),
        episodes=SqliteEpisodeStore(conn),
        tmp_path=tmp_path,
    )


def add_exchanges(conn, n: int) -> None:
    """n exchanges = 2n rows. The threshold counts EXCHANGES, not messages."""
    for i in range(n):
        conn.execute("INSERT INTO chat_log (role, content) VALUES ('user', ?)", (f"msg {i}",))
        conn.execute("INSERT INTO chat_log (role, content) VALUES ('assistant', ?)", (f"reply {i}",))
    conn.commit()


class CountingClient(ScriptedClient):
    """A scripted client that also records how many times it was asked.

    An explicit counter, NOT "an empty script will raise" — `consolidate_if_due`
    wraps the model call in a broad `except Exception`, so a client that blows
    up is indistinguishable from one that was never called. A mutation test
    caught exactly that: breaking the threshold from `every_n * 2` to `every_n`
    left this file green, because the extra call raised IndexError and was
    quietly swallowed into `return 0`.

    It also keeps every call's kwargs. Some properties are invisible in the
    RESULT and only legible in the REQUEST — `max_tokens` is one: a budget too
    small for a reasoning model produces the same "return 0, log untouched"
    outcome as a healthy refusal (see the budget test below).
    """

    def __init__(self, script):
        super().__init__(script)
        self.calls = 0
        self.kwargs: list[dict] = []

    def _create(self, **kw):
        self.calls += 1
        self.kwargs.append(kw)
        return super()._create(**kw)


def run(memory, script, every_n=3):
    memory.client = CountingClient(script)
    return consolidate_if_due(memory.conn, memory.client, "small-model",
                              every_n, memory.facts, memory.episodes)


def unconsolidated(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM chat_log WHERE consolidated = 0").fetchone()[0]


# ---------- the threshold


@pytest.mark.parametrize("exchanges", [0, 1, 2])
def test_below_the_threshold_the_model_is_never_called(memory, exchanges):
    """The whole point of the diamond: under N exchanges costs ZERO tokens.

    `client.calls == 0` is the real assertion. Returning 0 is not enough — the
    error path also returns 0, so a broken threshold that calls the model and
    fails would look identical from the return value alone."""
    add_exchanges(memory.conn, exchanges)
    assert run(memory, script=[], every_n=3) == 0
    assert memory.client.calls == 0, "the summarizer must not run below the threshold"
    assert unconsolidated(memory.conn) == exchanges * 2, "and nothing may be marked done"


def test_the_threshold_counts_exchanges_not_messages(memory):
    """An exchange is two rows (user + assistant). every_n=3 means SIX rows, and
    the boundary is exact: five rows is not due, six is."""
    add_exchanges(memory.conn, 2)
    memory.conn.execute("INSERT INTO chat_log (role, content) VALUES ('user', 'lone')")
    memory.conn.commit()
    assert memory.conn.execute("SELECT COUNT(*) FROM chat_log").fetchone()[0] == 5
    assert run(memory, script=[], every_n=3) == 0
    assert memory.client.calls == 0, "five rows is under three exchanges"


def test_exactly_at_the_threshold_it_fires(memory):
    add_exchanges(memory.conn, 3)
    assert run(memory, [response([text_block(DISTILLED)])], every_n=3) == 2
    assert memory.client.calls == 1, "one summarizer call per consolidation, not one per exchange"


# ---------- what it writes


def test_facts_and_the_episode_both_land(memory):
    add_exchanges(memory.conn, 3)
    assert run(memory, [response([text_block(DISTILLED)])]) == 2

    rows = memory.conn.execute("SELECT subject, content, source FROM facts ORDER BY id").fetchall()
    assert [r["subject"] for r in rows] == ["alex", "acme demo"], "subjects are normalised lowercase"
    assert [r["source"] for r in rows] == ["consolidation", "consolidation"], (
        "provenance matters — the dashboard shows which facts the agent inferred "
        "versus which the user stated"
    )
    episodes = memory.conn.execute("SELECT summary FROM episodes").fetchall()
    assert [e["summary"] for e in episodes] == ["Planned the Acme demo with Alex."]


def test_half_written_facts_are_dropped_not_stored(memory):
    """A fact with no subject or no content is noise. Storing it would put a
    blank row in the user's memory tab that they can see and cannot explain."""
    add_exchanges(memory.conn, 3)
    partial = json.dumps({"facts": [{"subject": "Alex"},
                                    {"content": "no subject here"},
                                    {"subject": "Raj", "content": "Raj plays tennis."}],
                          "episode": "Talked about friends."})
    run(memory, [response([text_block(partial)])])
    stored = [r["subject"] for r in memory.conn.execute("SELECT subject FROM facts").fetchall()]
    assert stored == ["raj"]


def test_a_conversation_worth_no_facts_still_marks_the_log_done(memory):
    """Small talk is a legitimate outcome. Returning 0 facts must NOT mean
    'try again next time' — otherwise the same chit-chat gets re-summarised
    forever, paying for a model call each round."""
    add_exchanges(memory.conn, 3)
    assert run(memory, [response([text_block('{"facts": [], "episode": ""}')])]) == 0
    assert unconsolidated(memory.conn) == 0


@pytest.mark.parametrize("facts_value", [None, ""])
def test_a_present_but_unusable_facts_field_is_not_a_crash(memory, facts_value):
    """A model can write `"facts": null` (or `""`) instead of `[]` when it
    finds nothing worth keeping — JSON has no type guard. `dict.get(key, [])`
    only defaults when the key is ABSENT, so a present-but-null facts field
    used to reach `for f in None` and raise TypeError *outside* the summarizer's
    try/except. That crashed `maybe_consolidate` at turn end and left the whole
    batch unconsolidated, so the same rows were re-summarised forever.

    An unusable facts field is the same outcome as an empty one: nothing to
    store, log marked done. The episode (when present) must still be saved."""
    add_exchanges(memory.conn, 3)
    distilled = json.dumps({"facts": facts_value, "episode": "Talked about the weather."})
    assert run(memory, [response([text_block(distilled)])]) == 0
    assert unconsolidated(memory.conn) == 0, "the batch must still be marked consolidated"
    episodes = memory.conn.execute("SELECT summary FROM episodes").fetchall()
    assert [e["summary"] for e in episodes] == ["Talked about the weather."]


# ---------- bookkeeping: the expensive mistakes


def test_consolidated_rows_are_never_read_twice(memory):
    """Without this, every run re-summarises the whole history and re-adds every
    fact. The user watches their memory tab fill with duplicates."""
    add_exchanges(memory.conn, 3)
    run(memory, [response([text_block(DISTILLED)])])
    assert unconsolidated(memory.conn) == 0

    # a second run must not even ASK the model — there is nothing unconsolidated
    assert run(memory, script=[]) == 0
    assert memory.client.calls == 0
    assert memory.conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 2


def test_only_the_rows_it_read_are_marked(memory):
    """Messages that arrive DURING a consolidation must survive it. The UPDATE
    targets explicit ids for exactly this reason — a blanket
    'UPDATE chat_log SET consolidated=1' would swallow them unsummarised."""
    add_exchanges(memory.conn, 3)
    seen = memory.conn.execute("SELECT id FROM chat_log").fetchall()

    class LateWriter(ScriptedClient):
        def _create(self, **kw):
            add_exchanges(memory.conn, 1)      # a message lands mid-summary
            return super()._create(**kw)

    consolidate_if_due(memory.conn, LateWriter([response([text_block(DISTILLED)])]),
                       "small-model", 3, memory.facts, memory.episodes)

    still_open = memory.conn.execute(
        "SELECT id FROM chat_log WHERE consolidated = 0").fetchall()
    assert len(still_open) == 2, "the late exchange must still be waiting its turn"
    assert {r["id"] for r in still_open}.isdisjoint({r["id"] for r in seen})


# ---------- failure posture: never lose the log


def test_a_summarizer_error_leaves_the_log_untouched(memory):
    """'never lose the log' — a 429 or a dead key must cost you nothing but the
    attempt. If this marked rows consolidated, a single outage would silently
    delete a conversation from memory forever."""
    add_exchanges(memory.conn, 3)

    class Boom:
        def __init__(self):
            self.messages = SimpleNamespace(create=self._create)

        def _create(self, **_kw):
            raise RuntimeError("rate limited")

    assert consolidate_if_due(memory.conn, Boom(), "small-model", 3,
                              memory.facts, memory.episodes) == 0
    assert unconsolidated(memory.conn) == 6, "every row must still be waiting"
    assert memory.conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0


def test_unparseable_output_leaves_the_log_untouched(memory):
    add_exchanges(memory.conn, 3)
    assert run(memory, [response([text_block("I'm not sure what to extract here.")])]) == 0
    assert unconsolidated(memory.conn) == 6


def test_a_reasoning_model_that_never_reaches_text_leaves_the_log_untouched(memory):
    """Live bug (2026-08-04): kimi-k2.6 spends its whole budget on a `thinking`
    block before any JSON — on a real 40-row backlog it hit stop_reason=max_tokens
    with ZERO text blocks. `text.index("{")` on the empty joined string used to
    raise, get swallowed by the broad except, and return 0 — safe, but silently,
    forever, since the same truncation repeats every turn. The fix bumped the
    budget (600 -> 4096) AND added this explicit guard so the "no JSON at all"
    case is recognized rather than stumbled into via an exception."""
    add_exchanges(memory.conn, 3)
    thinking_only = response(
        [SimpleNamespace(type="thinking", thinking="reasoning about facts..." * 50)],
        stop_reason="max_tokens",
    )
    assert run(memory, [thinking_only]) == 0
    assert unconsolidated(memory.conn) == 6, "a thinking-only reply must not be mistaken for done"
    assert memory.conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 0


def test_the_summarizer_asks_for_a_budget_a_reasoning_model_can_finish_in(memory):
    """THE assertion the test above cannot make.

    The bug #74 fixed was a 600-token ceiling: a reasoning model spent all of it
    thinking and never emitted the JSON. But the test above passes on the
    UNFIXED code, because both versions end the same way — return 0, log
    untouched, no facts. The old path just gets there by raising ValueError into
    the broad `except`. Verified by reverting consolidation.py and re-running:
    still green. A test that passes on broken code is not a regression test.

    The only thing that actually distinguishes fixed from broken is the number
    sent to the API, so assert on that. `CountingClient` already sees the
    kwargs; nothing new is needed to reach them.

    Why 2048 and not the exact 4096: pinning the literal would fail the day
    someone tunes it upward, which is the wrong direction to defend. The floor
    is what matters — the measured failure was a 40-row backlog truncating at
    600, and 2048 was enough for it.

    This is the same trap `CountingClient`'s own docstring warns about: when a
    broad `except` swallows the difference, the observable outcome is identical
    and only the call itself tells you which code you are running.
    """
    add_exchanges(memory.conn, 3)
    run(memory, [response([text_block(DISTILLED)])])
    budget = memory.client.kwargs[-1]["max_tokens"]
    assert budget >= 2048, (
        f"the summarizer asks for only {budget} output tokens. This prompt carries the "
        "WHOLE unconsolidated log, and a reasoning model spends a thinking block before "
        "any JSON — at 600 it returned zero text blocks on a real 40-row backlog and "
        "memory silently stopped growing. Do not lower this below a reasoning model's "
        "preamble."
    )


# ---------- the prompt


def test_the_prompt_carries_the_log_and_demands_json_only():
    filled = SUMMARIZER_PROMPT.format(log="user: hi\nassistant: hello")
    assert "user: hi" in filled
    assert "ONLY this JSON" in filled
    assert '"facts"' in filled and '"episode"' in filled
    assert "worth remembering in a month" in filled, (
        "the durability instruction is what keeps chit-chat out of long-term memory"
    )


def test_the_keep_gate_decides_which_proposed_facts_are_stored(memory, monkeypatch):
    """Spec 005 B1: consolidation stores only what slot_gate.keep returns, and
    reports that count. The gate's own behaviour is test_slot_gate.py's."""
    from waku.memory import slot_gate
    monkeypatch.setattr(slot_gate, "keep",
                        lambda proposed: [f for f in proposed if f["subject"] == "Alex"])
    add_exchanges(memory.conn, 3)
    assert run(memory, [response([text_block(DISTILLED)])]) == 1
    stored = [r[0] for r in memory.conn.execute("SELECT subject FROM facts").fetchall()]
    assert stored == ["alex"]   # the store lowercases subjects


# ---------- spec 006: every kept fact reaches Waku Memory


class FakeRemember:
    """Stands in for app.py's MCP call. Records every send; `fail` makes the
    next sends raise, the way a dropped connection or a refused key would."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.sent: list[tuple[str, str]] = []

    def __call__(self, body: str, scope: str) -> str:
        if self.fail:
            raise RuntimeError("MCP call waku_memory_memory.remember failed: timed out")
        self.sent.append((body, scope))
        return f"mem-{len(self.sent)}"


def run_with(memory, script, remember, every_n=3):
    memory.client = CountingClient(script)
    return kept_if_due(memory.conn, memory.client, "small-model", every_n,
                       memory.facts, memory.episodes, remember=remember)


def unsynced_contents(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT content FROM facts WHERE synced = 0 ORDER BY id")]


def test_each_kept_fact_is_sent_once_and_marked_synced(memory):
    remember = FakeRemember()
    add_exchanges(memory.conn, 3)
    kept = run_with(memory, [response([text_block(DISTILLED)])], remember)
    assert remember.sent == [("Alex prefers morning meetings.", "global"),
                             ("The Acme demo is on Friday.", "global")]
    assert unsynced_contents(memory.conn) == []
    assert [k["memory_id"] for k in kept] == ["mem-1", "mem-2"]

    # the next consolidation sends nothing it already sent
    add_exchanges(memory.conn, 3)
    run_with(memory, [response([text_block('{"facts": [], "episode": ""}')])], remember)
    assert len(remember.sent) == 2


def test_a_failed_send_never_fails_the_turn_and_is_retried_first(memory):
    remember = FakeRemember(fail=True)
    add_exchanges(memory.conn, 3)
    kept = run_with(memory, [response([text_block(DISTILLED)])], remember)
    assert [k["memory_id"] for k in kept] == [None, None]
    assert unconsolidated(memory.conn) == 0, "the log is consolidated; only the send waits"
    assert unsynced_contents(memory.conn) == ["Alex prefers morning meetings.",
                                              "The Acme demo is on Friday."]

    remember.fail = False
    later = json.dumps({"facts": [{"subject": "Raj", "content": "Raj plays tennis."}],
                        "episode": "Talked about Raj."})
    add_exchanges(memory.conn, 3)
    run_with(memory, [response([text_block(later)])], remember)
    assert [body for body, _ in remember.sent] == [
        "Alex prefers morning meetings.", "The Acme demo is on Friday.", "Raj plays tennis."]
    assert unsynced_contents(memory.conn) == []


def test_unsent_facts_wait_for_a_consolidation_that_is_due(memory):
    """'The next consolidation', not the next turn: below the threshold
    nothing is sent and the model is not called."""
    memory.facts.add_unsynced("alex", "Alex prefers morning meetings.", "global")
    remember = FakeRemember()
    add_exchanges(memory.conn, 1)
    assert run_with(memory, [], remember) == []
    assert remember.sent == []


def test_a_dead_server_costs_one_failed_send_not_one_per_fact(memory):
    calls = []

    def remember(body, scope):
        calls.append(body)
        raise RuntimeError("timed out")

    memory.facts.add_unsynced("old", "An older fact.", "global")
    add_exchanges(memory.conn, 3)
    run_with(memory, [response([text_block(DISTILLED)])], remember)
    assert calls == ["An older fact."]
    assert len(unsynced_contents(memory.conn)) == 3


def test_without_remember_nothing_is_marked_unsent(memory):
    """No Waku Memory connected: the facts are stored exactly as before, and
    none waits for a send that will never come."""
    add_exchanges(memory.conn, 3)
    assert len(run_with(memory, [response([text_block(DISTILLED)])], None)) == 2
    assert unsynced_contents(memory.conn) == []


# ---------- spec 006: research findings, and where they land

RESEARCH = json.dumps({
    "facts": [{"subject": "Notion AI", "content": "Notion AI launched agents on 2026-09-30."},
              {"subject": "Descript", "content": "Descript costs $24 a month."}],
    "episode": "Researched the competitors of muse.ai.",
    "company_research": True,
})


def test_the_prompt_asks_for_research_findings_and_the_flag():
    """The prompt asked for facts about the user only, so a research turn's
    findings about competitors were dropped before anything could keep them."""
    filled = SUMMARIZER_PROMPT.format(log="user: research muse.ai")
    for word in ("companies", "products", "markets", "prices", "launches"):
        assert word in filled
    assert "subject is the company" in filled
    assert '"company_research"' in filled


def test_company_research_is_remembered_in_the_company_project(memory):
    from waku.memory.consolidation import COMPANY_PROJECT
    remember = FakeRemember()
    add_exchanges(memory.conn, 3)
    kept = run_with(memory, [response([text_block(RESEARCH)])], remember)
    assert COMPANY_PROJECT == "Company brain"
    assert {scope for _, scope in remember.sent} == {"project:Company brain"}
    assert [k["project"] for k in kept] == ["Company brain", "Company brain"]


@pytest.mark.parametrize("flag", [False, "false", None, "yes"])
def test_anything_but_true_is_remembered_globally(memory, flag):
    remember = FakeRemember()
    batch = json.loads(DISTILLED)
    if flag is not None:
        batch["company_research"] = flag
    add_exchanges(memory.conn, 3)
    kept = run_with(memory, [response([text_block(json.dumps(batch))])], remember)
    assert {scope for _, scope in remember.sent} == {"global"}
    assert [k["project"] for k in kept] == [None, None]


def test_a_flag_written_as_a_string_still_counts(memory):
    remember = FakeRemember()
    batch = {**json.loads(RESEARCH), "company_research": "true"}
    add_exchanges(memory.conn, 3)
    run_with(memory, [response([text_block(json.dumps(batch))])], remember)
    assert {scope for _, scope in remember.sent} == {"project:Company brain"}


def test_a_retried_fact_keeps_the_project_it_was_meant_for(memory):
    remember = FakeRemember(fail=True)
    add_exchanges(memory.conn, 3)
    run_with(memory, [response([text_block(RESEARCH)])], remember)
    remember.fail = False
    add_exchanges(memory.conn, 3)
    run_with(memory, [response([text_block('{"facts": [], "episode": ""}')])], remember)
    assert {scope for _, scope in remember.sent} == {"project:Company brain"}
    assert len(remember.sent) == 2


# ---------- the assistant's own operating state is never kept (2026-10-05)

OPS_FACTS = [
    "User's treg balance is $0.759 USD (759,000 micro), enabling completion of full research passes.",
    "User's treg balance of $0.00188 is insufficient to complete YouTube research.",
    "The TikHub search returned a 402 when the balance ran out.",
    "treg rate-limited the Aviato calls.",
    "The research turn used 328.5k input tokens.",
    "Sean is out of treg credits.",
]
USER_FACTS = [
    "User researches competitor funding with treg.",
    "Sean values work-life balance.",
    "Sean pays for his tools with a credit card.",
    "Sean's startup spends about $500 a month on AWS.",
]


@pytest.mark.parametrize("content", OPS_FACTS)
def test_a_balance_a_402_or_a_token_count_is_not_a_fact(content):
    from waku.memory.consolidation import is_ops_state

    assert is_ops_state({"subject": "user", "content": content}), content


@pytest.mark.parametrize("content", USER_FACTS)
def test_a_fact_about_the_user_is_not_operating_state(content):
    from waku.memory.consolidation import is_ops_state

    assert not is_ops_state({"subject": "sean", "content": content}), content


def test_consolidation_keeps_the_user_facts_and_drops_the_operating_state(memory):
    proposed = [{"subject": "user", "content": c} for c in [*OPS_FACTS, *USER_FACTS]]
    distilled = json.dumps({"facts": proposed, "episode": "Researched Letta's funding with treg."})
    add_exchanges(memory.conn, 3)
    memory.client = CountingClient([response([text_block(distilled)])])
    kept = kept_if_due(memory.conn, memory.client, "small-model", 3, memory.facts, memory.episodes)
    assert [k["content"] for k in kept] == USER_FACTS
    # and the summariser is told the same rule
    assert "account balances, credits" in memory.client.kwargs[0]["messages"][0]["content"]


# --- spec 018: a fact about what memory holds or lacks is the assistant's own
# state, not a fact about the person ---

from waku.memory.consolidation import is_memory_state  # noqa: E402

# The sentence kept and sent to Waku Memory on 2026-10-07 after Sean asked
# "What is our company's legal entity name and business address?" and the agent
# answered that it had no address.
JUNK = ("The user does not have the company's business address stored in memory and "
        "requested it be provided for future use on legal pages and footers.")


@pytest.mark.parametrize("content", [
    JUNK,
    "No record of Sean's passport number exists in memory.",
    "The assistant could not find the user's address in memory.",
    "Waku Memory has no business address for the company.",
])
def test_a_fact_about_what_memory_lacks_is_memory_state(content):
    assert is_memory_state({"subject": "company", "content": content})


@pytest.mark.parametrize("content", [
    "Sean has no passport.",
    "Alex prefers morning meetings.",
    "Sean does not keep his passwords in a notes app.",
    "The user connected Claude Code to Waku Memory.",
])
def test_a_fact_about_the_person_is_not_memory_state(content):
    assert not is_memory_state({"subject": "sean", "content": content})


def _question_only_exchange(memory):
    memory.conn.execute("INSERT INTO chat_log (role, content) VALUES ('user', ?)",
                        ("What is our company's legal entity name and business address?",))
    memory.conn.execute("INSERT INTO chat_log (role, content) VALUES ('assistant', ?)",
                        ("The legal entity is AutoManus Technologies, Inc. I don't have a business address.",))
    memory.conn.commit()


def test_a_question_only_turn_keeps_no_fact_and_sends_nothing(memory):
    _question_only_exchange(memory)
    sent = []
    client = ScriptedClient([response([text_block(json.dumps({
        "facts": [{"subject": "company", "content": JUNK}], "episode": "Asked about the address."}))])])
    kept = kept_if_due(memory.conn, client, "small", 1, memory.facts, memory.episodes,
                       remember=lambda body, scope: sent.append(body) or "m1")
    assert kept == []
    assert sent == []
    assert memory.facts.list() == []


def test_a_real_fact_in_the_same_turn_is_still_kept(memory):
    _question_only_exchange(memory)
    client = ScriptedClient([response([text_block(json.dumps({
        "facts": [{"subject": "company", "content": JUNK},
                  {"subject": "sean", "content": "Sean registered the company in Delaware."}],
        "episode": "Asked about the address."}))])])
    kept = kept_if_due(memory.conn, client, "small", 1, memory.facts, memory.episodes)
    assert [k["content"] for k in kept] == ["Sean registered the company in Delaware."]


def test_the_summariser_is_told_to_extract_only_what_the_person_said():
    assert "Extract only what the person said" in SUMMARIZER_PROMPT
    assert "what the assistant's memory holds or lacks" in SUMMARIZER_PROMPT


# ---------- deduplication and noise prevention (Issue #109)


def test_consolidation_drops_facts_already_in_semantic_memory(memory):
    """When a fact is already known in semantic memory (e.g. saved live by the
    agent during conversation), consolidation must not duplicate it or send it again."""
    remember = FakeRemember()
    memory.facts.add("Alex", "Alex prefers morning meetings.", source="user")

    add_exchanges(memory.conn, 3)
    kept = run_with(memory, [response([text_block(DISTILLED)])], remember)

    # Only the new Acme demo fact should be kept and sent
    assert len(kept) == 1
    assert kept[0]["content"] == "The Acme demo is on Friday."
    assert remember.sent == [("The Acme demo is on Friday.", "global")]

    # Semantic memory should hold only one row for Alex
    alex_rows = memory.conn.execute(
        "SELECT id, source FROM facts WHERE subject = 'alex'"
    ).fetchall()
    assert len(alex_rows) == 1
    assert alex_rows[0]["source"] == "user"


def test_sqlite_fact_store_does_not_insert_duplicate_fact(memory):
    """add and add_unsynced are idempotent: a second identical fact is never inserted.

    add() inserts with synced=1 (the schema default). add_unsynced() finding that
    row returns None — the fact is treated as already delivered and no retry send
    is needed. The row count stays at one.
    """
    memory.facts.add("Vedansh", "Prefers working late nights.", source="user")
    memory.facts.add("vedansh", "prefers working late nights.", source="consolidation")
    # Row inserted by add() has synced=1 (default), so add_unsynced signals no send needed.
    second_id = memory.facts.add_unsynced("vedansh", "  Prefers working late nights.  ", "global")
    assert second_id is None  # already synced; caller must not send again

    rows = memory.conn.execute("SELECT id, content FROM facts WHERE subject = 'vedansh'").fetchall()
    assert len(rows) == 1


def test_the_prompt_instructs_empty_list_and_negative_guidance():
    """Prompt must explicitly guide against math, syntax questions, and trivial noise."""
    filled = SUMMARIZER_PROMPT.format(log="user: how to center a div\nassistant: display flex")
    assert '"facts": []' in filled
    assert "General knowledge, math" in filled
    assert "never extract things like" in filled
    assert "omit transient Q&A and chit-chat" in filled


@pytest.mark.parametrize("mode, sends", [("plugin", False), ("agent", True)])
def test_under_plugin_mode_consolidation_keeps_its_facts_here_and_retries_only_failed_sends(tmp_path, mode, sends):
    """Spec 021 D1: with the Waku plugin installed, the server extracts from
    the Stop hook. Consolidation keeps this batch's facts on this machine and
    sends none of them. The amendment (E2) sends again a fact an earlier send
    failed on, whatever the batch: it was meant for Waku Memory and never got
    there."""
    from waku.config import Settings
    from waku.memory import Memory

    memory = Memory(connect(tmp_path), Settings(home=tmp_path, memory_mode=mode, consolidate_every=3),
                    CountingClient([response([text_block(DISTILLED)])]))
    memory.conn.execute("INSERT INTO facts (subject, content, source, synced, scope) "
                        "VALUES ('raj', 'Raj plays tennis.', 'consolidation', 0, 'global')")
    memory.conn.commit()
    remember = FakeRemember()
    memory.remember = remember
    add_exchanges(memory.conn, 3)
    memory.maybe_consolidate()
    stored = [r[0] for r in memory.conn.execute("SELECT content FROM facts ORDER BY id")]
    assert stored == ["Raj plays tennis.", "Alex prefers morning meetings.", "The Acme demo is on Friday."]
    assert bool(remember.sent) is True
    if not sends:
        # only the fact that failed earlier; none of this batch's two
        assert remember.sent == [("Raj plays tennis.", "global")]
        assert memory.remember is remember   # save_note keeps its send
    else:
        assert len(remember.sent) == 3


# ---------- Bug fixes from #427: dedup limit and double-send


def test_contains_finds_a_fact_beyond_the_first_200_rows(memory):
    """SqliteFactStore.contains must search the full table, not just recent rows.

    Regression for the bug where the dedup check in kept_if_due used
    facts.list(limit=200) and missed duplicates of facts older than position 200.
    Insert 201 rows, then call contains() on the oldest one: it must be found.
    """
    # Insert 201 distinct facts so the first one sits beyond any 200-row cap.
    for i in range(201):
        memory.conn.execute(
            "INSERT INTO facts (subject, content, source) VALUES (?, ?, 'user')",
            (f"person-{i}", f"Person {i} likes hiking."),
        )
    memory.conn.commit()

    # The very first fact (oldest, lowest id) must still be found.
    assert memory.facts.contains("person-0", "Person 0 likes hiking.") is True
    # A fact that was never stored must not be found.
    assert memory.facts.contains("person-0", "Person 0 likes swimming.") is False


def test_consolidation_drops_duplicate_of_old_fact_beyond_200(memory):
    """kept_if_due must drop a proposed fact that already exists as an older row,
    even when the store holds more than 200 entries.

    Regression for the bug where the dedup set was built from list(limit=200)
    and facts beyond position 200 were silently re-inserted.
    """
    # Seed 201 facts so the first one is beyond any 200-row cap.
    for i in range(200):
        memory.conn.execute(
            "INSERT INTO facts (subject, content, source) VALUES (?, ?, 'user')",
            (f"person-{i}", f"Person {i} likes hiking."),
        )
    # This is the 201st row — the target duplicate.
    memory.facts.add("Alex", "Alex prefers morning meetings.", source="user")
    memory.conn.commit()

    remember = FakeRemember()
    add_exchanges(memory.conn, 3)
    # DISTILLED proposes both Alex and Acme; Alex is already stored.
    kept = run_with(memory, [response([text_block(DISTILLED)])], remember)

    # Only the genuinely new Acme fact should be kept.
    assert len(kept) == 1
    assert kept[0]["content"] == "The Acme demo is on Friday."
    # Alex must NOT have been sent to Waku Memory again.
    assert all("morning meetings" not in s for s, _ in remember.sent)


def test_add_unsynced_returns_none_for_already_synced_duplicate(memory):
    """add_unsynced returns None when the duplicate row already has synced=1.

    None signals to kept_if_due that the fact already reached Waku Memory and
    must not be sent again. It returns the existing id when synced=0 so a
    previously-failed send is retried.
    """
    # Rows from add() carry synced=1 (the schema default).
    memory.facts.add("Sean", "Sean founded the company in 2024.", source="user")
    result_synced = memory.facts.add_unsynced("Sean", "Sean founded the company in 2024.", "global")
    assert result_synced is None  # already synced; no second send

    # A row stored with synced=0 (failed send) must expose its id for retry.
    memory.conn.execute(
        "INSERT INTO facts (subject, content, source, synced, scope) VALUES (?, ?, 'consolidation', 0, 'global')",
        ("raj", "Raj plays tennis."),
    )
    memory.conn.commit()
    result_unsynced = memory.facts.add_unsynced("raj", "Raj plays tennis.", "global")
    assert isinstance(result_unsynced, int)  # id returned; caller will retry send


def test_already_synced_duplicate_is_not_sent_to_waku_memory(memory):
    """When add_unsynced signals an already-synced duplicate (returns None),
    kept_if_due must not call remember() for that fact.

    Regression for the bug where the caller sent to Waku Memory regardless of
    whether the row was already synced, creating a duplicate on the remote side.
    """
    # Store the Alex fact as already synced (default via add()).
    memory.facts.add("Alex", "Alex prefers morning meetings.", source="user")

    remember = FakeRemember()
    add_exchanges(memory.conn, 3)
    # Summarizer proposes Alex again alongside the new Acme fact.
    run_with(memory, [response([text_block(DISTILLED)])], remember)

    # Alex must not appear in what was sent to Waku Memory.
    sent_contents = [body for body, _ in remember.sent]
    assert "Alex prefers morning meetings." not in sent_contents
    # The new Acme fact must still go through normally.
    assert "The Acme demo is on Friday." in sent_contents


class ListOnlyStore:
    """A store with `list` and no `contains`, the shape of the Mem0, Supabase,
    LangMem and Zep stores."""

    def __init__(self, rows):
        self.rows, self.added = rows, []

    def list(self, limit: int = 200) -> list[dict]:
        return self.rows[:limit]

    def add(self, subject, content, source="user"):
        self.added.append(content)


def test_a_store_without_contains_still_drops_duplicates(memory):
    """The duplicate check moved to `contains`, which only the SQLite store has.
    Every other store must still be checked against its newest facts."""
    store = ListOnlyStore([{"subject": "alex", "content": "Alex prefers morning meetings."}])
    add_exchanges(memory.conn, 3)
    memory.client = CountingClient([response([text_block(DISTILLED)])])
    kept_if_due(memory.conn, memory.client, "small-model", 3, store, memory.episodes)
    assert store.added == ["The Acme demo is on Friday."]
