// 실제 Chrome으로 시연 페이지를 열어 부팅 → S2 자동 시연 끝까지 → 허브 전원 뽑기·다시 꽂기(T13)를 확인한다.
//   node demo/check/e2e.js [Pyodide 주소]      // serve.py를 먼저 켠다. 주소를 주면 index.html의 CDN 대신 그 주소
const {chromium} = require('playwright');
const CDN = process.argv[2];
(async () => {
  const b = await chromium.launch(process.env.CHROME ? {executablePath: process.env.CHROME} : {});
  const pg = await b.newPage({viewport: {width: 1600, height: 1300}});
  const errs = []; pg.on('pageerror', e => errs.push(e.message));
  if (CDN) await pg.addInitScript(c => { if (window === window.top) window.AL_PYODIDE = c; }, CDN);
  const t0 = Date.now();
  await pg.goto('http://127.0.0.1:8765/index.html');
  await pg.waitForFunction(() => document.getElementById('capn').textContent !== '부팅', null, {timeout: 150000});
  const cap = async () => (await pg.textContent('#capn')) + ' ' + (await pg.textContent('#capt'));
  console.log(`부팅 ${(Date.now() - t0) / 1000}초: ${await cap()}`);
  if ((await pg.textContent('#capn')) !== '준비') process.exit(1);
  await pg.click('#play');
  const t1 = Date.now(); let last = '';
  while (Date.now() - t1 < 150000) {
    const c = await cap();
    if (c !== last) { console.log(((Date.now() - t1) / 1000).toFixed(1), c); last = c; }
    if (/^(8\/8|멈춤)/.test(c)) break;
    await pg.waitForTimeout(500);
  }
  if (!last.startsWith('8/8')) process.exit(1);
  await pg.screenshot({path: 'e2e-s2.png'});
  const q = () => pg.textContent('#espq');
  await pg.click('#power'); await pg.waitForFunction(() => document.getElementById('power').textContent === '전원 꽂기');
  for (const k of ['#kplus', '#kminus', '#kplus']) await pg.click(k);
  await pg.waitForTimeout(6000); console.log('허브 꺼짐 · 단말 누름 3번:', await q());
  await pg.click('#power'); await pg.waitForFunction(() => document.getElementById('power').textContent === '전원 뽑기', null, {timeout: 30000});
  await pg.waitForFunction(() => /못 보낸 누름 0개/.test(document.getElementById('espq').textContent), null, {timeout: 20000});
  console.log('다시 켬:', await q());
  console.log('페이지 오류', errs.length ? errs : '없음');
  await b.close();
  process.exit(errs.length ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
