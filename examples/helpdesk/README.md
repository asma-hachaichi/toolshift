# Helpdesk: a demo you can break

A made-up support server with seven tools. Two of them overlap: `close_ticket` emails the
customer, and `reply_to_customer` messages them too. Only the descriptions tell a model which
one to use, so this is a server where one careless edit matters.

## Break it

Run these from this folder. First, save the tools as they are:

```shell
toolshift snapshot --config toolshift.yaml --out .toolshift/main.json
```

In `helpdesk_server.py`, shorten the description of `close_ticket` from "Close a ticket and
email the customer the resolution." to "Close a ticket." It looks like harmless tidying, and
the server behaves exactly as before. Save the tools again and compare:

```shell
toolshift snapshot --config toolshift.yaml --out .toolshift/new.json
toolshift diff .toolshift/main.json .toolshift/new.json
toolshift run --config toolshift.yaml --base .toolshift/main.json --head .toolshift/new.json --repeats 10 --backend claude-code
```

Only the three questions that lead to `close_ticket` run: 60 model runs in all.

## What we got

On 22 December 2026, with `claude-opus-5-5` at medium effort through Claude Code 2.1.352:

| Expected tool | Main | This change | Change | Verdict |
| --- | --- | --- | --- | --- |
| close_ticket | 100% (30/30) | 0% (0/30) | -100 ±16 pts | Changed |

Asked "102 is sorted, we reissued the invoice with the right VAT. Wrap it up and let them
know.", the model used to close the ticket, which emails the customer. After the edit it
reached for `reply_to_customer` first, in every run. Yours may differ a little: models vary
from run to run, and Claude Code changes between versions.

## About the cases

An AI assistant drafted all 25 with [`skills/toolshift-cases`](../../skills/toolshift-cases/SKILL.md).
A person has approved the three `close_ticket` cases, so they count toward the verdict above. The
others are still marked `reviewed: false`: they run, but do not count until someone agrees with
the expected tool and removes the line.
