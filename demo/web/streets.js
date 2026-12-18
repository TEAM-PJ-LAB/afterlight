// 바탕 지도: 시연 페이지는 외부 지도 타일 이미지를 받을 수 없어, 같은 OSM 도보망(data/osm/ddp_walk.graphml)을 선으로 그린다.
L.tileLayer = function () {
  const g = L.layerGroup();
  g.getAttribution = () => '© OpenStreetMap contributors';
  g.on('add', e => {
    const map = e.target._map;
    if (!map.getPane('streets')) map.createPane('streets').style.zIndex = 250;
    const r = L.canvas({pane: 'streets', padding: 0.5});
    window.__realFetch('streets.json').then(x => x.json()).then(ls => {
      for (const l of ls) {
        const p = []; for (let i = 1; i < l.length; i += 2) p.push([l[i], l[i + 1]]);
        L.polyline(p, {renderer: r, color: l[0] === 2 ? '#34417a' : '#222c52', weight: l[0] === 2 ? 2.4 : 1.2, interactive: false}).addTo(g);
      }
    }).catch(() => {});
  });
  return g;
};
