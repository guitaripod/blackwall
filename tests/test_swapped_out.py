import asyncio

from blackwall import speed, swap, worker

SERVER = {"build": {"engine": "llama.cpp", "build": "b1"}, "weights": "abc", "launch": "f00"}
SPEC = {"reps": 2, "max_tokens": 8, "concurrency": [1, 2], "rounds": 1, "depths": [], "depth_reps": 1,
        "depth_max_tokens": 8}
PROMPTS = {"reasoning-v1": "think", "code-v1": "code"}


class Sampler:
    def window(self, start, end):
        return {"power_w": 100.0}

    def timeline(self):
        return [{"t": 1}]

    def close(self):
        pass


class Host:
    """llama-swap as the run sees it: the server answering for the model, and what else is loaded beside it."""

    def __init__(self, instances, others=(("unrager",),)):
        self.instances = list(instances)
        self.loaded = list(others)
        self.loads = 0

    def instance(self):
        return self.instances[0] if len(self.instances) == 1 else self.instances.pop(0)

    def others(self):
        return list(self.loaded[0] if len(self.loaded) == 1 else self.loaded.pop(0))

    def ensure_loaded(self):
        self.loads += 1

    def sampler(self):
        return Sampler()

    def contention(self, samples=1):
        return []

    def cooldown(self):
        return {}


def speed_run(host, halt, yields=True, done=None, kept=None):
    run = speed.SpeedRun.__new__(speed.SpeedRun)
    run.profile, run.host, run.spec, run.levels, run.context = None, host, SPEC, [1, 2], None
    run.effort, run.run_id, run.report, run.abort = "none", "r", lambda *args: None, halt
    run.partial = (kept.append if kept is not None else None)
    run.done, run.server_key, run.yields = done or {}, SERVER, yields
    run.pinned, run.beside, run.session, run.counter, run.contention = None, [], 1, 0, []
    run.counters = lambda: None
    return run


def row(**fields):
    return {"start": 0.0, "end": 1.0, "ttft_s": 0.1, "decode_tps": 150.0, "completion_tokens": 8, **fields}


def test_a_row_measured_across_a_reload_is_dropped_and_the_run_gives_way_to_what_was_asked_for():
    host = Host([["http://localhost:10023", 7]], others=[["unrager"]])
    halt = worker.Halt()
    run = speed_run(host, halt)
    run.pin()
    host.instances = [["http://localhost:10023", 9]]
    host.loaded = [["pennyroyal", "unrager"]]

    async def take():
        return row()

    assert asyncio.run(run.measured(take)) is None
    assert halt.reason == "swapped"
    assert halt.found == [{"name": "pennyroyal (another client asked llama-swap for it)"}]


def test_a_model_that_stayed_put_keeps_its_row():
    host = Host([["http://localhost:10023", 7]])
    halt = worker.Halt()
    run = speed_run(host, halt)
    run.pin()

    async def take():
        return row(decode_tps=151.0)

    assert asyncio.run(run.measured(take))["decode_tps"] == 151.0
    assert not halt.is_set()


def test_a_run_holding_the_card_loads_the_model_again_and_measures_the_row_anew():
    host = Host([["p", 7]])
    halt = worker.Halt()
    run = speed_run(host, halt, yields=False)
    run.pin()
    host.instances = [["p", 9], ["p", 9]]
    taken = []

    async def take():
        taken.append(1)
        return row(ttft_s=46.2 if len(taken) == 1 else 0.1)

    found = asyncio.run(run.measured(take))
    assert found["ttft_s"] == 0.1 and len(taken) == 2 and host.loads == 1 and not halt.is_set()


def test_llama_swap_not_answering_for_a_moment_is_not_a_swap():
    class Silent(Host):
        def instance(self):
            raise OSError("connection refused")

    run = speed_run(Silent([None]), worker.Halt())
    run.pinned = ["p", 7]
    assert not run.moved()


def test_rows_from_an_earlier_session_on_the_same_server_are_kept_and_failed_ones_measured_again():
    done = {"server": SERVER, "single": [row(prompt="reasoning-v1", rep=0), {"error": "reset", "prompt": "code-v1", "rep": 0}],
            "concurrency": [{"concurrency": 1, "round": 0, "streams": [row()]}], "depth": [], "sustain": [],
            "cooldowns": [], "telemetry": [{"t": 0}], "contention": [{"name": "steam"}]}
    run = speed_run(Host([["p", 7]]), worker.Halt(), done=done)
    run.spec = {**SPEC, "sustain": {"reps": 3}}
    results = {"single": [], "concurrency": [], "depth": [], "sustain": [], "cooldowns": []}
    assert run.carried(results) == 2
    assert [entry["rep"] for entry in results["single"]] == [0] and results["single"][0]["prompt"] == "reasoning-v1"
    assert run.earlier_telemetry == [{"t": 0}] and run.contention == [{"name": "steam"}]


