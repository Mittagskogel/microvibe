"""``python3 -m microvibe`` — run the curses monitor."""
import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
