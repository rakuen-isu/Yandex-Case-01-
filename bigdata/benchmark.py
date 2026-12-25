"""Замер wall time и пикового RSS отдельных процессов на Linux."""
import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from analyze import ROOT
from storage.import_snapshot import load_attempts

CONFIG = ROOT / "data/bigdata/scenarios-yandex-100.json"


def measure(command, cwd=None, expected=0):
    start = time.perf_counter()
    with subprocess.Popen(command, cwd=cwd, stdout=subprocess.DEVNULL) as process:
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
        if process.returncode != expected:
            raise RuntimeError(f"{Path(command[0]).name}: код {process.returncode}, ожидался {expected}")
    return {"elapsed_sec": round(time.perf_counter() - start, 6),
            "peak_rss_mib": round(usage.ru_maxrss / 1024, 3)}


def synthetic_card(profile, rank):
    return (f'<div class="WorkerCard"><a href="/profile/{profile}" aria-label="Тест {rank}">'
            f'Тестовый исполнитель {rank}</a><p>Ремонт сантехники</p></div>')


def make_replays(binary, work):
    fixtures = {
        "replay-full": "".join(synthetic_card(str(rank), rank) for rank in range(1, 6)),
        "replay-short": "".join(synthetic_card(profile, rank)
                                for rank, profile in enumerate(("1", "1?ref=test", "6"), 1)),
        "replay-empty": "<p>Ничего не найдено</p>",
    }
    phases = []
    for label, html in fixtures.items():
        cwd = work / label
        cwd.mkdir()
        (cwd / "fixture.html").write_text(html, encoding="utf-8")
        run = measure([binary, "--replay", CONFIG, "fixture.html"], cwd)
        (folder,) = (cwd / "replays/yandex").iterdir()
        rows = json.loads((folder / "result.json").read_text(encoding="utf-8"))
        if rows.keys() != json.loads(CONFIG.read_text(encoding="utf-8")).keys():
            raise ValueError(f"{label}: неполная партия")
        phases.append((f"{label}={folder}", len(rows), run))
    return phases


def make_experiments(binary, work, anchor):
    scenarios = json.loads(CONFIG.read_text(encoding="utf-8"))
    experiment_specs = (
        (7, {0: (), 1: ("1", "1?ref=test", "2"), 2: ("1", "1?ref=test", "2")},
         ("1", "2", "3", "7", "8")),
        (14, {0: (), 1: (), 2: ("2", "7", "9"), 3: ("2", "7", "9")},
         ("2", "7", "9", "10", "11")),
    )
    phases = []
    for offset, profiles_by_remainder, default_profiles in experiment_specs:
        label = f"experiment-d{offset:02}"
        cwd = work / label
        cwd.mkdir()
        groups = {}
        for scenario_index, (query, url) in enumerate(scenarios.items()):
            profiles = profiles_by_remainder.get(scenario_index % 10, default_profiles)
            groups.setdefault(profiles, {})[query] = url
        measurements = []
        for index, (profiles, queries) in enumerate(groups.items()):
            config = cwd / f"group-{index}.json"
            fixture = cwd / f"group-{index}.html"
            config.write_text(json.dumps(queries, ensure_ascii=False), encoding="utf-8")
            html = "".join(synthetic_card(profile, rank) for rank, profile in enumerate(profiles, 1))
            fixture.write_text(html or "<p>Ничего не найдено</p>", encoding="utf-8")
            measurements.append(measure([binary, "--replay", config, fixture], cwd))
        (folder,) = (cwd / "replays/yandex").iterdir()
        subprocess.run([sys.executable, ROOT / "parser/check_snapshot.py", folder, "--scenarios", CONFIG],
                       check=True, stdout=subprocess.DEVNULL)
        metadata = {"actual_date": folder.name, "anchor_date": anchor.isoformat(),
                    "experiment_date": (anchor + timedelta(days=offset)).isoformat(),
                    "offset_days": offset}
        (folder / "experiment.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        phases.append((f"{label}={folder}", len(scenarios), {
            "elapsed_sec": round(sum(row["elapsed_sec"] for row in measurements), 6),
            "peak_rss_mib": max(row["peak_rss_mib"] for row in measurements),
        }, metadata))
    return phases


