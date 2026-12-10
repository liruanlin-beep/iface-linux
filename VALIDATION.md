# Verify the Linux release

Run these commands from an extracted source archive. The packaged test runner uses the same terminal module selection as the source installer and wheel.

```bash
./iface --version
./iface doctor
python3 tools/verify_terminal.py --release-tree --report terminal-validation.json
```

The suite exercises scientific parsers and calculations, menu choices, job preparation, Slurm request construction, and controlled AI plans. It removes display variables and rejects accidental GUI imports. On an interpreter built without Tkinter, add `--require-no-tk` to verify that installation condition too. Dependencies for geometry and scientific exports must be present to exercise those tests.

## Check a site configuration

Run `iface` from a directory outside the release tree to check the installed command and current-directory handling. Open groups 2 and 7, then use `commands` and `search vacuum`. Run `iface SUBCOMMAND --help` to inspect any parameters.

With a valid prepared calculation, run `iface submit DIR --cores 12` and check that Slurm accepts the requested resources in preview mode. From the numbered menu, `303 DIR` also shows its interactive core default. Use `601 DIR` on a completed calculation and compare reported TOTEN and the extrapolated energy against the final OUTCAR energy block. The status of a queued job can be tested separately with a real scheduler receipt.

`iface ai --job DIR --show-context` inspects local context without a network call or a credential. To test online replies, configure your own DeepSeek key as described in the [AI guide](AI.md).

Release-specific hashes, test counts, the command-help snapshot and site acceptance measurements accompany the downloadable source and wheel.