def test_rows_measured_on_another_build_or_before_rows_were_tagged_with_one_are_measured_again():
    results = {"single": [], "concurrency": [], "depth": [], "sustain": [], "cooldowns": []}
    for done in ({"single": [row(prompt="code-v1", rep=0)]},
                 {"server": {**SERVER, "build": {"engine": "llama.cpp", "build": "b2"}}, "single": [row(prompt="code-v1", rep=0)]}):
        run = speed_run(Host([["p", 7]]), worker.Halt(), done=done)
        assert run.carried(results) == 0 and results["single"] == []


def test_a_speed_phase_interrupted_by_a_swap_finishes_in_the_next_session_without_the_spoiled_row(monkeypatch):
    monkeypatch.setattr(speed.suite, "canonical_prompts", lambda: PROMPTS)
    monkeypatch.setattr(speed, "Filler", lambda: None)
    monkeypatch.setattr(speed.swap, "accept_length", lambda before, after: None)
    kept = []
    host = Host([["p", 7]])
    halt = worker.Halt()
    first = speed_run(host, halt, kept=kept)
    measured = []

    async def stream_once(content, max_tokens):
        measured.append(content)
        if len(measured) == 4:
            host.instances = [["p", 9]]
            host.loaded = [["pennyroyal", "unrager"]]
        return row(ttft_s=46.0 if len(measured) == 4 else 0.1)

    first.stream_once = stream_once
    asyncio.run(first.run())
    assert halt.reason == "swapped"
    partial = kept[-1]
    assert [(entry["prompt"], entry["rep"]) for entry in partial["single"]] == [("reasoning-v1", 0)]
    assert all(entry["ttft_s"] < 1 for entry in partial["single"]) and partial["server"] == SERVER

    measured.clear()
    second_host = Host([["p", 11]], others=[["pennyroyal", "unrager"]])
    second = speed_run(second_host, worker.Halt(), done=partial)

    async def steady(content, max_tokens):
        measured.append(content)
        return row()

    second.stream_once = steady
    result = asyncio.run(second.run())
    assert [(entry["prompt"], entry["rep"]) for entry in result["single"]] == [
        ("reasoning-v1", 0), ("reasoning-v1", 1), ("code-v1", 0), ("code-v1", 1)]
    assert [(entry["concurrency"], entry["round"]) for entry in result["concurrency"]] == [(1, 0), (2, 0)]
    assert all(entry["ttft_s"] < 1 for entry in result["single"])
    assert result["telemetry"] == [{"t": 1}, {"t": 1}]


def test_the_watch_names_the_model_a_client_swapped_in_and_ignores_one_that_stayed():
    host = Host([["p", 7]], others=[["unrager"]])
    watch = worker.GpuWatch(worker.Halt(), None, "quality", host)
    assert watch.swapped_for() == []
    host.instances = [None]
    host.loaded = [["pennyroyal", "unrager"]]
    assert watch.swapped_for() == [{"name": "pennyroyal (another client asked llama-swap for it)"}]


def test_a_watch_without_llama_swap_to_ask_never_calls_a_swap():
    class Phone:
        def instance(self):
            return "phone"

        def others(self):
            return []

    watch = worker.GpuWatch(worker.Halt(), None, "quality", Phone())
    assert watch.swapped_for() == []


def test_an_instance_is_the_proxy_and_the_pid_behind_it_and_only_while_ready(monkeypatch):
    monkeypatch.setattr(swap, "listener", lambda port: {10023: 4242}.get(port))
    monkeypatch.setattr(swap, "running", lambda: [{"model": "qwen4", "state": "ready", "proxy": "http://localhost:10023"},
                                                  {"model": "unrager", "state": "ready", "proxy": "http://localhost:10029"}])
    assert swap.instance("qwen4") == ["http://localhost:10023", 4242]
    assert swap.others("qwen4") == ["unrager"]
    monkeypatch.setattr(swap, "running", lambda: [{"model": "qwen4", "state": "starting", "proxy": "http://localhost:10023"}])
    assert swap.instance("qwen4") is None
    monkeypatch.setattr(swap, "running", lambda: [])
    assert swap.instance("qwen4") is None


def test_a_missing_server_answer_after_a_load_is_asked_for_again(monkeypatch):
    monkeypatch.setattr(worker, "SERVER_INFO_PAUSE_S", 0)

    class Settling:
        def __init__(self):
            self.answers, self.loads = [{}, {"endpoint": "/props", "info": {"total_slots": 8}}], 0

        def server_info(self):
            return self.answers.pop(0)

        def ensure_loaded(self):
            self.loads += 1

    host = Settling()
    assert worker.read_server(host)["info"]["total_slots"] == 8 and host.loads == 1
