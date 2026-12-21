"""Команды автономного исполнителя."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent_workflows import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
