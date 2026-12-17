"""Create a clean distribution, never archive the workspace or application data."""
from datetime import date
import hashlib,json,os,platform,shutil,subprocess,tempfile,zipfile,plistlib
from pathlib import Path
root=Path(__file__).resolve().parents[1]
version=json.loads((root/'package.json').read_text())['version']
if platform.system()!='Darwin':
    # Retain the existing Windows portable archive entry point.
    folder=root/'build/package/win-unpacked'
    if not (folder/'ModelMonitor.exe').is_file():raise SystemExit('Run npm run package:win on Windows first.')
    output=root/'release'/'ModelMonitor-win-x64.zip'
    output.parent.mkdir(exist_ok=True)
    if output.exists():raise SystemExit('Archive exists; replace previously published assets explicitly.')
    files=[p for p in folder.rglob('*') if p.is_file()]
    if any(p.suffix in ('.db','.sqlite','.sqlite3') or p.name in ('connections.enc','recovery.enc','auth.json') for p in files):raise SystemExit('Unexpected local data in package.')
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
        for p in files:z.write(p,Path('ModelMonitor')/p.relative_to(folder))
    output.with_suffix('.zip.sha256').write_text(hashlib.sha256(output.read_bytes()).hexdigest()+'  '+output.name+'\n')
    raise SystemExit(0)
if platform.machine()!='arm64':raise SystemExit('Current macOS package requires arm64.')
app=root/'build/package/mac-arm64/ModelMonitor.app'
info=plistlib.loads((app/'Contents/Info.plist').read_bytes())
assert info['CFBundleShortVersionString']==version
acceptance=root/'build/qa/release/acceptance.json'
checks=json.loads(acceptance.read_text());assert checks['version']==version and all(c['passed'] for c in checks['checks'])
subprocess.run(['/usr/bin/codesign','--verify','--deep','--strict',str(app)],check=True)
resources=app/'Contents/Resources'
assert checks['runtime_sha256']=={'asar':hashlib.sha256((resources/'app.asar').read_bytes()).hexdigest(),'engine':hashlib.sha256((resources/'engine/modelmonitor-engine').read_bytes()).hexdigest()},'Runtime changed after acceptance'
assert {p.name for p in resources.iterdir()} <= {'app.asar','app.asar.unpacked','engine','references','electron.icns','licenses'},'Unexpected resources'
# Fail closed on user-state files. Empty fixture directories and testing logs are not distributed.
for p in app.rglob('*'):
    if p.name in ('auth.json','connections.enc','recovery.enc','endpoints.json','.env','.DS_Store') or p.suffix in ('.db','.sqlite','.sqlite3','.log','.jsonl'):
        raise SystemExit('Unexpected private/runtime file: '+str(p.relative_to(app)))
ref_files=sorted((resources/'references').glob('*.json'))
assert len(ref_files)==len(list((root/'resources/references').glob('*.json')))
for p in ref_files:assert p.read_bytes()==(root/'resources/references'/p.name).read_bytes()
# Electron application archive must contain only the explicit runtime allowlist.
check_asar="""const a=require('@electron/asar'),p=require('path');const file=process.argv[1];for(const n of a.listPackage(file)){if(!(/^\\/(dist|apps)(\\/|$)/.test(n)||n==='/package.json'))throw new Error('Unexpected archive path: '+n);}console.log('ASAR_ALLOWLIST_PASS');"""
subprocess.run(['node','-e',check_asar,str(resources/'app.asar')],cwd=root,check=True)
output=root/'release'
if output.exists() and any(output.iterdir()):raise SystemExit('Release folder is not empty; clear or move previously published assets explicitly.')
output.mkdir(exist_ok=True)
try:
    with tempfile.TemporaryDirectory(prefix='modelmonitor-distribution-') as tmp:
        content=Path(tmp)/'ModelMonitor';content.mkdir()
        subprocess.run(['/usr/bin/ditto',str(app),str(content/'ModelMonitor.app')],check=True)
        for p in sorted((root/'docs/release').iterdir()):
            if not p.is_file() or p.suffix not in ('.txt','.md'):continue
            shutil.copy2(p,output/p.name);shutil.copy2(p,content/p.name)
        # ditto preserves executable bits and framework symlinks on macOS.
        archive=output/'ModelMonitor-mac-arm64.zip'
        subprocess.run(['/usr/bin/ditto','-c','-k','--sequesterRsrc','--keepParent',str(content),str(archive)],check=True)
        (content/'Applications').symlink_to('/Applications',target_is_directory=True)
        dmg=output/'ModelMonitor-mac-arm64.dmg'
        subprocess.run(['/usr/bin/hdiutil','create','-volname',f'ModelMonitor {version}','-srcfolder',str(content),'-ov','-format','UDZO',str(dmg)],check=True)
    shutil.copy2(acceptance,output/'verification.json')
    manifest={'product':'ModelMonitor','version':version,'date':date.today().isoformat(),'platform':'macOS','architecture':'arm64','minimum_macos':info['LSMinimumSystemVersion'],'signature':'ad-hoc','apple_notarized':False,'real_model_requests_during_release_tests':0,'bundled_references':len(ref_files),'reference_sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in ref_files},'artifacts':{p.name:{'bytes':p.stat().st_size,'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in output.iterdir() if p.suffix in ('.zip','.dmg')}}
    manifest['build_tools']={'node':subprocess.check_output(['node','--version'],text=True).strip(),'python':platform.python_version(),'electron':json.loads((root/'node_modules/electron/package.json').read_text())['version'],'electron_builder':json.loads((root/'node_modules/electron-builder/package.json').read_text())['version']}
    source_files=[p for folder in ('apps','engines','resources') for p in (root/folder).rglob('*') if p.is_file() and '__pycache__' not in p.parts and p.suffix not in ('.pyc','.pyo')]
    source_files += [root/name for name in ('package.json','package-lock.json','tsconfig.json','vite.config.ts')]
    manifest['source_sha256']={str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(source_files)}
    manifest['source_basis']='Local working-tree files; no Git tag has been created by this packaging step.'
    (output/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    files=sorted(p for p in output.iterdir() if p.is_file())
    (output/'SHA256SUMS.txt').write_text(''.join(hashlib.sha256(p.read_bytes()).hexdigest()+'  '+p.name+'\n' for p in files))
    print('RELEASE_READY',output)
except BaseException:
    # Leave an explicit marker so a failed build cannot be mistaken for a release.
    (output/'INCOMPLETE').write_text('Packaging failed. Do not distribute.\n')
    raise
