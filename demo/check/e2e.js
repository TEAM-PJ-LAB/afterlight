// 실제 Chrome으로 시연 페이지를 열어 부팅 → 자동 시연 끝까지(단말 설치 7 + S2 7 + 테이블 수 1) →
// 허브 전원 뽑기 중 단말 키 3번 → 다시 꽂으면 마지막 값 한 줄로 반영(T13)을 확인한다.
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
  while (Date.now() - t1 < 300000) {
    const c = await cap();
    if (c !== last) { console.log(((Date.now() - t1) / 1000).toFixed(1), c); last = c; }
    if (/^(16\/16|멈춤)/.test(c)) break;
    await pg.waitForTimeout(500);
  }
  if (!last.startsWith('16/16')) { await pg.screenshot({path: 'e2e-fail.png'}); console.log(await pg.textContent('#serial')); process.exit(1); }
  await pg.screenshot({path: 'e2e-all.png'});
  console.log('CSV:', (await pg.textContent('#csvn')), '| 수신 기기:', await pg.textContent('#rcvst'));
  const q = () => pg.textContent('#espq');
  const seq0 = Number((await q()).match(/seq (\d+)/)[1]);
  await pg.click('#power'); await pg.waitForFunction(() => document.getElementById('power').textContent === '전원 꽂기');
  for (const k of ['#', '#', '*']) { await pg.click(`.pad button[data-k="${k}"]`); await pg.waitForTimeout(400); }
  await pg.waitForTimeout(5000); console.log('허브 꺼짐 · 단말 키 3번:', await q());
  await pg.click('#power'); await pg.waitForFunction(() => document.getElementById('power').textContent === '전원 뽑기', null, {timeout: 30000});
  await pg.waitForFunction(() => /보낼 값 없음/.test(document.getElementById('espq').textContent), null, {timeout: 60000});
  console.log('다시 켬:', await q());
  const serial = await pg.textContent('#serial');
  const ok200 = serial.split('\n').filter(l => l.startsWith('[보냄] ') && / → 200 /.test(l) && l.slice(5, l.indexOf(' → ')).trim().split(',')[2] === String(seq0 + 3));
  console.log('다시 켠 뒤 보낸 줄(seq', seq0 + 3, '):', ok200.length, '줄');
  // OLED 없는 단말: 공장 초기화 → 설정 Wi-Fi(시리얼의 이름·비밀번호) → 운영자 콘솔 '대기 단말' QR → 허브 설정 화면 → 연결
  await pg.click('#eoled'); await pg.click('#efr'); await pg.waitForTimeout(5800);
  const owner = pg.frame({name: 'owner'}), kiosk = pg.frame({name: 'kiosk'});
  await pg.click('#scan'); await owner.waitForSelector('#pw', {timeout: 15000});
  await owner.fill('#pw', 'store-pass-2026'); await owner.click('#save');
  await pg.waitForFunction(() => /QR 연결 대기/.test(document.getElementById('espq').textContent), null, {timeout: 20000});
  await pg.waitForFunction(() => /휴대폰으로 이 주소를 여세요/.test(document.getElementById('serial').textContent), null, {timeout: 20000});
  await kiosk.waitForFunction(() => /OLED 없음/.test(document.getElementById('pend').textContent) && document.querySelector('#pend img'), null, {timeout: 20000});
  console.log('콘솔 대기 단말:', (await kiosk.textContent('#pend')).replace(/\s+/g, ' ').slice(0, 120));
  await pg.click('#scan'); await owner.waitForFunction(() => /가게 코드/.test(document.querySelector('.sec.on h1')?.textContent || ''), null, {timeout: 20000});
  console.log('가게 코드 자동 채움:', (await owner.inputValue('#sc')).length > 10);
  await owner.click('button:has-text("가게 확인")'); await owner.click('#next2');
  await owner.waitForFunction(() => /휴대폰 위치/.test(document.getElementById('pos').textContent), null, {timeout: 20000});
  await owner.click('button:has-text("이 위치로 다음")'); await owner.click('#finbtn');
  await pg.waitForFunction(() => /평소 · .*보낼 값 없음/.test(document.getElementById('espq').textContent), null, {timeout: 30000});
  await owner.waitForFunction(() => /받았어요/.test(document.getElementById('t5').textContent), null, {timeout: 15000});
  console.log('OLED 없는 단말 연결:', await q());
  console.log('페이지 오류', errs.length ? errs : '없음');
  await pg.screenshot({path: 'e2e-nooled.png', fullPage: true});
  await b.close();
  process.exit(errs.length || ok200.length !== 1 ? 1 : 0);
})().catch(e => { console.error(e); process.exit(1); });
