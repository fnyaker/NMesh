"""
The map: the small drawing on Home, and the whole one in its own dialog, with
what the machines somebody manages say about their own links.
"""

DIALOG = """<dialog id="map-dialog" class="full" aria-labelledby="map-title">
  <div class="sheet">
    <header class="sheet-head">
      <h2 id="map-title" data-i18n="console.mesh_map">Map of the network</h2>
      <span class="row small muted gap-4 map-legend">
        <span class="row"><i class="dot self"></i><span data-i18n="console.map_this_machine">this machine</span></span>
        <span class="row"><i class="dot direct"></i><span data-i18n="console.map_direct">direct link</span></span>
        <span class="row"><i class="dot routed"></i><span data-i18n="console.map_routed">through another machine</span></span>
        <span class="row"><i class="dot reported"></i><span data-i18n="console.map_reported">reported by a machine you manage</span></span>
        <span class="row"><i class="seg lossy"></i><span data-i18n="console.map_lossy">losing packets</span></span>
        <span class="row"><i class="seg failing"></i><span data-i18n="console.map_failing">failing</span></span>
        <span class="row"><i class="seg bundled"></i><span data-i18n="console.map_bundled">combined links</span></span>
        <span class="row"><i class="seg seeking"></i><span data-i18n="console.map_seeking">looking for a second link</span></span>
      </span>
      <span class="grow"></span>
      <span id="map-summary" class="badge"></span>
      <button id="map-close" class="icon" aria-label="Close" data-i18n-attr="aria-label:common.close"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    </header>
    <div class="sheet-body map-body">
      <div class="map-canvas">
        <svg id="map-svg" class="mesh-graph" viewBox="0 0 900 520" role="img"
             aria-label="Map of the network, draggable and zoomable" data-i18n-attr="aria-label:console.mesh_map_draggable_and_zoomable"></svg>
        <div class="map-zoom" role="group" aria-label="Zoom" data-i18n-attr="aria-label:console.zoom">
          <button id="map-in" class="icon sm" aria-label="Zoom in" data-i18n-attr="aria-label:console.zoom_in">+</button>
          <button id="map-out" class="icon sm" aria-label="Zoom out" data-i18n-attr="aria-label:console.zoom_out">−</button>
          <button id="map-fit" class="icon sm" aria-label="Show the whole network" data-i18n-attr="aria-label:console.fit_the_whole_mesh">⤢</button>
        </div>
        <p id="map-hint" class="map-hint muted tiny" data-i18n="console.drag_to_move_pinch_or_scroll_to_zoom">Drag to move · pinch or scroll to zoom</p>
      </div>
      <aside class="map-side">
        <h3 data-i18n="console.links">Links</h3>
        <div id="map-links" class="stack"></div>
        <div id="map-reported" class="stack"></div>
        <div id="map-grow" class="map-grow stack" hidden>
          <h3 data-i18n="console.beyond_this_node">Beyond this machine</h3>
          <p class="tiny muted" data-i18n="console.map_grow_what">While this map is open, the machines you manage that allow it say what they are connected to. It is their word, not a measurement: it is drawn dashed, and disappears when they go quiet.</p>
          <div id="map-grow-list" class="stack"></div>
          <div class="row">
            <button id="map-grow-clear" class="sm" data-i18n="console.drop_what_was_reported">Drop what was reported</button></div>
        </div>
      </aside>
    </div>
  </div>
</dialog>
"""

