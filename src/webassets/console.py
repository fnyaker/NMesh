"""
Console page (/).

Four screens and one more: Home says how this machine is doing, Machines who it
is connected to, Apps what runs on it, Settings the few choices a person makes.
Advanced holds everything else, and shows in expert mode. Every screen is a
route, so it can be linked to, bookmarked and reached with the Back button.

This file is the frame: the markup around the screens, reading the node, moving
from one machine to another. A screen is one file (`console_home.py`,
`console_machines.py`…) with its markup and its script; it registers itself in
`SCREENS` with what it draws and what it reads when it is opened, and nothing
of it runs while another one is on show.
"""

from . import (console_apps, console_config, console_developer, console_diagnostics,
               console_home, console_join, console_machines, console_map,
               console_network, console_publishing, console_settings, console_trust, ui)

_ADVANCED = (("network", "console.adv_network", "Network", console_network.HTML),
             ("trust", "console.adv_trust", "Trust", console_trust.HTML),
             ("publishing", "console.adv_publishing", "Publishing", console_publishing.HTML),
             ("config", "console.configuration", "Configuration", console_config.HTML),
             ("diagnostics", "console.diagnostics", "Diagnostics", console_diagnostics.HTML),
             ("developer", "console.adv_developer", "Developer", console_developer.HTML))

_ADVANCED_TABS = "\n".join(
    f'        <button role="tab" data-subtab="{name}" aria-selected="false" data-i18n="{key}">{word}</button>'
    for name, key, word, _html in _ADVANCED)
_ADVANCED_VIEWS = "\n".join(
    f'      <div data-sub="{name}" class="stack" hidden>\n{html}      </div>'
    for name, _key, _word, html in _ADVANCED)

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#f6f8fa" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0a0e13" media="(prefers-color-scheme: dark)">
<title data-i18n="console.nmesh_console">NMesh Console</title>
<script src="/theme.js"></script>
<script src="/i18n.js"></script>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/style.css">
</head>
<body data-app-name="NMesh Console" data-ctx-stays>

<div id="login" class="gate">
  <form id="login-form">
    <div class="mark" aria-hidden="true" data-i18n="console.nm">NM</div>
    <div>
      <p class="eyebrow" data-i18n="console.nmesh_console">NMesh Console</p>
      <h1 data-i18n="console.unlock_this_node">Open the console of this machine</h1>
    </div>
    <p class="muted small" data-i18n="console.the_password_is_checked_on_this">The machine that shows this page checks the password. It opens everything, restarting and updating included.</p>
    <label class="field"><span data-i18n="console.console_password">Console password</span>
      <input id="password" type="password" autocomplete="current-password" autofocus>
    </label>
    <button type="submit" class="primary wide" data-i18n="console.open_console">Open console</button>
    <p id="login-error" class="msg error" role="alert"></p>
  </form>
</div>

<a class="skip" href="#main" data-i18n="console.skip_to_content">Skip to content</a>
<div id="shell" class="shell hidden">
  <aside class="rail">
    <a class="brand" href="/"><span class="mark" aria-hidden="true" data-i18n="console.nm">NM</span>
      <span><b>NMesh</b><span data-i18n="console.console">Console</span></span></a>
    <nav id="nav" class="nav" role="tablist" aria-label="Console sections" data-i18n-attr="aria-label:console.console_sections">
      <button role="tab" data-tab="home" data-label="Home" aria-label="Home" aria-controls="panel-home" aria-selected="true" data-i18n-attr="data-label:console.home;aria-label:console.home"><span class="lbl" data-i18n="console.home">Home</span></button>
      <button role="tab" data-tab="machines" data-label="Machines" aria-label="Machines" aria-controls="panel-machines" aria-selected="false" data-i18n-attr="data-label:console.machines;aria-label:console.machines"><span class="lbl" data-i18n="console.machines">Machines</span><span id="nav-peers" class="tail"></span></button>
      <button role="tab" data-tab="apps" data-label="Apps" aria-label="Apps" aria-controls="panel-apps" aria-selected="false" data-i18n-attr="data-label:console.apps;aria-label:console.apps"><span class="lbl" data-i18n="console.apps">Apps</span></button>
      <button role="tab" data-tab="settings" data-label="Settings" aria-label="Settings" aria-controls="panel-settings" aria-selected="false" data-i18n-attr="data-label:console.settings;aria-label:console.settings"><span class="lbl" data-i18n="console.settings">Settings</span></button>
      <button role="tab" class="expert-tab" data-tab="advanced" data-label="Advanced" aria-label="Advanced" aria-controls="panel-advanced" aria-selected="false" data-i18n-attr="data-label:console.advanced;aria-label:console.advanced"><span class="lbl" data-i18n="console.advanced">Advanced</span></button>
      <p class="eyebrow nav-label" data-i18n="console.applications">Apps</p>
      <div id="app-links"></div>
    </nav>
    <div class="rail-foot">
      <div class="rail-state"><span id="rail-dot" class="dot"></span><span id="rail-text" data-i18n="console.connecting">Connecting…</span></div>
      <label class="check rail-switch"><input type="checkbox" role="switch" data-expert-toggle>
        <span data-i18n="console.expert_mode">Expert mode</span></label>
      <button id="logout" class="ghost wide" data-i18n="console.sign_out">Sign out</button>
    </div>
  </aside>

  <main id="main">
    <header class="topbar">
      <div class="who">
        <span class="badge" id="node-state">…</span>
        <button id="self-node" class="ghost sm mono" title="Show this machine's details" data-i18n-attr="title:console.show_this_machine_s_details"></button>
      </div>
      <label class="ctx-pick" id="ctx-pick" hidden><span class="sr-only" data-i18n="console.machine_being_managed">Machine being managed</span>
        <select id="ctx-node"></select></label>
      <span class="grow"></span>
      <div id="refresh" class="refresh">
        <i id="refresh-live" class="live" aria-hidden="true"></i>
        <label class="sr-only" for="refresh-secs" data-i18n="console.how_often_the_changing_numbers_are">How often the changing numbers are re-read, in seconds (0 turns it off)</label>
        <input id="refresh-secs" type="number" min="0" max="30" step="1" inputmode="numeric">
        <span class="unit" aria-hidden="true">s</span>
        <label class="sr-only" for="refresh-pick" data-i18n="console.auto_refresh">Auto-refresh</label>
        <select id="refresh-pick">
          <option value="0" data-i18n="console.off">Off</option>
          <option value="1">1s</option>
          <option value="2">2s</option>
          <option value="5">5s</option>
          <option value="10">10s</option>
          <option value="30">30s</option>
        </select>
        <button id="refresh-now" class="icon sm" aria-label="Refresh now" title="Refresh now" data-i18n-attr="aria-label:console.refresh_now;title:console.refresh_now">⟳</button>
      </div>
      <button id="palette-open" class="ghost sm"><span data-i18n="common.search">Search</span> <span class="kbd">⌘K</span></button>
      <button id="theme-toggle" class="icon" aria-label="Switch theme" data-i18n-attr="aria-label:console.switch_theme"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 14.8A8.6 8.6 0 0 1 9.2 3.5a8.6 8.6 0 1 0 11.3 11.3Z"/></svg></button>
      <div class="menu-wrap more-wrap">
        <button class="icon" data-menu="more" aria-haspopup="true" aria-expanded="false"
                aria-label="More" data-i18n-attr="aria-label:console.more">⋯</button>
        <div id="more" class="menu" role="region" hidden aria-label="More" data-i18n-attr="aria-label:console.more">
          <div class="menu-head"><span class="grow" data-i18n="ui.this_machine">This machine</span>
            <span class="row"><i id="more-dot" class="dot"></i>
              <span id="more-state" class="muted" data-i18n="console.connecting">Connecting…</span></span></div>
          <button class="item" id="more-search" data-menu-close data-i18n="console.search_commands">Search &amp; commands</button>
          <label class="item check"><input type="checkbox" role="switch" data-expert-toggle>
            <span data-i18n="console.expert_mode">Expert mode</span></label>
          <div id="more-apps"></div>
          <div class="sep"></div>
          <button class="item" id="more-logout" data-menu-close data-i18n="console.sign_out">Sign out</button>
        </div>
      </div>
    </header>

