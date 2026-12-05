"""Entry point of the installed hebsub-core.exe (the subtitle service the player starts)."""
import multiprocessing
import sys

from hebsub_core.__main__ import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
