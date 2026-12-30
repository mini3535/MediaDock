#!/usr/bin/env python3
"""Standard-library deployment entry point."""
import sys

if sys.version_info < (3, 10):
    raise SystemExit('部署向导需要 Python 3.10 或更高版本。')

from deployment.cli import main

if __name__ == '__main__':
    main()
