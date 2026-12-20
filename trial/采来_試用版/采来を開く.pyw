"""Double-click entry for the local Windows trial."""
from pathlib import Path
import runpy
import sys
sys.dont_write_bytecode=True
runpy.run_path(str(Path(__file__).with_name('controller.py')),run_name='__main__')