JS = r"""
// ---- topology --------------------------------------------------------------
const SVG_NS = "http://www.w3.org/2000/svg";
function svgEl(name, attrs){
  const node = document.createElementNS(SVG_NS, name);
  Object.entries(attrs || {}).forEach(([key, value]) => node.setAttribute(key, String(value)));
  return node;
}
// One drawing routine, two sizes. The small card is a glance; the expanded one
// is where the mesh is actually watched, so it labels every edge with the
// medium and the latency, and thickens it with what it carries.
const GRAPH_SMALL = {w:420, h:250, rx:96, ry:58, rx2:168, ry2:100, r:9, self:12,
                     rx3:216, ry3:124, labels:false};
// The inner ring is wide because the expanded map labels every edge, and a
// label as long as "tcp · 0.8 ms · 24% loss · MLO measuring" needs the room
// to stay clear of the name of the node at its end.
const GRAPH_BIG = {w:900, h:520, rx:330, ry:180, rx2:420, ry2:235, r:13, self:18,
                   // A third ring, for what other machines report. Placed
                   // outside the two this node can vouch for, because distance
                   // from the centre is exactly what it means here: how far
                   // from what we saw ourselves.
                   rx3:560, ry3:330, labels:true};

function drawGraph(state){ renderGraph($("graph"), state, GRAPH_SMALL); }

// Every direct edge shares one endpoint, so labelling at the midpoint piles
// them all around the centre. Two thirds of the way out, nudged off the line,
// they sit next to the node they describe instead.
function edgeLabelAt(from, to, share){
  const t = share == null ? .66 : share;
  const dx = to.x - from.x, dy = to.y - from.y;
  const length = Math.hypot(dx, dy) || 1;
  return {x:from.x + dx * t - (dy / length) * 9,
          y:from.y + dy * t + (dx / length) * 9 - 2};
}

// ---- the map, past what this node can see -----------------------------------
// A node draws what it *measures*: its own links, and the sessions it routes.
// Everything beyond is another machine's word about its own links, and this
// page does not keep it — **fleet does**. Three reasons, and none of them is
// tidiness:
//
//   * a reload must not empty the map, and two tabs must not each go asking
//     forty machines the same question;
//   * what is drawn has to be *now*. Fleet holds a freshness book, not a
//     history: a machine that has not confirmed its links in the last few
//     seconds has no links on this map rather than old ones
//     (`src/apps/fleet_links.py`);
//   * and asking for it is what tells this node somebody is looking, which is
//     what makes those machines push. A map nobody has open costs nothing.
//
// So there is no store here at all. `MAP_LINKS` is the last answer, held only
// until the next one.
let MAP_LINKS = {edges:[], nodes:[], sources:[], following:[], may_ask:[]};

// What the drawing needs, with anything this node can see itself taken out: a
// reported edge to a machine we are talking to *is* our own link, and drawing
// both would say the mesh is twice the size it is.
function mapReported(state){
  const known = new Set([state.id]);
  const topology = state.topology || {};
  (topology.direct || []).forEach((node) => known.add(node.id));
  (topology.routed || []).forEach((node) => known.add(node.id));
  const edges = (MAP_LINKS.edges || []).filter(
    (edge) => !(known.has(edge.a) && known.has(edge.b)));
  const drawn = new Set();
  edges.forEach((edge) => { drawn.add(edge.a); drawn.add(edge.b); });
  const nodes = (MAP_LINKS.nodes || []).filter(
    (node) => drawn.has(node.id) && !known.has(node.id));
  return {edges, nodes};
}

let MAP_NAMES = {};

// What decides the drawing: which nodes are on it, where each sits, and what
// they are called. Everything else — a stroke that thickens, a latency in a
// label, an uptime — is written into the drawing that is already there.
function graphShape(state, size){
  const topology = state.topology || {};
  const grown = size.labels ? mapReported(state) : {nodes:[], edges:[]};
  return JSON.stringify([size.w, !!size.labels, state.id,
    (topology.direct || []).map((node) => [node.id, node.pseudo || "",
                                           (node.state || {}).mlo || ""]),
    (topology.routed || []).map((node) => [node.id, node.via, node.pseudo || ""]),
    // Reported nodes and edges only on the expanded map: the card on the
    // overview answers "am I connected", which is this node's own question.
    grown.nodes.map((node) => node.id),
    grown.edges.map((edge) => edge.a + "|" + edge.b)]);
}

// The numbers on a drawing that has not changed shape.
function patchGraph(svg, state, size){
  const topology = state.topology || {};
  (topology.direct || []).forEach((node) => {
    const counters = node.counters || {}, quality = node.quality || {};
    const line = svg.querySelector('[data-edge="' + CSS.escape(node.id) + '"]');
    if(line){
      line.setAttribute("stroke-width",
        graphWeight((counters.bytes_in || 0) + (counters.bytes_out || 0)).toFixed(2));
      const health = edgeHealth(node);
      line.classList.toggle("lossy", health === "lossy");
      line.classList.toggle("failing", health === "failing");
    }
    const label = svg.querySelector('[data-elabel="' + CSS.escape(node.id) + '"]');
    if(label) label.textContent = edgeLabelText(node);
    const caption = svg.querySelector('[data-caption="' + CSS.escape(node.id) + '"]');
    if(caption) caption.textContent = upFor(node);
  });
  graphSummary(state, size);
}

// What the way to one node is doing, as the node decided it
// (`MeshNode._link_state`) — read, never re-derived. A node too old to say gets
// the rule this page used before: amber past a tenth lost or 150 ms of jitter.
function edgeHealth(node){
  const state = node.state || {};
  if(state.quality) return state.quality === "clean" ? "" : state.quality;
  const quality = node.quality || {};
  return (quality.loss || 0) >= 0.1 || (quality.jitter_ms || 0) > 150 ? "lossy" : "";
}

const upFor = (node) => node.since
  ? t("console.up_for", {duration: fmtDuration(node.since)}) : "";

// Multi-link operation, in words an operator reads without the manual.
const MLO_WORDS = {
  seeking: "console.mlo_seeking", forming: "console.mlo_forming",
  apart: "console.mlo_apart", active: "console.mlo_active",
  degraded: "console.mlo_degraded", parallel: "console.mlo_parallel",
};
const MLO_SHORT = {
  active: "console.mlo_short_active", degraded: "console.mlo_short_degraded",
  forming: "console.mlo_short_forming", seeking: "console.mlo_short_seeking",
  apart: "console.mlo_short_apart",
};
const mloIn = (table, state, params) => !state || !state.mlo ? ""
  : Object.prototype.hasOwnProperty.call(table, state.mlo) ? t(table[state.mlo], params) : state.mlo;
const mloShort = (state) => !state || state.mlo === "parallel" ? "" : mloIn(MLO_SHORT, state);
function mloWords(node){
  const state = node.state || {};
  if(state.mlo === "seeking" && state.retry_in)
    return t("console.mlo_seeking_again", {duration: fmtDuration(state.retry_in)});
  if(state.mlo === "apart" && state.apart_ms != null)
    return t("console.mlo_apart_by", {ms: state.apart_ms});
  return mloIn(MLO_WORDS, state);
}

function edgeLabelText(node){
  const quality = node.quality || {}, state = node.state || {};
  const loss = state.loss == null ? quality.loss : state.loss;
  return [node.transport || "?", node.rtt_ms == null ? "" : node.rtt_ms + " ms",
          loss ? t("console.loss_share", {share: Math.round(loss * 100)}) : "",
          mloShort(state), (state.profile || []).join(", ")].filter(Boolean).join(" · ");
}

// The second line of a node holding (or after) more than one link, drawn
// beside the first: what MLO is doing is read off the pair, not off a colour.
function twinLine(from, to, offset, kind, id){
  const dx = to.x - from.x, dy = to.y - from.y;
  const length = Math.hypot(dx, dy) || 1;
  const ox = -dy / length * offset, oy = dx / length * offset;
  return svgEl("line", {x1:from.x + ox, y1:from.y + oy, x2:to.x + ox, y2:to.y + oy,
                        class:"edge twin " + kind, "data-twin":id});
}

// Thickness carries volume: a fat pale line is a busy healthy link.
const graphWeight = (bytes) => Math.min(5, 1.2 + Math.log10(1 + (bytes || 0) / 1024) * 0.7);

function graphSummary(state, size){
  const topology = state.topology || {};
  const direct = (topology.direct || []).length, routed = (topology.routed || []).length;
  // Both are node counts: the map draws one dot per identity, however many
  // links that identity holds. The card's sub-line says so in words.
  const summary = t("console.map_direct_count", {count: direct}) +
    (routed ? " · " + t("console.map_routed_count", {count: routed}) : "");
  if(size.labels) $("map-summary").textContent = summary;
  else $("map-count").textContent = summary;
}

function renderGraph(svg, state, size){
  const topology = state.topology || {}, direct = topology.direct || [], routed = topology.routed || [];
  // Node labels are drawn from ids alone deeper in, so collect the names here.
  MAP_NAMES = {};
  for(const node of direct.concat(routed)) if(node.pseudo) MAP_NAMES[node.id] = node.pseudo;
  // Rebuilt only when the drawing is a different drawing. Replacing the whole
  // SVG every two seconds took the keyboard focus off a node with it, so a node
  // could be tabbed to and never pressed, and a click landing mid-rebuild hit
  // an element that was no longer in the document.
  const shape = graphShape(state, size);
  if(svg.dataset.graphShape === shape){ patchGraph(svg, state, size); return; }
  svg.dataset.graphShape = shape;
  svg.replaceChildren();
  svg.setAttribute("viewBox", "0 0 " + size.w + " " + size.h);
  const grown = size.labels ? mapReported(state) : {nodes:[], edges:[]};
  const centre = {x:size.w / 2, y:size.h / 2}, place = new Map();
  direct.forEach((node, index) => {
    // Half a step off the top, so the centre node's own label has room.
    const step = Math.PI * 2 / Math.max(1, direct.length);
    const angle = step * index - Math.PI / 2 + (direct.length > 1 ? step / 2 : Math.PI / 2);
    place.set(node.id, {x:centre.x + Math.cos(angle) * size.rx,
                        y:centre.y + Math.sin(angle) * size.ry});
  });
  routed.forEach((node, index) => {
    const step = Math.PI * 2 / Math.max(1, routed.length);
    const angle = step * index - Math.PI / 2 + step / 2 + .3;
    place.set(node.id, {x:centre.x + Math.cos(angle) * size.rx2,
                        y:centre.y + Math.sin(angle) * size.ry2});
  });
  // The outer ring, in id order. Sorted rather than laid out by who reported
  // them: a deterministic place is what keeps the map still between two polls,
  // and a node that moves every two seconds is a node nobody can click.
  grown.nodes.forEach((node, index) => {
    const step = Math.PI * 2 / Math.max(1, grown.nodes.length);
    const angle = step * index - Math.PI / 2 + step / 2;
    place.set(node.id, {x:centre.x + Math.cos(angle) * size.rx3,
                        y:centre.y + Math.sin(angle) * size.ry3});
  });
  // Colour carries health beside it: a thin amber line is a link losing probes.
  direct.forEach((node) => {
    const point = place.get(node.id);
    const counters = node.counters || {};
    const health = edgeHealth(node), mlo = (node.state || {}).mlo;
    const line = svgEl("line", {
      x1:centre.x, y1:centre.y, x2:point.x, y2:point.y,
      class:"edge" + (health ? " " + health : ""), "data-edge":node.id,
      "stroke-width":graphWeight((counters.bytes_in || 0) + (counters.bytes_out || 0)).toFixed(2)});
    svg.appendChild(line);
    if(mlo) svg.appendChild(twinLine(centre, point, size.labels ? 5 : 3.5, mlo, node.id));
    if(size.labels){
      // Halfway while there are few: the label then sits clear of the node's
      // own name. With many, the middles crowd the centre (`edgeLabelAt`).
      const label = svgEl("text", Object.assign(
        edgeLabelAt(centre, point, direct.length <= 4 ? .5 : null),
        {class:"elabel", "data-elabel":node.id}));
      label.textContent = edgeLabelText(node);
      svg.appendChild(label);
    }
  });
  routed.forEach((node) => {
    const from = place.get(node.via) || centre, to = place.get(node.id);
    svg.appendChild(svgEl("line", {x1:from.x, y1:from.y, x2:to.x, y2:to.y,
                                   class:"edge routed"}));
    if(size.labels){
      const label = svgEl("text", Object.assign(edgeLabelAt(from, to, .5),
                                                {class:"elabel"}));
      label.textContent = t("console.via", {via: shortId(node.via)});
      svg.appendChild(label);
    }
  });
  // Reported edges, drawn before the dots so a claim never sits on top of
  // something this node measured. Dashed, faint, and labelled with *who said
  // so* rather than with a latency: we did not measure this and must not look
  // as though we had.
  grown.edges.forEach((edge) => {
    const from = place.get(edge.a), to = place.get(edge.b);
    if(!from || !to) return;
    svg.appendChild(svgEl("line", {x1:from.x, y1:from.y, x2:to.x, y2:to.y,
                                   class:"edge reported",
                                   "data-reported":edge.a + "|" + edge.b}));
    if(size.labels){
      const label = svgEl("text", Object.assign(edgeLabelAt(from, to, .5),
                                                {class:"elabel reported"}));
      label.textContent = t("console.said_by", {from: shortId(edge.from)});
      svg.appendChild(label);
    }
  });
  const dot = (id, point, kind, label, caption) => {
    const group = svgEl("g", {class:"node " + kind, tabindex:"0", role:"button",
                              "data-node-id":id, "aria-label":label});
    // An invisible, generous target under the visible dot. A 9px circle is a
    // fine thing to look at and a poor thing to hit — with a finger it is
    // barely a third of what a touch target has to be, and even with a mouse
    // the gap between the circle and its label swallowed clicks.
    group.appendChild(svgEl("circle", {cx:point.x, cy:point.y, class:"hit",
                                       r:Math.max(size.r * 2.2, 18)}));
    group.appendChild(svgEl("circle", {cx:point.x, cy:point.y,
                                       r:kind === "self" ? size.self : size.r}));
    const text = svgEl("text", {x:point.x,
                                y:point.y + (kind === "self" ? size.self + 15 : size.r + 11)});
    text.textContent = kind === "self" ? t("console.map_this_machine")
                                       : nodeLabel(id, (MAP_NAMES[id] || ""));
    group.appendChild(text);
    // A string, even an empty one, means "this node has a caption slot": a link
    // that has no uptime yet gets one anyway, so the value can be written into
    // it later without redrawing the whole map.
    if(typeof caption === "string" && size.labels){
      const under = svgEl("text", {x:point.x, y:point.y + size.r + 22,
                                   class:"elabel", "data-caption":id});
      under.textContent = caption;
      group.appendChild(under);
    }
    svg.appendChild(group);
  };
  direct.forEach((node) => dot(node.id, place.get(node.id), "direct",
                               t("console.map_direct_to", {node: nodeLabel(node.id, node.pseudo)}),
                               upFor(node)));
  routed.forEach((node) => dot(node.id, place.get(node.id), "routed",
                               t("console.map_routed_to",
                                 {node: nodeLabel(node.id, node.pseudo), via: shortId(node.via)}), null));
  grown.nodes.forEach((node) => dot(node.id, place.get(node.id), "reported",
                                    t("console.map_reported_by",
                                      {node: nodeLabel(node.id, node.pseudo), from: shortId(node.from)}),
                                    t("console.reported")));
  dot(state.id, centre, "self", t("console.map_this_machine"));
  if(!direct.length && !routed.length){
    const text = svgEl("text", {x:centre.x, y:centre.y + size.self + 34, class:"lonely"});
    text.setAttribute("fill", "var(--text-faint)");
    text.setAttribute("text-anchor", "middle");
    text.textContent = t("console.no_links_yet");
    svg.appendChild(text);
  }
  graphSummary(state, size);
}

// ---- the expanded map ------------------------------------------------------
// Same data, more of it: the small card answers "am I connected", this answers
// "what is the mesh doing right now".
let MAP_PICK = null;

function paintMap(){
  const dialog = $("map-dialog");
  if(!dialog.open || !STATE) return;
  paintGrow();
  renderGraph($("map-svg"), STATE, GRAPH_BIG);
  // renderGraph resets the viewBox to the whole drawing; whatever the operator
  // had zoomed into has to survive the two-second poll, or the map is unusable
  // as soon as it refreshes under the finger.
  applyMapView();
  const direct = (STATE.topology || {}).direct || [];
  // A pick that no longer exists is dropped — the one deselection a repaint is
  // allowed to make.
  if(MAP_PICK && !direct.some((node) => node.id === MAP_PICK)) MAP_PICK = null;
  // Reported machines get a row of their own, under the links: they are on the
  // drawing, so a panel that listed only what we measured would make half the
  // map unclickable and unexplained.
  const reported = mapReported(STATE).nodes;
  setHTML("map-reported", reported.length ? reported.map((node) =>
    '<div class="map-link" data-link="' + esc(node.id) + '">' +
    '<div class="top"><b>' + esc(nodeLabel(node.id, node.pseudo || "")) + "</b>" +
    badge(t("console.reported")) + overlayBadges(node.id) + "</div>" +
    '<div class="tiny muted">' + esc(t("console.said_by", {from: shortId(node.from)})) + " · " +
    esc(fmtAgo((Date.now() - node.at) / 1000)) + "</div>" +
    '<div class="btn-row"><button class="sm" data-link-details="' + esc(node.id) +
    '">' + esc(t("console.open")) + "</button></div></div>").join("") : "");
  setHTML("map-links", direct.length ? direct.map((node) => {
    const quality = node.quality || {}, counters = node.counters || {};
    // The recent share, the one the line beside it is drawn from: the lifetime
    // one is a different number under the same word.
    const share = (node.state || {}).loss == null ? quality.loss : node.state.loss;
    const loss = share == null ? null : Math.round(share * 100);
    return '<div class="map-link' + (MAP_PICK === node.id ? " on" : "") +
      '" data-link="' + esc(node.id) + '">' +
      '<div class="top"><b>' + esc(nodeLabel(node.id, node.pseudo)) + "</b>" +
      badge(node.transport || "?", "") +
      (loss ? badge(loss + "%", edgeHealth(node) === "failing" ? "danger" : "warn") : "") +
      ((node.state || {}).profile || []).map((name) => badge(name, "")).join("") +
      overlayBadges(node.id) + "</div>" +
      (mloWords(node) ? '<div class="tiny mlo ' +
        ({active: "ok", degraded: "warn"}[(node.state || {}).mlo] || "muted") +
        '">' + esc(t("console.multi_link", {state: mloWords(node)})) + "</div>" : "") +
      '<div class="tiny muted">' +
      esc(node.rtt_ms == null ? t("console.not_measured_yet") : node.rtt_ms + " ms" +
        (quality.jitter_ms ? " ±" + quality.jitter_ms : "")) +
      " · " + fmtBytes((counters.bytes_in || 0) + (counters.bytes_out || 0)) +
      (node.since ? " · " + esc(upFor(node)) : "") + "</div>" +
      (node.remote ? '<div class="tiny muted mono truncate">' + esc(node.remote) + "</div>" : "") +
      sparkHTML(quality.samples_ms, {width:240, height:22}) +
      '<div class="btn-row"><button class="sm" data-link-details="' + esc(node.id) +
      '">' + esc(t("console.open")) + "</button></div></div>";
  }).join("") : emptyHTML(t("console.no_links_yet"), t("console.they_show_here")));
  highlightEdge();
  revealPick();
}

// ---- what fleet knows, and what it can reach -------------------------------
// Asked of **fleet and only fleet**, deliberately: growing the map means
// driving another machine's console, which is remote management under another
// name. When that is something other apps may offer, this is the line that
// changes — and the page will not have to, because it already renders whatever
// words it is handed.
let MAP_TARGETS = [], MAP_OVERLAY = {};
// How often the open map asks fleet for what the machines are reporting. Well
// inside the freshness window fleet keeps (`fleet_links.FRESH_FOR`), so what is
// on screen is never something no machine has confirmed.
const MAP_LINKS_EVERY = 5000;

async function askFleet(op, args){
  try{
    const answer = await CHANNEL.call("apps.call",
      {app:"fleet", op, args: args || {}});
    return (answer || {}).result || {};
  }catch(_){ return {}; }          // no fleet, or it is not running: no map
}

async function loadMapExtras(){
  const at = CONTEXT.epoch;
  const [targets, overlay] = await Promise.all([askFleet("map_targets"),
                                                askFleet("map_overlay")]);
  if(CONTEXT.epoch !== at) return;
  MAP_TARGETS = targets.targets || [];
  MAP_OVERLAY = overlay.nodes || {};
  paintGrow();
}

// The live half, on its own cadence while the map is open. Asking is also how
// this console says somebody is looking, which is what keeps the machines
// pushing — so a map left open stays current, and a map nobody has open stops
// costing anything within seconds of being closed.
let MAP_LINKS_TIMER = null;

async function refreshMapLinks(){
  if(!$("map-dialog").open) return;
  const at = CONTEXT.epoch;
  const answer = await askFleet("map_links");
  if(CONTEXT.epoch !== at) return;
  if(answer && Array.isArray(answer.edges)) MAP_LINKS = answer;
  if(STATE) paintMap();
}

function watchMapLinks(on){
  clearInterval(MAP_LINKS_TIMER);
  MAP_LINKS_TIMER = null;
  if(!on) return;
  refreshMapLinks();
  MAP_LINKS_TIMER = setInterval(refreshMapLinks, MAP_LINKS_EVERY);
}

function paintGrow(){
  const block = $("map-grow");
  const may = MAP_LINKS.may_ask || [];
  block.hidden = may.length === 0 && MAP_TARGETS.length === 0;
  if(block.hidden) return;
  const fresh = new Map((MAP_LINKS.sources || []).map((row) => [row.id, row]));
  const following = new Set(MAP_LINKS.following || []);
  setHTML("map-grow-list", may.map((id) => {
    const target = MAP_TARGETS.find((row) => row.id === id) || {};
    const name = nodeLabel(id, target.label || target.pseudo);
    const said = fresh.get(id);
    // Three states and they are different things: it is telling us its links
    // now, it has been asked and has not answered, or it never granted this.
    const state = said
      ? badge(plural(said.links, "link") + " · " + fmtAgo(said.age), "ok")
      : (following.has(id) ? badge(t("console.map_waiting"), "warn") : badge(t("console.map_not_asked")));
    return '<div class="row"><span class="grow truncate">' + esc(name) + "</span>" +
      state + "</div>";
  }).join("") || '<p class="tiny muted">' + esc(t("console.map_nobody_granted")) + "</p>");
}

$("map-grow-clear").addEventListener("click", async (event) => {
  await withBusy(event.target, async () => {
    try{
      await apiJson("/api/fleet/links-forget", "POST", {});
      MAP_LINKS = {edges:[], nodes:[], sources:[], following:[],
                   may_ask: MAP_LINKS.may_ask || []};
      if(STATE) paintMap();
      // Said plainly, because it is what happens: the machines are still
      // following, so anything still true comes back within seconds.
      toast(t("console.dropped_whatever_is_still_true_will"));
    }catch(_){ toast(t("console.that_could_not_be_dropped"), "danger"); }
  });
});

// What an app says about a node, rendered in the app's own words. The map holds
// no idea of what `managed` or a log policy means — which is what makes this the
// shape a second app could fill without this file changing.
function overlayBadges(id){
  const row = MAP_OVERLAY[id];
  if(!row || !(row.badges || []).length) return "";
  return row.badges.map((word) => badge(word, row.tone || "")).join("");
}

// The drawing and the list are one selection, so picking on either has to bring
// the other into view — otherwise clicking a node on the map appears to do
// nothing when its row is below the fold.
function revealPick(){
  if(!MAP_PICK) return;
  const row = document.querySelector('[data-link="' + CSS.escape(MAP_PICK) + '"]');
  if(row) row.scrollIntoView({block:"nearest"});
}
function highlightEdge(){
  $$("#map-svg [data-edge]").forEach((edge) =>
    edge.classList.toggle("on", edge.dataset.edge === MAP_PICK));
  $$("#map-svg [data-node-id]").forEach((node) =>
    node.classList.toggle("picked", node.dataset.nodeId === MAP_PICK));
}
// ---- panning and zooming the map -------------------------------------------
// The viewBox *is* the camera: moving it pans, shrinking it zooms, and every
// label and stroke stays crisp because nothing is rasterised. Null means "the
// whole drawing", which is what a fresh open and the fit button both give.
let MAP_VIEW = null;
// Fitted with a margin: labels are drawn outside their circle, and a box that
// ends exactly at the outermost node cuts the captions on the rim in half.
const MAP_FIT = {x:-60, y:-24, w:GRAPH_BIG.w + 120, h:GRAPH_BIG.h + 48};
const MAP_MIN_W = MAP_FIT.w / 10, MAP_MAX_W = MAP_FIT.w;
const MAP_ASPECT = MAP_FIT.h / MAP_FIT.w;

function mapView(){
  return MAP_VIEW || MAP_FIT;
}
function applyMapView(){
  const svg = $("map-svg"), view = mapView();
  svg.setAttribute("viewBox", view.x + " " + view.y + " " + view.w + " " + view.h);
  $("map-fit").disabled = MAP_VIEW === null;
  // How many drawing units one screen pixel is worth right now. Labels are
  // sized from it, so a name stays the same size on screen whatever the zoom
  // and whatever the screen: zooming in spreads the mesh out instead of
  // inflating the text, and a phone gets readable labels at the fitted view
  // rather than the 4px it would get from a fixed size in a 1020-wide box.
  const rect = svg.getBoundingClientRect();
  const unit = rect.width ? Math.max(view.w / rect.width, view.h / rect.height) : 1;
  svg.style.setProperty("--map-unit", unit.toFixed(3));
  // Level of detail. Readable labels and a whole mesh on a 344px-wide phone are
  // not both possible, and shrinking the text until it fits produces neither.
  // So the drawing drops detail as it zooms out — captions first, then names —
  // and gives it back on the way in, which is what a map does.
  svg.classList.toggle("lod-2", unit > 1.6);
  svg.classList.toggle("lod-3", unit > 2.6);
  $("map-hint").textContent = t(unit > 2.6
    ? "console.zoom_in_for_names" : "console.drag_to_move_pinch_or_scroll_to_zoom");
}
// The SVG letterboxes itself inside its box (xMidYMid meet), so screen-to-user
// has to account for the bars as well as the scale.
function mapFrame(view){
  const rect = $("map-svg").getBoundingClientRect();
  const scale = Math.min(rect.width / view.w, rect.height / view.h) || 1;
  return {rect, scale,
          padX:(rect.width - view.w * scale) / 2,
          padY:(rect.height - view.h * scale) / 2};
}
function mapPoint(clientX, clientY){
  const view = mapView(), frame = mapFrame(view);
  return {x:view.x + (clientX - frame.rect.left - frame.padX) / frame.scale,
          y:view.y + (clientY - frame.rect.top - frame.padY) / frame.scale};
}
// Zoom about a fixed point: whatever was under the cursor (or between the two
// fingers) stays under it, which is the only zoom that does not feel random.
function zoomMapTo(width, anchor, clientX, clientY){
  const w = Math.min(MAP_MAX_W, Math.max(MAP_MIN_W, width));
  const h = w * MAP_ASPECT;
  const frame = mapFrame({x:0, y:0, w, h});
  // All the way out is the fitted view, not a camera that happens to be that
  // wide: zooming out fully is how you ask for "show me everything again".
  MAP_VIEW = w >= MAP_MAX_W ? null
    : {x:anchor.x - (clientX - frame.rect.left - frame.padX) / frame.scale,
       y:anchor.y - (clientY - frame.rect.top - frame.padY) / frame.scale, w, h};
  applyMapView();
}
function zoomMapBy(factor){
  const view = mapView(), rect = $("map-svg").getBoundingClientRect();
  const cx = rect.left + rect.width / 2, cy = rect.top + rect.height / 2;
  zoomMapTo(view.w / factor, mapPoint(cx, cy), cx, cy);
}

const MAP_PTR = new Map();       // live pointers, so a pinch can be told from a drag
let MAP_PINCH = null, MAP_MOVED = 0;
// Capturing the pointer is what makes a drag survive leaving the element — and
// it also retargets the `click` that follows onto the capturing element. So the
// node under the finger is remembered here, at press time, or clicking a node
// on the map reaches the SVG and never the node.
let MAP_DOWN_ON = null;

function mapPointerDown(event){
  MAP_PTR.set(event.pointerId, {x:event.clientX, y:event.clientY});
  MAP_DOWN_ON = (event.target.closest && event.target.closest("[data-node-id]")) || null;
  $("map-svg").setPointerCapture(event.pointerId);
  MAP_MOVED = 0;
  if(MAP_PTR.size === 2){
    const [a, b] = [...MAP_PTR.values()];
    MAP_PINCH = {span:Math.hypot(a.x - b.x, a.y - b.y) || 1,
                 width:mapView().w,
                 anchor:mapPoint((a.x + b.x) / 2, (a.y + b.y) / 2)};
  }
  $("map-svg").classList.add("grabbing");
}
function mapPointerMove(event){
  const last = MAP_PTR.get(event.pointerId);
  if(!last) return;
  const dx = event.clientX - last.x, dy = event.clientY - last.y;
  MAP_PTR.set(event.pointerId, {x:event.clientX, y:event.clientY});
  MAP_MOVED += Math.abs(dx) + Math.abs(dy);
  if(MAP_PTR.size >= 2 && MAP_PINCH){
    const [a, b] = [...MAP_PTR.values()];
    const span = Math.hypot(a.x - b.x, a.y - b.y) || 1;
    zoomMapTo(MAP_PINCH.width * (MAP_PINCH.span / span), MAP_PINCH.anchor,
              (a.x + b.x) / 2, (a.y + b.y) / 2);
    return;
  }
  const view = mapView(), frame = mapFrame(view);
  MAP_VIEW = {x:view.x - dx / frame.scale, y:view.y - dy / frame.scale,
              w:view.w, h:view.h};
  applyMapView();
}
function mapPointerUp(event){
  MAP_PTR.delete(event.pointerId);
  if(MAP_PTR.size < 2) MAP_PINCH = null;
  if(!MAP_PTR.size) $("map-svg").classList.remove("grabbing");
}

$("map-svg").addEventListener("pointerdown", mapPointerDown);
$("map-svg").addEventListener("pointermove", mapPointerMove);
$("map-svg").addEventListener("pointerup", mapPointerUp);
$("map-svg").addEventListener("pointercancel", mapPointerUp);
// Not passive: a scroll over the map has to zoom the map, not the sheet.
$("map-svg").addEventListener("wheel", (event) => {
  event.preventDefault();
  const factor = Math.exp(-event.deltaY * (event.deltaMode === 1 ? .03 : .0015));
  zoomMapTo(mapView().w / factor, mapPoint(event.clientX, event.clientY),
            event.clientX, event.clientY);
}, {passive:false});
$("map-svg").addEventListener("dblclick", () => { MAP_VIEW = null; applyMapView(); });
$("map-in").addEventListener("click", () => zoomMapBy(1.5));
$("map-out").addEventListener("click", () => zoomMapBy(1 / 1.5));
$("map-fit").addEventListener("click", () => { MAP_VIEW = null; applyMapView(); });
$("map-dialog").addEventListener("keydown", (event) => {
  if(event.key === "+" || event.key === "=") zoomMapBy(1.5);
  else if(event.key === "-") zoomMapBy(1 / 1.5);
  else if(event.key === "0"){ MAP_VIEW = null; applyMapView(); }
  else return;
  event.preventDefault();
});

$("map-open").addEventListener("click", () => {
  MAP_VIEW = null;
  $("map-dialog").showModal();
  paintMap();
  // Read when the map is opened, not on the cadence: what fleet can reach and
  // what it knows are two local questions, and a map nobody is looking at
  // should cost nothing at all.
  loadMapExtras();
  watchMapLinks(true);
});
$("map-close").addEventListener("click", () => $("map-dialog").close());
// Closed by the button, by Escape, or by the dialog being dismissed: the one
// place all three end up, so the machines stop being asked whichever way the
// operator left.
$("map-dialog").addEventListener("close", () => watchMapLinks(false));
$("map-links").addEventListener("click", (event) => {
  const details = event.target.closest("[data-link-details]");
  if(details){ openNode(details.dataset.linkDetails); return; }
  const row = event.target.closest("[data-link]");
  if(!row) return;
  MAP_PICK = MAP_PICK === row.dataset.link ? null : row.dataset.link;
  paintMap();
});
$("map-svg").addEventListener("click", (event) => {
  // A pan that happens to end on a node is not a click on it.
  if(MAP_MOVED > 6) return;
  const node = MAP_DOWN_ON ||
    (event.target.closest && event.target.closest("[data-node-id]"));
  if(!node) return;
  const id = node.dataset.nodeId;
  // Selecting, not opening: the details are one button away in the row this
  // highlights, and a dialog over the map hides the thing being explored.
  MAP_PICK = MAP_PICK === id ? null : id;
  paintMap();
});
$("graph").addEventListener("click", (event) => {
  const node = event.target.closest && event.target.closest("[data-node-id]");
  if(node){ openNode(node.dataset.nodeId); return; }
  // Clicking the card itself is the obvious way to ask for a bigger one.
  $("map-open").click();
});
$("graph").addEventListener("keydown", (event) => {
  if(!["Enter", " "].includes(event.key)) return;
  const node = event.target.closest("[data-node-id]");
  if(node){ openNode(node.dataset.nodeId); event.preventDefault(); }
});
// Whatever a map held was said to the machine we were on.
SCREENS["map"] = {forget(){
  MAP_LINKS = {edges:[], nodes:[], sources:[], following:[], may_ask:[]};
  MAP_TARGETS = []; MAP_OVERLAY = {}; MAP_NAMES = {}; MAP_PICK = null;
}};
"""
