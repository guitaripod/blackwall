import asyncio
import json
import statistics
import threading
import time
import traceback
import urllib.error
from datetime import datetime

from . import board, datasets, doctor, engine, gpu, grader, hosts, lmx, metrics, notify, paths, schedule, speed, stack, store, suite, swap, units
from . import phone
from .profiles import Profile, fingerprint

RAM_FLOOR_GB = 8.0
RAM_PER_RUN_GB = 4.0
RAM_WAIT_S = 1800
GPU_WAIT_S = 1800
CARD_CHECK_S = 15
GPU_CHECK_S = 30
YIELD_STRIKES = 2
YIELD_RETRY_S = 300
MEMORY_RETRY_S = 120
RAM_SUSTAIN_S = 45
MEMORY_CHECK_S = 5
STALL_LIMIT = 3
LOAD_RETRY_PAUSE_S = 5
SERVER_INFO_TRIES = 3
SERVER_INFO_PAUSE_S = 5
MIN_WINDOW_S = 900
SPEED_WINDOW_S = 1800


class Events:
    """Progress for `blackwall run` and `blackwall status`: one JSON line per update plus a readable worker.log."""

    def __init__(self, run_dir):
        self.events = run_dir / "events.jsonl"
        self.log_path = run_dir / "worker.log"
        self.last = (None, None)
        self.audience = None
        self.run = {}

    def watched_by(self, host, run):
        """A host that can show a run its own progress — the phone's screen — is told about every phase from here,
        so the app never has to guess what the box is doing."""
        self.audience = host
        self.run = {"run": run["id"], "model": run.get("name") or run["model"], "suite": run["suite"]}

    def emit(self, phase, **fields):
        entry = {"t": round(time.time(), 1), "phase": phase, **fields}
        with self.events.open("a") as handle:
            handle.write(json.dumps(entry) + "\n")
        self.log(f"{phase} " + " ".join(f"{key}={value}" for key, value in fields.items()))
        self.show(phase, fields)

    def show(self, phase, fields):
        if self.audience is None:
            return
        note = fields.get("reason") or fields.get("detail") or fields.get("error")
        self.audience.report({**self.run, "phase": phase, "done": fields.get("done"),
                              "total": fields.get("total"), "note": str(note)[:160] if note else None})

    def log(self, message):
        with self.log_path.open("a") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")

    def progress(self, phase, done, total):
        """Emits the first and last item and every 2% between, so the event file stays small on long tasks."""
        step = max(1, total // 50)
        if (phase, done) == self.last:
            return
        if done in (0, total) or done % step == 0 or phase != self.last[0]:
            self.last = (phase, done)
            self.emit(phase, done=done, total=total)


class Halt:
    """Why a run has to stop early, set once by whichever guard notices first; the runners poll it."""

    def __init__(self):
        self.event = threading.Event()
        self.reason = None
        self.found = []

    def set(self, reason, found=None):
        if not self.event.is_set():
            self.reason = reason
            self.found = list(found or [])
            self.event.set()

    def is_set(self):
        return self.event.is_set()


def wait_for_memory(events, halt):
    """Holds a run at the door while the box is short of RAM. Several quality runs share the card happily and the
    card has the room, but each one holds its question set in memory, and a run killed at question four hundred has
    wasted more than the minutes it waited here."""
    deadline = time.time() + RAM_WAIT_S
    announced = False
    while gpu.mem_available_gb() < RAM_FLOOR_GB + RAM_PER_RUN_GB:
        if halt.is_set() or time.time() > deadline:
            return False
        if not announced:
            events.emit("waiting", reason=f"{gpu.mem_available_gb():.1f} GB of RAM free, waiting for room")
            announced = True
        time.sleep(30)
    return True


class MemoryGuard(threading.Thread):
    """Stops a run if free RAM stays under the floor, so a benchmark can never take the desktop down. A dip of a few
    seconds (a compile, a browser tab) is written down with the programs that caused it and ridden out; unloading the
    model for one costs every request in flight and a reload. When several runs share the box only the youngest gives
    way: each one deciding for itself means they all stop at once, which costs every run instead of the one that was
    least far along."""

    def __init__(self, halt, events, run_id=None):
        super().__init__(daemon=True)
        self.halt = halt
        self.events = events
        self.run_id = run_id
        self.stopped = threading.Event()
        self.low_since = None

    def check(self, available, now):
        """Takes one reading of free RAM and says whether the run has to stop: only once it has been under the floor
        for RAM_SUSTAIN_S without recovering. The first reading of a dip records who held the memory."""
        if available >= RAM_FLOOR_GB:
            self.low_since = None
            return False
        if self.low_since is None:
            self.low_since = now
            users = ", ".join(f"{name} {size} GB" for name, size in gpu.top_memory_users())
            self.events.emit("memory low", available=round(available, 1), biggest=users)
        return now - self.low_since >= RAM_SUSTAIN_S

    def answered_bytes(self, run_id):
        """How much of its work a run has already written down, which is what it stands to lose."""
        directory = paths.RUNS / run_id
        return sum(path.stat().st_size for path in directory.glob("*.jsonl")) if directory.exists() else 0

    def gives_way(self):
        """Of the runs sharing the box, the one with the least written down yields. Comparing run ids instead would
        pick whichever model sorts last, and a batch started in the same second shares its timestamp entirely."""
        if not self.run_id:
            return True
        db = store.connect()
        peers = [run["id"] for run in units.busy(store.list_runs(db), units.GPU_CLASS)]
        if len(peers) < 2:
            return True
        return min(peers, key=lambda peer: (self.answered_bytes(peer), peer)) == self.run_id

    def run(self):
        while not self.stopped.wait(MEMORY_CHECK_S):
            available = gpu.mem_available_gb()
            if self.check(available, time.monotonic()) and self.gives_way():
                self.events.emit("abort", reason=f"free RAM {available:.1f} GB for {RAM_SUSTAIN_S} s; this run has the "
                                                 "least to lose and gives way")
                self.halt.set("memory")
                swap.unload()
                return

    def stop(self):
        self.stopped.set()


class CardGuard(threading.Thread):
    """Stops the run when the driver can't reach the card at all. A GPU that has fallen off the bus answers nothing, so
    every request after it would be recorded as a failure of the model."""

    def __init__(self, halt, events):
        super().__init__(daemon=True)
        self.halt = halt
        self.events = events
        self.stopped = threading.Event()
        self.fault = None

    def run(self):
        misses = 0
        while not self.stopped.wait(CARD_CHECK_S):
            misses = misses + 1 if gpu.health() is None else 0
            if misses >= 2:
                self.fault = gpu.last_fault() or "nvidia-smi can no longer reach the GPU"
                self.events.emit("abort", reason=f"the GPU stopped answering: {self.fault}")
                self.halt.set("card")
                return

    def stop(self):
        self.stopped.set()


class GpuWatch(threading.Thread):
    """For runs that give way: stops the run once another program has used the GPU for a minute. What counts depends on
    the phase the run is in (see gpu.strict_for): anything sharing the card while a speed number is measured, only work
    that could starve the server while quality runs."""

    def __init__(self, halt, events, phase, host=None):
        super().__init__(daemon=True)
        self.halt = halt
        self.events = events
        self.stopped = threading.Event()
        self.found = []
        self.phase = phase
        self.host = host
        self.pinned, self.beside = self.pin()

    def pin(self):
        """The server answering when the watch starts and what llama-swap holds beside it."""
        try:
            return self.host.instance(), self.host.others()
        except (AttributeError, OSError):
            return None, []

    def swapped_for(self):
        """What a client asked llama-swap for in the model's place, once the model is no longer the one that was
        loaded: the most direct sign that someone wants the card, and the cause of every request in flight failing.
        Empty while the same server answers, or when llama-swap cannot be asked."""
        if self.pinned is None:
            return []
        try:
            if self.host.instance() == self.pinned:
                return []
            rivals = [name for name in self.host.others() if name not in self.beside]
        except OSError:
            return []
        return [{"name": f"{name} (another client asked llama-swap for it)"} for name in rivals] or [
            {"name": "another model a client asked llama-swap for"}]

    def run(self):
        strikes = 0
        while not self.stopped.wait(GPU_CHECK_S):
            taken = self.swapped_for()
            if taken:
                self.found = taken
                self.events.emit("yielding", to=gpu.describe_contention(taken))
                self.halt.set("swapped", taken)
                return
            found = gpu.contention(samples=2, strict=gpu.strict_for(self.phase))
            strikes = strikes + 1 if found else 0
            if strikes >= YIELD_STRIKES:
                self.found = found
                self.events.emit("yielding", to=gpu.describe_contention(found))
                self.halt.set("gpu")
                return

    def stop(self):
        self.stopped.set()


def wait_for_gpu(host, events):
    """Waits up to 30 minutes while other GPU work runs (a game, ComfyUI) so it can't skew speed; returns what was still
    running when it had to go ahead anyway."""
    deadline = time.time() + GPU_WAIT_S
    announced = False
    while True:
        found = host.contention()
        if not found:
            return []
        if time.time() > deadline:
            return [process["name"] for process in found]
        if not announced:
            events.emit("waiting", reason=f"GPU busy: {host.describe_contention(found)}")
            announced = True
        time.sleep(30)


def submit(db, run_id, profile, effort, run_dir, events, which):
    if not lmx.available():
        events.emit("localmaxxing", skipped="lmx is not installed or not logged in")
        return
    missing = lmx.missing_fields(profile)
    if missing:
        events.emit("localmaxxing", skipped=f"set {', '.join(missing)} for {profile.id} in {paths.PROFILES}")
        return
    if which in ("all", "speed"):
        events.emit("localmaxxing", step="speed runs")
        for entry in lmx.speed_runs(profile, run_dir, run_id, events.log):
            store.add_submission(db, run_id, entry["kind"], entry["remote_id"], entry["value"], entry)
    if which in ("all", "evals"):
        events.emit("localmaxxing", step="GSM8K and HellaSwag shards")
        extra = {}
        for dataset, entries in lmx.shard_runs(profile, effort, run_dir, events.log).items():
            for entry in entries:
                store.add_submission(db, run_id, f"shard.{dataset}", str(entry["shard"]), entry["accuracy"], entry)
            if entries:
                extra[f"lmx.{dataset}"] = {"value": statistics.mean(entry["accuracy"] for entry in entries),
                                           "unit": "%", "n": len(entries)}
        store.set_metrics(db, run_id, extra)


def earlier_speed(partial_file):
    """The rows an earlier session of this run measured, or None when there are none worth reading."""
    try:
        return json.loads(partial_file.read_text())
    except (OSError, ValueError):
        return None


def measure_speed(db, run_id, profile, spec, level, run_dir, events, halt, levels, context, host, server=None,
                  yields=True):
    """Measures speed once; a speed.json already in the run (resumed, or carried over with --reuse) is scored instead.
    A session that gave way part through leaves its rows in speed.partial.json, and the next one measures only what is
    missing when it runs on the same server."""
    speed_file = run_dir / "speed.json"
    partial_file = run_dir / "speed.partial.json"
    if speed_file.exists():
        result = json.loads(speed_file.read_text())
    else:
        def keep(found):
            partial_file.write_text(json.dumps(found, indent=1))

        result = asyncio.run(speed.SpeedRun(profile, spec, level, run_id, events.progress, halt, levels, context,
                                            host=host, partial=keep, done=earlier_speed(partial_file), server=server,
                                            yields=yields).run())
        if not halt.is_set():
            speed_file.write_text(json.dumps(result, indent=1))
            partial_file.unlink(missing_ok=True)
    store.set_metrics(db, run_id, metrics.speed_metrics(result))
    return [process["name"] for process in result.get("contention", [])]


def add_energy(run_dir, task, watt_hours):
    """Adds one session's board energy for a task, so a run paused and continued over several nights sums them."""
    if watt_hours is None:
        return
    path = run_dir / "energy.json"
    energy = json.loads(path.read_text()) if path.exists() else {}
    energy[task] = round(energy.get(task, 0.0) + watt_hours, 3)
    path.write_text(json.dumps(energy, indent=1))


def park_for_window(db, run, events, window, host):
    """Ends this session before the window closes and frees the GPU; the run continues when the window next opens."""
    resumes = schedule.next_start(datetime.now(), window["start"]).timestamp()
    host.unload()
    count = schedule.park(db, run["id"], resumes, f"the {window['start']}–{window['end']} window was closing", "paused",
                          False)
    events.emit("paused", until=schedule.describe(resumes))
    if count == 1:
        notify.send("Blackwall paused", f"{run['model']}: stopped before {window['end']}; continues {schedule.describe(resumes)}",
                    run=run["id"], status="paused")


def free_the_phone(host, events):
    """A finished run leaves the model loaded otherwise, and the phone has to sit in the foreground holding a gigabyte
    of weights nothing is reading until the next run relaunches the app. The card is left alone: llama-swap unloads on
    its own, and another run sharing the box may still be using what it holds."""
    if host.kind != "phone":
        return
    try:
        host.unload()
    except Exception as error:
        events.log(f"unloading the phone failed: {error!r}")


def halt_fault(halt, host, card):
    """The message a stopped run fails with, or nothing when stopping was only a reason to try again later. A phone
    that iOS killed for memory is the second kind on the desktop and the first kind here: the model does not fit in
    what the phone will give it, and the same settings ten minutes later are killed the same way."""
    if halt.reason == "memory" and host.kind == "phone":
        return ("stopped because the phone had no room for the model: "
                f"{card.fault if card else 'iOS killed the app'}")
    if halt.reason == "card":
        return f"stopped because the GPU stopped answering: {card.fault if card else ''}"
    if halt.reason == "device":
        return f"stopped because the phone stopped answering: {card.fault if card else ''}"
    return None


def retry_delay(reason):
    """How long a run stays parked: ten minutes for a program that wants the GPU, two for a memory dip, which is over
    long before that and which the start of the next session waits out anyway."""
    return MEMORY_RETRY_S if reason == "memory" else YIELD_RETRY_S


def give_way(db, run, events, found, host, retry_s=YIELD_RETRY_S):
    """Frees the GPU for whatever else wants it and tries again later, from the saved answers."""
    resumes = time.time() + retry_s
    names = ", ".join(process["name"] for process in found) or "another program"
    host.unload()
    count = schedule.park(db, run["id"], resumes, f"gave the GPU to {names}", "yielded", True)
    schedule.install_timer()
    events.emit("yielded", to=names, retry=schedule.describe(resumes))
    if count == 1:
        notify.send("Blackwall gave way", f"{run['model']} paused while {names} uses the GPU; it tries again every five minutes",
                    run=run["id"], status="yielded")


def answers_kept(run_dir):
    """Answers written so far across the quality tasks: what a run has to show for its sessions."""
    count = 0
    for task in suite.QUALITY_TASKS:
        path = run_dir / f"{task}.jsonl"
        if path.exists():
            count += sum(1 for line in path.read_text().splitlines() if line.strip())
    return count


def stalled(db, run_id, run_dir):
    """Counts the sessions in a row that ended with the server failing and no answer gained since the last one did.
    A server that died comes back when it is loaded again; the same questions failing session after session will fail
    the same way at the next retry, and giving way every ten minutes would go on all night."""
    flags = (store.get_run(db, run_id) or {}).get("flags") or {}
    kept, last = answers_kept(run_dir), flags.get("stall") or {}
    count = last.get("count", 0) + 1 if kept == last.get("answers") else 1
    store.update_run(db, run_id, flags={**flags, "stall": {"answers": kept, "count": count}})
    return count


def refresh_board(events):
    """The local page shows a run as it goes: each scored task is on it when the next one starts, not only once the run
    has ended."""
    try:
        board.rebuild()
    except Exception as error:
        events.log(f"leaderboard rebuild failed: {error!r}")


def finished_note(db, run_id, model):
    entry = store.metrics_of(db, run_id).get("index.quality")
    return f"{model}: quality index {entry['value']:.1f}" if entry and entry.get("value") is not None else f"{model}: done"


def loading(host, events):
    """Loads the model. A 5xx from llama-swap means the model did not start, usually because small models a client
    keeps loading held the VRAM; they are unloaded and the load tried once more, and a second refusal is the server
    going missing, which gives way and tries again later instead of failing a run that has hours of answers saved."""
    for attempt in (1, 2):
        try:
            return host.ensure_loaded()
        except urllib.error.HTTPError as error:
            if error.code < 500:
                raise
        except urllib.error.URLError:
            pass
        if attempt == 1:
            events.emit("load refused", retry="after unloading everything else")
            host.unload()
            time.sleep(LOAD_RETRY_PAUSE_S)
    raise engine.ServerGone("the server would not load, twice")


def read_server(host):
    """What the server says it runs with. Right after a load the answer can be missing, when a client had the model
    swapped out again in the moment between; a run that went on without it would run its questions at the wrong width
    and record no build, so the model is loaded again and asked once more before going on with what there is."""
    for attempt in range(SERVER_INFO_TRIES):
        info = host.server_info()
        if info:
            return info
        if attempt + 1 < SERVER_INFO_TRIES:
            time.sleep(SERVER_INFO_PAUSE_S)
            host.ensure_loaded()
    return {}


def speed_server(profile, build, weights):
    """What a speed row was measured on: the build, the weights and the launch command. Rows from an earlier session
    of a run are kept only when all three are the same."""
    return {"build": build, "weights": weights, "launch": fingerprint(profile.cmd) if profile.cmd else None}


def execute(run_id):
    db = store.connect()
    run = store.get_run(db, run_id)
    run_dir = paths.RUNS / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    events = Events(run_dir)
    profile = Profile(**run["profile"])
    spec = suite.SUITES[suite.kind_of(run["suite"])]
    flags = run["flags"] or {}
    tasks = flags.get("tasks") or ["speed", *suite.QUALITY_TASKS]
    level = flags.get("effort_level") or run["effort"]
    window = flags.get("window")
    halt = Halt()
    host = hosts.for_profile(profile)
    guards = ([MemoryGuard(halt, events, run_id), CardGuard(halt, events)] if host.kind == "gpu"
              else [host.guard(halt, events)])
    guards = [each for each in guards if each]
    for each in guards:
        each.start()
    card = next((each for each in guards if isinstance(each, (CardGuard, phone.Guard))), None)
    watch = sampler = None
    events.watched_by(host, run)
    store.update_run(db, run_id, status="running", started=time.time(), error=None)
    events.emit("started", model=profile.id, suite=run["suite"], effort=f"{run['effort']} ({level})")
    contention = []
    try:
        if suite.version_of(run["suite"]) != suite.VERSION:
            raise RuntimeError(f"this run was started under suite v{suite.version_of(run['suite'])} and this Blackwall runs "
                               f"v{suite.VERSION}; start a new run, with --reuse {run_id} to carry over what still applies")
        deadline = schedule.window_deadline(window, datetime.now())
        if deadline and deadline - time.time() < MIN_WINDOW_S:
            park_for_window(db, run, events, window, host)
            return
        phase = "speed" if "speed" in tasks and not (run_dir / "speed.json").exists() else "quality"
        if schedule.gives_way(flags) and host.kind == "gpu":
            found = host.contention(strict=gpu.strict_for(phase))
            if found:
                give_way(db, run, events, found, host)
                return
        elif host.kind == "gpu":
            contention += wait_for_gpu(host, events)
        if host.kind == "gpu" and not wait_for_memory(events, halt):
            give_way(db, run, events, [{"name": f"a box with only {gpu.mem_available_gb():.1f} GB free"}], host)
            return
        seconds = loading(host, events)
        info = read_server(host)
        (run_dir / "server_info.json").write_text(json.dumps(info, indent=1))
        capacity = swap.capacity(info, unified=host.kv_unified())
        profile.context = profile.context or capacity["context"]
        context = swap.positive(profile.context, capacity["context"])
        hardware, build = host.describe(), host.build(info)
        moved = stack.changed(store.last_complete(db, run["model"], run_id), hardware, build)
        if moved:
            flags["stack_change"] = moved
            events.emit("stack", changed="; ".join(moved))
        weights = host.digest(info)
        store.update_run(db, run_id, hardware=hardware, flags=flags, profile=profile.to_dict(), harness=stack.harness(),
                         server={"load_s": seconds, **swap.trimmed_info(info), "build": build, "capacity": capacity,
                                 "weights": weights})
        events.emit("loaded", seconds=seconds, context=context, slots=capacity["slots"], pool=capacity["pool"],
                    build=stack.build_label(build))
        checks = asyncio.run(doctor.run(profile, level, context, capacity, moved))
        (run_dir / "doctor.json").write_text(json.dumps(checks, indent=1))
        server = (store.get_run(db, run_id) or {}).get("server") or {}
        store.update_run(db, run_id, server={**server, "probe": asyncio.run(doctor.fingerprint(profile, level))})
        for check in checks:
            if check["status"] != "ok":
                events.emit("doctor", check=check["check"], status=check["status"], detail=check["detail"])
        if doctor.failures(checks):
            detail = "; ".join(f"{check['check']}: {check['detail']}" for check in doctor.failures(checks))
            raise (engine.ServerGone if engine.server_error(detail) else RuntimeError)("doctor: " + detail)
        if schedule.gives_way(flags) and host.kind == "gpu":
            watch = GpuWatch(halt, events, phase, host)
            watch.start()
        if "speed" in tasks:
            if deadline and not (run_dir / "speed.json").exists() and deadline - time.time() < SPEED_WINDOW_S:
                park_for_window(db, run, events, window, host)
                return
            slots = capacity["slots"] or suite.CONCURRENCY
            levels = [each for each in spec["speed"]["concurrency"] if each <= slots] or [1]
            contention += measure_speed(db, run_id, profile, spec["speed"], level, run_dir, events, halt, levels,
                                        context, host, speed_server(profile, build, weights), schedule.gives_way(flags))
            if watch:
                watch.phase = "quality"
        sampler = host.sampler(interval_ms=1000)
        runner = engine.QualityRunner(profile, run_dir, level, events.progress, halt, capacity["slots"], capacity["pool"],
                                      deadline)
        failed_items = 0
        for task in suite.QUALITY_TASKS:
            if task not in tasks:
                continue
            if halt.is_set() or runner.drained:
                break
            items = datasets.build(task, spec[task], context)
            started = time.time()
            failures = asyncio.run(runner.run(task, items))
            add_energy(run_dir, task, sampler.energy_wh(started, time.time()))
            if failures:
                failed_items += len(failures)
                events.emit(task, failed=len(failures), example=failures[0]["error"][:200])
            if halt.is_set() or runner.drained:
                break
            graded = None
            if task == "lcb":
                events.emit("grading", task="lcb")
                graded = grader.grade(run_dir)
            store.set_metrics(db, run_id, metrics.task_metrics(task, metrics.load(run_dir, task), graded))
            refresh_board(events)
        if halt.is_set():
            fault = halt_fault(halt, host, card)
            if fault:
                raise RuntimeError(fault)
            if halt.reason == "memory":
                give_way(db, run, events, [{"name": f"a box with under {RAM_FLOOR_GB:.0f} GB free"}], host,
                         retry_delay("memory"))
                return
            give_way(db, run, events, halt.found or (watch.found if watch else []), host)
            return
        if runner.drained:
            park_for_window(db, run, events, window, host)
            return
        store.set_metrics(db, run_id, metrics.quality_index(store.metrics_of(db, run_id), run_dir))
        store.set_metrics(db, run_id, metrics.energy_metrics(run_dir))
        store.set_metrics(db, run_id, metrics.time_metrics(run_dir))
        if flags.get("submit"):
            which = flags["submit"] if flags["submit"] in lmx.SUBMIT_CHOICES else "all"
            if watch:
                watch.phase = "submit"
            try:
                submit(db, run_id, profile, level, run_dir, events, which)
            finally:
                if watch:
                    watch.phase = "quality"
        flags = {**((store.get_run(db, run_id) or {}).get("flags") or flags),
                 "contended": sorted(set(contention)), "failed_items": failed_items}
        flags.pop("parked", None)
        store.update_run(db, run_id, status="complete", finished=time.time(), flags=flags)
        events.emit("complete")
        notify.send("Blackwall finished", finished_note(db, run_id, profile.id), run=run_id, status="complete")
    except engine.ServerGone as error:
        events.emit("server gone", reason=str(error)[:200])
        if halt.reason == "memory":
            give_way(db, run, events, [{"name": f"a box with under {RAM_FLOOR_GB:.0f} GB free"}], host,
                     retry_delay("memory"))
            return
        if stalled(db, run_id, run_dir) < STALL_LIMIT:
            give_way(db, run, events, [{"name": "a server that stopped answering"}], host)
            return
        fault = f"the same questions failed {STALL_LIMIT} sessions running, so another try would too: {error}"
        store.update_run(db, run_id, status="failed", finished=time.time(), error=fault[:500])
        events.emit("failed", error=fault[:300])
        host.unload()
        notify.send("Blackwall failed", f"{profile.id}: {fault[:200]}", run=run_id, status="failed")
    except Exception as error:
        store.update_run(db, run_id, status="failed", finished=time.time(), error=str(error)[:500])
        events.emit("failed", error=str(error)[:300])
        events.log(traceback.format_exc())
        notify.send("Blackwall failed", f"{profile.id}: {str(error)[:200]}", run=run_id, status="failed")
    finally:
        for each in guards:
            each.stop()
        free_the_phone(host, events)
        if watch:
            watch.stop()
        if sampler:
            sampler.close()
        refresh_board(events)
        try:
            schedule.tick(db)
        except Exception as error:
            events.log(f"starting the next scheduled run failed: {error!r}")
