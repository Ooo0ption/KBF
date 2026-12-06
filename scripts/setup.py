"""Create an isolated, project-owned development Python environment."""
import os
import subprocess
import sys
import venv
from pathlib import Path

root = Path(__file__).resolve().parent.parent
folder = root / '.venv'
if not folder.exists():
    venv.EnvBuilder(with_pip=True).create(folder)
python = folder / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
subprocess.run([str(python), '-m', 'pip', 'install', '-r', str(root / 'requirements.txt')], check=True)
print('Python environment ready. Next: npm install, npm start')
