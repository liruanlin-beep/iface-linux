# Terminal feature reference

The Linux edition exposes the computational tasks from the desktop workflow through numbered menu entries and shell commands. The map below lists the operations provided by this release.

| Task | Terminal entry |
| --- | --- |
| Project initialization and task folders | `project init`, `project show`, `project list`, `project task` |
| Local and remote files | `files list`, `files copy`, `files get`, `files put` |
| Atomic structures | `view`, `convert`, `edit`, `measure` |
| Surface and interface construction | `terminations`, `slab`, `interface`, `scan`, `surface-scan` |
| VASP inputs and scheduling | `prepare`, `check`, `submit`, `doctor` |
| Multi-stage calculations | `workflow create`, `adaptive`, `status`, `run`, `retry` under `workflow` |
| Job operations | `jobs`, `status`, `progress`, `diagnose`, `retry`, `cancel` |
| Scientific results | `summary`, `rank`, `surface-energy`, `pdos`, `charge-diff` |
| Assistance | `ai` for plans and job queries, `advice` for reviewed INCAR changes |
| Command discovery | `commands`, `search`, and per-command `--help` |

Structures retain VASP atom numbering in the terminal. Input manifests record hashes, pseudopotential assembly order, parameters, and the scheduler script used for preparation. A Slurm receipt ties an accepted submission to its calculation directory. The terminal can export structures, tables, plots and grids without a graphical session.

The Al example and source installer ship with the Linux distribution. Earlier releases and their accompanying research manuscript are independent archives. [Installation and guides](README.md)
