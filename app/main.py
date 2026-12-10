"""Launch the numbered workbench or run a batch command with python3 -m app.main."""
import sys
from pathlib import Path


def main(argv=None):
    if __package__ in {None, ""}:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from app.cluster_cli import main as cli
    return cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
