import {build} from 'esbuild';
import {execFileSync} from 'node:child_process';
import {copyFile, mkdir, writeFile, readFile, readdir} from 'node:fs/promises';
// One catalogue for the Windows polling loop and the bundled key picker.
const catalogue = execFileSync(process.env.FOREST_BUILD_PYTHON || 'python',
  ['-B','-c','import json, hotkey_catalog as h; print(json.dumps([list(h.VIRTUAL_KEYS),h.DEFAULT_KEYS]))'],
  {cwd:'..',encoding:'utf8',windowsHide:true}).trim();
await mkdir('dist', {recursive:true});
await build({
  entryPoints:['app.jsx'], bundle:true, outfile:'dist/app.js', target:'chrome110',
  define:{__KEY_CATALOGUE__:catalogue},
  loader:{'.woff2':'file'}, minify:true, legalComments:'eof', logLevel:'info'
});
await copyFile('index.html', 'dist/index.html');
const packages = JSON.parse(await readFile('package-lock.json','utf8')).packages;
const licenses = [];
for (const [dir, pkg] of Object.entries(packages)) {
  if (!dir || pkg.dev) continue;
  const license = (await readdir(dir)).find(name => /^licen[sc]e(\.md|\.txt)?$/i.test(name));
  if (!license) throw new Error('Missing license for ' + dir);
  licenses.push(dir.slice('node_modules/'.length)+' '+pkg.version+'\n'+await readFile(dir+'/'+license,'utf8'));
}
await writeFile('dist/licenses.txt',licenses.join('\n\n'));
