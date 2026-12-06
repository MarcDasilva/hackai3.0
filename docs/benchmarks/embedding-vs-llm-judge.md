# Embedding vs LLM judge — 520 held-out queries, 10 candidates each

## Accuracy (main result)

| System | hit@1 (95% CI) | hit@3 | MRR (95% CI) | mean rank | judge better / tie / embed better |
|---|---|---|---|---|---|
| Embedding (bge-base-v5) | 0.263 (0.225–0.302) | 0.612 | 0.491 (0.462–0.519) | 3.15 | — |
| Claude Sonnet 5.5 judge | 0.102 (0.077–0.129) | 0.363 | 0.332 (0.311–0.354) | 4.31 | 92 / 119 / 309 |

Random guessing: hit@1 0.100, MRR 0.293.

### By split and goal (hit@1 / MRR)

| System | test | backtest | collaboration | job | supervisor |
|---|---|---|---|---|---|
| Embedding (bge-base-v5) | 0.29 / 0.52 (n=380) | 0.19 / 0.42 (n=140) | 0.26 / 0.48 (n=433) | 0.20 / 0.47 (n=40) | 0.38 / 0.59 (n=47) |
| Claude Sonnet 5.5 judge | 0.09 / 0.33 (n=380) | 0.12 / 0.35 (n=140) | 0.08 / 0.31 (n=433) | 0.17 / 0.40 (n=40) | 0.28 / 0.51 (n=47) |

## Cost and latency per query (10 candidates)

| System | p50 latency | p95 latency | $ per query | $ per 1,000 queries |
|---|---|---|---|---|
| Embedding (bge-base-v5) | 2,252 ms | 2,628 ms | $0.00000 | $0.00 |
| Claude Sonnet 5.5 judge | 1,491 ms | 2,202 ms | $0.01293 | $12.93 |

Embedding latency is CPU on this machine, encoding the query and all 10 profiles from scratch; marginal cost $0. Judge cost is what OpenRouter billed.
Production path (Modal T4, query only, researcher vectors precomputed): p50 192 ms, p95 202 ms, about $0.000031 of GPU time per query.

## Searching the whole map (4,823 researchers) per query

| System | calls | $ per query | serial latency |
|---|---|---|---|
| Claude Sonnet 5.5 judge | 482 | $6.23 | 12.8 min |
| Embedding | 1 query embedding + one vector search | ≈$0 | milliseconds |

## Judge details

- Claude Sonnet 5.5 judge: 5,814 input / 130 output tokens (0 reasoning) per query; 0 incomplete outputs.

## Head-to-head: Embedding (bge-base-v5) vs Claude Sonnet 5.5 judge, refereed blind by Claude Opus 5.5

Each query's top pick from each system; when they differ, Opus sees both profiles as A/B, twice with the order swapped. A side wins only if it wins both orders.

- Same top pick: 203 of 520 queries
- Different picks: 317 → embedding wins 55, Claude Sonnet 5.5 wins 225, ties 37
- Embedding's share of decided head-to-heads: 19.6% (95% CI 15.0%–24.3%)
- Where they differ, the real match was the embedding's pick 105 times, Claude Sonnet 5.5's pick 21 times
- When one pick was the real match and the referee decided, it chose the real match 32/119 times
- Referee cost $6.91 total; p50 5.5 s per disputed query (two calls)