""" + ui.CTX_BAR + """
    <div id="standing-bar" class="standing-bar" role="status" hidden>
      <span><b id="standing-head"></b> <span id="standing-what" class="what"></span></span>
      <button id="standing-go" class="sm" data-i18n="console.add_a_machine">Add a machine</button>
    </div>
    <div id="restart-bar" class="standing-bar warn" role="status" hidden>
      <span><b data-i18n="console.restart_needed">Restart needed.</b> <span id="restart-what" class="what"></span></span>
      <button id="restart-go" class="sm" data-i18n="console.restart">Restart</button>
    </div>
    <div id="return-bar" class="standing-bar warn" role="status" hidden>
      <span id="return-what"></span>
    </div>

    <section id="panel-home" class="content panel" role="tabpanel" data-panel="home">
""" + console_home.HTML + """    </section>

    <section id="panel-machines" class="content panel" role="tabpanel" data-panel="machines" hidden>
""" + console_machines.HTML + """
      <div data-sub="add" class="stack" hidden>
""" + console_machines.ADD_HTML + """
        <!-- One block, taken whole from its own file: see `console_join.py`. -->
        <div id="join-block" class="stack">
""" + console_join.HTML + """        </div>
      </div>
    </section>

    <section id="panel-apps" class="content panel" role="tabpanel" data-panel="apps" hidden>
""" + console_apps.HTML + """    </section>

    <section id="panel-settings" class="content panel" role="tabpanel" data-panel="settings" hidden>
""" + console_settings.HTML + """    </section>

    <section id="panel-advanced" class="content panel" role="tabpanel" data-panel="advanced" hidden>
      <div class="page-head">
        <div class="grow"><h1 data-i18n="console.advanced">Advanced</h1>
          <p class="lede" data-i18n="console.adv_lede">Everything else this machine shows and lets you set. None of it is needed day to day.</p></div>
      </div>
      <nav class="subnav" role="tablist" aria-label="Advanced sections" data-i18n-attr="aria-label:console.adv_sections">
""" + _ADVANCED_TABS + """
      </nav>
""" + _ADVANCED_VIEWS + """
    </section>
  </main>
</div>

<dialog id="node-dialog" class="wide" aria-labelledby="node-dialog-title">
  <div class="sheet">
    <header class="sheet-head"><h2 id="node-dialog-title" data-i18n="node.node">Machine</h2>
      <button id="node-dialog-close" class="icon" aria-label="Close" data-i18n-attr="aria-label:common.close"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></header>
    <!-- The whole body is the shared node view — the same one /node serves. -->
    <div class="sheet-body"><div id="node-detail"></div></div>
  </div>
</dialog>
""" + console_map.DIALOG + """
<dialog id="modal" aria-labelledby="modal-title">
  <div class="sheet">
    <header class="sheet-head"><h2 id="modal-title"></h2>
      <button id="modal-close" class="icon" aria-label="Close" data-i18n-attr="aria-label:common.close"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></header>
    <div id="modal-body" class="sheet-body"></div>
  </div>
</dialog>

<dialog id="perm-dialog" class="wide" aria-labelledby="perm-title">
  <div class="sheet">
    <header class="sheet-head"><h2 id="perm-title" data-i18n="console.permissions">Permissions</h2>
      <button id="perm-close" class="icon" aria-label="Close" data-i18n-attr="aria-label:common.close"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></header>
    <div class="sheet-body stack">
      <p id="perm-intro" class="muted small"></p>
      <div id="perm-body" class="perm-list"></div>
      <p id="perm-msg" class="msg"></p>
      <div id="perm-secret" class="copyable" hidden>
        <code id="perm-secret-text" class="mono secret"></code>
        <button id="perm-secret-copy" class="sm" data-i18n="common.copy">Copy</button>
      </div>
    </div>
    <footer class="sheet-foot">
      <button id="perm-token" hidden data-i18n="console.connector_token">Connector token</button>
      <button id="perm-forget" class="danger" hidden data-i18n="console.forget_this_app">Forget this app</button>
      <span class="grow"></span>
      <button id="perm-done" class="primary" data-i18n="console.done">Done</button>
    </footer>
  </div>
</dialog>

<dialog id="confirm-dialog" aria-labelledby="confirm-title">
  <div class="sheet">
    <header class="sheet-head"><h2 id="confirm-title"></h2></header>
    <div class="sheet-body"><div id="confirm-body"></div></div>
    <footer class="sheet-foot">
      <button id="confirm-cancel" data-i18n="common.cancel">Cancel</button>
      <button id="confirm-ok" class="primary" data-i18n="console.confirm">Confirm</button>
    </footer>
  </div>
</dialog>

<dialog id="palette" class="palette" aria-label="Command palette" data-i18n-attr="aria-label:console.command_palette">
  <div class="sheet">
    <input id="palette-input" type="text" placeholder="Jump to a section, or run an action…"
           autocomplete="off" spellcheck="false" aria-controls="palette-list" data-i18n-attr="placeholder:console.jump_to_a_section_or_run_an_action">
    <div id="palette-list" class="list" role="listbox"></div>
  </div>
</dialog>

<div id="toasts" class="toasts" role="status" aria-live="polite"></div>
<script src="/app.js"></script>
</body>
</html>
"""


# Only what is genuinely this page's: the drawings, the log, and the app tiles.
# Everything else comes from the design system — if something here starts to look
# reusable, it belongs in `ui.py`, not in a second copy.
CONSOLE_PAGE_CSS = """
#chart{width:100%;height:236px;display:block}
/* The live figures sit in the legend, each in a box as wide as its widest
   reading: a rate that grows a digit must not shove its neighbour along, and a
   header badge that did exactly that wrapped the card a line taller. */
.chart-legend{display:flex;flex-wrap:wrap;gap:var(--s-2) var(--s-5);color:var(--text-muted)}
.chart-legend .row{gap:var(--s-2)}
.chart-legend b{display:inline-block;min-width:10ch;font-weight:600;color:var(--text)}
.rail-switch{padding-inline:var(--s-2);font-size:var(--fs-xs);color:var(--text-muted)}
.menu .item.check{display:flex;align-items:center;gap:var(--s-2);margin:0}
.power-text{font-size:var(--fs-sm);color:var(--text);min-height:3em}
/* The node's own log, live. A grid per line so the columns hold while the
   message wraps; capped in height, and scrolled by the page only while the
   reader is already at the end. */
