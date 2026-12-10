# DeepSeek assistant

Open menu entry `701` to ask a question or describe a calculation in your preferred language. The first online request prompts privately for your DeepSeek API key. The menu reuses it for that session. The shell client reads `DEEPSEEK_API_KEY`. In Bash or zsh, the following command sets it for the current shell with hidden input.

```bash
export DEEPSEEK_API_KEY="$(python3 -c 'from getpass import getpass; print(getpass("DeepSeek API key: "))')"
```

Online plans are requested from the official DeepSeek API. Use `--model NAME` to select an available model. A planning request sends the question and the allowed operation schema. Directory-specific INCAR advice sends the relevant parameter and status summary. Credentials are excluded from the jobs launched by an approved plan.

Replies default to English. Both `ai` and `advice` accept `--reply-language zh` for a Chinese reply. The question itself can be written in either language.

## Generate and inspect a plan

The workspace contains the structures and job folders the plan may use. Give the assistant exact relative paths. If your site's example directory is a symbolic link, copy the structure into your own workspace first.

```bash
cd ~/iface
mkdir -p studies/ai-al
cp -L examples/Al/POSCAR studies/ai-al/POSCAR
./iface ai --workspace studies/ai-al --save-plan plan.json \
  'Build a three-layer Al(111) slab from POSCAR, with 12 angstroms of vacuum per side, in slab. From slab/POSCAR prepare static VASP inputs with a 3x3x1 mesh in run, then check run.'
./iface ai --workspace studies/ai-al --apply-plan plan.json
./iface ai --workspace studies/ai-al --apply-plan plan.json --execute
```

The first call saves a new plan. The next two commands preview and execute that same file offline. Review the plane, layer counts, mesh, INCAR settings, and destinations before execution. Each operation is a typed instruction handled by iface. Processing stops at a failed step; the execution report lists the steps already run.

## Submit, monitor and read results

```bash
./iface submit studies/ai-al/run --cores 12
./iface ai --workspace studies/ai-al --save-plan submit.json \
  'Submit the checked run directory to Slurm using 12 CPU cores.'
./iface ai --workspace studies/ai-al --apply-plan submit.json --execute --submit
./iface status studies/ai-al/run
./iface progress studies/ai-al/run --history 3
./iface --json summary studies/ai-al/run
```

For a 12-core request, verify the submission step contains `"op": "submit"`, `"directory": "run"` and `"cores": 12`. Formal queue submission requires both execution flags. Read the JobID from `run/.iface-slurm.json`. Use `status` while queued, `progress` for iteration history and `summary` for energies. A summary immediately after submission can describe the prepared structure while VASP is still waiting to run.

## Ask about an existing calculation

```bash
./iface ai --job studies/ai-al/run --show-context
./iface ai 'Has this calculation converged? Explain its energy.' --job studies/ai-al/run
```

The first command shows the compact context locally without an API key. The second sends this summary with the question to the official API. The context includes structure and energy summaries and the Slurm state; atomic coordinates and raw files stay on the cluster. When using a structured plan inside a chosen workspace, the assistant can also request local read-only `status`, `progress` and `describe` operations. An explicit `--job` makes the intended calculation unambiguous.

## Review INCAR changes

```bash
./iface advice studies/ai-al/run --save-report advice.json
./iface advice studies/ai-al/run --from-report advice.json --apply NELM SIGMA --out reviewed-input
```

The first command requests a report based on the current INCAR, calculation state and diagnostic codes. The second selects settings actually present in that report, checks the source fingerprint and writes a new INCAR and audit record. Remove the shell credential after use with `unset DEEPSEEK_API_KEY`.
