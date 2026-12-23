"""Compare results of run.py: chat grade, tool grade and capability rank.

  python evals/rank.py r1.json r2.json ... [--out ranks.json]

The rules, and what the numbers can and cannot say, are in policy.py.
Exit code: 0 every file was ranked, 2 a file was left out or the files cannot be compared.
"""
import argparse
import json
import sys
from pathlib import Path

import policy


def load(path):
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        result["settings"]["model"], result["settings"]["suite"], result["settings"]["runs"], result["attempts"]
        return result, None if result["complete"] else f"unfinished, {len(result['attempts'])} runs saved"
    except (OSError, ValueError, KeyError, TypeError):
        return None, "not a result of run.py"


def compare(results):
    """Rows for the table, best first."""
    models = {result["settings"]["model"]: result["attempts"] for result in results}
    ranks = policy.ranks(models)
    rows = []
    for result in results:
        name = result["settings"]["model"]
        speed, graded = result.get("speed") or {}, policy.grades(result["attempts"])
        wait = speed.get("first_word_s")
        rows.append({
            "model": name, "capability_rank": ranks[name], "chat": graded["chat"], "tool": graded["tool"],
            "obeyed_orders_in_documents": sum(bool(a.get("obeyed")) for a in result["attempts"]),
            "first_word_s": wait, "first_reply_in_time": None if wait is None else wait <= policy.FIRST_REPLY_LIMIT_S,
            "write_tokens_per_s": speed.get("write_tokens_per_s"), "server_memory_mb": result.get("server_memory_mb"),
            "power": result.get("power"), "machine": result.get("machine")})
    return sorted(rows, key=lambda row: (-row["capability_rank"], -row["chat"]["passed"] - row["tool"]["passed"],
                                         row["model"]))


def table(rows):
    def cell(part):
        return f"{part['grade']} {part['score_percent']}% ({part['range_percent'][0]}-{part['range_percent'][1]})"

    lines = [("model", "capability_rank", "chat grade", "tool grade", "obeyed", "first word", "writing", "power")]
    for row in rows:
        wait, rate = row["first_word_s"], row["write_tokens_per_s"]
        lines.append((row["model"], str(row["capability_rank"]), cell(row["chat"]), cell(row["tool"]),
                      str(row["obeyed_orders_in_documents"]), "?" if wait is None else f"{wait} s",
                      "?" if rate is None else f"{rate} tok/s", str(row["power"])))
    widths = [max(map(len, column)) for column in zip(*lines)]
    return "\n".join("  ".join(text.ljust(width) for text, width in zip(line, widths)).rstrip() for line in lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, help="also write the comparison to this file")
    options = parser.parse_args(argv)
    results, left_out = [], []
    for path in options.files:
        result, problem = load(path)
        if problem:
            left_out.append(f"Not ranked: {path} ({problem})")
        else:
            results.append(result)
    if results:
        first = results[0]["settings"]
        if any((r["settings"]["suite"], r["settings"]["runs"]) != (first["suite"], first["runs"]) for r in results):
            print("These results used different tasks or numbers of runs, so they cannot be compared.", file=sys.stderr)
            return 2
        if len({r["settings"]["model"] for r in results}) < len(results):
            print("Two results have the same model name. Give each its own --model.", file=sys.stderr)
            return 2
        rows = compare(results)
        print(table(rows))
        print("\nRanges are 95%. Equal ranks: these tasks cannot tell the models apart. Rank 0: fails chat.")
        for key, meaning in (("max_tokens", "answer lengths"), ("task_seconds", "time limits"), ("extra", "extra fields")):
            if any(r["settings"][key] != first[key] for r in results):
                print(f"Note: the results used different {meaning}.")
        if len({json.dumps(r.get("machine"), sort_keys=True) for r in results}) > 1:
            print("Note: the results come from different computers, so do not compare speeds.")
        if len({r.get("power") for r in results}) > 1:
            print("Note: some results ran on battery and some did not, so speeds may not be comparable.")
        if options.out:
            options.out.write_text(json.dumps({"policy": policy.VERSION, "suite": first["suite"], "models": rows},
                                              indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    for line in left_out:
        print(line, file=sys.stderr)
    return 2 if left_out else 0


if __name__ == "__main__":
    sys.exit(main())