.logview{max-height:62vh;min-height:220px;overflow:auto;font:var(--fs-xs)/1.55 var(--mono);
  background:var(--surface-2);border:1px solid var(--border);border-radius:var(--r-md);
  padding:var(--s-2) var(--s-3)}
.logview .ll{display:grid;grid-template-columns:96px 44px minmax(64px,140px) minmax(0,1fr);
  gap:var(--s-3);padding:1px 0;border-bottom:1px solid var(--border)}
.logview .ll:last-child{border-bottom:0}
.logview .ll time,.logview .ll .src{color:var(--text-muted);white-space:nowrap;overflow:hidden;
  text-overflow:ellipsis}
.logview .ll .lvl{font-weight:700;text-transform:uppercase;color:var(--text-muted)}
.logview .ll.warn .lvl{color:var(--warn)}
.logview .ll.error .lvl{color:var(--danger)}
.logview .ll.error .msg{color:var(--danger)}
.logview .ll .msg{white-space:pre-wrap;word-break:break-word}
.logview .ll .fields{color:var(--text-muted)}
.logview .gap{color:var(--warn);padding:var(--s-1) 0;font-style:italic}
.logview .empty{font-family:var(--font)}
@media (max-width:640px){
  .logview .ll{grid-template-columns:64px minmax(0,1fr)}
  .logview .ll .lvl,.logview .ll .src{display:none}
}
/* A node's own links, unfolded under it: indented, quieter, and not clickable
   as a row — the node above is the thing you open. */
.link-row>td:first-child{white-space:nowrap}
/* The fold button and the name share a line inside the cell, never as the
   cell: a `td` set to flex stops being a table cell, keeps its own height, and
   its border and text no longer line up with the rest of the row. */
.link-row .cell-row{display:inline-flex;align-items:center;gap:var(--s-2);vertical-align:middle}
.link-row .fold{width:20px;min-height:20px;font-size:var(--fs-xs);flex:none}
.link-row[data-inner]{background:var(--surface-2)}
.link-row[data-inner]>td{color:var(--text-muted)}
.link-in{display:inline-block;width:14px;border-left:1px solid var(--border-strong);
  border-bottom:1px solid var(--border-strong);height:8px;margin-right:var(--s-2)}
.dot.in{background:var(--accent)}
.dot.out{background:var(--warn)}
/* Each card keeps its own height: stretching the shorter one left a hole under
   the graph, and growing the canvas to fill it fed back into the row height. */
#panel-home .split,#panel-advanced .split{align-items:start}
#graph{width:100%;height:auto;max-height:260px}
#map-svg{width:100%;height:100%;min-height:320px}
#graph.clickable{cursor:zoom-in}
.mesh-graph .edge{stroke:var(--border-strong);stroke-width:1.5}
.mesh-graph .edge.routed{stroke-dasharray:3 4;opacity:.75}
.mesh-graph .node circle{stroke:var(--surface);stroke-width:2;transition:r var(--speed) var(--ease)}
.mesh-graph .node circle.hit{fill:transparent;stroke:none;transition:none}
.mesh-graph .node.direct circle:not(.hit){fill:var(--accent)}
.mesh-graph .node.routed circle:not(.hit){fill:var(--warn)}
/* A claim, drawn as one: hollow, faint, dashed. Nothing this node measured
   looks like this, which is the whole point of the layer. */
.mesh-graph .edge.reported{stroke-dasharray:2 5;opacity:.5;stroke-width:1}
.mesh-graph .node.reported circle:not(.hit){fill:none;stroke:var(--text-faint);
  stroke-dasharray:2 3}
.mesh-graph .node.reported text{fill:var(--text-faint)}
.mesh-graph .node.self circle:not(.hit){fill:var(--text)}
.mesh-graph .node.self text{fill:var(--text);font-weight:700}
/* Labels sit over the edges: painting the stroke first gives each one a halo of
   the card's own background, so nothing has to be moved out of the way. */
.mesh-graph .node text{font:600 9px var(--font);fill:var(--text-muted);text-anchor:middle;
  paint-order:stroke;stroke:var(--surface);stroke-width:3px;stroke-linejoin:round}
.mesh-graph .node{cursor:pointer}
.mesh-graph .node:hover circle:not(.hit),
.mesh-graph .node:focus-visible circle:not(.hit){r:13}
.mesh-graph .node:focus-visible{outline:none}
.mesh-graph .node:focus-visible circle:not(.hit){stroke:var(--ring);stroke-width:2.5}

#map-svg{width:100%;height:100%;min-height:0;flex:1 1 auto;
  /* The browser's own pan/zoom would fight the drag handler for the same
     gesture, and on a phone it wins. This map does its own. */
  touch-action:none;cursor:grab;user-select:none}
#map-svg.grabbing{cursor:grabbing}
.map-body{display:grid;grid-template-columns:minmax(0,1fr) 280px;gap:var(--s-4);
  padding:var(--s-4);overflow:hidden;flex:1 1 auto}
.map-canvas{position:relative;display:flex;min-width:0;min-height:0;overflow:hidden;
  border:1px solid var(--border);border-radius:var(--r-md);background:var(--surface)}
.map-zoom{position:absolute;right:var(--s-3);bottom:var(--s-3);display:flex;
  flex-direction:column;gap:2px;padding:2px;background:var(--surface);
  border:1px solid var(--border);border-radius:var(--r-md);box-shadow:var(--shadow-1)}
.map-zoom button{width:30px;min-height:30px}
#transport-blocks [data-view-panel]{display:flex;flex-direction:column;gap:var(--s-4)}
#transport-blocks [data-facts]:empty{display:none}
#transport-blocks h3{margin-bottom:calc(-1 * var(--s-2))}
.map-hint{position:absolute;left:var(--s-3);bottom:var(--s-3);pointer-events:none}
.map-side{overflow-y:auto;min-height:0;border-left:1px solid var(--border);
  padding-left:var(--s-4)}
.map-legend .dot.self{background:var(--text)}
.map-legend .dot.direct{background:var(--accent)}
.map-legend .dot.routed{background:var(--warn)}
.map-legend .dot.reported{background:transparent;border:1px dashed var(--text-faint)}
.map-grow{border-top:1px solid var(--border);padding-top:var(--s-3);margin-top:var(--s-3)}
.map-grow .row{gap:var(--s-2)}
.map-link{border:1px solid var(--border);border-radius:var(--r-md);padding:var(--s-2) var(--s-3);
  cursor:pointer;font-size:var(--fs-sm);background:var(--surface)}
