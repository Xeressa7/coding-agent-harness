// Diyagram görünümü: ajanın Model ↔ araç kategorisi arasındaki gidip gelmesini sabit
// konumlu kutu-ok (UML activity/state diyagramı tarzı) bir şema olarak gösterir.
//
// "Dosyalar" görünümü dosya bazlı bir harita verir; bu görünüm ondan farklı olarak
// her araç çağrısını değil, ToolStarted/ToolFinished.category'nin (read, search,
// write, exec, network, plan — tools/base.py) yedi sabit düğümünden hangisine
// gidip geldiğini gösterir. Düğümler önceden sabit konumlanmıştır (watch_files.js'teki
// gibi canlı DOM grid'ine bağlı koordinat hesaplamaya gerek yok); yalnız o ana kadar
// hiç görülmemiş düğüm/ok soluk çizilir, görülünce renklenir. En son dokunulan
// düğüm/ok "active" sınıfıyla vurgulanır — "şu an neredeyiz" sorusunun cevabıdır.
//
// build(model) saftır: HarnessLedger.compile çıktısından düğüm/ok listesini kurar.
"use strict";

(function () {
  const LABELS = {
    start: "Başladı", model: "Model", end: "Bitti",
    read: "Okuma", search: "Arama", write: "Yazma",
    exec: "Çalıştırma", network: "Ağ", plan: "Planlama", other: "Diğer",
  };
  const CATS = ["read", "search", "write", "exec", "network", "plan", "other"];
  const CATEGORY_CLASS = {
    read: "k-read", search: "k-search", write: "k-write",
    exec: "k-bash", network: "k-net", plan: "k-plan", other: "k-other",
  };

  const el = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };
  const svg = (tag, attrs) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  };

  // ---------------------------------------------------------------- hesap (saf)
  // Olay akışını Başladı → Model ↔ kategori → ... → Bitti geçişlerine indirger.
  function build(model) {
    const nodeOrder = [];
    const nodes = new Map();
    const edges = new Map();
    const node = (id) => {
      if (!nodes.has(id)) { nodes.set(id, { id, label: LABELS[id] || id, count: 0, active: false }); nodeOrder.push(id); }
      return nodes.get(id);
    };
    const edge = (from, to) => {
      const key = `${from}>${to}`;
      if (!edges.has(key)) edges.set(key, { from, to, count: 0, active: false });
      return edges.get(key);
    };

    const records = model.records
      .filter((r) => r.kind === "model" || r.kind === "tool")
      .slice()
      .sort((a, b) => (a.start ?? 0) - (b.start ?? 0));

    node("start").count = 1;
    let pos = "start", activeNode = "start", activeEdge = null;

    for (const r of records) {
      if (r.kind === "model") {
        const m = node("model");
        m.count += 1;
        if (pos !== "model") activeEdge = edge(pos, "model"), (activeEdge.count += 1);
        pos = "model"; activeNode = "model";
      } else {
        const cat = CATS.includes(r.category) ? r.category : "other";
        const n = node(cat);
        if (r.status !== "error") n.count += 1;  // a failed call is not done work
        activeEdge = edge("model", cat); activeEdge.count += 1;
        pos = cat; activeNode = cat;
        if (r.status !== "running" && r.status !== "permission") {
          activeEdge = edge(cat, "model"); activeEdge.count += 1;
          pos = "model"; activeNode = "model";
        }
      }
    }

    const anyRunning = model.turns.some((t) => t.status === "running");
    let status = "idle";
    if (records.length) status = anyRunning ? "running" : "done";
    if (model.turns.length && !anyRunning) {
      node("end").count = 1;
      activeEdge = edge(pos, "end"); activeEdge.count += 1;
      activeNode = "end";
    }

    for (const id of nodes.keys()) nodes.get(id).active = id === activeNode;
    for (const e of edges.values()) e.active = e === activeEdge;

    return { nodes: nodeOrder.map((id) => nodes.get(id)), edges: [...edges.values()], status };
  }

  // ---------------------------------------------------------------- çizim
  // Sabit layout: Model ortada, yedi kategori etrafında eşit açılarla, Başladı
  // solda, Bitti sağda. Yalnız o ana kadar görülen düğüm/ok tam renkli çizilir.
  const W = 640, H = 460, CX = 330, CY = 240, R = 150;
  const LAYOUT = { start: [40, CY], model: [CX, CY], end: [600, CY] };
  CATS.forEach((cat, i) => {
    const angle = -Math.PI / 2 + (i * 2 * Math.PI) / CATS.length;
    LAYOUT[cat] = [CX + R * Math.cos(angle), CY + R * Math.sin(angle)];
  });
  const EDGE_SLOTS = [
    ["start", "model"], ["model", "end"],
    ...CATS.map((c) => ["model", c]), ...CATS.map((c) => [c, "model"]), ...CATS.map((c) => [c, "end"]),
  ];
  const SIZE = { start: 16, model: 30, end: 18 }; // yarıçap/yarı-yükseklik; kategoriler 24

  function create(root) {
    let events = [], timer = null;

    root.replaceChildren();
    const svgEl = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "gr-svg" });
    const defs = svg("defs", {});
    const marker = svg("marker", {
      id: "gr-arrow", viewBox: "0 0 10 10", refX: 9, refY: 5,
      markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse",
    });
    marker.append(svg("path", { d: "M0,0 L10,5 L0,10 z", class: "gr-arrowhead" }));
    defs.append(marker);
    const edgesLayer = svg("g", { class: "gr-edges" });
    const nodesLayer = svg("g", { class: "gr-nodes" });
    svgEl.append(defs, edgesLayer, nodesLayer);
    const legend = el("div", "gr-legend");
    root.append(svgEl, legend);

    function edgeLine(from, to, e, endpointsSeen) {
      const [x1, y1] = LAYOUT[from], [x2, y2] = LAYOUT[to];
      const mx = (x1 + x2) / 2, my = (y1 + y2) / 2 - 18; // hafif kavis: oklar üst üste binmesin
      const cat = CATS.includes(from) ? from : CATS.includes(to) ? to : null;
      const catCls = cat && e ? " " + CATEGORY_CLASS[cat] : "";
      const seen = Boolean(e) && endpointsSeen;
      const cls = "gr-edge" + catCls + (seen ? "" : " gr-unseen") + (seen && e.active ? " active" : "");
      const path = svg("path", {
        d: `M${x1},${y1} Q${mx},${my} ${x2},${y2}`, class: cls, "marker-end": "url(#gr-arrow)",
      });
      if (e && e.count > 1) {
        const title = svg("title", {});
        title.textContent = `${e.count}×`;
        path.append(title);
      }
      return path;
    }

    function nodeBox(id, seen) {
      const [x, y] = LAYOUT[id];
      const cls = ["gr-node"];
      if (CATEGORY_CLASS[id]) cls.push(CATEGORY_CLASS[id]);
      if (id === "model") cls.push("gr-model");
      if (id === "start" || id === "end") cls.push("gr-endpoint");
      if (!seen) cls.push("gr-unseen");
      if (seen && seen.active) cls.push("active");
      const g = svg("g", { class: cls.join(" "), transform: `translate(${x},${y})` });
      const r = SIZE[id] || 24;
      if (id === "start" || id === "end") {
        g.append(svg("circle", { r, class: "gr-shape" }));
      } else {
        // The box grows with its label (13px text, about 7.5px a letter) and with the counter line.
        const counted = Boolean(seen && seen.count && id !== "start");
        const w = Math.max(r * 2, (LABELS[id] || id).length * 7.5 + 24);
        const h = r * 1.2 + (counted ? 10 : 0);
        g.append(svg("rect", { x: -w / 2, y: -h / 2, width: w, height: h, rx: 10, class: "gr-shape" }));
      }
      const counted = Boolean(seen && seen.count && id !== "start");
      const label = svg("text", { class: "gr-label", "text-anchor": "middle", dy: counted ? -2 : 4 });
      label.textContent = LABELS[id] || id;
      g.append(label);
      if (counted) {
        const count = svg("text", { class: "gr-count", "text-anchor": "middle", dy: 14 });
        count.textContent = `×${seen.count}`;
        g.append(count);
      }
      return g;
    }

    function draw() {
      const compiled = window.HarnessLedger.compile(events);
      const g = build(compiled);
      const nodeByid = new Map(g.nodes.map((n) => [n.id, n]));
      const edgeByKey = new Map(g.edges.map((e) => [`${e.from}>${e.to}`, e]));

      edgesLayer.replaceChildren(
        ...EDGE_SLOTS.map(([a, b]) =>
          edgeLine(a, b, edgeByKey.get(`${a}>${b}`), nodeByid.has(a) && nodeByid.has(b)),
        ),
      );
      nodesLayer.replaceChildren(...Object.keys(LAYOUT).map((id) => nodeBox(id, nodeByid.get(id))));

      legend.textContent =
        g.status === "running" ? "● Ajan çalışıyor — en son nerede olduğu vurgulu"
        : g.status === "done" ? "Bitti"
        : "Henüz bir olay yok; bu bir görev çalışırken dolacak.";
    }

    return {
      reset() { events = []; draw(); },
      append(event) { events.push(event); if (!timer) timer = setTimeout(() => { timer = null; if (root.offsetParent) draw(); }, 150); },
      visible() { draw(); },
    };
  }

  window.HarnessGraph = { create, build };
})();
