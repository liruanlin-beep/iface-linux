# Projects, files and jobs

## Organize a project

```bash
iface project init study
iface project task study al-relax
iface project list .
iface project show study
iface files list study/tasks
iface files copy examples/Al/POSCAR study/structures/Al.POSCAR
```

Projects contain `structures`, `tasks` and `results`. Existing projects with a `tasks` directory can be opened with `project show`. Local file or directory copies require a new destination.

## Transfer files

```bash
iface files list Desktop/lrl/iface --host research-node
iface files get Desktop/lrl/iface/examples/Al/POSCAR Al-from-node.POSCAR --host research-node
iface files put Al-from-node.POSCAR Desktop/lrl/Al-copy.POSCAR --host research-node
```

Use an OpenSSH host alias or `user@host`. Relative remote paths begin in the login directory. Put ports, jump hosts and identities in your SSH configuration. Quote paths containing spaces. Each transfer handles a regular file and expects a destination filename. Downloads publish a completed file. Uploads stage data on the remote filesystem and use the OpenSSH hardlink extension to publish the new filename.

## Inspect or cancel a job

```bash
iface jobs
iface jobs --project study
iface status study/tasks/al-relax
iface progress study/tasks/al-relax --history 3
iface cancel study/tasks/al-relax
```

`jobs` shows the current user's queue. Its project mode scans saved submission receipts. `status` queries the scheduler using available Slurm tools. With expired controller records and accounting disabled, a finished job may have an unknown scheduler state; use its VASP outputs and timing footer as additional evidence. An iteration-budget percentage describes steps used, while EDIFF, forces and termination markers describe convergence.

`cancel` previews the JobID. To actually cancel the job, add `--execute`. iface checks the recorded directory, JobID, scheduler work directory and user. For historical submissions without an iface receipt, use `jobs` to inspect the queue and `progress` to read local outputs.

## Diagnose and retry

```bash
iface diagnose study/tasks/al-relax
iface retry study/tasks/al-relax --out study/tasks/al-relax-r2
iface retry study/tasks/al-relax --out study/tasks/al-relax-r2 --apply
iface check study/tasks/al-relax-r2
iface submit study/tasks/al-relax-r2 --cores 12
```

Diagnosis combines iterations, VASP errors and available Slurm state. The retry preview lists the proposed settings and files. Applying it writes new inputs, a before-state backup and provenance records in the new directory. Add `--use-contcar` to continue from a checked final geometry. `--copy-only --apply` produces an independent input copy for manual changes. The final command is a preflight; add `--execute` for a fresh submission.