.map-link:hover,.map-link.on{border-color:var(--accent);background:var(--accent-soft)}
.map-link .top{display:flex;gap:var(--s-2);align-items:baseline}
.map-link .top b{font-family:var(--mono);font-size:var(--fs-xs);flex:1 1 auto;min-width:0;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.mesh-graph .edge.lossy{stroke:var(--warn)}
.mesh-graph .edge.failing{stroke:var(--danger);stroke-dasharray:6 3}
/* The second line of a node with more than one link, one style per thing MLO
   can be doing: a bundle carrying is a solid pair, the rest are drafts of one. */
.mesh-graph .edge.twin{stroke-width:1.3;pointer-events:none}
.mesh-graph .edge.twin.active{stroke:var(--accent)}
.mesh-graph .edge.twin.degraded{stroke:var(--warn);stroke-dasharray:5 3}
.mesh-graph .edge.twin.forming{stroke:var(--accent);stroke-dasharray:4 4;opacity:.7}
.mesh-graph .edge.twin.seeking{stroke:var(--text-faint);stroke-dasharray:1 4;
  stroke-linecap:round}
.mesh-graph .edge.twin.parallel,.mesh-graph .edge.twin.apart{stroke:var(--border-strong)}
#map-svg .edge.twin{vector-effect:non-scaling-stroke}
.map-link .mlo.ok{color:var(--ok)}
.map-link .mlo.warn{color:var(--warn)}
.map-legend .seg{display:inline-block;width:18px;height:0;border-top:2px solid var(--border-strong)}
.map-legend .seg.lossy{border-top-color:var(--warn)}
.map-legend .seg.failing{border-top:2px dashed var(--danger)}
.map-legend .seg.bundled{border-top:5px double var(--accent)}
.map-legend .seg.seeking{border-top:2px dotted var(--text-faint)}
#map-svg .edge.on{stroke:var(--accent);stroke-width:3}
#map-svg .node.picked circle:not(.hit){stroke:var(--accent);stroke-width:3}
#map-svg .node.picked text{fill:var(--text);font-weight:700}
/* Sized in drawing units scaled by --map-unit, which the camera keeps in step
   with the zoom — the on-screen result is a constant 12px and 10px. */
#map-svg .node text{font-size:calc(12px * var(--map-unit,1))}
#map-svg .node text,#map-svg .elabel{stroke-width:calc(3px * var(--map-unit,1))}
#map-svg .elabel{font:600 calc(10px * var(--map-unit,1)) var(--font);fill:var(--text-muted);
  text-anchor:middle;paint-order:stroke;stroke:var(--surface);stroke-linejoin:round}
/* A link's thickness says how much it carries; that reading should not change
   because the operator zoomed in. */
#map-svg .edge{vector-effect:non-scaling-stroke}
#map-svg.lod-2 .elabel{display:none}
#map-svg.lod-3 text{display:none}
/* On a narrow screen the link list is not dropped — it goes under the drawing,
   which is where the drawing sends you anyway once you tap an edge. */
@media (max-width:900px){
  /* The drawing is nearly twice as wide as it is tall, so a tall row is mostly
     empty letterbox — height it to what the drawing actually uses. */
  .map-body{grid-template-columns:minmax(0,1fr);grid-template-rows:minmax(200px,34vh) minmax(0,1fr);
    padding:var(--s-3);gap:var(--s-3)}
  .map-side{border-left:0;border-top:1px solid var(--border);padding-left:0;
    padding-top:var(--s-3)}
  .map-legend{display:none}
  /* Kept on a phone: at the fitted zoom the drawing is dots, and the line is
     what says they have names a tap away. */
  .map-hint{right:44px}
}
@media (max-width:720px){
  /* The small card's labels are in viewBox units: at phone width the drawing is
     scaled to about three quarters, and 9px lands under 7. */
  #graph .node text{font-size:12px}
  /* The bar has to fit an identifier, a state and the controls; the context
     picker gives up width first because its label is repeated underneath it. */
  .ctx-pick select{max-width:120px}
}

.qr-video{width:100%;max-height:260px;border-radius:var(--r-md);background:#000;object-fit:cover}

.app-tile{display:flex;flex-direction:column;gap:var(--s-3);padding:var(--s-4);
  background:var(--surface);border:1px solid var(--border);border-radius:var(--r-lg);
  box-shadow:var(--shadow-1)}
.app-tile .top{display:flex;align-items:center;gap:var(--s-3)}
.app-ic{width:34px;height:34px;flex:none;border-radius:10px;display:grid;place-items:center;
  background:var(--accent-soft);color:var(--accent);font:700 var(--fs-xs)/1 var(--font)}
.app-tile h3{flex:1 1 auto;min-width:0}
.app-tile p{font-size:var(--fs-sm);color:var(--text-muted);flex:1 1 auto}
.app-tile .btn-row{margin-top:auto}
.app-tile .perm-sum{font-size:var(--fs-sm);color:var(--text-muted);
  padding:var(--s-2) 0;border-top:1px solid var(--border)}
/* One row per permission an app asked for; a child sits under its parent so
   "readstate" and "readstate.logs" read as the whole and one part of it. */
.perm-list{display:flex;flex-direction:column;border:1px solid var(--border);
  border-radius:var(--r-md);overflow:hidden}
.perm-row{display:flex;gap:var(--s-3);align-items:flex-start;padding:var(--s-3);
  border-bottom:1px solid var(--border)}
.perm-row:last-child{border-bottom:0}
.perm-row.child{padding-left:calc(var(--s-3) + 26px);background:var(--surface-2)}
.perm-row .what{flex:1 1 auto;min-width:0;display:flex;flex-direction:column;gap:2px}
.perm-row .what .name{font-weight:620}
.perm-row .what .why{font-size:var(--fs-sm);color:var(--text)}
.perm-row .what .desc{font-size:var(--fs-xs);color:var(--text-muted)}
.perm-row input{margin-top:3px}
#api-rows td:first-child code{white-space:nowrap}
#api-rows td:nth-child(2){min-width:16ch}
#mcp-config{white-space:pre-wrap;word-break:break-all;padding:var(--s-3);
  border:1px solid var(--border);border-radius:var(--r-md);background:var(--surface-2)}
/* A watched row stays one line high: the version is a hint, not the row. The
   wrapper scrolls on a narrow screen rather than squeezing the name into a
   column one character wide. */
#watch-rows td:first-child strong{white-space:nowrap}
#watch-rows .tiny{max-width:34ch;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#watch-rows code,#publisher-rows code{white-space:nowrap}
/* -- the simple view --------------------------------------------------------- */
/* Advanced is on show in expert mode, and wherever an address led to it: a tab
   that is open and not listed would be a screen with no name. */
:root:not([data-expert="1"]) .nav .expert-tab:not([aria-selected="true"]){display:none}
/* One half of the invitation block at a time, the half that was asked for, and
   its own headings only where every way of connecting is on show. */
#join-block[data-choice="invite"] > article:first-of-type .split > .stack:last-child,
#join-block[data-choice="use"] > article:first-of-type .split > .stack:first-child,
#join-block[data-choice="use"] > article:first-of-type > .card-head,
#join-block[data-choice="use"] > article:first-of-type .notice{display:none}
#join-block > article:first-of-type .split{grid-template-columns:minmax(0,1fr)}
:root:not([data-expert="1"]) #join-block > .eyebrow,
:root:not([data-expert="1"]) #join-block > details{display:none}
/* A paused cadence stays on show: hiding it would leave a page standing still
   with nothing to say so, and no way to start it again. */
:root:not([data-expert="1"]) .refresh:not(.paused){display:none}
.headline{display:flex;align-items:center;gap:var(--s-3)}
.headline .dot{width:12px;height:12px;flex:none}
.page-head .lede{max-width:64ch}
.answer{display:flex;gap:var(--s-3);align-items:baseline;flex-wrap:wrap}
.answer b{font-size:var(--fs-md)}
.machine-row{display:flex;align-items:center;gap:var(--s-3);width:100%;min-height:var(--tap);
  padding:var(--s-2) var(--s-3);border:0;border-bottom:1px solid var(--border);border-radius:0;
  background:transparent;color:var(--text);text-align:left;justify-content:flex-start}
