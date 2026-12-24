"""Stage the inputs of the 128-method mutation comparison (read-only on sources).

Three systems, same 128 focal methods (28 hard re2 methods of
bench/ablation-re2-hard30.json + the 100 of bench/next100-candidates.json):

  full  -- Full agent.  re2-28: runs/ablation-re2-full/full-iso (thesis CSR 96.3%);
           next100: runs/next100-full/<p>-nocw.
  bench -- Benchmark mode. re2-28: runs/re2-fair28-iso (thesis CSR 89.5%; only 3 rows
           were re-scored there, the other 25 keep their artefacts in
           runs/re2-fair28/work, so both work dirs are merged, iso on top);
           next100: runs/next100-benchmark/<p>-nocw.
  cw    -- CITYWALK's final (self-repaired) tests, GLM-5.3-Flash. They come from a separate
           checkout of its pipeline, which is not in this repository: set
           CITYWALK_DIR to the directory holding <project>_<model>_cream/.
           Only generated/ + manifest.json are staged; they are scored by `eval`.

Every unit gets its own directory runs/mutation-128/<system>/<unit>/ so that
mutation.jsonl and work/mut never touch the source run directories.
Writes units.json (unit -> source dir, build dir) for the run script.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "runs/mutation-128"
CREAM = Path(os.environ.get("CITYWALK_DIR", ""))
PROJECTS = ["hjson-cpp", "json.cpp", "leveldb", "ninja", "tinyxml2", "yaml-cpp", "re2"]
SKIP = shutil.ignore_patterns("*.profraw", "*.profdata", "build", "build-llvm", "mut")


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def key(focal: dict) -> str:
    return f"{focal['file']}::{focal['name']}@{focal['start_line']}"


def stage(dst: Path, src: Path, extra_work: list[Path] = (), rows_from: Path | None = None):
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    rows_from = rows_from or src
    shutil.copy2(rows_from / "manifest.json", dst / "manifest.json")
    shutil.copy2(rows_from / "rows.jsonl", dst / "rows.jsonl")
    shutil.copytree(rows_from / "generated", dst / "generated")
    work = dst / "work"
    for w in [src / "work", *extra_work]:
        shutil.copytree(w, work, ignore=SKIP, dirs_exist_ok=True)


def main() -> int:
    if not os.environ.get("CITYWALK_DIR") or not CREAM.is_dir():
        print("set CITYWALK_DIR to the CITYWALK output directory", file=sys.stderr)
        return 2
    hard28 = load(REPO / "bench/ablation-re2-hard30.json")
    next100 = load(REPO / "bench/next100-candidates.json")
    units = []

    # --- Full and benchmark mode -------------------------------------------
    full28 = REPO / "runs/ablation-re2-full/full-iso"
    stage(OUT / "full/re2-28", full28)
    units.append({"system": "full", "unit": "re2-28", "source": str(full28.relative_to(REPO)),
                  "build": "runs/ablation-re2-full/full-nocw/build-llvm"})
    fair = REPO / "runs/re2-fair28"
    fair_iso = REPO / "runs/re2-fair28-iso"
    stage(OUT / "bench/re2-28", fair, extra_work=[fair_iso / "work"], rows_from=fair_iso)
    units.append({"system": "bench", "unit": "re2-28", "source": "runs/re2-fair28-iso (+ runs/re2-fair28/work)",
                  "build": "runs/re2-fair28/work/build"})
    for system, root in (("full", "runs/next100-full"), ("bench", "runs/next100-benchmark")):
        for p in PROJECTS:
            src = REPO / root / f"{p}-nocw"
            stage(OUT / system / p, src)
            units.append({"system": system, "unit": p, "source": str(src.relative_to(REPO)),
                          "build": f"{root}/{p}-nocw/build-llvm"})

    # --- CITYWALK ----------------------------------------------------------
    full_manifests = {p: load(REPO / f"runs/next100-full/{p}-nocw/manifest.json") for p in PROJECTS}
    focal_by_key = {}
    for p, m in full_manifests.items():
        for e in m["entries"]:
            focal_by_key[key(e["focal"])] = (p, e["focal"], m["project"])
    m28 = load(full28 / "manifest.json")
    for e in m28["entries"]:
        focal_by_key[key(e["focal"])] = ("re2", e["focal"], m28["project"])
    wanted = {p: list(v) for p, v in next100.items()}
    wanted["re2"] = hard28 + [k for k in wanted["re2"] if k not in hard28]

    cw_report = {}
    for p in PROJECTS:
        cream = CREAM / f"{p}_zai-org__GLM-5.3-Flash_cream"
        tests = {t.name: t for t in (cream / "tests").glob("*_test.cpp")}
        dst = OUT / "cw" / p
        if dst.exists():
            shutil.rmtree(dst)
        (dst / "generated").mkdir(parents=True)
        entries, missing = [], []
        project_path = None
        for i, k in enumerate(wanted[p]):
            _, focal, project_path = focal_by_key[k]
            base = Path(focal["file"]).name.replace(".", "_")
            short = focal["name"].split("::")[-1]
            hit = None
            # CITYWALK numbers lines from the declaration's first line, which
            # can sit one or two lines above ours (template<>, return type).
            for line in (focal["start_line"], focal["start_line"] - 1,
                         focal["start_line"] + 1, focal["start_line"] - 2):
                name = f"{base}_{short}_{line}_test.cpp"
                if name in tests:
                    hit = name
                    break
            entry = {"focal": focal, "index": i, "model": "zai-org/GLM-5.3-Flash (CITYWALK)",
                     "fix_phase": 0, "total_tokens": 0, "duration_s": 0.0}
            if hit:
                shutil.copy2(tests[hit], dst / "generated" / hit)
                entry["test_file"] = hit
                entry["error"] = ""
            else:
                entry["test_file"] = None
                entry["error"] = "CITYWALK produced no test for this method"
                missing.append(k)
            entries.append(entry)
        manifest = {"project": project_path,
                    "config": {"source": str(cream), "note": "CITYWALK final tests (after its own repair)"},
                    "entries": entries}
        (dst / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        cw_report[p] = {"methods": len(entries), "missing": missing}
        units.append({"system": "cw", "unit": p, "source": str(cream), "build": f"runs/mutation-128/cw/{p}/work/build"})

    (OUT / "units.json").write_text(json.dumps(units, indent=1), encoding="utf-8")
    print(json.dumps(cw_report, indent=1))
    print(f"{len(units)} units staged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
