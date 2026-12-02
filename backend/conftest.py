"""pytest 引导：无论从哪个目录启动，都能以 ``src.*`` 导入后端包。"""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
