"""Bundle Python, SciPy and the exact upstream source into a relocatable folder."""
import os
import subprocess
import sys
import shutil
import importlib.metadata
import sysconfig
from pathlib import Path

root = Path(__file__).resolve().parent.parent
source = root / 'engines' / 'kbf'
subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--onedir',
    '--name', 'modelmonitor-engine', '--distpath', str(root / 'build' / 'engine'),
    '--workpath', str(root / 'build' / 'pyinstaller'), '--specpath', str(root / 'build'),
    '--paths', str(source), '--paths', str(source / 'upstream'),
    '--hidden-import', 'scipy.stats', '--collect-all', 'zhconv', '--hidden-import', 'generate_probes',
    '--hidden-import', 'tomlkit', str(source / 'service.py')], check=True, cwd=root)
bundle = root / 'build' / 'engine' / 'modelmonitor-engine'
shutil.copyfile(source / 'upstream' / 'LICENSE', bundle / 'LICENSE-KBF.txt')
python_license = Path(sysconfig.get_path('stdlib')) / 'LICENSE.txt'
if not python_license.is_file():
    raise SystemExit('Python runtime license not found; package cannot be released.')
shutil.copyfile(python_license, bundle / 'LICENSE-Python.txt')
for name in ('pyinstaller','numpy','scipy','requests','urllib3','certifi','charset-normalizer','idna','tomlkit','zhconv'):
    dist = importlib.metadata.distribution(name)
    for item in dist.files or []:
        if any(word in item.name.lower() for word in ('license','copying','notice')) and '..' not in item.parts:
            original = Path(dist.locate_file(item))
            if original.is_file():
                destination = bundle / 'third-party-licenses' / name / Path(*item.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(original, destination)
