# Changes

## 5.4.0 · 2026-12-04

Added numbered heterojunction scans, rigid gap adjustment, model selection, matched frozen references, and thickness convergence reports.

Publication packaging on 2026-12-10 adds portable installation instructions and
the project website, fixes the CI source-directory version, and handles both
standard-library and lxml XML parser errors in the PDOS command.

## 5.3.0 · 2026-12-04

- Added an English command directory and search to the numbered terminal menu.
- Extended the DeepSeek assistant with read-only queries for jobs, iteration
  progress and calculation directories.
- Shipped English guides for the Linux workbench, Slurm, workflows and analysis.

## 5.2.0 · 2026-12-04

- Select the number of CPU cores when validating or submitting a VASP calculation
  in the terminal, with `submit --cores`, or in a DeepSeek submission plan.
- Inspect surface-cell area, atom count, total and per-atom energies and electronic
  convergence through terminal function 601 and machine-readable summaries.

## 5.1.0 · 2026-12-04

- Browse seven groups of VASP tools from a Linux terminal or enter a three-digit
  command number directly at the prompt. Dotted command numbers and Shell
  subcommands remain available for existing workflows.

## 5.0.0 · 2026-12-04

- Distributed an independent terminal application for Python 3.10 and newer.
- Exposed project and file operations, structure and interface tools, scan and
  dependent calculation workflows, Slurm monitoring, isolated retries and
  scientific post-processing as shell commands.
- Added a version-specific source installer, wheel and display-free release checks.

## 4.2.0 · 2026-12-04

- Added `iface ai` for terminal-based DeepSeek advice and previewing structured
  slab, interface, input preparation, validation, summary and Slurm plans.
- Plans can be reviewed as JSON and executed offline within the selected
  workspace. Formal submission requires both `--execute` and `--submit`.

## 4.1.0

Added native server commands for surface and interface modeling, preparing and verifying VASP inputs, Slurm validation and submission, and recursive result summaries. The source launcher supports headless Python 3.10+ environments.

## 4.0.0 — 2026-09-28

- Restore the complete original Windows desktop application on Linux:
  structure viewer/editor, surface/interface modeling, independent layer and
  separation controls, inputs, dependent workflows, task center, remote files,
  results, post-processing and controlled AI assistant.
- Preserve every original calculation template, scientific implementation,
  queue control and Agent tool. Remove the 3.x terminal edition from the current
  source tree; historical versions remain in Git tags and releases.
- Adapt display text, fonts, scrolling, packaging, file/editor/terminal opening,
  user-data paths and secure credential storage for Linux.
- Include the original regression tests plus focused platform/translation
  contract checks and headless Linux acceptance.

This release supersedes 3.1.0 and 3.0.1. Manuscript work is outside its scope.
