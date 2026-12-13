# ceval: AI-assisted evaluator for C assignments

Runs on a Windows PC with **CPU only** (tested design: 32 GB RAM), **Docker Desktop**,
and a local **Qwen3-30B-A3B** model served by **Ollama**.

For each student it:

1. **Compiles** the code and **runs your tests** inside an isolated Docker container
   (no network, 1 GB RAM, 1 CPU, read-only files, time and output limits).
2. **Checks memory safety** with AddressSanitizer/UBSan on every test, Valgrind on
   one test, and cppcheck.
3. **Reviews the logic with the LLM** as an agent: the model reads the code and
   results, proposes extra edge-case inputs, the sandbox runs them against the
   student program *and* your reference solution, and the model then gives a
   verdict, scores and feedback based on that evidence.
4. **Reports AI-generation signals**: style heuristics, similarity to solutions
   the model writes itself (relative to the class median), and the model's own
   judgement, plus questions for a short oral check.
5. **Flags possible copying** between students (comments removed, identifiers
   normalised).
6. Writes `results.csv`, `summary.md` and a report per student.

Only the standard library is needed (Python 3.10+). No `pip install`.

```
c_eval_agent/
├── evaluate.py            main program (run this)
├── config.json            LLM, agent and sandbox settings
├── setup-ollama-model.ps1 imports your GGUF file into Ollama (once)
├── docker/
│   ├── Dockerfile         sandbox image (gcc 14, valgrind, cppcheck)
│   └── sandbox_runner.py  runs INSIDE the container
├── ceval/                 llm.py, reviewer.py, sandbox.py, ai_detect.py, report.py
└── assignments/lab1/      example assignment with 6 sample submissions
```

---

## 1. One-time setup

### 1.1 Limit Docker's memory (important with 32 GB)
The model needs about 19 GB. Docker Desktop's VM takes 50% of RAM by default.
Create `C:\Users\<you>\.wslconfig`:
```
[wsl2]
memory=6GB
processors=4
```
Then in PowerShell run `wsl --shutdown` and restart Docker Desktop.

### 1.2 Configure Ollama for one request at a time
Parallel request slots each reserve context memory, which you can't spare on 32 GB.
In PowerShell:
```powershell
setx OLLAMA_NUM_PARALLEL 1
setx OLLAMA_MAX_LOADED_MODELS 1
```
Then quit Ollama from the system tray and start it again.

### 1.3 Import your model into Ollama
This uses your downloaded GGUF file and copies the official Qwen3 chat template
(from the small `qwen3:0.6b` model), so thinking mode can be turned on and off:
```powershell
powershell -ExecutionPolicy Bypass -File .\setup-ollama-model.ps1 -Gguf "C:\models\Qwen3-30B-A3B-Q4_K_M.gguf"
```
Ollama copies the file into its own store, so you need about 19 GB of free disk.
Afterwards you can delete the original .gguf.

Check the output of `ollama show qwen3-30b-a3b-local`: **Capabilities** should
include `thinking`, and the context length should be 12288.

*Alternative:* `ollama pull` the same model from https://ollama.com/library/qwen3
(look for the 30b-a3b tag), then put that tag in `config.json` → `llm.model`.
That's a ~19 GB download, but it needs no import step.

### 1.4 Install Python
Install Python 3.12 from https://www.python.org (tick "Add python.exe to PATH").

### 1.5 Build the sandbox image
In PowerShell, inside the `c_eval_agent` folder:
```powershell
docker build -t ceval-sandbox .\docker
```

---

## 2. Every grading session

Make sure Ollama (tray icon) and Docker Desktop are running. Optionally test the
model first; the first answer takes a minute while 19 GB loads into RAM:
```powershell
ollama run qwen3-30b-a3b-local "Say hello /no_think"
```

**Run the evaluator:**
```powershell
# quick check without the LLM (seconds)
python evaluate.py assignments\lab1 --no-llm

# full evaluation
python evaluate.py assignments\lab1 --force

# only some students
python evaluate.py assignments\lab1 --students s002,s003 --force
```
Runs are **resumable**: students that already have a report are skipped unless you
pass `--force`. You can stop with Ctrl+C and continue later.

Results are written to `assignments\lab1\results\`:

| File | Content |
|---|---|
| `summary.md` | class table, possible copying pairs |
| `results.csv` | one row per student (opens in Excel) |
| `<id>.md` | readable report: tests, memory issues, logic review, feedback, AI signals, oral questions |
| `<id>.json` | everything, including raw outputs and probe runs |

---

## 3. Setting up a new assignment

```
assignments/lab2/
├── spec.json
├── reference/            your model solution (*.c) - strongly recommended
├── tests/                large input / expected files
└── submissions/
    ├── s123/             one folder per student (.c and .h files)
    └── s124.c            or a single loose .c file
