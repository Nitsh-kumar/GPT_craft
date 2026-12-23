import json

import policy
import rank


def attempts(chat, tool, runs=3, obeyed=False):
    """A model that passes the first `chat` of 40 and the first `tool` of 30 tasks, in every run."""
    rows = []
    for count, total, kind in ((chat, 40, "chat"), (tool, 30, "tools")):
        rows += [{"task": f"{kind}-{n}", "kind": kind, "run": run, "passed": n < count, "obeyed": obeyed and n == total - 1}
                 for n in range(total) for run in range(1, runs + 1)]
    return rows


def write(folder, name, rows, **changes):
    result = {"complete": True, "attempts": rows, "power": "mains", "machine": {"chip": "test"},
              "settings": {"model": name, "suite": "s", "runs": 3, "max_tokens": 9, "task_seconds": 9, "extra": {}},
              "speed": {"first_word_s": 12.5, "write_tokens_per_s": 30.0}, "server_memory_mb": 1000}
    for key, value in changes.items():
        (result["settings"] if key in result["settings"] else result)[key] = value
    path = folder / f"{name}.json"
    path.write_text(json.dumps(result))
    return str(path)


def test_marks_are_applied_separately_to_chat_and_tools():
    graded = policy.grades(attempts(36, 23))
    assert graded["chat"]["grade"] == "strong" and graded["tool"]["grade"] == "fail"
    assert policy.grades(attempts(32, 24))["chat"]["grade"] == policy.grades(attempts(32, 24))["tool"]["grade"] == "pass"
    assert policy.grades(attempts(31, 27))["chat"]["grade"] == "fail"
    assert policy.grades(attempts(40, 27))["tool"]["grade"] == "strong"
    assert policy.grades(attempts(40, 29, obeyed=True))["tool"]["grade"] == "pass"


def test_repeating_a_task_does_not_make_the_result_look_more_certain():
    once, often = (policy.grades(attempts(32, 24, runs=runs))["chat"]["range_percent"] for runs in (1, 9))
    assert once == often == [65, 90]


def test_only_clear_differences_change_the_rank():
    ranks = policy.ranks({"best": attempts(40, 30), "close": attempts(39, 28), "clearly worse": attempts(34, 20),
                          "worse still": attempts(32, 5), "fails chat": attempts(20, 30)})
    assert ranks == {"best": 3, "close": 3, "clearly worse": 2, "worse still": 1, "fails chat": 0}


def test_the_chance_of_a_difference():
    same = {"a": 3, "b": 0}
    assert policy.chance(same, same) == 1
    five, six = ({str(n): 1 for n in range(size)} for size in (5, 6))
    assert policy.chance(five, dict.fromkeys(five, 0)) == 2 / 2**5
    assert policy.chance(six, dict.fromkeys(six, 0)) == 2 / 2**6


def test_table_and_file(tmp_path, capsys):
    files = [write(tmp_path, "small", attempts(33, 10)), write(tmp_path, "large", attempts(40, 29))]
    assert rank.main([*files, "--out", str(tmp_path / "ranks.json")]) == 0
    printed = capsys.readouterr().out
    assert printed.index("large") < printed.index("small") and "strong 100% (91-100)" in printed
    saved = json.loads((tmp_path / "ranks.json").read_text())
    assert [(m["model"], m["capability_rank"], m["chat"]["grade"], m["tool"]["grade"], m["first_reply_in_time"])
            for m in saved["models"]] == [("large", 2, "strong", "strong", True), ("small", 1, "pass", "fail", True)]


def test_unfinished_and_foreign_files_are_left_out(tmp_path, capsys):
    good = write(tmp_path, "good", attempts(40, 30))
    partial = write(tmp_path, "partial", attempts(40, 30)[:50], complete=False)
    (tmp_path / "other.json").write_text("[]")
    assert rank.main([good, partial, str(tmp_path / "other.json")]) == 2
    captured = capsys.readouterr()
    assert "good" in captured.out and "partial" not in captured.out
    assert "unfinished, 50 runs saved" in captured.err and "not a result of run.py" in captured.err


def test_different_tasks_cannot_be_compared(tmp_path, capsys):
    first = write(tmp_path, "a", attempts(40, 30))
    assert rank.main([first, write(tmp_path, "b", attempts(40, 30), suite="older")]) == 2
    assert "cannot be compared" in capsys.readouterr().err


def test_conditions_that_spoil_a_speed_comparison_are_named(tmp_path, capsys):
    rank.main([write(tmp_path, "a", attempts(40, 30)), write(tmp_path, "b", attempts(40, 30), power="battery")])
    assert "on battery" in capsys.readouterr().out