.machine-row:last-child{border-bottom:0}
.machine-row:hover{background:var(--surface-2)}
.machine-row .name{flex:1 1 auto;min-width:0;overflow:hidden;line-height:1.5;text-overflow:ellipsis;
  white-space:nowrap;font-weight:560}
.choices{display:grid;gap:var(--s-3);grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr))}
.choice{display:flex;flex-direction:column;align-items:flex-start;gap:var(--s-1);height:auto;
  padding:var(--s-4);text-align:left;white-space:normal}
.choice span{font-weight:400;font-size:var(--fs-sm);color:var(--text-muted)}
.choice[aria-pressed="true"]{border-color:var(--accent);background:var(--accent-soft)}
.long-list{max-height:62vh;overflow:auto}
[data-part]{scroll-margin-top:calc(var(--topbar-h) + var(--s-3))}
.badge:empty{display:none}
.key-text{display:block;max-height:9em;overflow:auto}
@media (max-width:640px){#panel-machines .seen{display:none}
  #panel-machines td,#panel-machines th{padding-inline:var(--s-2)}}
.secret{overflow-wrap:anywhere;user-select:all}
.cards-1{display:flex;flex-direction:column;gap:var(--s-4);max-width:760px;width:100%}
@media (max-width:720px){
  /* What this machine is called fits; what it is doing is said by the menu. */
  .topbar .who .badge{display:none}
}
"""


_JS = r"""
// ── console page ────────────────────────────────────────────────────────────
// Reads the node's state and draws the screen on show. Nothing is cached across
// a reload: what the node says is the truth.

let STATE = null, PREVIOUS = null;
// `false`, or the context epoch a request is in flight for. Never a boolean
// once one is running: see tick().
let TICKING = false;
// Something changed while a read was in flight. What that read answers may be
// from before the change, so another one follows it.
let READ_AGAIN = false;
const RATES = [];                       // ~90 samples, the throughput window
// The last rate measured. A repaint triggered by a change did not measure one
// and must not invent a zero: nothing about the throughput changed because a
// link came up.
let RATE_NOW = {inbound:0, outbound:0};

// ---- the screens -----------------------------------------------------------
// One entry per address: `paint(state)` draws it from the node's state, `enter`
// reads what that state does not hold, `live` reads it again when something
// changed, `leave` stops what it started. Only the one on show is ever asked.
const SCREENS = {};
let ON_SHOW = null;
const screenNow = () =>
  SCREENS[ROUTER.section + (ROUTER.sub ? "/" + ROUTER.sub : "")] || null;
function onRoute(){
  const next = screenNow();
  if(ON_SHOW && ON_SHOW !== next && ON_SHOW.leave) ON_SHOW.leave();
  ON_SHOW = next;
  if(STATE){
    paintStandingBar(STATE);
    if(next && next.paint) next.paint(STATE);
  }
  if(next && next.enter) next.enter();
}
// Where each address given out before went. They are in bookmarks, in guides
// and in the messages of older nodes.
ROUTER.moved = {
  "overview": "home",
  "network": "machines", "network/peers": "machines", "network/join": "machines/add",
  "network/reach": "advanced/network",
  "apps/installed": "apps", "apps/store": "apps/find", "apps/api": "advanced/developer",
  "settings/identity": "settings/name", "settings/updates": "settings/update",
  "settings/security": "settings/password", "settings/appearance": "settings/look",
  "settings/config": "advanced/config", "settings/diagnostics": "advanced/diagnostics",
  "settings/logs": "advanced/diagnostics/logs", "settings/advanced": "advanced/developer",
};
// Leaving expert mode from a screen it alone lists would leave the page on a
// tab that is no longer there.
EXPERT.subscribe((on) => { if(!on && ROUTER.section === "advanced") ROUTER.go("home"); });

// The machine the controls act on, as a question about it must name it.
const actingOn = () => CONTEXT.node ? CONTEXT.name
  : STATE ? nodeLabel(STATE.id, STATE.pseudo) : t("ui.this_machine");
const confirmHere = (options) =>
  confirmAction(Object.assign({danger: true, machine: actingOn()}, options));

// ---- gate ------------------------------------------------------------------
function showGate(){
  REFRESH.stop();
  $("shell").classList.add("hidden");
  $("login").classList.remove("hidden");
  $("password").focus();
}
function enterConsole(){
  $("login").classList.add("hidden");
  $("shell").classList.remove("hidden");
  ROUTER.start(onRoute);
  CONTEXT.paint();
  // A context carried over a reload is a claim until the console that holds the
  // session agrees; `confirm` drops it if that session is gone.
  CONTEXT.confirm().then(loadTargets);
  CHANNEL.operations();
  REFRESH.mount(onCadence);
}
SESSION.onLost = showGate;
SESSION.load();

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  setMessage("login-error", "");
  const button = event.submitter || $("login-form").querySelector("button");
  await withBusy(button, async () => {
    const {token, error} = await signIn($("password").value);
    if(!token){ setMessage("login-error", error, true); return; }
    SESSION.set(token);
    $("password").value = "";
    enterConsole();
  });
});
$("logout").addEventListener("click", async () => {
  // Straight to the local console: signing out is never a remote action, and
  // the remote session goes with it rather than outliving the operator.
  await CONTEXT.leave();
  try{ await api("/api/logout", "POST"); }catch(_){}
  SESSION.clear(); showGate();
});

// ---- reading the node ------------------------------------------------------
// One reader of the node's state, two reasons to call it.
//
//   * the **interval**, for the numbers that never stop moving — throughput,
//     latency, jitter, load. Those want a steady cadence: a rate is a
//     difference over a known time, and sampling it whenever a link happened to
//     come up would make the chart a picture of the mesh's mood rather than of
//     its throughput.
//   * a **change**, for the things that either are or are not. Those want to be
//     instant, and they carry no rate.
//
// So `sample` is the whole difference between the two, and it is the only one.
// Two readers would be two descriptions of one node.
const onCadence = () => tick(true);
async function tick(sample){
  // Held per context, not as a plain flag: a tick for the node we just left
  // must not make the tick for the node we just entered look redundant. That
  // is how a switch used to leave the old machine's numbers on screen until
  // the next timer — for ever, with auto-refresh off.
  const epoch = CONTEXT.epoch;
  if(TICKING === epoch){
    // The cadence comes round again by itself. A change does not.
    if(sample !== true) READ_AGAIN = true;
    return;
  }
  TICKING = epoch;
  try{
    STATE = await CHANNEL.call("node.state");
    if(sample === false) STATE._rates = RATE_NOW;
    else trackRates(STATE);
    paintHeader(STATE); paintAppLinks(STATE); paintStandingBar(STATE);
    paintRestart(STATE); paintBroken(STATE); paintMap();
    const screen = screenNow();
    if(screen && screen.paint) screen.paint(STATE);
    if(screen && screen.live) screen.live();
  }catch(error){
    // The rail is a verdict about the node on screen, so it has to name the
    // one it is about: "Console unreachable" over a machine being managed from
    // a console that is answering fine reads as this console having died.
    if(!isStale(error)) railState("danger", CONTEXT.node
      ? t("console.is_not_answering", {name: CONTEXT.name}) : t("console.console_unreachable"));
  }finally{
    if(TICKING === epoch){
      TICKING = false;
      if(READ_AGAIN){ READ_AGAIN = false; tick(false); }
    }
  }
}
// The node says when something structural moved; the page reads then. Every
// event inside one frame is answered by one repaint (EVENTS.FRAME), so a burst
// of forty link changes is one pass over the list rather than forty.
EVENTS.on(["links", "nodes", "names", "reach", "packages"], () => tick(false));

