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
// 핀: Leaflet 기본 핀은 PNG 파일이라 이 페이지(이미지는 data:·blob:만)에서 안 보인다. 같은 모양의 SVG 핀으로 바꾼다.
L.Marker.prototype.options.icon = L.icon({
  iconUrl: 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="25" height="41" viewBox="0 0 25 41"><path d="M12.5 0C5.6 0 0 5.6 0 12.5 0 21.9 12.5 41 12.5 41S25 21.9 25 12.5C25 5.6 19.4 0 12.5 0z" fill="#ffb547" stroke="#1a1206" stroke-width="1.2"/><circle cx="12.5" cy="12.5" r="4.6" fill="#1a1206"/></svg>'),
  iconSize: [25, 41], iconAnchor: [12.5, 41], tooltipAnchor: [12, -28]});
