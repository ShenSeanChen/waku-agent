"""CLI gateway — the zero-setup way to talk to your Waku.

The Gateway Interface box: a gateway only moves text in and out; everything
interesting happens in the loop. The Telegram gateway is the same ~60 lines
with polling instead of input().
"""

from __future__ import annotations

import sqlite3

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from waku.app import Waku
from waku.loop.agent import connection_notice, credits_notice, text_with_sign_in

console = Console()


def _memory_snapshot(conn: sqlite3.Connection) -> str:
    """Render a bounded, read-only view of Waku's local memory."""
    fact_count = conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
    facts = conn.execute("SELECT subject, content FROM facts ORDER BY id DESC LIMIT 8").fetchall()
    episode_count = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
    episodes = conn.execute(
        "SELECT happened_at, summary FROM episodes ORDER BY happened_at DESC, id DESC LIMIT 5"
    ).fetchall()
    pending = conn.execute("SELECT COUNT(*) FROM chat_log WHERE consolidated = 0").fetchone()[0]

    lines = [f"Semantic facts ({fact_count})"]
    lines.extend(f"- [{row['subject']}] {row['content']}" for row in facts)
    if not facts:
        lines.append("- none yet")

    lines.extend(["", f"Recent episodes ({episode_count})"])
    lines.extend(f"- {row['happened_at']} - {row['summary']}" for row in episodes)
    if not episodes:
        lines.append("- none yet")

    lines.extend(["", f"Unconsolidated chat messages: {pending}"])
    return "\n".join(lines)


def _observer(kind: str, event: dict) -> None:
    """Show the loop's internals live — the video's 'transparent harness' beat."""
    if kind == "tool":
        console.print(f"  [dim]tool · {event['tool']}({event['args']}) → {event['output'][:80]}[/dim]")
    elif kind == "gate":
        console.print(f"  [dim]gate · {event['decision']} — {event.get('reason','')}[/dim]")
    elif kind == "consolidation":
        missed = sum(1 for k in event.get("kept") or [] if k.get("sent") is False)
        note = f"; Waku Memory did not answer, {missed} kept here only" if missed else ""
        console.print(f"  [dim]memory · consolidated {event['new_facts']} fact(s) from recent chats{note}[/dim]")


def main() -> None:
    from waku.config import load_settings
    from waku.memory_choice import maybe_ask

    maybe_ask(load_settings())   # spec 020: asked once, only in a terminal
    waku = Waku()
    waku.session.session_id = "terminal"   # its own conversation thread in the inbox
    console.print(Panel.fit(
        "[bold]Waku[/bold] — local, yours, transparent.\n"
        f"home: {waku.settings.home.resolve()}   model: {waku.settings.model}\n"
        "Commands: /memory · /quit",
        border_style="cyan",
    ))
    from waku.config import home_notice
    if notice := home_notice():
        console.print(f"[yellow]{notice}[/yellow]", markup=True)
    paused = False
    while True:
        try:
            user_message = console.input("[bold cyan]you ›[/bold cyan] ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user_message:
            continue
        if user_message in ("/quit", "/exit"):
            break
        if user_message == "/memory":
            console.print(
                Panel(
                    Text(_memory_snapshot(waku.conn)),
                    title="Memory snapshot",
                    border_style="cyan",
                )
            )
            continue
        try:
            result = waku.respond(user_message, observer=_observer, source="cli")
        except Exception as exc:
            # Out of Waku credits (spec 042): one sentence with the link to
            # pay, then stop, because every next message would be refused too.
            # A provider we cannot reach at all (issue #363) gets the same
            # treatment: a sentence with what to check, not a traceback.
            notice = credits_notice(exc) or connection_notice(exc)
            if notice is None:
                raise  # a real bug still shows its traceback
            console.print(Text(notice))
            paused = True
            break
        console.print(f"[bold green]waku ›[/bold green] {text_with_sign_in(result)}\n")
    waku.close()   # spec 021: lets the last turn's Stop hook finish
    if paused:
        raise SystemExit(1)
    console.print("[dim]bye — your memory stays in state.db[/dim]")


if __name__ == "__main__":
    main()