function trackRates(state){
  let inbound = 0, outbound = 0;
  const restarted = !PREVIOUS || PREVIOUS.id !== state.id || state.uptime < PREVIOUS.uptime ||
    state.total.bytes_in < PREVIOUS.bytes_in || state.total.bytes_out < PREVIOUS.bytes_out;
  if(!restarted){
    const elapsed = state.server_time - PREVIOUS.time;
    if(elapsed > 0){
      inbound = (state.total.bytes_in - PREVIOUS.bytes_in) / elapsed;
      outbound = (state.total.bytes_out - PREVIOUS.bytes_out) / elapsed;
    }
  }else RATES.length = 0;
  PREVIOUS = {id:state.id, uptime:state.uptime, time:state.server_time,
              bytes_in:state.total.bytes_in, bytes_out:state.total.bytes_out};
  RATES.push({t:state.server_time, inbound:Math.max(0,inbound),
              outbound:Math.max(0,outbound)});
  while(RATES.length > 90) RATES.shift();
  state._rates = RATE_NOW = {inbound, outbound};
}

// A section of the node's own snapshot that could not be built. Empty on a
// healthy node, and a page that quietly drew one panel short would be the bug
// this exists to make impossible to miss — the node writes the traceback to its
// log, and this is what sends somebody to look. Said once per change, not once
// per tick: a toast every two seconds is a toast nobody reads.
let BROKEN_SAID = "";
function paintBroken(state){
  const names = (state.broken || []).join(", ");
  if(names === BROKEN_SAID) return;
  BROKEN_SAID = names;
  if(names) toast(t("console.this_node_could_not_build", {names}), "danger",
                  t("console.its_log_says_why"));
}

// ---- the frame around the screens -------------------------------------------
// The rail is hidden on a phone and the same line shows in the ⋯ menu; written
// once so the two cannot disagree about whether this node is up.
function railState(kind, text){
  ["rail", "more"].forEach((where) => {
    $(where + "-dot").className = "dot " + kind;
    $(where === "rail" ? "rail-text" : "more-state").textContent = text;
  });
}
// Machines, not links: a machine may hold several links at once, and a figure
// under the wrong one of those two words is a figure that is wrong.
function paintHeader(state){
  const nodes = state.node_count || 0;
  $("self-node").textContent = nodeLabel(state.id, state.pseudo);
  $("self-node").title = state.pseudo ? state.pseudo + "\n" + state.id : state.id;
  const pill = $("node-state");
  pill.textContent = state.running ? t("console.running") : t("console.stopped");
  pill.title = state.running
    ? t("console.running_for", {duration: fmtDuration(state.uptime)}) : "";
  pill.className = "badge " + (state.running ? "ok" : "danger");
  railState(state.running ? (nodes ? "live" : "ok") : "danger",
    !state.running ? t("console.stopped")
      : nodes ? t("console.connected_to_machines", {count: nodes})
              : t("console.not_connected"));
  $("nav-peers").textContent = nodes || "";
}

// The membership, said out loud — and said in one place. `standing` is the
// node's own word for where this node stands (see `trust_status`); the console
// renders it and never re-derives it, because two expressions for one quantity
// is two chances to disagree about what the node is.
const STANDING_WORDS = {
  member: "console.standing_member", root: "console.standing_root",
  expired: "console.standing_expired", none: "console.standing_none",
};
// The two standings nothing works under, plus the deadline that has stopped
// being a countdown. Anything else returns nothing and the bar stays down.
function standingNotice(trust){
  if(trust.standing === "member" && trust.seconds_left
     && trust.seconds_left <= 3 * 86400){
    // Renewal starts a month out and asks again every six hours, so by three
    // days it has gone unanswered something like a hundred times. That is not a
    // countdown any more, it is a fault with a deadline on it.
    return {level: "warn",
            head: t("console.membership_ends_in", {duration: fmtDuration(trust.seconds_left)}),
            what: t("console.membership_ends_what")};
  }
  if(trust.standing === "expired") return {level: "danger",
    head: t("console.membership_ended"), what: t("console.membership_ended_what")};
  if(trust.standing === "none") return {level: "danger",
    head: t("console.not_in_a_network"), what: t("console.not_in_a_network_what")};
  return null;
}
// Across the top of whatever screen the reader is on: a node that cannot
// authenticate has no working page, and every symptom of it shows up somewhere
// else as something that looks like a broken network. Home says the same thing
// in its own first line, so there it would only be said twice.
function paintStandingBar(state){
  const bar = $("standing-bar");
  const notice = standingNotice(state.trust || {});
  bar.hidden = !notice || (notice.level === "danger" && ROUTER.section === "home");
  if(bar.hidden) return;
  bar.classList.toggle("warn", notice.level === "warn");
  $("standing-head").textContent = notice.head;
  $("standing-what").textContent = notice.what;
}
$("standing-go").addEventListener("click", () => ROUTER.go("machines", "add"));

// ---- saying what an action did ---------------------------------------------
// Applied and written down are two claims. The node says when the second is
// false, and nothing else on the page would: the change works until a restart.
function warnUnsaved(data){
  if(data && data.persisted === false)
    toast(t("console.applied_not_saved"), "warn", saidIn(data, "note"));
}
// One operation, and the node's own answer: `message` is said once it said yes,
// its own sentence when it said no.
async function run(op, params, message, failure){
  try{
    const data = await CHANNEL.call(op, params || {});
    toast(message);
    warnUnsaved(data);
    tick();
    return true;
  }catch(error){
    if(isStale(error)) return false;
    toast(failure || t("console.control_action_failed"), "danger",
          isRefused(error) ? error.message : "");
    // Refused because the page was behind the node, more often than not.
    tick();
    return false;
  }
}
// The same for a control that has its own line to answer on. `false` when it
// was refused, and then the sentence is on that line.
async function runQuietly(op, params, line, failure){
  try{
    const {ok, error, data} = await CHANNEL.ask(op, params || {});
    if(!ok){ setMessage(line, error || failure, true); return false; }
    return data || true;
  }catch(error){
    if(!isStale(error)) setMessage(line, failure, true);
    return false;
  }
}

// ---- switches ----------------------------------------------------------------
// A switch shows what the node holds. Pressing it asks; it moves for good when
// the node agreed, and goes back when it did not.
function paintSwitch(box, on){
  if(!box || box.dataset.asking) return;
  box.checked = !!on;
}
async function askSwitch(box, op, params, message){
  const wanted = box.checked;
  box.dataset.asking = "1"; box.disabled = true;
  const done = await run(op, params, message);
  delete box.dataset.asking; box.disabled = false;
  if(!done) box.checked = !wanted;
  return done;
}

