"""Offline report latency on small tracked files, with a warm filesystem cache."""

import json
from pathlib import Path
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

from penhin_code.agent.report import CodingReport
from penhin_code.tools.workspace import Workspace, using_workspace


def measure(count):
    with TemporaryDirectory(prefix="penhin-report-") as directory:
        root = Path(directory)
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        for index in range(count):
            group = root / f"group-{index // 100:03}"
            if index % 100 == 0:
                group.mkdir()
            (group / f"file-{index % 100:02}.txt").write_bytes(b"x" * 1024)
        subprocess.run(["git", "add", "-f", "."], cwd=root, check=True)
        workspace = Workspace(root)
        try:
            with using_workspace(workspace):
                report = CodingReport(root, "benchmark")
                report.start()
                assert len(report.state["baseline"]) == count
                report.finish("waiting")
                samples = []
                for _ in range(5):
                    start = perf_counter()
                    summary = report.finish("waiting")
                    samples.append(round(1000 * (perf_counter() - start), 1))
                    assert not summary["changes"]
                return {"files": count, "milliseconds": samples, "median": median(samples)}
        finally:
            workspace.close()


if __name__ == "__main__":
    for size in (1000, 10000):
        print(json.dumps(measure(size)), flush=True)