def reparse_archive_day(binary, folder, work):
    source = work / "original-html"
    source.mkdir()
    results = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    attempts = load_attempts(folder)
    config = work / "scenarios.json"
    config.write_text(json.dumps({query: row["source_url"] for query, row in results.items()}),
                      encoding="utf-8")
    for query, entries in attempts.items():
        name = Path(entries[-1]["raw_file"]).name
        (source / (query + ".html")).symlink_to((folder / "raw" / name).resolve(strict=True))
    run = measure([binary, "--import", config, source, "--captured-on", folder.name], work)
    parsed = work / "snapshots/yandex" / folder.name / "result.json"
    new = json.loads(parsed.read_text(encoding="utf-8"))
    for query, row in results.items():
        for field in ("city", "source_url", "status", "top5", "ads"):
            if new[query][field] != row[field]:
                raise ValueError(f"{query}: при повторном разборе отличается {field}")
    return run


def benchmark(binary, historical, replay_root):
    with tempfile.TemporaryDirectory() as work:
        def command(database):
            return [sys.executable, "-B", ROOT / "bigdata/analyze.py", "--db", Path(work) / database]

        def count(path):
            return len(json.loads((path / "result.json").read_text(encoding="utf-8")))

        real_rows = sum(map(count, historical))
        real_dates = [path.name for path in historical]
        measurements = []

        def record(name, provenance, observations, command_line):
            measurements.append({"name": name, "provenance": provenance, "observations": observations,
                                 **measure(command_line)})

        record("one_date", "snapshot", count(historical[0]),
               command("one.sqlite") + [historical[0]])
        record("whole_archive", "snapshot", real_rows, command("archive.sqlite") + historical)
        if historical[1:-1]:
            measure(command("one.sqlite") + historical[1:-1])
        record("incremental_add", "snapshot", count(historical[-1]),
               command("one.sqlite") + [historical[-1]])
        record("full_rebuild", "snapshot", real_rows,
               command("one.sqlite") + ["--rebuild", *historical])
        first_date = historical[0]
        if (first_date / "raw").is_dir():
            measurements.append({"name": "reparse_one_date", "provenance": "snapshot",
                                 "observations": count(first_date),
                                 **reparse_archive_day(binary, first_date, Path(work))})

        replay_root.mkdir(parents=True, exist_ok=True)
        run_root = Path(tempfile.mkdtemp(prefix="run-", dir=replay_root))
        replays = make_replays(binary, run_root)
        for spec, n, run in replays:
            measurements.append({"name": "parse_" + spec.split("=", 1)[0], "provenance": "replay",
                                 "observations": n, **run})
        first, second, third = [spec for spec, _, _ in replays]
        first_count, second_count, third_count = [n for _, n, _ in replays]
        total = first_count + second_count + third_count
        replay = command("replays.sqlite") + ["--replay"]
        record("one_batch", "replay", first_count, replay + [first])
        measure(replay + [second])
        record("incremental_add", "replay", third_count, replay + [third])
        record("full_rebuild", "replay", total, replay + ["--rebuild", first, second, third])
        experiments = make_experiments(binary, run_root, date.fromisoformat(real_dates[-1]))
        for spec, n, run, _ in experiments:
            measurements.append({"name": "parse_" + spec.split("=", 1)[0], "provenance": "experiment",
                                 "observations": n, **run})
        (initial, n_initial, _, _), (followup, n_followup, _, _) = experiments
        experiment = command("experiment.sqlite") + ["--replay"]
        record("one_batch", "experiment", n_initial, experiment + [initial])
        record("incremental_add", "experiment", n_followup, experiment + [followup])
        record("full_rebuild", "experiment", n_initial + n_followup,
               experiment + ["--rebuild", initial, followup])
    return {"measured_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "system": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}",
            "snapshot_dates": real_dates,
            "experiment_batches": [dict(batch_id=spec.split("=", 1)[0], observations=n, **metadata)
                                   for spec, n, _, metadata in experiments],
            "measurements": measurements}, [phase[0] for phase in (*replays, *experiments)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parser", type=Path, required=True)
    parser.add_argument("--replays-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("historical", nargs="+", type=Path)
    args = parser.parse_args()
    if len(args.historical) < 2:
        parser.error("Нужны как минимум два исторических среза")
    report, replays = benchmark(args.parser.resolve(), args.historical, args.replays_dir.resolve())
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Тестовые партии для --replay")
    print(*replays, sep="\n")


if __name__ == "__main__":
    main()