// ---- paged lists -----------------------------------------------------------
// One paging implementation for machines and installed packages: same controls,
// same empty states, same failure text.
const PAGES = {
  active:{scope:"active", query:"", limit:20, offset:0, total:0},
  known:{scope:"known", query:"", limit:20, offset:0, total:0},
  installed:{query:"", limit:20, offset:0, total:0},
};
const PAGE_URL = {installed:"/api/store/installed"};
async function readPage(kind){
  const page = PAGES[kind];
  // The node tables are an operation; the installed list is still a route.
  const data = page.scope
    ? await CHANNEL.call("node.list", {scope:page.scope, query:page.query,
                                       limit:page.limit, offset:page.offset})
    : await legacyPage(kind, page);
  page.total = Math.max(0, Math.floor(Number(data.total) || 0));
  return data.items || [];
}
async function fetchPage(kind){
  const page = PAGES[kind];
  const items = await readPage(kind);
  if(items.length || !page.offset || !page.total) return items;
  // The list got shorter than the page it was open on: the last one there is.
  page.offset = Math.floor((page.total - 1) / page.limit) * page.limit;
  return readPage(kind);
}
async function legacyPage(kind, page){
  const params = new URLSearchParams({q:page.query, limit:String(page.limit),
                                      offset:String(page.offset)});
  const response = await api(PAGE_URL[kind] + "?" + params.toString());
  if(!response.ok) throw new Error("list failed");
  return response.json();
}
function paintPager(kind, id, redraw){
  const page = PAGES[kind], element = $(id);
  // One page of one page is no choice.
  element.hidden = page.total <= page.limit && !page.offset;
  const first = page.total ? page.offset + 1 : 0;
  const last = Math.min(page.total, page.offset + page.limit);
  setHTML(element, '<span class="grow num">' +
    esc(t("console.page_of", {first, last, total: page.total})) +
    '</span><button class="sm" data-page="prev"' + (page.offset === 0 ? " disabled" : "") +
    ">" + esc(t("console.previous")) + '</button><button class="sm" data-page="next"' +
    (page.offset + page.limit >= page.total ? " disabled" : "") + ">" +
    esc(t("console.next")) + "</button>");
  element.onclick = (event) => {
    const direction = event.target.dataset.page;
    if(!direction) return;
    page.offset = direction === "next" ? page.offset + page.limit
                                       : Math.max(0, page.offset - page.limit);
    redraw();
  };
}
function spanRow(columns, html){
  return '<tr><td colspan="' + columns + '" class="flush">' + html + "</td></tr>";
}

// Label and value pairs. The labels are the shape; the values are written into
// them, so a figure that moves does not take away what a reader had selected.
// Each row is [id, label, value].
const paintPairs = (host, rows, build) => paintLive(host, rows.map((row) => row[0]).join("|"),
  () => rows.map(([id, label]) => build(esc(host + ":" + id), esc(label))).join(""),
  Object.fromEntries(rows.map(([id, , value]) => [host + ":" + id, String(value)])));
const paintStats = (host, rows) => paintPairs(host, rows, (key, label) =>
  '<div class="stat sm"><span class="v" data-v="' + key + '"></span><span class="k">' + label + "</span></div>");
const paintFacts = (host, rows, tone) => paintPairs(host, rows, (key, label) =>
  "<dt>" + label + '</dt><dd class="' + (tone || "") + '" data-v="' + key + '"></dd>');

// ---- a machine's sheet -----------------------------------------------------
// The dialog is a frame; what is inside it is the shared view, which is also
// what /node serves. One description of a machine, wherever it is looked at.
let DETAIL_ID = null;
async function openNode(id, seed){
  DETAIL_ID = id;
  const dialog = $("node-dialog");
  if(!dialog.open) dialog.showModal();
  $("node-dialog-title").textContent = nodeLabel(id, (seed && seed.pseudo) || MAP_NAMES[id] || "");
  await NODEVIEW.mount("node-detail", id, {
    selfId: STATE ? STATE.id : null,
    seed,
    onGone(){ dialog.close(); refreshPeers(); tick(); },
  });
}
$("node-dialog-close").addEventListener("click", () => $("node-dialog").close());
$("self-node").addEventListener("click", () => STATE &&
  openNode(STATE.id, {id:STATE.id, connected:true, self:true, addresses:STATE.advertised || []}));

// What was picked, as bytes. Read here and sent over the channel a chunk at a
// time (`CHANNEL.upload`) rather than as one body: the relay to a node being
// managed carries 24 kB per request, so the whole-body route could only ever
// publish to the machine serving the page.
async function selectedFiles(input){
  const files = [];
  for(const file of input.files)
    files.push({path: file.name,
                bytes: new Uint8Array(await file.arrayBuffer())});
  return files;
}
"""

_JS_START = r"""
// ---- managing another machine ----------------------------------------------
// The fleet app knows which nodes granted us `manage`; the console lists them
// here. Switching is not a login by itself: the target's own console password
// is asked for, and the token it returns never reaches this page — it stays in
// the local console's memory for as long as this session lasts.
// A node that also granted `passwordless` mints that session against the grant
// instead, which is the only key an operator holds on a machine they
// provisioned: its password was generated on first start, on a box with no
// screen, and printed to a log nobody read.
let TARGETS = [];

async function loadTargets(){
  // Same reason, and the visible cost is larger: this list is the context
  // selector in the top bar, so a failed read used to remove the way back to
  // every other machine until something else happened to call this again.
  const data = await FEED.read("/api/remote/targets").catch(() => null);
  if(!data || !Array.isArray(data.targets)) return;
  TARGETS = data.targets;
  const pick = $("ctx-pick");
  pick.hidden = !(data.available && TARGETS.length);
  const select = $("ctx-node");
  const options = [["", t("ui.this_machine")]].concat(TARGETS.map((target) => {
    const name = nodeLabel(target.id, target.label);
    return [target.id, target.connected || target.passwordless
      ? name : t("console.password_needed", {name})];
  }));
  const keep = select.value;
  setHTML(select, options.map((pair) =>
    '<option value="' + esc(pair[0]) + '">' + esc(pair[1]) + "</option>").join(""));
  select.value = TARGETS.some((target) => target.id === keep) ? keep : CONTEXT.node;
}

// Everything typed into a screen, and everything a status line said, was about
// the machine on screen: a passphrase, an invitation, a name being looked for.
// Taken from the page rather than from a list, so a field added later cannot be
// the one that carries one machine's secret under another's name. What belongs
// to this browser says so (`data-browser`).
function forgetTyped(){
  $$("#main .panel input, #main .panel textarea, #main .panel select").forEach((field) => {
    if(field.closest("[data-browser]")) return;
    if(field.type === "checkbox" || field.type === "radio") field.checked = field.defaultChecked;
    else if(field.type === "file") field.value = "";
    else if(field.tagName === "SELECT"){
      const first = [...field.options].findIndex((option) => option.defaultSelected);
      field.selectedIndex = first < 0 ? 0 : first;
    }else field.value = field.defaultValue;
  });
  $$("#main .panel .msg, #main .panel [data-forget]").forEach((line) => {
    line.textContent = "";
    line.classList.remove("error");
    if(line.dataset.forget === "hide") line.hidden = true;
  });
}

