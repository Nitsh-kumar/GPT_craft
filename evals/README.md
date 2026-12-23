# Model tests

These tests show whether a local model is good enough for GPTCraft. They use the product's own prompts and
tool definitions: 20 chat tasks, 20 questions about a pasted document and 30 tool tasks. Code checks the
answers; no model judges another. Edits and commands are recorded, never carried out, and files are read from
a temporary folder of invented files.

Pass marks, ranking rules and **what the numbers cannot tell you** are in [policy.py](policy.py).

## Run

Once: `cd backend && uv sync --locked`. Then, from the repository's main folder:

**llama.cpp** (the runtime the app ships). `--start` also measures the load time and stops the server afterwards:

```sh
python evals/run.py --url http://127.0.0.1:8091 --model qwen3.5-9b-q4 --runs 3 --out qwen9b.json \
  --start "llama-server -m /path/to/model.gguf --port 8091 -c 32768 -np 1 --jinja"
```

**oMLX** (Mac). Start its server, then use the model id it lists. Unload other models first, or the memory
figure includes them:

```sh
EVAL_API_KEY=... python evals/run.py --url http://127.0.0.1:<port> --model <id> --runs 3 --out model.json
```

**Compare** all candidates in one command, because ranks only mean something within it:

```sh
python evals/rank.py qwen9b.json model.json --out ranks.json
```

## Good to know

- Results are saved after every task. Run the same command again to continue. `--restart` starts over.
- On a Mac on battery, the run stops below 40% (exit code 3). The result says whether it ran on mains or battery.
- `--model` names the result, so include the quantisation. llama.cpp ignores the name and answers with the model it loaded.
- For a model that thinks too long: `--extra '{"chat_template_kwargs": {"enable_thinking": false}}'`.
- Speed is measured on a new prompt of about 8,000 tokens. "First word" is the first visible text, after any thinking.
- Memory is what the system reports for the server process. On a Mac it can miss part of the graphics memory.
- Each result holds every answer, so a surprising failure can be read. If a check is wrong, fix it, add the answer
  to the task's examples and run again: results from different versions of the tasks cannot be compared.

Tasks are in `tasks/`, each with its checks and with right and wrong answers that test those checks:
`backend/.venv/bin/python -m pytest evals/tests` (Windows: `backend\.venv\Scripts\python`).
