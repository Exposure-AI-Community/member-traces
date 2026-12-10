"""Command line entry that works from any folder: python3 /path/to/plugin/cli.py <command>."""
import sys

from mt.__main__ import main

if __name__ == "__main__":      # workers re-import this file; without the guard each one would start the job again
    sys.exit(main(sys.argv[1:]))