// Everything on this page describes one node. A switch invalidates all of it at
// once — the caches, the panels, and anything still in flight — because the
// alternative is a number nobody re-derived still standing under the new
// machine's name. Registered rather than called inline, so a view added later
// is reset by the same list as the rest.
CONTEXT.subscribe(() => {
  STATE = null; PREVIOUS = null; RATES.length = 0; TICKING = false; READ_AGAIN = false;
  BROKEN_SAID = "";              // a verdict about the machine we just left
  // And the rail, which is the one thing on the chrome that outlived a switch:
  // it is only ever repainted by a tick that *succeeded*, so a node that had
  // stopped answering left its verdict standing over the machine you came back
  // to until the next good read — and with the interval off, for ever.
  railState("", t("console.reading_the_machine"));
  RATE_NOW = {inbound:0, outbound:0};
  RETURNING.run += 1;
  ["standing-bar", "restart-bar", "return-bar"].forEach((id) => { $(id).hidden = true; });
  // Whatever is open describes the machine we just left, a question included.
  $$("dialog[open]").forEach((dialog) => dialog.close());
  forgetTyped();
  // Each screen drops what it was holding, on show or not.
  Object.values(SCREENS).forEach((screen) => { if(screen.forget) screen.forget(); });
  ["active", "known", "installed"].forEach((kind) => {
    PAGES[kind].offset = 0; PAGES[kind].query = "";
    LINKS_OPEN[kind] && LINKS_OPEN[kind].clear();
    $(kind + "-list").innerHTML = "";
    delete $(kind + "-list").dataset.shape;
  });
  $("ctx-node").value = CONTEXT.node;
  CHANNEL.operations();
  // The stream, the repaint and what the shared views hold are not this page's
  // to remember any more: `CONTEXT.set` restarts the one and runs the other
  // once everybody has dropped what they held, and each shared view drops its
  // own (`ui.js`, `channel.js`, `nodeview.js`). What is left here is this
  // page's: the section on screen, and who we could switch to next.
  onRoute();
  loadTargets();
});

function askForContext(node){
  const target = TARGETS.find((entry) => entry.id === node);
  if(!target){ $("ctx-node").value = CONTEXT.node; return; }
  if(target.connected){ CONTEXT.set(node, target.label, target.caps); return; }
  const name = nodeLabel(node, target.label);
  const free = !!target.passwordless;
  $("modal-title").textContent = t("console.manage", {name});
  $("modal-body").innerHTML =
    '<p class="muted small">' + esc(t(free ? "console.manage_without_password"
                                           : "console.manage_with_password")) + "</p>" +
    '<p class="mono tiny muted">' + esc(node) + "</p>" +
    (free ? "" :
      '<label class="field"><span>' + esc(t("console.password_of", {name})) + "</span>" +
      '<input id="ctx-pass" type="password" autocomplete="off"></label>') +
    '<div class="btn-row"><button id="ctx-go" class="primary" data-i18n="console.connect">Connect</button>' +
    '<button id="ctx-no" data-i18n="common.cancel">Cancel</button></div><p id="ctx-msg" class="msg"></p>';
  const finish = () => { $("modal").close(); $("ctx-node").value = CONTEXT.node; };
  $("ctx-go").addEventListener("click", (event) => withBusy(event.target, async () => {
    const password = free ? null : $("ctx-pass").value;
    if(!free && !password){ setMessage("ctx-msg", t("console.a_password_is_needed"), true); return; }
    setMessage("ctx-msg", t("console.connecting_over_the_mesh"));
    let answer = {ok:false, data:{}};
    try{ answer = await apiJson("/api/remote/connect", "POST", {node, password}); }catch(_){}
    if(!free) $("ctx-pass").value = "";
    if(!answer.ok || !answer.data.ok){
      setMessage("ctx-msg", answer.data.error ||
        t(free ? "console.that_machine_refused" : "console.that_machine_refused_the_password"), true);
      return;
    }
    $("modal").close();
    CONTEXT.set(node, target.label, target.caps);
  }));
  $("ctx-no").addEventListener("click", finish);
  $("modal").addEventListener("close", () => { $("ctx-node").value = CONTEXT.node; },
                              {once:true});
  $("modal").showModal();
  if(!free) $("ctx-pass").focus();
}

$("ctx-node").addEventListener("change", (event) => {
  const node = event.target.value;
  if(!node){ CONTEXT.leave(); return; }
  askForContext(node);
});

// ---- palette ---------------------------------------------------------------
[[t("console.home"), "home"],
 [t("console.machines"), "machines"],
 [t("console.add_a_machine"), "machines", "add"],
 [t("console.apps"), "apps"],
 [t("console.find_an_app"), "apps", "find"],
 [t("console.settings"), "settings"],
 [t("language.label"), "settings", "language"],
 [t("console.console_password"), "settings", "password"],
 [t("console.energy_and_performance"), "settings", "energy"],
 [t("console.updates"), "settings", "update"],
 [t("console.adv_network"), "advanced", "network"],
 [t("console.adv_trust"), "advanced", "trust"],
 [t("console.adv_publishing"), "advanced", "publishing"],
 [t("console.configuration"), "advanced", "config"],
 [t("console.diagnostics"), "advanced", "diagnostics"],
 [t("fleet.logs"), "advanced", "diagnostics/logs"],
 [t("console.protocol_trace"), "advanced", "diagnostics/trace"],
 [t("console.adv_developer"), "advanced", "developer"],
].forEach(([label, section, sub]) => PALETTE.add(label,
  t(section === "advanced" ? "console.advanced" : "console.go_to"),
  () => ROUTER.go(section, sub || "")));
[[t("console.check_for_updates"), () => {
   ROUTER.go("settings", "update"); $("update-check").click();
 }],
 [t("console.open_the_map"), () => $("map-open").click()],
 [t("console.ping_active_nodes"), pingEverybody],
 [t("common.theme"), () => THEME.toggle()],
 [t("console.restart"), restartNode],
 [t("ui.back_to_this_node"), () => CONTEXT.leave()],
].forEach(([label, act]) => PALETTE.add(label, t("console.action"), act));

$("palette-open").addEventListener("click", () => PALETTE.open());
$("more-search").addEventListener("click", () => PALETTE.open());
$("more-logout").addEventListener("click", () => $("logout").click());
$("modal-close").addEventListener("click", () => $("modal").close());

mountShell();
// A live cookie session means the console can be entered without re-typing the
// password; anything else drops to the gate.
(async function resume(){
  try{
    // Cookie-only on purpose: this asks whether the browser still holds a
    // session, before any token is loaded. One frame, like everything else.
    const response = await fetch(CONTROL_PATH, {method:"POST",
      headers:{"Content-Type":"application/json"},
      body: JSON.stringify({v:1, id:"resume", op:"node.state", params:{}})});
    if(response.ok){ enterConsole(); return; }
  }catch(_){}
  showGate();
})();
"""

# The frame first, then each screen, then what starts them: a screen registers
# itself while the script loads, and nothing is drawn before all of them have.
CONSOLE_PAGE_JS = _JS + "".join(part.JS for part in (
    console_home, console_map, console_machines, console_join, console_apps,
    console_settings, console_network, console_trust, console_publishing,
    console_config, console_diagnostics, console_developer)) + _JS_START