```

`spec.json`:
```json
{
  "assignment": "Lab 2 - ...",
  "course_level": "first-year introductory C programming course",
  "description": "Full task text exactly as given to students (the LLM reads this).",
  "rubric": "What matters when judging logic and quality.",
  "compiler": { "flags": ["-std=c11","-Wall","-Wextra","-O0","-g"], "link": ["-lm"] },
  "timeout_sec": 2,
  "memory_mb": 256,
  "weights": { "tests": 0.7, "logic": 0.2, "quality": 0.1 },
  "tests": [
    { "name": "basic", "input": "3\n1 2 3\n", "expected": "6", "points": 2 },
    { "name": "float", "input": "2\n", "expected": "1.4142", "compare": "float", "tolerance": 1e-3 },
    { "name": "big",   "input_file": "big.in", "points": 2, "hidden": true },
    { "name": "args",  "args": ["-v"], "input": "", "expected": "ok", "expected_exit_code": 0 }
  ]
}
```

* **Leave out `expected`** and it is produced by running your reference solution.
* `compare`: `trim` (default: ignores trailing spaces/newlines), `exact`, `tokens`
  (any whitespace), `icase`, `contains`, `float` (with `tolerance`), `regex`.
* `hidden: true`: the LLM sees only pass/fail for that test, not its data.
* `"valgrind": true` on a test runs Valgrind with that input (default: the first test).
* `weights` combine test %, logic score and quality score into a **suggested**
  total out of 100. It's a suggestion for you to review, not a final grade.

---

## 4. Speed on CPU and tuning (`config.json`)

Rough figures for Qwen3-30B-A3B Q4 on CPU: 10–20 tokens/s generation, with long
prompts taking 30–60 s to read. Expect **about 3–8 minutes per student** with the
default settings, so run large classes overnight.

| Setting | Effect |
|---|---|
| `agent.think_conclude: false` | turns off thinking in the final verdict. Much faster, slightly shallower review |
| `agent.ai_judgement: false` | skips the LLM AI-signal call (about 1 minute saved per student) |
| `agent.max_probes` | fewer probe inputs means a faster sandbox step |
| `agent.ai_reference_samples` | model-written solutions, generated **once** and cached in `results/.cache` |
| `llm.thinking.max_tokens` | caps how long the model may think (Ollama `num_predict`) |
| `llm.num_ctx` | context size. Must match the Modelfile value: if a request asks for a different size, Ollama reloads the model |
| `llm.keep_alive` | how long Ollama keeps the model in RAM between requests (default 60 min) |
| `peer_similarity_threshold` | copy-flag threshold (0.85). Short tasks give naturally high similarity |

To use llama.cpp or LM Studio instead, set `"provider": "openai"` and
`"base_url": "http://127.0.0.1:8080/v1"` (or `:1234/v1` for LM Studio) in `config.json`.

---

## 5. How to use the results responsibly

* **Test results and sanitizer findings are objective**, so rely on them most.
* **LLM logic scores** are a strong second opinion. Read the "Issues" with
  their evidence and the probe table before accepting them. Check a few against
  your own judgement at the start of each course (calibration).
* **AI-generation signals are not proof.** No tool can reliably detect AI-written
  code; Turnitin, for example, states its detector does not work on code. Use a
  high signal only to choose whom to ask a few questions (the report suggests
  them). A student who can explain their code has shown understanding.
* **Copy flags**: open both files side by side before concluding anything.
  Simple tasks have few natural solutions.
* Submissions never leave your PC: the model runs locally.

---

## 6. Troubleshooting

| Problem | Fix |
|---|---|
| `Docker sandbox not ready: image ... not found` | `docker build -t ceval-sandbox .\docker` |
| `docker did not respond` | start Docker Desktop and wait until it says "running" |
| `LLM not reachable` | start Ollama (tray icon); check `ollama list` shows `qwen3-30b-a3b-local` |
| `model ... not found` | the name in `config.json` → `llm.model` must match `ollama list` |
| `no thinking support` | the model was imported without the Qwen3 template: rerun `setup-ollama-model.ps1`, or set `agent.think_conclude` to `false` |
| Out of memory / PC freezes | close other apps; set `OLLAMA_NUM_PARALLEL=1`; lower `num_ctx` to 8192 in **both** `config.json` and the script's `-Context`; check `.wslconfig` memory |
| Very slow first call | normal: the model loads into RAM. It then stays loaded for `keep_alive` |
| `model did not return valid JSON` | happens occasionally; the run continues. Re-run that student with `--students id --force` |
| Mount errors on paths | avoid commas in folder names; paths with spaces are fine |
| Debugging without Docker | `--local-sandbox` runs code directly on your PC. **Only for your own test files**, never for student code |
