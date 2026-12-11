"""Run local Blender probes and save one auditable CSV row per method and case."""

import argparse
import csv
import json
import os
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REVISIONS = {
    "halilogia": ("Blender-Copilot", "e906c0ce4fd4cbaaabfec3da033796931d353c0f"),
    "alexderbin": (
        "sketch3d-blender-camera",
        "e20eba4374e428ee58322d648cb8f7f96fcfebfd",
    ),
    "asedias": ("bl-mcp", "de3c773ec2ab83d2b859f928b75a8e6f351ef128"),
    "tamerkarakan": ("blender-mcp", "22ab69900ec2afff874e46d9e5a4572a47a07758"),
}
SUITES = [
    ("standard", 41),
    ("replication", 97531),
    ("assembly", 20261212),
    ("contact", 41),
    ("contact_repeat", 97531),
]


def check_revisions(root):
    for owner, (repo, revision) in REVISIONS.items():
        path = root / owner

        def git(*args, path=path):
            return subprocess.check_output(
                ["git", "-C", str(path), *args], text=True
            ).strip()

        if (
            not path.is_dir()
            or git("rev-parse", "HEAD") != revision
            or git("status", "--porcelain")
        ):
            raise ValueError(
                f"Expected clean checkout of {owner}/{repo} at {revision} in {path}"
            )


def run_suite(folder, seed, blender, rivals):
    contact = folder.name.startswith("contact")
    generator = "contact.py" if contact else "shots.py"
    judge = "contact_judge.py" if contact else "judge.py"
    args = ["--support"] if contact else ["--search"]
    if folder.name == "assembly":
        args.append("--stress")
    command = [
        sys.executable,
        str(HERE / generator),
        str(folder),
        "--seed",
        str(seed),
        *args,
    ]
    subprocess.run(command, check=True)
    options = [
        "-b",
        "-t",
        "4",
        "--factory-startup",
        "--disable-autoexec",
        "--python-exit-code",
        "1",
        "-P",
    ]
    if rivals:
        # Isolate the upstream code from credentials, user files and the network.
        # This variant expects a standalone Blender tarball and a merged /usr.
        mounts = []
        for name in (
            ("asedias", "tamerkarakan") if contact else ("alexderbin", "halilogia")
        ):
            mounts.extend(["--ro-bind", str(rivals / name), "/rivals/" + name])
        cmd = [
            "bwrap",
            "--unshare-all",
            "--die-with-parent",
            "--ro-bind",
            "/usr",
            "/usr",
            "--ro-bind",
            "/etc/fonts",
            "/etc/fonts",
            "--symlink",
            "usr/lib",
            "/lib",
            "--symlink",
            "usr/lib",
            "/lib64",
            "--symlink",
            "usr/bin",
            "/bin",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--clearenv",
            "--setenv",
            "PATH",
            "/usr/bin",
            "--setenv",
            "HOME",
            "/tmp",
            "--setenv",
            "LANG",
            "C.UTF-8",
            "--ro-bind",
            str(blender.parent),
            "/blender",
            "--ro-bind",
            str(HERE),
            "/benchmarks",
            *mounts,
            "--bind",
            str(folder),
            "/cases",
            "--chdir",
            "/tmp",
            "/blender/" + blender.name,
            *options,
            "/benchmarks/" + judge,
            "--",
            "/cases",
            "--rivals",
            "/rivals",
        ]
    else:
        cmd = [str(blender), *options, str(HERE / judge), "--", str(folder)]
    with (folder / "judge.log").open("w") as log:
        subprocess.run(
            cmd, check=True, stdout=log, stderr=subprocess.STDOUT, timeout=600
        )


def summarize(root):
    rows = []
    for suite, seed in SUITES:
        data = json.loads((root / suite / "scores.json").read_text())
        if data["seed"] != seed:
            raise ValueError(f"Unexpected seed in {suite}")
        for name, results in data["results"].items():
            for method, result in results.items():
                rows.append(
                    {
                        "suite": suite,
                        "seed": seed,
                        "blender": data["blender"],
                        "case": name,
                        "method": method,
                        **{
                            key: result.get(key)
                            for key in (
                                "status",
                                "framed",
                                "fill",
                                "padding",
                                "visible",
                                "degrees",
                                "z",
                                "signed_error",
                            )
                        },
                    }
                )
    with (root / "scores.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for group in (
        "clear",
        "clutter assembly",
        "sealed",
        "flat",
        "ramp",
        "cross",
        "miss",
    ):
        selected = [row for row in rows if row["case"].split("-")[0] in group.split()]
        print(group)
        for method in sorted({r["method"] for r in selected}):
            sample = [r for r in selected if r["method"] == method]
            good = [r for r in sample if r["status"] in ("pass", "declined")]
            stats = ""
            if good and group == "clutter assembly":
                angle = statistics.mean(r["degrees"] for r in good)
                visible = statistics.mean(r["visible"] for r in good)
                stats = f"   mean turn {angle:.2f}°   mean visible {visible:.1%}"
            print(f"  {method:20} {len(good)}/{len(sample)}{stats}")
    print(
        "Independent geometry check", json.loads((root / "geometry.json").read_text())
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "--rivals",
        type=Path,
        help="Opt in to pinned external tools using Linux bubblewrap",
    )
    parser.add_argument(
        "--summarize", action="store_true", help="Rebuild the CSV from saved scores"
    )
    args = parser.parse_args()
    root = args.folder.resolve()
    if not args.summarize:
        binary = shutil.which(os.getenv("BLENDER_BIN", "blender"))
        if not binary:
            parser.error("Set BLENDER_BIN or add Blender to PATH")
        rivals = args.rivals.resolve() if args.rivals else None
        if rivals:
            if not shutil.which("bwrap"):
                parser.error("Comparing third-party scripts requires bubblewrap")
            check_revisions(rivals)
        root.mkdir(parents=True)
        for suite, seed in SUITES:
            run_suite(root / suite, seed, Path(binary).resolve(), rivals)
        with (root / "geometry.json").open("w") as file:
            subprocess.run(
                [sys.executable, str(HERE / "crosscheck.py"), "--count", "4096"],
                check=True,
                stdout=file,
            )
    summarize(root)


if __name__ == "__main__":
    main()
