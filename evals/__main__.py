"""`uv run python -m evals run --model <名稱>`。"""

import sys

from .cli import main

sys.exit(main(sys.argv[1:]))
