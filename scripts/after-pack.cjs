// Keep distribution resources explicit; run before electron-builder signs the app.
const fs=require('node:fs'),path=require('node:path');
module.exports=async context=>{
 const resources=context.electronPlatformName==='darwin'
  ?path.join(context.appOutDir,context.packager.appInfo.productFilename+'.app','Contents','Resources')
  :path.join(context.appOutDir,'resources');
 fs.rmSync(path.join(resources,'default_app.asar'),{force:true});
 const licenses=path.join(resources,'licenses');fs.mkdirSync(licenses,{recursive:true});
 const root=context.packager.projectDir;
 for(const [source,name] of [
  ['node_modules/electron/dist/LICENSE','LICENSE-Electron.txt'],
  ['node_modules/electron/dist/LICENSES.chromium.html','LICENSES-Chromium.html'],
  ['engines/kbf/upstream/LICENSE','LICENSE-KBF.txt'],
  ['docs/release/THIRD_PARTY_NOTICES.txt','THIRD-PARTY.txt']
 ])fs.copyFileSync(path.join(root,source),path.join(licenses,name));
};
