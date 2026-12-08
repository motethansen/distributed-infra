# Local models

The fleet's `local` agent runs on Ollama on one mini PC (Ryzen 7 7735HS, Radeon 680M, 19 GiB of usable
memory), reachable only over the tailnet. It answers with text: it cannot read or change files, it takes one
request at a time, and its context is 16k tokens.

## Which model does what

| Work | Model |
|---|---|
| classify, extract, reformat, tag, summarise, proofread, and anything not listed | `qwen3.5:9b` |
| writing review, day plan | `gemma4:26b` |

The picks live in `config/routing.yaml` under `local:`.

## Fit test, 2026-12-08

One run per task at temperature 0, on made-up text, marked by script. The marks look for expected facts and
formats, so read them as a first filter between models. They say little about how good the prose is.

| Task | qwen3.5:9b | gpt-oss:20b | gemma4:26b | qwen3.8:27b |
|---|---|---|---|---|
| Classify 10 messages | 100% (15 s) | 100% (46 s) | 100% (53 s) | 100% (63 s) |
| Extract invoice fields | 100% (7 s) | 100% (5 s) | 100% (6 s) | 100% (15 s) |
| Summarise | 100% (5 s) | 100% (5 s) | 100% (6 s) | 100% (14 s) |
| Review code (3 planted bugs) | 100% (26 s) | 100% (54 s) | 100% (18 s) | 100% (48 s) |
| Multi-step arithmetic | right (58 s) | wrong (18 s) | wrong (23 s) | right (243 s) |
| Referee a weak paragraph | 100% (60 s) | 100% (38 s) | 100% (46 s) | 100% (192 s) |
| Write a small function | 100% (13 s) | 100% (14 s) | 100% (10 s) | 100% (21 s) |
| Sort 10 notes into folders | 90% (16 s) | 100% (48 s) | 100% (54 s) | 100% (17 s) |
| Proofread | 91% (5 s) | 91% (5 s) | 91% (4 s) | 91% (286 s) |
| Shorten, keeping numbers | 100% (4 s) | 100% (12 s) | 100% (5 s) | 100% (375 s) |
| Day plan with 10 constraints | 80% (16 s) | 100% (36 s) | 100% (22 s) | timed out |
| Reply as strict JSON, 3 prompts | 3 of 3 | 2 of 3 | 2 of 3, one in a code fence | all timed out |

The first task a model gets includes the time to load it, so its first row of each round is slow.

## What follows from it

- `qwen3.5:9b` is the everyday model: fast, and the only one that returned clean JSON every time.
- `gemma4:26b` takes day plans, because `qwen3.5:9b` scheduled 30 minutes for a 90 minute task.
- `qwen3.8:27b` is too big for this machine. It slowed to minutes per reply and then hit the 15 minute
  limit. Nothing routes to it.
- Code that reads JSON from a local model must tolerate a code fence and a missing closing bracket.
- Check a day plan before you rely on it.

Run the test again after a model change or a memory change, and update the picks.
