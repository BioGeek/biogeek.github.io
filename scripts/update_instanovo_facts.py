#!/usr/bin/env python3
"""Keep the moving InstaNovo facts current wherever they are quoted.

Two numbers about InstaNovo change on their own schedule, and a hard-coded copy
goes stale without anyone noticing. Each is therefore a GENERATED PHRASE with one
fixed shape, found and rewritten in place in YAML, Quarto and LaTeX alike (in .tex
files the underscore is escaped):

benchmark  InstaNovo v1.2.2 ranks first of 16 tools by median peptide-level rank
           across 86 datasets in the living denovo_benchmarks (Nov 2026)

    denovo_benchmarks (github.com/bittremieuxlab/denovo_benchmarks) adds tools and
    datasets. Source: the awesome list's denovo.db, rebuilt from upstream every
    Monday by its refresh-benchmarks workflow. The ranking reproduces the "Rank
    across every dataset" chart on
    https://jeroen.vangoey.be/awesome_de_novo_peptide_sequencing/#rank-across-every-dataset
    exactly: peptide-level AP, only tools that ran on every dataset, rank per
    dataset, ordered by median rank with median AP breaking ties. The phrase names
    the benchmarked release, because that is not the model in the 2025 paper.

training   InstaNovo v1.2.0 (the current model) is trained on ~63 million spectra

    The current model is the newest `instanovo-vX.Y.Z` transformer in the PUBLIC
    model registry, instanovo/models.json on instadeepai/InstaNovo main. Its
    training-set size is read from that entry's `training_spectra` field when the
    registry carries one; until it does, from data/instanovo_training_sizes.json,
    kept by hand. Nothing private is read.

Guards (the script writes what it safely can, then exits non-zero, failing CI):
  exit 2  InstaNovo fell below third: a claim that turned from a strength into a
          weakness needs a person, not a cron job, to decide what the CV says.
  exit 3  a newer model was released and its training-set size is unknown: add it
          to data/instanovo_training_sizes.json (or to models.json upstream).

Output: data/instanovo_facts.json (the numbers, the phrases, and the regex that
finds each phrase, which ai-job-search's check_cv_facts.py reuses), plus every
phrase rewritten in the target files.

Usage:
  python scripts/update_instanovo_facts.py                    # fetch, update site
  python scripts/update_instanovo_facts.py --db path/to/denovo.db
  python scripts/update_instanovo_facts.py --facts data/instanovo_facts.json \\
      --files ../ai-job-search/cv/example.tex                 # reuse elsewhere
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import statistics
import sys
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path

DB_URL = ("https://raw.githubusercontent.com/BioGeek/awesome_de_novo_peptide_sequencing/"
          "main/denovo.db")
MODELS_URL = "https://raw.githubusercontent.com/instadeepai/InstaNovo/main/instanovo/models.json"
RANKING_URL = ("https://jeroen.vangoey.be/awesome_de_novo_peptide_sequencing/"
               "#rank-across-every-dataset")
TOOL = "InstaNovo"
DEFAULT_JSON = Path("data/instanovo_facts.json")
SIZES_JSON = Path("data/instanovo_training_sizes.json")
DEFAULT_FILES = [Path("Jeroen_Van_Goey_CV.yaml"), Path("index.qmd")]
ORDINALS = {1: "first", 2: "second", 3: "third"}
UA = {"User-Agent": "biogeek-site instanovo-facts"}

PHRASES = {
    "benchmark": "{tool} v{version} ranks {ordinal} of {n_tools} tools by median peptide-level "
                 "rank across {n_datasets} datasets in the living denovo_benchmarks ({as_of})",
    "training": "{tool} v{version} (the current model) is trained on ~{millions} million spectra",
}
# Each matches any earlier version of its phrase, LaTeX-escaped or not.
PATTERNS = {
    "benchmark": (r"InstaNovo v[0-9][0-9.]* ranks [a-z]+ of \d+ tools by median peptide-level "
                  r"rank across \d+ datasets in the living denovo(?:\\_|_)benchmarks "
                  r"\([A-Z][a-z]{2} \d{4}\)"),
    "training": r"InstaNovo v[0-9][0-9.]* \(the current model\) is trained on ~\d+ million spectra",
}


def fetch(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as resp:
        return resp.read()


# ------------------------------------------------------------------ benchmark

def benchmark(db: Path) -> dict:
    con = sqlite3.connect(db)
    source = dict(con.execute("SELECT key, value FROM benchmark_source"))
    n_datasets = con.execute("SELECT count(*) FROM benchmark_dataset").fetchone()[0]
    rows = con.execute(
        """SELECT r.dataset, t.display_name, t.version, t.n_datasets, r.ap_peptide
           FROM benchmark_result r JOIN benchmark_tool t ON t.tool = r.tool
           WHERE r.is_latest = 1""").fetchall()
    n_tools_total = len({r[1] for r in rows})
    versions = {r[1]: r[2] for r in rows}
    # Only tools that ran on every dataset can be ranked against each other.
    full = [r for r in rows if r[3] == n_datasets and r[4] is not None]

    by_dataset: dict[str, list] = {}
    for r in full:
        by_dataset.setdefault(r[0], []).append(r)
    ranks: dict[str, list[tuple[int, float]]] = {}
    for group in by_dataset.values():
        for i, r in enumerate(sorted(group, key=lambda r: -r[4]), 1):
            ranks.setdefault(r[1], []).append((i, r[4]))
    order = sorted(ranks, key=lambda k: (statistics.median(x[0] for x in ranks[k]),
                                         -statistics.median(x[1] for x in ranks[k])))
    ranking = [{
        "tool": k,
        "version": versions[k],
        "position": i,
        "median_rank": statistics.median(x[0] for x in ranks[k]),
        "median_ap_peptide": round(statistics.median(x[1] for x in ranks[k]), 4),
        "datasets_ranked_first": sum(1 for x in ranks[k] if x[0] == 1),
    } for i, k in enumerate(order, 1)]

    me = next((r for r in ranking if r["tool"] == TOOL), None)
    if me is None:
        raise SystemExit(f"{TOOL} is not among the tools ranked on every dataset")
    as_of = datetime.fromisoformat(source["commit_date"].replace("Z", "+00:00")).strftime("%b %Y")
    out = {
        "version": me["version"], "position": me["position"], "median_rank": me["median_rank"],
        "datasets_ranked_first": me["datasets_ranked_first"], "n_tools_ranked": len(ranking),
        "n_tools_total": n_tools_total, "n_datasets": n_datasets, "level": "peptide",
        "as_of": as_of,
        "upstream": {k: source.get(k) for k in ("repo", "commit", "commit_date", "fetched")},
        "ranking_url": RANKING_URL, "ranking": ranking,
    }
    if me["position"] in ORDINALS:
        out["phrase"] = PHRASES["benchmark"].format(
            tool=TOOL, version=me["version"], ordinal=ORDINALS[me["position"]],
            n_tools=len(ranking), n_datasets=n_datasets, as_of=as_of)
    return out


# ------------------------------------------------------------------- training

def version_tuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def training(models: dict, sizes: dict) -> dict:
    current = {}
    for key, entry in models.get("transformer", {}).items():
        m = re.fullmatch(r"instanovo-v(\d+\.\d+\.\d+)", key)
        if m:
            current[m.group(1)] = entry
    version = max(current, key=version_tuple)
    entry = current[version]
    spectra, source = entry.get("training_spectra"), "instanovo/models.json"
    if spectra is None and version in sizes:
        spectra, source = sizes[version]["spectra"], sizes[version]["source"]
    out = {"version": version, "registry": MODELS_URL, "spectra": spectra, "source": source}
    if spectra:
        out["phrase"] = PHRASES["training"].format(
            tool=TOOL, version=version, millions=round(spectra / 1e6))
    return out


# -------------------------------------------------------------------- rewrite

def rewrite(path: Path, pattern: re.Pattern, phrase: str) -> str:
    """Return 'updated', 'current' or 'absent'."""
    text = path.read_text()
    if not pattern.search(text):
        return "absent"
    new_phrase = phrase.replace("_", r"\_") if path.suffix == ".tex" else phrase
    new = pattern.sub(lambda _: new_phrase, text)
    if new == text:
        return "current"
    path.write_text(new)
    return "updated"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--db", type=Path, help="local denovo.db (default: download from GitHub)")
    src.add_argument("--facts", type=Path, help="reuse an instanovo_facts.json; fetch nothing")
    ap.add_argument("--models", type=Path, help="local models.json (default: InstaNovo main on GitHub)")
    ap.add_argument("--json", type=Path, default=DEFAULT_JSON, help="where to write the facts")
    ap.add_argument("--files", type=Path, nargs="*", help="files to rewrite (default: CV YAML, index.qmd)")
    args = ap.parse_args()

    if args.facts:
        facts = json.loads(args.facts.read_text())
    else:
        with tempfile.TemporaryDirectory() as tmp:
            db = args.db
            if db is None:
                db = Path(tmp) / "denovo.db"
                db.write_bytes(fetch(DB_URL))
            bench = benchmark(db)
        models = json.loads(args.models.read_text() if args.models else fetch(MODELS_URL))
        sizes = json.loads(SIZES_JSON.read_text()) if SIZES_JSON.exists() else {}
        facts = {"tool": TOOL, "benchmark": bench, "training": training(models, sizes),
                 "patterns": PATTERNS}
        args.json.parent.mkdir(parents=True, exist_ok=True)
        new = json.dumps(facts, indent=2, ensure_ascii=False) + "\n"
        if not args.json.exists() or args.json.read_text() != new:
            args.json.write_text(new)

    b, t = facts["benchmark"], facts["training"]
    print(f"benchmark: {TOOL} v{b['version']} position {b['position']} of {b['n_tools_ranked']} ranked "
          f"tools ({b['n_tools_total']} in the benchmark), median rank {b['median_rank']}, best on "
          f"{b['datasets_ranked_first']} of {b['n_datasets']} datasets, as of {b['as_of']}")
    print(f"training:  current model v{t['version']}, "
          + (f"~{round(t['spectra'] / 1e6)} million spectra ({t['source']})" if t.get("spectra")
             else "training-set size UNKNOWN"))

    status = 0
    for key, fact in (("benchmark", b), ("training", t)):
        if "phrase" not in fact:
            status = status or (2 if key == "benchmark" else 3)
            continue
        pattern = re.compile(facts["patterns"][key])
        for f in args.files if args.files is not None else DEFAULT_FILES:
            print(f"  {key:9} {rewrite(f, pattern, fact['phrase']):8} {f}")
    if "phrase" not in b:
        print(f"REFUSED (benchmark): {TOOL} is no longer in the top three. That phrase was not "
              "rewritten; decide by hand what the CV and site should say.", file=sys.stderr)
    if "phrase" not in t:
        print(f"REFUSED (training): model v{t['version']} is the newest in the public registry but its "
              f"training-set size is unknown. Add it to {SIZES_JSON} (or a `training_spectra` field "
              "to models.json upstream); the old phrase was left alone.", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
