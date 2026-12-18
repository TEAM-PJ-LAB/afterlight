// 시연 페이지와 같은 Pyodide(wasm 파이썬)에서 S2 시나리오를 돌려 결과 JSON을 마지막 줄에 찍는다.
//   node pyodide_run.js <Pyodide 폴더> <demo/dist> <bridge.py> <scenario.py>
const fs = require('fs');
const [pyoDir, dist, bridgePy, scenarioPy] = process.argv.slice(2);
const {loadPyodide} = require(pyoDir + '/pyodide.js');
(async () => {
  const py = await loadPyodide({indexURL: pyoDir + '/'});
  await py.loadPackage(['numpy', 'sqlite3', 'pydantic', 'anyio', 'sniffio', 'idna', 'typing_extensions', 'annotated_types', 'ssl'], {messageCallback: () => {}});
  py.FS.writeFile('/home/pyodide/scenario.py', fs.readFileSync(scenarioPy, 'utf8'));
  for (const f of ['libs.json', 'app.json']) {           // 페이지(index.html)의 writeBundle과 같은 자리에 쓴다
    for (const [p, t] of Object.entries(JSON.parse(fs.readFileSync(dist + '/' + f, 'utf8')).files)) {
      const full = '/al/' + p; py.FS.mkdirTree(full.slice(0, full.lastIndexOf('/'))); py.FS.writeFile(full, t);
    }
  }
  if (fs.readFileSync(bridgePy, 'utf8') !== py.FS.readFile('/al/vpi/bridge.py', {encoding: 'utf8'})) throw new Error('app.json의 bridge.py가 다르다');
  py.globals.set('POP', fs.readFileSync(dist + '/population.json', 'utf8'));
  const out = await py.runPythonAsync(`
import sys, json; sys.path[:0] = ['/al/vpi', '/al/lib', '/al/app', '/home/pyodide']
import bridge, scenario
pi = bridge.VirtualPi(scenario.ADMIN, 'check-session-key', 'https://demo.afterlight')
await pi.boot(POP)
r = await scenario.run(pi)
await pi.shutdown()
json.dumps(r, ensure_ascii=False)`);
  console.log(out);
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
