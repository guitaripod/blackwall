# Changelog

All notable changes to Blackwall are listed here, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the versions follow [Semantic Versioning](https://semver.org/). The published `board.json` carries its own `schema` number, described in [docs/data.md](docs/data.md).

## [Unreleased]

### Added
- **An effort card: a model at every effort it was ranked at, against up to three others.** The share card's new *Every effort* view (`card.html#show=efforts&m=a,b`) lists each model's efforts with the quality each reached, the gain over its lowest effort and the energy a correct answer took, and draws quality against Wh per correct answer as one line per model, so the price of thinking longer reads at a glance; one model alone also gets its scores task by task. A model's efforts join up even when they ran under different llama-swap ids (Qwen4 thinks under one and answers straight under another), and a row served on a different build says how. Every model's detail and the pinned comparison link to it as *every effort ↗*, and `blackwall card <model> [<model>…]` draws the PNG headlessly and prints its path and, with `site_url` set, the card's public link; `--effort` gives that effort's model, head-to-head or ranked card instead.
- **A note on a run shows as a mark on its row.** `blackwall run --note` was stored but never reached the board; the note now follows the run onto it, drawn as an amber asterisk after the quality index with the note as its tooltip and in the model's detail, so a score measured under a caveat says so where it is read.
- **A light game can share the card with a quality pass.** `share_card = ["swtor.exe"]` in `config.toml` names programs a run past its speed phase keeps going beside instead of giving way to, and a parked run starts again while they play; their share of the SMs no longer counts toward the 60% that stops a run either, which is how SWTOR at 30–55% plus a browser tab used to park it. A speed measurement still waits for them, and a card they leave with under 4 GB of VRAM still stops the run.
- **A board effort a template lacks can stand in for one it has.** `effort_aliases = { medium = "high" }` in a model's `models.toml` entry runs `--effort medium` at the template's `high` and ranks it under medium. Qwen4's template takes only off, low, high and xhigh and refuses anything else, and its everyday thinking level is high, so that is the level comparable with the other models' medium; the launch line shows it as `at effort medium (high)`.

### Fixed
- **A full cache under MTP drafting is retried like any full cache.** When answers in flight fill llama.cpp's shared KV pool, a server drafting with MTP splits its batch, which its drafting cannot follow (llama.cpp issue 24840), and aborts every request with "speculative batch index N is not inside the current sub-batch". Blackwall took that for an ordinary failure, retried at full width into the same full pool, and lost the questions (two of Qwen4's math items). It is now recognised as the overflow it is, so the questions go again one at a time.
- **A model swapped out under a run no longer spoils its numbers or fights the client that asked.** When another client asked llama-swap for a different model, llama-swap unloaded the run's model, the run's next request loaded it straight back and killed the other model as it started, and the two went back and forth while the speed rows in between timed a reload (a 46-second time to first token went in as a sample). The run now tells when the server answering is no longer the one it loaded: a speed row measured across that is dropped, and the run gives way to the model that was asked for, named in the log, as it does for a game. With `--keep-gpu` it loads the model again and measures the row anew instead.
- **Giving way during speed costs the row in flight, not the phase.** `speed.partial.json` was written as rows landed but never read back, so every yield started the speed phase over and a run that gave way every twenty minutes never finished it. A resumed session now measures only the rows still missing, when the build, weights and launch command are the same as the session that measured the rest; sustained decode on a phone is still kept only whole.
- **HellaSwag is skipped where it cannot be scored.** It is scored by the log-probabilities of the prompt's own tokens, which upstream llama.cpp does not return (it ignores `echo`), so every llama.cpp run sent 371 questions, had none scored and reported "submitted 0 new shards". One request now finds that out first, and the log says why HellaSwag was left out; GSM8K is submitted as before.
- **A run no longer goes on without knowing its server.** When the model was swapped out again just after loading, `/props` came back empty and the run recorded no build and ran its questions four at a time instead of at the server's width. It now loads the model again and asks up to three times.
- **An openai-style thinking level now reaches a llama.cpp template.** The level went out as the top-level `reasoning_effort` field, which llama.cpp does not hand to a chat template that reads it, so every level rendered the template's default (0.9) and a `none` run measured the same answers as a `max` one. For llama.cpp it now travels as `chat_template_kwargs.reasoning_effort`, which is what the template reads; an engine that takes the field itself (SGLang, vLLM) still gets it top-level.

## [2.6.0] - 2026-11-22

