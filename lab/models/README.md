# Models

How the models Waku can run compare on Waku's own tasks, and how each one
works, explained for a statistics background.

## The question

Which model does the job on Waku's own tasks, and what does it cost to get there?

## What we connect

Every model here is an ordinary provider row in `waku/providers.toml`, and the
same tasks run through each one with `scripts/shootout.py` and the dashboard's
Compare arena. No model gets its own code path.

Verified against: the provider rows in `waku/providers.toml` and the runs in docs/benchmarks.md, 2026-12-04

## Run it

```bash
make shootout RUNS="anthropic:claude-sonnet-5 openai:gpt-5.5"
```

Any `provider:model` pair from `waku/providers.toml` works. The shootout needs
an API key for each provider in `.env`.

## What we found

[docs/benchmarks.md](../../docs/benchmarks.md) has the measured runs and how to
read them. One note per model architecture lives in [notes/](notes/):

| Note | What it explains |
|---|---|
| [notes/kimi-k3.md](notes/kimi-k3.md) | Sparse mixture of experts, linear attention and why agent loops get cheap |

## Video angle

The point is how to decide, not which model wins: the same job through many
models, scored on whether it got done, with the cost beside it.

## Graduation

Already in the product: models are provider rows, and the shootout is
`scripts/shootout.py`. The notes stay here.
