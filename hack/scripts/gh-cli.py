"""Команды интеграции GitHub."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gh_runtime import main

if __name__ == "__main__":
    if sys.argv[1:2] in (["issue-approve"], ["issue-revoke"]):
        from gh_issue_batch import main as batch_main
        sys.exit(batch_main(sys.argv[1:]))
    sys.exit(main(sys.argv[1:]))
