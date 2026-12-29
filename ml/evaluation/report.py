"""Rebuild matched comparisons without network access."""
import csv
import json
import sys
from pathlib import Path
from statistics import mean
from ml.evaluation.routes import cases, PLANS, needs_llm

STRATEGIES = ("rule", "llm", "hybrid", "fixed", "single")


def decision(row, strategy):
    if strategy in ("single", "fixed"):
        return ("single" if strategy == "single" else "standard"), 0, 0, False
    consult = needs_llm(strategy, row["reason"])
    ms = 0 if strategy == "llm" else row["rule_ms"]
    if consult:
        call = row["llm"]
        return call["plan"], ms + call["ms"], call["usd"], True
    return row["rule"], ms, 0, False


def avg(values):
    known = [v for v in values if v is not None]
    return round(mean(known), 8) if known else None


def summarize(rows, labels, strategy):
    selections = [decision(row, strategy) for row in rows]
    return dict(n=len(rows), calls=sum(d[3] for d in selections),
                valid=sum(d[0] in PLANS for d in selections),
                matched=sum(d[0] == labels[r["id"]] for d, r in zip(selections, rows)),
                mean_ms=avg(d[1] for d in selections), mean_known_usd=avg(d[2] for d in selections),
                unknown_costs=sum(d[2] is None for d in selections))


def checks(key, output):
    """Two mechanical checks. These are proxies, not a factual or creativity grade."""
    if not output:
        return False, False
    ideas = output["recommended_ideas"]
    count = len(ideas) == (1 if key in ("27", "30") else 2)
    if key in ("25", "28"):
        detail = len({i["title"].strip().casefold() for i in ideas}) == len(ideas)
    elif key in ("26", "29"):
        detail = all(i["key_risks"] for i in ideas)
    else:
        text = json.dumps(output, ensure_ascii=False).replace(" ", "").replace(",", "").replace("\u202f", "")
        detail = ("3000" if key == "27" else "2000") in text and all(i["feasibility_notes"] for i in ideas)
    return count, detail


def build(out):
    dataset = [c for c in cases() if c["split"] != "test"]
    labels = {c["id"]: c["target"] for c in dataset}
    attempts = list(map(json.loads, (out / "routes.jsonl").read_text().splitlines()))
    first, latest = {}, {}
    for r in attempts:
        first.setdefault(r["id"], r)
        latest[r["id"]] = r
    if latest.keys() != labels.keys():
        raise ValueError("Incomplete or unexpected routing cases")
    result = {"attempts": len(attempts), "call_failures": sum(not r["llm"]["plan"] for r in attempts)}
    validation = [latest[c["id"]] for c in dataset if c["split"] == "validation"]
    for name, rows in (("first", list(first.values())), ("latest", list(latest.values())),
                       ("validation", validation)):
        result[name] = {s: summarize(rows, labels, s) for s in STRATEGIES[:-1]}
    answers = list(map(json.loads, (out / "answers.jsonl").read_text(encoding="utf8").splitlines()))
    result["answer_attempts"] = len(answers)
    result["execution_pairs"] = len({(a["id"], a["plan"]) for a in answers})
    result["answer_failures"] = sum(bool(a["error"]) for a in answers)
    matched = []
    # A dict keeps the last value, so reversing the log selects first attempts.
    for stage, records in (("initial", reversed(answers)), ("latest", answers)):
        by_plan = {(a["id"], a["plan"]): a for a in records}
        result[stage + "_answers"] = {}
        for s in STRATEGIES:
            sample = []
            for key in ("25", "26", "27", "28", "29", "30"):
                plan, ms, usd, _ = decision(latest[key], s)
                if not plan:
                    raise ValueError("Complete routing before comparing answer quality")
                run = by_plan[key, plan]
                count, detail = checks(key, run["answer"])
                sample.append(dict(stage=stage, id=key, strategy=s, plan=plan, error=run["error"],
                                   count=int(count), detail=int(detail), ms=round(ms + run["ms"], 4),
                                   usd=round(usd + run["usd"], 9) if None not in (usd, run["usd"]) else None))
            matched.extend(sample)
            result[stage + "_answers"][s] = dict(
                successes=sum(not r["error"] for r in sample), checks=sum(r["count"] + r["detail"] for r in sample),
                completed_mean_ms=avg(r["ms"] for r in sample if not r["error"]),
                completed_mean_known_usd=avg(r["usd"] for r in sample if not r["error"]),
                unknown_costs=sum(r["usd"] is None for r in sample))
    with (out / "selections.csv").open("w", newline="", encoding="utf8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["id", "split", "target", "gate", "rule", "llm", "hybrid"])
        for case in dataset:
            r = latest[case["id"]]
            writer.writerow([case["id"], case["split"], case["target"], r["reason"],
                             *(decision(r, s)[0] for s in STRATEGIES[:3])])
    with (out / "matched.csv").open("w", newline="", encoding="utf8") as file:
        writer = csv.DictWriter(file, fieldnames=list(matched[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(matched)
    (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    return result


if __name__ == "__main__":
    build(Path(sys.argv[1]))