### Added
- **Suite time.** Every run records how long it spent measuring, per task and in all, counted between consecutive progress lines so the time it sat parked for a game, low memory or a reboot is left out. The board shows it as a "Suite time" column under "What it cost", as a fact in each model's detail and as "took 5 min" on each task; `blackwall rescore` fills it in for an older run. Two models with the same quality index can differ by a day here: Inkling 2 Mini took 29.5 hours, Qwen 3.8 27B on SGLang 3.8.
- **Prefill speed on the board.** A "Prefill 32k" column shows the prompt tokens a server reads per second on a 32k-token prompt, the number that decides how long every long-context question waits.
- **Where the engine came from.** A run served by a fork of its engine is tagged "Fork build" with the repository, and `engine = { ..., note = "..." }` in `models.toml` tags it "Early engine build" and puts the caveat at the top of the model's detail, so speed measured on days-old support for a new architecture is not read as the model's own.
- Every new column, tag and fact explains itself on hover, and the terms open a glossary entry on a tap.
- Inkling 2 Mini 26B (llama.cpp, Q8, DSpark) and Qwen 3.8 27B Uncensored (SGLang, FP8, DFlash2) are on the board at medium effort.

### Fixed
- **A run on SGLang or vLLM no longer fails while recording its weights.** Those servers report the model's directory, and the digest step opened it as a file. A directory is now hashed as its weight files in name order; a single `.gguf` keeps the digest it had.

## [2.5.0] - 2026-10-24

### Changed
- **Yielding counts the whole share, not each program alone.** Four browser tabs at 20% of the SMs each starve a server as surely as one game at 80%, and none of them crossed a line on its own. Programs are now graded one by one and then as a single share of the SMs: 25% stops a speed measurement, 60% stops anything.

- **A dead worker is recovered by what it got done, not by how many times it died.** The retry budget of six now counts interruptions in a row that left no new answer on disk. A run that is killed every few questions but keeps answering them is a machine rebooting, not a failing run, and no longer runs out of tries; one that dies six times at the same place still fails, naming it.
- **Recovery is immediate and knows why.** The tick that a crashed worker triggers is told by systemd which unit died and how (`oom-kill`, `signal`, `exit-code`), so the run is back on the schedule at once instead of after a grace period, and `blackwall status` says `recovering after the worker ran out of memory at mrcr 31/60`.
- **A retry starts when it is due.** Instead of a wake-up unit per run that swallowed its own failures, each tick arms one for the earliest waiting run, named for the second it fires, so a run that gave the card away comes back after five minutes, not after the next poll.
- **The poll stays on while a worker runs.** It was switched off whenever nothing was scheduled, so a reboot during a run, with no timer left to fire at boot, left the run marked running until someone looked. It is switched off when nothing is scheduled or running.
- Only one tick works at a time. A tick can now come from the poll, a crashed worker, a wake-up and the end of a run, and two that both saw the card free could start two runs.

### Fixed
- **A running worker can no longer build the page from a template it does not match.** A worker holds the Blackwall it started with for hours while the template on disk may have moved on, and a placeholder renamed in between left a stray marker on the page. The worker now rebuilds the page in a fresh interpreter.
- **A run that yielded and was later paused by its window no longer holds the card overnight.** Holding the card was inferred from counters that were never cleared, so a run that had once given way to a game kept its place against everything queued behind it even while waiting for tomorrow's window. Each pause now says whether the run holds the card: giving way and recovering do, a closing window does not.
- **A quality-only run no longer yields like a speed run.** The watcher started in the strict state and only relaxed once a speed measurement had finished, so a run with no speed task was parked by a browser tab for its whole length. The watcher now takes its phase (speed, quality or submit) from the run, and a failing submission puts it back.
- **The schedule's timer no longer depends on who wrote it.** The tick unit ran whichever Python last installed it, so one `python -m blackwall.cli` from a system interpreter pinned it to one that cannot import Blackwall, and every tick failed silently: nothing scheduled started and no run recovered. It now runs the installed `blackwall`, and falls back to the interpreter only when there is none.

## [2.4.0] - 2026-10-24

### Added
- **A run finishes itself.** A worker that vanishes without writing its verdict — a reboot, a kill, the OOM killer — is no longer written off: the answers it saved are on disk, so the run goes back on the schedule by itself and continues from the exact question it stopped at, up to six times. Each retry waits longer than the last, a retry shows up in `worker.log` and in `blackwall status` as `recovering after the worker stopped at mrcr 31/60`, and past the budget it fails naming where it got to.
- **Recovery starts within seconds, not minutes.** A worker unit carries `OnFailure=blackwall-tick.service`, so a crash triggers a tick at once, and a recovering run arms its own wake-up for the moment it is due. A reboot is caught by `OnBootSec=90s` on the tick timer and a reconcile grace cut from five minutes to one.
- `blackwall resume` clears the recovery budget, so a run that gave up gets a fresh set of tries when a person asks for it.

