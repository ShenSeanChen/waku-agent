"""Old tool results, cut once the model has read them.

The loop re-sends the whole conversation on every call, so a large tool
result rides along on every iteration after the one that produced it. On
2026-10-05 one treg research turn made 8 calls in 8 iterations (Reddit and X
searches, YouTube comments) and sent 626.5k tokens in for 8.4k out: the model
cost $1.334 and treg $0.007. Most of those tokens were search and comment JSON
the model had already read.

`shrink_seen` is a `trim` step for run_loop (waku/loop/agent.py). Before each
call after the first, every tool result except the newest message's is one
the model has already read; a result longer than LONG_CHARS keeps its first
KEEP_CHARS characters and a note saying how long it was. The newest results
are not touched by it: the model has not read them yet. They meet one budget
instead, `cap_result` below, applied by the loop as each result arrives. The trace keeps every
output whole (waku/ops/tracing.py), so nothing is lost to the person.

Results older than the latest iteration are the only ones cut, so a provider
that caches a prompt's prefix loses at most the part after the result cut in
this call, and each result is cut once: a cut result is shorter than
LONG_CHARS and is never cut again.
"""

from __future__ import annotations

from collections.abc import Callable

# A result this long or shorter is left whole: a calendar answer or a memory
# fact costs less than the note that would replace it.
LONG_CHARS = 4000
# What a cut result keeps: its opening, which for search JSON holds the first
# few hits and their fields.
KEEP_CHARS = 2000
NOTE = ("\n\n[Cut from {total:,} characters after you read it. The whole output is in "
        "this turn's trace. Results you have read are cut before each later call, so "
        "write down what you need from a result before you call the next tool.]")

Trim = Callable[[list[dict]], None]


# ---- the first read: one result's budget (spec 039) -----------------------
#
# shrink_seen cuts a result only after the model has read it once. That once
# can be the whole cost: on 2026-12-04 "What was the last thing I asked you to
# remember?" made waku_memory_memory_recall answer with the whole memory
# index, and the call that read it took 188,140 input tokens, about $0.40.
# So the model's copy of any one result is cut to RESULT_CHARS the first time,
# with a note that says so and how to ask for less. The trace keeps it whole.

# The budget, in tokens, and the characters a token is taken to be. Tool JSON
# ran 2.7 characters a token in spec 039's count (F24), prose about 4; 3 keeps
# the budget near its token figure for both.
RESULT_TOKENS = 8_000
CHARS_PER_TOKEN = 3
RESULT_CHARS = RESULT_TOKENS * CHARS_PER_TOKEN
# A cut moves back to the last line end within this many characters, so a
# list is not cut through the middle of a line when it need not be.
LINE_SLACK = 2_000

TRIMMED = ("\n\n[Trimmed: this result was {total:,} characters, about {tokens:,} tokens; "
           "you see the first {kept:,}. {how}]")
NARROWER = ("To see more, call the tool again with a narrower request: a more specific "
            "query, a smaller limit, one page or one id.")
# memory.recall takes no limit, so a narrower recall is not the way to less.
RECALL_SUFFIX = "memory_recall"
NARROWER_RECALL = ("Recall returns every memory in scope. To find something in it, call "
                   "{search} with what you are looking for, or {get} with an id from above.")


def _how(tool: str) -> str:
    if tool.endswith(RECALL_SUFFIX):
        server = tool[: -len(RECALL_SUFFIX)]
        return NARROWER_RECALL.format(search=f"{server}memory_search", get=f"{server}memory_get")
    return NARROWER


def cap_result(tool: str, text: str) -> str:
    """`text` as the model should first read it: whole when it is within
    RESULT_CHARS, otherwise its opening and the TRIMMED note."""
    if not isinstance(text, str) or len(text) <= RESULT_CHARS:
        return text
    kept = text[:RESULT_CHARS]
    line_end = kept.rfind("\n")
    if line_end >= RESULT_CHARS - LINE_SLACK:
        kept = kept[:line_end]
    return kept + TRIMMED.format(total=len(text), tokens=len(text) // CHARS_PER_TOKEN,
                                 kept=len(kept), how=_how(tool))


def shrink_seen(messages: list[dict]) -> None:
    """Cut each long tool result the model has already read, in place."""
    for message in messages[:-1]:
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            text = block.get("content")
            if isinstance(text, str) and len(text) > LONG_CHARS:
                block["content"] = text[:KEEP_CHARS] + NOTE.format(total=len(text))


def chain(*steps: Trim) -> Trim:
    """One `trim` that runs `steps` in order. app.py runs reports.shrink_read
    first, so an earlier report becomes its digest rather than its first
    KEEP_CHARS characters."""
    def run(messages: list[dict]) -> None:
        for step in steps:
            step(messages)
    return run
