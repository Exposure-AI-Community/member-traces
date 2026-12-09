"""Command line entry that works from any folder: python3 /path/to/plugin/cli.py <command>."""
import sys

from mt.__main__ import main

sys.exit(main(sys.argv[1:]))