## [2.3.0] - 2026-10-24

### Changed
- **A browser no longer parks a quality run.** Yielding is now graded: while a speed number is being measured, anything else using the card still stops the run at 25% of the SMs or 4 GB, but during quality — where the score does not depend on how fast the answer arrives — only work that could starve the server does: 60% of the SMs, 4 GB held, or under 4 GB of VRAM free. A video-calling browser that used to park a three-hour pass every ten minutes now runs alongside it.
- A parked run retries after five minutes instead of ten.
- **The queue drains before it fills.** A run that has started and not finished holds its device until it completes, however many times it gives way to a game, so a model queued behind it can no longer take the card while it waits out a retry. Runs parked by their own daily window do not hold the card.

## [2.2.0] - 2026-10-17

### Added
- **A wall card, and it is the page's link preview.** With nothing asked of it the share card now shows BLACKWALL across the top (with the page's cyan and red slip and the scan line through it), who leads and by how much, the fastest and the leanest model, and the wall drawn from the board: quality against decode speed with the frontier as a green staircase and a whisker on every dot. It is the first choice in the card's *Show* menu, so *The wall* sits beside *A ranking*, *Head to head* and *One model*. Links that name models or a mode keep their own card.

### Changed
- `docs/card.png`, and so the `card.png` an exported page names in its link preview, is the wall card instead of the top-two comparison.

## [2.1.0] - 2026-10-17

The leaderboard page is rebuilt. What is measured, the scores and the `board.json` schema (only keys were added) are unchanged.

### Added
- **A verdict first.** A sentence generated from the data says who leads, or that two models are tied when their intervals overlap, with cards for the smartest, the fastest and the leanest.
- **Rank ranges.** Each model carries a range such as `#1–2` and its chance of being first, from 1,600 simulated reruns of the quality index (fixed seed), so a tie looks like a tie.
- **Weigh it your way.** Sliders and presets (equal, coding agent, chat and knowledge, long documents, math and reasoning) re-rank the table and move the chart live. The default rank stays beside yours, with an arrow for who moved and a sentence saying so.
- **The wall is interactive.** It plots against speed, peak throughput, first token or energy; drag across it to focus a group; an optional mode shows each dot's possible reruns; hovering a dot or a row lights the other.
- **A profile for every row.** Strengths and gaps against the whole board, the scores inside each task with the weakest one open, how the model behaves, its provenance and the command that reproduces the run. The charts and every number are one click further.
- **Compare.** Pin up to four models (shift-click, `c` or the plus button) for a head-to-head that calls a difference only when its 95% interval clears zero.
- **Runs in progress.** `board.json` gains `live`, and the table shows a running model with the tasks scored so far and the span its index can still land in. The local page now rebuilds after every scored task, not only when a run ends.
- **Keyboard and search.** `Ctrl K` or `/` opens a command palette; `j`, `k`, `Enter`, `c` and `w` move through the board. Dotted terms explain themselves in place.
- **A fuller address.** The page writes the effort, open model, axis, weights, compared models, sort and tab into the address and reads them back. The old `#model~effort` links still work.
- **Light theme** behind a toggle (the page stays dark until you pick it, and remembers the choice), a phone layout that turns the table into cards, and a plain table inside `<noscript>`.

### Changed
- The page keeps every number the old one showed: suite tabs, setup notices, health notes, quick-run and repeat chips, the cost columns, the per-prompt-length charts, run history, localmaxxing ids and the share cards.
- The page tests drive a real browser when Chromium is installed (`uv run --with playwright pytest`) and skip otherwise.

## [2.0.3] - 2026-10-17

The RAM safety stop no longer fires on a dip of a few seconds. What is measured and the `board.json` schema are unchanged.

### Fixed
- **A short dip in free RAM no longer unloads the model.** The guard checked once every five seconds and unloaded the model the first time free RAM was under 8 GB. A run on a busy desktop was stopped seven times in a day by dips that were over in seconds (a compile, a browser), each one costing every request in flight and a reload. Free RAM now has to stay under the floor for 45 seconds before the run stops.
- **A memory stop is retried within minutes, not after ten.** The cause is over long before that, and the next session waits for room anyway. A run that stopped for memory no longer counts toward the same-questions-failed limit either.

### Added
- **Dips are written down with their cause.** The first reading of every dip records the programs holding the most memory (processes of one name summed) as a `memory low` event in the run's log, so the next stop names what caused it.

## [2.0.2] - 2026-10-17

A run no longer fails for good when its server goes missing while loading. What is measured and the `board.json` schema are unchanged.

