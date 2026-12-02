"""保证无论从哪个目录、用 ``pytest`` 还是 ``python -m pytest`` 启动，
测试模块都能以 ``src.*`` 导入后端包。"""

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