### Fixed
- **A refused load is tried again, then waited out.** When llama-swap answers a load with a 5xx, because the model did not start (small models a client keeps loading held the VRAM), Blackwall unloads everything else and loads once more. A second refusal counts as the server going missing: the run gives way and tries again later, and fails only after the same stall limit as a server that dies mid-task.
- **A 5xx in the preflight check is a missing server, not a bad model.** The tool-call check of a model whose server vanished under it used to fail the run for good, with hours of answers saved.

### Board
- Nemotron 3.5 Super VL 120B (vLLM, NVFP4, MTP) joins the max-effort board.

## [2.0.1] - 2026-10-17

A cleanup release. What is measured, the scores and the `board.json` schema are unchanged.

### Changed
- **Leaner page and card.** The leaderboard page and the share card lose their phone-only code (class tabs, verdicts, thermal and battery columns), which the published board could no longer reach. What they render is unchanged, and share links no longer carry a stray `class=null`.
- **Plainer notes.** A ranking that spans two drivers on one card now says "2 drivers on one NVIDIA RTX PRO 6000 Blackwell" and names each by driver, in the terminal and in the README table.
- **`blackwall -h` lists every command**, and its examples show `export --site-url`.
- **The page footer** no longer claims the site is rebuilt after every run, which only the local page is.
- **Notifications and help text** write the name as Blackwall.
- **`scripts/publish.sh`** takes `SITE_URL` for the address the feed is built for.

### Documentation
- The README is tighter, its command list is aligned, and it covers `config.toml`, `hardware.json` and the phone note in one place each.
- `docs/data.md` describes every key of a model entry, including `fingerprint`, `repeats` and the phone-run fields.

## [2.0.0] - 2026-10-17

The first release as Blackwall: the benchmark for one NVIDIA RTX PRO 6000 Blackwell. It continues the mbench 1.x line under a new name, so the command, the data directory and the environment variables changed.

### Added
- **The wall over time.** A chart of the best quality index so far against the date each run finished, and a list of recent results that says which ones were a debut, a new best, or a move from the model's previous run.
- **An Atom feed.** `blackwall export --site-url URL` (or `site_url` in `config.toml`) writes `feed.xml` next to the page, one entry per finished run, with ids that never change.
- **`board.json` schema 1.** It carries `schema`, `generator`, a `history` of every finished run and a `published` block. Keys are only ever added; a breaking change bumps `schema`.
- **Deep links.** `#<model id>~<effort>` opens the page on that model at that effort (the effort is optional), and the address follows what you open.
- **A "Follow the board" section** on the published page, linking the feed, the data and the releases.
- **Link previews.** An exported page with an address names its share card and itself absolutely, which is what link previews follow.
- **A migration hint.** If mbench's directories are still there, every command says which `mv` moves each one.
- **A release workflow.** Pushing a version tag runs the tests, builds the wheel and sdist, and publishes a GitHub release with the notes from this file.

### Changed
- **Name.** The package, the command (`blackwall`), `~/.local/share/blackwall`, `~/.config/blackwall`, `~/.cache/blackwall`, the `BLACKWALL_*` environment variables, the `blackwall-tick` timer, the `blackwall-<run>` units and the `blackwall-lcb-grader` image all follow.
- **Look.** Black and NVIDIA green, a wall cut through the wordmark, chamfered panels, and a share card to match. The page is dark only.
- **The published board is the card's alone.** Phone runs stay in the database and in `blackwall ls --device phone`; their documentation moved to [docs/phone.md](docs/phone.md).
- **The page opens on the effort with the most timed models**, not always on medium.
- **Rows name only what differs.** When a ranking spans two drivers, a row says `driver 610.57.04` instead of repeating the card's name.
- **The wall is a list as well as a line**, beside the quality-against-speed chart.
- **The version lives in one place**, `blackwall/__init__.py`, and the build reads it from there.
- **Published JSON no longer names the machine.** The home directory is written `~`, and the `database` key is gone.

### Removed
- The light theme and the phone tab on the published page.

### Migrating from mbench
```
mv ~/.local/share/mbench ~/.local/share/blackwall
mv ~/.config/mbench ~/.config/blackwall
mv ~/.cache/mbench ~/.cache/blackwall
uv tool uninstall mbench && uv tool install git+https://github.com/guitaripod/blackwall
```
Rename `MBENCH_*` variables in your shell to `BLACKWALL_*`, and the `mbench-tick` timer is replaced the next time you schedule a run.

## Before 2.0

Versions 1.6.2 to 1.7.1 were released as mbench; their notes are on the [releases page](https://github.com/guitaripod/blackwall/releases).
