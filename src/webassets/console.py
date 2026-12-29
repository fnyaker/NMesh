"""
Console page (/).

Four sections, in the order someone actually needs them: what this node is doing
(Overview), who it is talking to and how to reach it (Network), what runs on it
(Apps), and what you can change (Settings). Every section is a route, so any
sub-page can be linked to, bookmarked, and reached with the Back button.
"""

from . import ui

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
<body data-app-name="NMesh Console">

<div id="login" class="gate">
  <form id="login-form">
    <div class="mark" aria-hidden="true" data-i18n="console.nm">NM</div>
    <div>
      <p class="eyebrow" data-i18n="console.local_management_plane">Local management plane</p>
      <h1 data-i18n="console.unlock_this_node">Unlock this node</h1>
    </div>
    <p class="muted small" data-i18n="console.the_password_is_checked_on_this">The password is checked on this machine and never leaves it. It
      protects every management action, including the ones that can restart or update the node.</p>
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
      <button role="tab" data-tab="overview" data-label="Overview" aria-label="Overview" aria-controls="panel-overview" aria-selected="true" data-i18n-attr="data-label:console.overview;aria-label:console.overview"><span class="lbl" data-i18n="console.overview">Overview</span></button>
      <button role="tab" data-tab="network" data-label="Network" aria-label="Network" aria-controls="panel-network" aria-selected="false" data-i18n-attr="data-label:console.network;aria-label:console.network"><span class="lbl" data-i18n="console.network">Network</span><span id="nav-peers" class="tail"></span></button>
      <button role="tab" data-tab="apps" data-label="Apps" aria-label="Apps" aria-controls="panel-apps" aria-selected="false" data-i18n-attr="data-label:console.apps;aria-label:console.apps"><span class="lbl" data-i18n="console.apps">Apps</span></button>
      <button role="tab" data-tab="settings" data-label="Settings" aria-label="Settings" aria-controls="panel-settings" aria-selected="false" data-i18n-attr="data-label:console.settings;aria-label:console.settings"><span class="lbl" data-i18n="console.settings">Settings</span></button>
      <p class="eyebrow nav-label" data-i18n="console.applications">Applications</p>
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
        <button id="self-node" class="ghost sm mono" title="Show this node's details" data-i18n-attr="title:console.show_this_node_s_details"></button>
      </div>
      <label class="ctx-pick" id="ctx-pick" hidden><span class="sr-only" data-i18n="console.node_being_managed">Node being managed</span>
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
      <button id="palette-open" class="ghost sm">Search <span class="kbd">⌘K</span></button>
      <button id="theme-toggle" class="icon" aria-label="Switch theme" data-i18n-attr="aria-label:console.switch_theme"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 14.8A8.6 8.6 0 0 1 9.2 3.5a8.6 8.6 0 1 0 11.3 11.3Z"/></svg></button>
      <div class="menu-wrap more-wrap">
        <button class="icon" data-menu="more" aria-haspopup="true" aria-expanded="false"
                aria-label="More" data-i18n-attr="aria-label:console.more">⋯</button>
        <div id="more" class="menu" role="region" hidden aria-label="More" data-i18n-attr="aria-label:console.more">
          <div class="menu-head"><span class="grow" data-i18n="console.this_node">This node</span>
            <span class="row"><i id="more-dot" class="dot"></i>
              <span id="more-state" class="muted" data-i18n="console.connecting">Connecting…</span></span></div>
          <button class="item" id="more-search" data-menu-close data-i18n="console.search_commands">Search &amp; commands</button>
          <label class="item check"><input type="checkbox" role="switch" data-expert-toggle>
            <span data-i18n="console.expert_mode">Expert mode</span></label>
          <div id="more-apps"></div>
          <div class="sep"></div>
          <button class="item danger" id="more-restart" data-menu-close data-i18n="console.restart_this_node">Restart this node</button>
          <p id="more-restart-why" class="menu-note" hidden></p>
          <button class="item" id="more-logout" data-menu-close data-i18n="console.sign_out">Sign out</button>
        </div>
      </div>
    </header>

""" + ui.CTX_BAR + """
    <div id="standing-bar" class="standing-bar" role="status" hidden>
      <span><b id="standing-head"></b> <span id="standing-what" class="what"></span></span>
      <button id="standing-go" class="sm" data-i18n="console.join_or_invite">Join or invite</button>
    </div>

    <!-- ── Overview ─────────────────────────────────────────────────────── -->
    <section id="panel-overview" class="content panel" role="tabpanel" data-panel="overview">
      <div class="page-head">
        <div class="grow">
          <p class="eyebrow" data-i18n="console.this_node">This node</p>
          <h1 id="overview-title" data-i18n="console.reading_node_status">Reading node status…</h1>
          <p class="lede" id="overview-lede" data-i18n="console.health_throughput_and_the_links_this">Health, throughput, and the links this node has authenticated.</p>
        </div>
        <div class="actions">
          <button id="ping-btn" data-i18n="console.ping_active_nodes">Ping active nodes</button>
          <button id="go-join" class="primary" data-i18n="console.add_a_node">Add a node</button>
        </div>
      </div>
      <article id="alerts-card" class="card" hidden>
        <div class="card-head"><div class="grow"><h2>Wants attention
          <span id="alerts-count" class="badge"></span></h2>
          <div class="sub" data-i18n="console.what_this_node_noticed_about_itself">What this node noticed about itself and about the
            machines it talks to. One line per problem, with how often</div></div>
          <button id="alerts-clear" class="sm" data-i18n="console.clear_all">Clear all</button></div>
        <div class="card-body tight"><div id="alerts-list" class="stack"></div></div>
      </article>
      <article id="first-run" class="card" hidden>
        <div class="card-head"><div class="grow"><h2 id="first-run-title"></h2>
          <div class="sub" id="first-run-sub"></div></div></div>
        <div class="card-body">
          <ol class="steps" id="first-run-steps"></ol>
          <div class="btn-row"><button id="first-run-go" class="primary" data-i18n="console.add_a_node">Add a node</button></div>
        </div>
      </article>
      <div id="metrics" class="stats"></div>
      <div class="split wide-first">
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.throughput">Throughput</h2>
            <div class="sub" data-i18n="console.nmesh_packet_bytes_excluding">NMesh packet bytes, excluding transport overhead</div></div></div>
          <div class="card-body">
            <canvas id="chart" height="240" role="img" aria-label="Inbound and outbound bytes per second" data-i18n-attr="aria-label:console.inbound_and_outbound_bytes_per"></canvas>
            <div class="chart-legend small">
              <span class="row"><i class="dot in"></i>Inbound <b id="rate-in" class="num"></b></span>
              <span class="row"><i class="dot out"></i>Outbound <b id="rate-out" class="num"></b></span>
              <span class="row muted">Peak <b id="chart-peak" class="num"></b></span>
            </div>
          </div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.topology">Topology</h2>
            <div class="sub" data-i18n="console.nodes_linked_directly_and_nodes">Nodes linked directly, and nodes reached through them</div></div>
            <span id="map-count" class="badge"></span>
            <button id="map-open" class="sm" data-i18n="console.expand">Expand</button></div>
          <div class="card-body">
            <svg id="graph" class="mesh-graph clickable" viewBox="0 0 420 250" role="img"
                 aria-label="Connected nodes — click to open the full map" data-i18n-attr="aria-label:console.connected_nodes_click_to_open_the"></svg>
            <details id="map-legend-text" class="tiny muted"><summary data-i18n="console.what_the_lines_mean">What the lines mean</summary>
              <p data-i18n="console.a_line_is_an_authenticated_direct">A line is an authenticated direct link: amber while it
              loses probes, red and dashed once it is failing, doubled when MLO bundles
              it, dotted beside it while MLO looks for a second link. A faint dashed
              line is a session routed through a first hop — anything deeper is opaque
              to this node by design.</p></details>
          </div>
        </article>
      </div>
      <article id="feed-card" class="card" hidden>
        <!-- Under the drawings, not above them: a card that comes and goes with
             what just happened must not push the graph up and down. -->
        <div class="card-head"><div class="grow"><h2 data-i18n="console.happening_now">Happening now</h2>
          <div class="sub" data-i18n="console.the_last_things_this_node_did_or_was">The last things this node did, or was told</div></div></div>
        <div class="card-body"><ul id="feed-list" class="feed"></ul></div>
      </article>
    </section>

    <!-- ── Network ──────────────────────────────────────────────────────── -->
    <section id="panel-network" class="content panel" role="tabpanel" data-panel="network" hidden>
      <div class="page-head">
        <div class="grow"><p class="eyebrow" data-i18n="console.mesh">Mesh</p><h1 data-i18n="console.network">Network</h1>
          <p class="lede" data-i18n="console.who_this_node_is_connected_to_how_it">Who this node is connected to, how it can be reached, and how to bring
            another node in.</p></div>
      </div>
      <nav class="subnav" role="tablist" aria-label="Network views" data-i18n-attr="aria-label:console.network_views">
        <button role="tab" data-subtab="peers" aria-selected="true" data-i18n="console.peers">Peers</button>
        <button role="tab" data-subtab="reach" aria-selected="false" data-i18n="console.reachability">Reachability</button>
        <button role="tab" data-subtab="join" aria-selected="false" data-i18n="console.add_a_node">Add a node</button>
      </nav>

      <div data-sub="peers" class="stack">
        <article class="card">
          <div class="card-head"><div class="grow"><h2>Connected nodes <span id="active-count" class="badge"></span></h2>
            <div class="sub" data-i18n="console.authenticated_and_open_a_node">Authenticated and open. A node holding several links unfolds onto them</div></div>
            <label class="search"><span class="sr-only" data-i18n="console.search_active_nodes">Search active nodes</span>
              <input id="active-search" type="search" placeholder="Search name, id, address, transport…" spellcheck="false" data-i18n-attr="placeholder:console.search_name_id_address_transport"></label>
          </div>
          <div class="card-body tight"><div class="table-wrap"><table id="active-table">
            <thead><tr><th data-i18n="node.node">Node</th><th data-i18n="node.state">State</th><th data-i18n="console.transport">Transport</th><th class="num" data-i18n="console.rtt">RTT</th><th data-i18n="console.seen">Seen</th><th class="tight"></th></tr></thead>
            <tbody id="active-list"></tbody></table></div>
            <div id="active-pager" class="pager"></div></div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2>Known nodes <span id="known-count" class="badge"></span></h2>
            <div class="sub" data-i18n="console.the_routing_table_reachable_not">The routing table — reachable, not necessarily connected</div></div>
            <label class="search"><span class="sr-only" data-i18n="console.search_known_nodes">Search known nodes</span>
              <input id="known-search" type="search" placeholder="Search name, id or address…" spellcheck="false" data-i18n-attr="placeholder:console.search_name_id_or_address"></label>
            <label class="field"><span class="sr-only" data-i18n="console.rows_per_page">Rows per page</span>
              <select id="known-limit" aria-label="Rows per page" data-i18n-attr="aria-label:console.rows_per_page">
                <option value="10" data-i18n="console.10_rows">10 rows</option>
                <option value="20" selected data-i18n="console.20_rows">20 rows</option>
                <option value="50" data-i18n="console.50_rows">50 rows</option>
                <option value="100" data-i18n="console.100_rows">100 rows</option>
              </select></label>
          </div>
          <div class="card-body tight"><div class="table-wrap"><table>
            <thead><tr><th data-i18n="node.node">Node</th><th data-i18n="node.state">State</th><th data-i18n="console.transport">Transport</th><th class="num" data-i18n="console.rtt">RTT</th><th data-i18n="console.seen">Seen</th><th class="tight"></th></tr></thead>
            <tbody id="known-list"></tbody></table></div>
            <div id="known-pager" class="pager"></div></div>
        </article>
      </div>

      <div data-sub="reach" class="stack" hidden>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.reachability">Reachability</h2>
            <div class="sub" data-i18n="console.whether_other_nodes_can_open_a_link">Whether other nodes can open a link to this one</div></div></div>
          <div class="card-body">
            <div id="network-summary" class="stats"></div>
            <div class="btn-row">
              <button id="reach-probe" data-i18n="console.confirm_reachability">Confirm reachability</button>
              <button id="net-recheck" data-i18n="console.re_check_network">Re-check network</button>
              <button id="dyn-toggle" class="only-expert"></button>
            </div>
            <div class="only-expert stack">
              <p class="muted small">Dynamic addressing moves a live link onto another address
                of the <em data-i18n="console.same">same</em> node when that one scores better — a LAN address instead
                of the public one, IPv6 instead of IPv4. It costs a dial and a handshake to find
                out, so it is off unless you ask for it.</p>
              <hr>
              <label class="field" for="balance"><span data-i18n="console.choosing_between_a_node_s_addresses">Choosing between a node&rsquo;s addresses</span>
                <span class="hint">Nodes are often reachable more than one way. This decides
                  which one is tried first: what the link <em data-i18n="console.measures">measures</em>, or what you said
                  the <em data-i18n="console.medium">medium</em> is worth. Each transport carries its own priority, in its
                  block below.</span>
                <input id="balance" type="range" min="0" max="100" step="5" value="50"
                       aria-describedby="balance-order"></label>
              <div class="scale"><span data-i18n="console.fastest_measured">Fastest measured</span><b id="balance-value"></b>
                <span data-i18n="console.preferred_medium">Preferred medium</span></div>
              <p id="balance-order" class="hint"></p>
            </div>
            <p class="muted small only-simple" data-i18n="console.how_this_node_trades_energy_for">How this node trades energy for speed is one
              setting, under Settings &rarr; Configuration. Expert mode shows the numbers it
              is made of here.</p>
            <p id="transport-status" class="msg"></p>
          </div>
        </article>
        <article class="card only-expert">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.multi_link_operation">Multi-link operation</h2>
            <div class="sub" data-i18n="console.two_links_to_one_node_carrying_its">Two links to one node, carrying its traffic together</div></div></div>
          <div class="card-body">
            <div id="mlo-summary" class="stats"></div>
            <p class="muted small">When this node holds two links to the same peer over media
              you marked <em data-i18n="console.mlo_ready">MLO ready</em> below, and the two measure within the skew, packets
              go down them in turn. It costs a probe every hundred milliseconds on each link,
              so it runs only while somebody is using this node — the console open, an app
              attached — unless you say otherwise. A link losing more than the drop share is
              benched: it keeps its probes, which is how it measures its way back in, and it
              rejoins at half that share.</p>
            <p class="muted small" data-i18n="console.packets_spread_over_two_links_arrive">Packets spread over two links arrive out of order by roughly
              twice the measured skew. Apps have to expect that, with or without this: a mesh
              routes, and a routed reply was never obliged to arrive after the one before it.</p>
            <div class="btn-row"><button id="mlo-always"></button></div>
            <div class="form-grid">
              <label class="field" for="mlo-skew"><span data-i18n="console.skew_two_links_may_differ_by">Skew two links may differ by</span>
                <span class="hint" data-i18n="console.further_apart_than_this_and_they_are">Further apart than this and they are not bundled: striping
                  across a fast link and a slow one delivers half the packets late.</span>
                <input id="mlo-skew" type="number" min="1" max="10000" step="1"></label>
              <label class="field" for="mlo-drop"><span data-i18n="console.drop_share_that_benches_a_link">Drop share that benches a link</span>
                <span class="hint" data-i18n="console.percent_of_its_last_50_probes_it">Percent of its last 50 probes. It rejoins at half this, so
                  a link at the threshold does not flap in and out on one probe.</span>
                <input id="mlo-drop" type="number" min="1" max="100" step="1"></label>
            </div>
            <hr>
            <p class="muted small">What this node agrees to be <em data-i18n="console.asked">asked</em> for, one range
              per mode. Two nodes take the fastest floor both offered, so raising a floor here
              is an opt-out no peer can talk back down — and a peer whose fast range does not
              reach this one gets no striping rather than one of the two paying for the
              other&rsquo;s idea of it. Nothing a peer sends lowers either number.</p>
            <div class="form-grid">
              <label class="field" for="ka-fast-min"><span data-i18n="console.fastest_ever">Fastest, ever</span>
                <span class="hint" data-i18n="console.the_fastest_this_node_will_be_probed">The fastest this node will be probed, striping or not.</span>
                <input id="ka-fast-min" type="number" min="50" max="600000" step="10"></label>
              <label class="field" for="ka-fast-max"><span data-i18n="console.slowest_still_fast">Slowest still &ldquo;fast&rdquo;</span>
                <span class="hint" data-i18n="console.beyond_this_striping_is_not_worth_it">Beyond this, striping is not worth it to this node.</span>
                <input id="ka-fast-max" type="number" min="50" max="600000" step="10"></label>
              <label class="field" for="ka-slow-min"><span data-i18n="console.fastest_when_idle">Fastest when idle</span>
                <span class="hint" data-i18n="console.with_nothing_happening_no_more_often">With nothing happening, no more often than this.</span>
                <input id="ka-slow-min" type="number" min="50" max="600000" step="1000"></label>
              <label class="field" for="ka-slow-max"><span data-i18n="console.slowest_when_idle">Slowest when idle</span>
                <span class="hint" data-i18n="console.past_this_the_link_stops_being">Past this the link stops being believable. Kept under the
                  medium&rsquo;s own timeout whatever is agreed.</span>
                <input id="ka-slow-max" type="number" min="50" max="600000" step="1000"></label>
            </div>
            <div class="table-wrap"><table>
              <thead><tr><th data-i18n="node.node">Node</th><th data-i18n="console.link">Link</th><th class="num" data-i18n="console.round_trip">Round trip</th>
                <th class="num" data-i18n="console.loss">Loss</th><th data-i18n="node.state">State</th><th class="num" data-i18n="console.reordering">Reordering</th></tr></thead>
              <tbody id="mlo-list"></tbody></table></div>
            <p id="mlo-status" class="msg"></p>
          </div>
        </article>
        <article class="card only-expert">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.transports">Transports</h2>
            <div class="sub" data-i18n="console.one_block_per_medium_what_is_bound">One block per medium: what is bound, what it carries, what it takes</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.settings_apply_to_the_running_node">Settings apply to the running node immediately unless one
              says otherwise, then go to the configuration file so they survive a restart.
              A value the transport refuses never reaches the file.</p>
            <div id="transport-blocks" class="stack"></div>
          </div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.addressing">Addressing</h2>
            <div class="sub" data-i18n="console.what_this_node_tells_other_nodes">What this node tells other nodes about itself</div></div></div>
          <div class="card-body"><dl id="addressing" class="kv"></dl></div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.membership">Membership</h2>
            <div class="sub" data-i18n="console.the_certificate_chain_this_node">The certificate chain this node presents to prove it belongs</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.a_membership_is_issued_for_a_year">A membership is issued for a year and renewed automatically a
              month before it runs out, from the node that admitted this one. It is the one trust
              failure a node can see coming: once the chain expires nothing will authenticate it,
              and the only way back in is a fresh invitation.</p>
            <dl id="trust" class="kv"></dl>
          </div>
        </article>
        <article class="card" id="abuse-card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="console.nodes_under_suspicion">Nodes under suspicion</h2>
            <div class="sub" data-i18n="console.what_the_applications_and_the_core">What the applications and the core have reported</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.being_in_the_network_is_not_being">Being in the network is not being trusted. Each application sets
              its own idea of too much — only chat knows what too many messages is — and reports
              the sender; this node decides what the reports add up to. A node past the first
              threshold stops being served, silently: it is told nothing, so it learns as late as
              possible. Complaints fade on their own, so a node that misbehaved once and then
              behaved comes back without anyone doing anything.</p>
            <div class="table-wrap"><table class="rows">
            <thead><tr><th data-i18n="node.node">Node</th><th data-i18n="console.standing">Standing</th><th class="num" data-i18n="console.score">Score</th>
              <th class="num" data-i18n="console.accusers">Accusers</th><th data-i18n="console.why">Why</th><th></th></tr></thead>
            <tbody id="abuse-list"></tbody></table></div>
            <div id="notice-block" hidden>
              <h3 data-i18n="console.noticed_not_judged">Noticed, not judged</h3>
              <p class="muted small" data-i18n="console.things_this_node_saw_and_will_not">Things this node saw and will not decide about, because the
                honest explanation is usually you: a peer whose traffic suddenly looks like a
                different machine (you upgraded it), or a member of the network that admitted far
                more nodes at once than it ever has (you rolled some out). It cannot tell either
                apart from a stolen key or a minted crowd, so it says so instead of acting.
                Nothing is held against anyone here: confirming just makes what they do now the
                new normal.</p>
              <div id="notice-list" class="stack"></div>
            </div>
            <dl id="behaviour" class="kv"></dl>
          </div>
        </article>
        <article class="card only-expert" id="refusals-card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="console.refused_handshakes">Refused handshakes</h2>
            <div class="sub" data-i18n="console.links_that_reached_this_node_and">Links that reached this node and were turned away, and why</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.a_node_drops_anything_it_cannot">A node drops anything it cannot verify, which is the point —
              but a mesh that will not connect looks the same from outside as one nobody is
              calling. These are the tests that failed, newest first. Nothing here is an error
              on its own: a stranger dialling a closed door lands here too.</p>
            <div class="table-wrap"><table class="rows">
            <thead><tr><th data-i18n="console.reason">Reason</th><th data-i18n="console.from">From</th><th class="num" data-i18n="console.times">Times</th><th data-i18n="console.last">Last</th></tr></thead>
            <tbody id="refusals-list"></tbody></table></div>
          </div>
        </article>
      </div>

      <div data-sub="join" class="stack" hidden>
        <p class="eyebrow" data-i18n="console.one_invitation_both_ways_round">One invitation, both ways round</p>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.invite_a_node">Invite a node</h2>
            <div class="sub" data-i18n="console.one_short_string_where_to_connect_a">One short string: where to connect, a way through somebody else
              when that fails, and a single-use code</div></div></div>
          <div class="card-body">
            <div class="notice warn"><span>The invitation <b data-i18n="console.is">is</b> the secret. Anyone who can
              read it can join this mesh until it expires or is used once.</span></div>
            <div class="split">
              <div class="stack">
                <h3 data-i18n="console.create_one">Create one</h3>
                <label class="field"><span data-i18n="console.into_which_node_s_network">Into which node's network</span>
                  <select id="inv-from"><option value="" data-i18n="console.this_node">This node</option></select></label>
                <label class="field"><span data-i18n="console.valid_for">Valid for</span>
                  <select id="tk-ttl">
                    <option value="60" data-i18n="console.1_minute">1 minute</option>
                    <option value="300" data-i18n="node.5_minutes">5 minutes</option>
                    <option value="600" selected data-i18n="console.10_minutes">10 minutes</option>
                    <option value="3600" data-i18n="node.1_hour">1 hour</option>
                  </select></label>
                <button id="tk-make" class="primary" data-i18n="console.create_invitation">Create invitation</button>
                <div id="tk-qr" class="qr-holder"></div>
                <div id="tk-out" class="copyable" hidden>
                  <code id="tk-text" class="mono"></code>
                  <button id="tk-copy" class="sm" data-i18n="common.copy">Copy</button>
                </div>
                <p id="tk-routes" class="muted small"></p>
                <p id="tk-status" class="msg"></p>
              </div>
              <div class="stack">
                <h3 data-i18n="console.use_one">Use one</h3>
                <label class="field"><span data-i18n="console.invitation">Invitation</span>
                  <textarea id="tk-in" class="mono" rows="3" placeholder="Paste or scan an invitation…" spellcheck="false" data-i18n-attr="placeholder:console.paste_or_scan_an_invitation"></textarea></label>
                <div class="btn-row">
                  <button id="tk-join" class="primary" data-i18n="console.join">Join</button>
                  <button id="tk-scan" data-i18n="console.scan_with_camera">Scan with camera</button>
                  <button id="tk-scan-stop" hidden data-i18n="console.stop_camera">Stop camera</button>
                </div>
                <video id="tk-video" class="qr-video" hidden muted playsinline></video>
                <p class="muted small" data-i18n="console.this_field_takes_any_of_them_an">This field takes any of them — an invitation, or a block
                  pasted from an older node. There is nothing to choose between.</p>
                <p id="tk-scan-status" class="msg"></p>
              </div>
            </div>
          </div>
        </article>
        <p class="eyebrow" data-i18n="console.when_neither_node_can_reach_the">When neither node can reach the other</p>
        <details class="card"><summary data-i18n="console.connect_two_nodes_by_hand">Connect two nodes by hand</summary>
          <div class="card-body">
            <p class="muted small" data-i18n="console.for_nodes_that_cannot_see_each_other">For nodes that cannot see each other yet: three blocks of text,
              moved by whatever channel you already trust.</p>
            <div class="split">
              <div class="stack"><h3 data-i18n="console.join_someone">Join someone</h3>
                <button id="cx-request" data-i18n="console.1_create_request">1 · Create request</button>
                <textarea id="cx-request-out" class="mono" rows="3" readonly placeholder="Send this request block" data-i18n-attr="placeholder:console.send_this_request_block"></textarea>
                <textarea id="cx-reply-in" class="mono" rows="3" placeholder="3 · Paste their reply block" data-i18n-attr="placeholder:console.3_paste_their_reply_block"></textarea>
                <button id="cx-complete" class="primary" data-i18n="console.connect">Connect</button>
              </div>
              <div class="stack"><h3 data-i18n="console.accept_someone">Accept someone</h3>
                <textarea id="cx-accept-in" class="mono" rows="3" placeholder="Paste their request block" data-i18n-attr="placeholder:console.paste_their_request_block"></textarea>
                <button id="cx-accept" data-i18n="console.2_make_invite">2 · Make invite</button>
                <textarea id="cx-accept-out" class="mono" rows="3" readonly placeholder="Send this invite block back" data-i18n-attr="placeholder:console.send_this_invite_block_back_2"></textarea>
              </div>
            </div>
            <p id="connect-status" class="msg"></p>
          </div>
        </details>
        <p class="eyebrow" data-i18n="console.the_primitives">The primitives</p>
        <details class="card"><summary data-i18n="console.invite_codes_and_certificates">Invite codes and certificates</summary>
          <div class="card-body">
            <div class="toolbar"><button id="gen-invite" data-i18n="console.generate_invite_code">Generate invite code</button>
              <code id="invite-out" class="mono grow"></code></div>
            <div class="toolbar">
              <label class="field grow"><span class="sr-only" data-i18n="fleet.address">Address</span>
                <input id="join-uri" class="mono" placeholder="host:port" spellcheck="false" data-i18n-attr="placeholder:console.host_port"></label>
              <label class="field grow"><span class="sr-only" data-i18n="console.invite_code">Invite code</span>
                <input id="join-code" class="mono" placeholder="Invite code" spellcheck="false" data-i18n-attr="placeholder:console.invite_code"></label>
              <button id="join-btn" data-i18n="console.join">Join</button></div>
            <hr>
            <div class="btn-row"><button id="show-cert" data-i18n="console.show_our_root_certificate">Show our root certificate</button></div>
            <textarea id="cert-out" class="mono" rows="3" readonly></textarea>
            <textarea id="trust-in" class="mono" rows="3" placeholder="Paste a root certificate to trust" data-i18n-attr="placeholder:console.paste_a_root_certificate_to_trust"></textarea>
            <div class="btn-row"><button id="trust-btn" data-i18n="console.trust_certificate">Trust certificate</button></div>
            <p id="invite-status" class="msg"></p>
          </div>
        </details>

        <p class="eyebrow" data-i18n="console.trust_already_given">Trust already given</p>
        <details class="card"><summary data-i18n="console.anchors_and_taking_a_membership_back">Anchors, and taking a membership back</summary>
          <div class="card-body">
            <p class="muted small" data-i18n="console.the_other_direction_nothing_here">The other direction. Nothing here adds a node — these are the two
              ways trust is withdrawn, and they are not the same act.</p>
            <h3 data-i18n="console.anchors_this_node_trusts">Anchors this node trusts</h3>
            <p class="muted small">Every chain that ends on one of these authenticates. Dropping an
              anchor is a decision only whoever runs this node can take — a root's certificate is
              signed by itself, so there is nobody above it to take it back.</p>
            <div id="roots-list" class="stack"></div>
            <hr>
            <h3 data-i18n="console.take_back_a_membership">Take back a membership</h3>
            <p class="muted small">Only for a node this one admitted: the statement is signed, so it
              cannot reach anybody else's members. It travels the mesh, ends the links that node
              holds here, and every node that hears it stops accepting its chain.</p>
            <div class="toolbar">
              <label class="field grow"><span class="sr-only" data-i18n="node.node">Node</span>
                <input id="revoke-node" class="mono" placeholder="Node id" spellcheck="false" data-i18n-attr="placeholder:fleet.node_id"></label>
              <label class="field"><span class="sr-only" data-i18n="console.reason">Reason</span>
                <select id="revoke-reason">
                  <option value="1" data-i18n="console.key_compromised">Key compromised</option>
                  <option value="3" data-i18n="console.left_the_network">Left the network</option>
                  <option value="2" data-i18n="console.superseded">Superseded</option>
                  <option value="0" data-i18n="console.unspecified">Unspecified</option>
                </select></label>
              <button id="revoke-btn" class="danger" data-i18n="console.revoke">Revoke</button></div>
            <p id="manage-status" class="msg"></p>
          </div>
        </details>
      </div>
    </section>

    <!-- ── Apps ─────────────────────────────────────────────────────────── -->
    <section id="panel-apps" class="content panel" role="tabpanel" data-panel="apps" hidden>
      <div class="page-head">
        <div class="grow"><p class="eyebrow" data-i18n="console.software">Software</p><h1 data-i18n="console.apps">Apps</h1>
          <p class="lede" data-i18n="console.built_in_applications_on_this_node">Built-in applications on this node, and how to find one on the mesh.
            There is no catalogue to browse: you ask for a name and signed records come back.</p></div>
      </div>
      <nav class="subnav" role="tablist" aria-label="App views" data-i18n-attr="aria-label:console.app_views">
        <button role="tab" data-subtab="installed" aria-selected="true" data-i18n="console.installed">Installed</button>
        <button role="tab" data-subtab="store" aria-selected="false" data-i18n="console.find_an_app">Find an app</button>
        <button role="tab" data-subtab="api" aria-selected="false" data-i18n="console.internal_api">Internal API</button>
      </nav>

      <div data-sub="installed" class="stack">
        <div id="builtin-apps" class="cards"></div>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.connected_apps">Connected apps</h2>
            <div class="sub">Apps outside this node's own code that asked for permissions — attached
              to its data connector, or installed with a manifest</div></div></div>
          <div class="card-body tight"><div id="attached-apps"></div></div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2>Local packages <span id="installed-count" class="badge"></span></h2>
            <div class="sub" data-i18n="console.fetched_from_the_mesh_and_unpacked">Fetched from the mesh and unpacked on this node</div></div>
            <label class="search"><span class="sr-only" data-i18n="console.search_installed_apps">Search installed apps</span>
              <input id="installed-search" type="search" placeholder="Search installed…" data-i18n-attr="placeholder:console.search_installed"></label></div>
          <div class="card-body tight"><div class="table-wrap"><table>
            <thead><tr><th data-i18n="console.app">App</th><th data-i18n="console.version">Version</th><th data-i18n="console.id">Id</th><th class="tight"></th></tr></thead>
            <tbody id="installed-list"></tbody></table></div>
            <div id="installed-pager" class="pager"></div></div>
        </article>
      </div>

      <div data-sub="api" class="stack" hidden>
        <article class="card" id="mcp-card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.mcp_server">MCP server</h2>
            <div class="sub">This node's operations as tools for an AI client — exactly the ones
              the MCP app was granted, and no others</div></div>
            <span id="mcp-state" class="badge" data-i18n="console.off_2">off</span></div>
          <div class="card-body stack">
            <p id="mcp-off" class="muted small" data-i18n="console.the_mcp_app_is_off_enable_it_on_the">The MCP app is off. Enable it on the Installed tab,
              then grant it what it may read and do — its tools are generated from that.</p>
            <div id="mcp-on" class="stack" hidden>
              <dl class="kv">
                <dt data-i18n="console.endpoint">Endpoint</dt><dd><code id="mcp-url" class="inline"></code></dd>
                <dt data-i18n="console.listening_on">Listening on</dt><dd id="mcp-where"></dd>
                <dt data-i18n="console.tools_right_now">Tools right now</dt><dd id="mcp-tools"></dd>
              </dl>
              <p id="mcp-error" class="msg error"></p>
              <p id="mcp-exposed" class="notice warn" hidden data-i18n="console.it_listens_beyond_this_machine">It listens beyond this machine. Anybody
                who can reach that address and holds the token can do whatever the MCP app was
                granted.</p>
              <div class="btn-row">
                <button id="mcp-show" data-i18n="console.show_the_client_configuration">Show the client configuration</button>
                <button id="mcp-rotate" class="danger" data-i18n="console.new_token">New token</button>
              </div>
              <pre id="mcp-config" class="mono small" hidden></pre>
              <details><summary data-i18n="console.listen_elsewhere">Listen elsewhere</summary>
                <form id="mcp-form" class="form-grid">
                  <label class="field"><span data-i18n="fleet.address">Address</span>
                    <input id="mcp-host" class="mono" autocomplete="off" spellcheck="false"></label>
                  <label class="field"><span data-i18n="console.port">Port</span>
                    <input id="mcp-port" class="mono" inputmode="numeric" autocomplete="off"></label>
                  <div class="btn-row"><button type="submit" class="primary" data-i18n="console.apply">Apply</button></div>
                </form>
                <p class="muted small">127.0.0.1 keeps it on this machine. Any other address makes
                  the node's operations reachable by whoever reaches that address with the token.</p>
              </details>
            </div>
          </div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2>Endpoints <span id="api-count" class="badge"></span></h2>
            <div class="sub">Every operation this node exposes — the console's, the apps', and the
              routes of apps that declare none — with the permission an app needs for each</div></div>
            <label class="search"><span class="sr-only" data-i18n="console.search_endpoints">Search endpoints</span>
              <input id="api-search" type="search" placeholder="Search endpoints…" data-i18n-attr="placeholder:console.search_endpoints_2"></label></div>
          <div class="card-body stack">
            <div class="segmented" role="group" aria-label="Which endpoints" data-i18n-attr="aria-label:console.which_endpoints">
              <button type="button" data-api-kind="all" aria-selected="true" data-i18n="console.all">All</button>
              <button type="button" data-api-kind="node" aria-selected="false" data-i18n="node.node">Node</button>
              <button type="button" data-api-kind="app" aria-selected="false" data-i18n="console.apps">Apps</button>
              <button type="button" data-api-kind="web" aria-selected="false" data-i18n="console.app_pages">App pages</button>
            </div>
            <p id="api-how" class="muted small"></p>
            <div class="table-wrap"><table>
              <thead><tr><th data-i18n="console.endpoint">Endpoint</th><th data-i18n="console.what_it_does">What it does</th><th data-i18n="console.an_app_needs">An app needs</th><th data-i18n="console.mcp_tool">MCP tool</th></tr></thead>
              <tbody id="api-rows"></tbody></table></div>
          </div>
        </article>
      </div>

      <div data-sub="store" class="stack" hidden>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.find_an_app">Find an app</h2>
            <div class="sub" data-i18n="console.type_a_name_the_mesh_answers_nothing">Type a name — the mesh answers, nothing is listed</div></div>
            <button id="app-wide" title="Ask the network, not just what this node already holds" data-i18n="console.ask_the_network" data-i18n-attr="title:console.ask_the_network_not_just_what_this">Ask the network</button></div>
          <div class="card-body stack">
            <p class="muted small">There is no store. A store is a list, and a list is a thing to
              fill with whatever an attacker feels like publishing — keeping that clean is a
              moderation problem nobody on a decentralised mesh is in a position to solve. So this
              works the way finding a person by name does: you ask for something, and signed
              records filed under that name come back. Each carries its author's key, checked
              against the signature it made.</p>
            <label class="field"><span data-i18n="console.app_name">App name</span>
              <input id="app-search" type="search" autocomplete="off" spellcheck="false"
                     placeholder="sketchpad" data-i18n-attr="placeholder:console.sketchpad"></label>
            <div id="app-results"></div>
          </div>
        </article>
        <details class="card"><summary data-i18n="console.publish_a_signed_release">Publish a signed release</summary>
          <div class="card-body">
            <div class="form-grid">
              <label class="field"><span data-i18n="fleet.name">Name</span><input id="store-name"></label>
              <label class="field"><span data-i18n="console.version">Version</span><input id="store-version" value="1.0.0"></label>
            </div>
            <label class="field"><span data-i18n="console.what_it_is">What it is</span>
              <textarea id="store-notes" rows="3" placeholder="a few lines — this is all anybody sees before they fetch it" data-i18n-attr="placeholder:console.a_few_lines_this_is_all_anybody_sees"></textarea></label>
            <label class="field"><span data-i18n="term.files">Files</span><input id="store-files" type="file" multiple></label>
            <div class="btn-row"><button id="store-publish-btn" class="primary" data-i18n="console.publish">Publish</button></div>
            <p id="store-status" class="msg"></p>
          </div>
        </details>
      </div>
    </section>

    <!-- ── Settings ─────────────────────────────────────────────────────── -->
    <section id="panel-settings" class="content panel" role="tabpanel" data-panel="settings" hidden>
      <div class="page-head">
        <div class="grow"><p class="eyebrow" data-i18n="console.node_controls">Node controls</p><h1 data-i18n="console.settings">Settings</h1>
          <p class="lede" data-i18n="console.everything_that_changes_how_this">Everything that changes how this node runs. Kept apart from live status
            so nothing here is a click away from a graph you were only reading.</p></div>
      </div>
      <nav class="subnav" role="tablist" aria-label="Settings sections" data-i18n-attr="aria-label:console.settings_sections">
        <button role="tab" data-subtab="identity" aria-selected="true" data-i18n="console.identity">Identity</button>
        <button role="tab" data-subtab="updates" aria-selected="false" data-i18n="console.updates">Updates</button>
        <button role="tab" data-subtab="security" aria-selected="false" data-i18n="console.security">Security</button>
        <button role="tab" data-subtab="appearance" aria-selected="false" data-i18n="console.this_browser">This browser</button>
        <button role="tab" data-subtab="config" aria-selected="false" data-i18n="console.configuration">Configuration</button>
        <button role="tab" data-subtab="diagnostics" aria-selected="false" data-i18n="console.diagnostics">Diagnostics</button>
        <button role="tab" data-subtab="logs" aria-selected="false" data-i18n="fleet.logs">Logs</button>
        <button role="tab" data-subtab="advanced" aria-selected="false" data-i18n="console.advanced">Advanced</button>
      </nav>

      <div data-sub="identity" class="stack">
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.what_this_node_is_called">What this node is called</h2>
            <div class="sub" data-i18n="console.a_name_you_choose_beside_the_id_you">A name you choose, beside the id you cannot</div></div></div>
          <div class="card-body">
            <p class="muted small">The id is this node's identity and never changes. A
              name is only a label, and not unique: check the id before you trust anything.</p>
            <div class="form-grid">
              <label class="field"><span data-i18n="fleet.name">Name</span>
                <input id="pseudo-input" type="text" maxlength="50" autocomplete="off"
                       placeholder="unnamed" spellcheck="false" data-i18n-attr="placeholder:console.unnamed"></label>
              <label class="field"><span data-i18n="fleet.node_id">Node id</span>
                <input id="pseudo-id" type="text" class="mono" readonly></label>
            </div>
            <div class="btn-row"><button id="pseudo-save" class="primary" data-i18n="console.save_name">Save name</button>
              <button id="pseudo-clear" data-i18n="console.remove_the_name">Remove the name</button></div>
            <p id="pseudo-status" class="msg"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.find_a_node_by_name">Find a node by name</h2>
            <div class="sub" data-i18n="console.whole_or_partial_best_match_first">Whole or partial — best match first</div></div>
            <button id="pseudo-wide" title="Also ask the network for this exact name" data-i18n="console.ask_the_network" data-i18n-attr="title:console.also_ask_the_network_for_this_exact">Ask the network</button></div>
          <div class="card-body">
            <label class="field"><span data-i18n="fleet.name">Name</span>
              <input id="pseudo-search" type="search" autocomplete="off"
                     placeholder="alice" spellcheck="false" data-i18n-attr="placeholder:console.alice"></label>
            <div class="table-wrap"><table class="rows">
              <thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="fleet.node_id">Node id</th><th></th></tr></thead>
              <tbody id="pseudo-results"></tbody></table></div>
            <p id="pseudo-search-status" class="msg"></p>
          </div>
        </article>
      </div>

      <div data-sub="updates" class="stack" hidden>
        <article class="card">
          <div class="card-head"><div class="grow"><h2>This node runs
            <span id="version-pill" class="badge num"></span></h2>
            <div class="sub" data-i18n="console.two_channels_can_replace_that_and">Two channels can replace that, and they are independent</div></div></div>
          <div class="card-body">
            <p class="muted small">The project's own releases come from GitHub and need this
              machine to reach it. Mesh releases come from nodes, signed by a key you pinned, and
              need no web host at all. Either can be the only one available; neither is a fallback
              for the other.</p>
            <p id="update-standing" class="msg"></p>
          </div>
        </article>

        <p class="eyebrow" data-i18n="console.getting_an_update">Getting an update</p>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.from_the_project">From the project</h2>
            <div class="sub" data-i18n="console.this_project_s_published_releases_on">This project's published releases, on GitHub</div></div></div>
          <div class="card-body">
            <p class="muted small">Nothing is installed without you confirming the exact version.
              Applying an update replaces the node's files, then restarts the node if something
              is there to bring it back — otherwise it says so and waits for you.</p>
            <p class="muted small">By default this asks for the latest published release. Set
              <code>update_branch</code> in the configuration to follow a branch instead: the
              version then comes from <code>src/version.py</code> at that branch, and installing
              takes its tree — a branch moves, so one that no longer carries the version you
              confirmed is refused.</p>
            <div class="btn-row">
              <button id="update-check" data-i18n="console.check_for_updates">Check for updates</button>
              <button id="update-apply" class="primary" hidden data-i18n="console.install">Install</button>
            </div>
            <p id="update-status" class="msg"></p>
            <pre id="update-notes" class="block" hidden></pre>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.from_the_mesh">From the mesh</h2>
            <div class="sub" data-i18n="console.find_a_package_by_name_or_by_the">Find a package by name, or by the node that publishes it</div></div>
            <button id="pkg-wide" title="Ask the network, not just what this node already holds" data-i18n="console.ask_the_network" data-i18n-attr="title:console.ask_the_network_not_just_what_this">Ask the network</button></div>
          <div class="card-body stack">
            <p class="muted small">A node publishes its own code, signed with its identity, and
              hands the package to whoever asks — publisher or any node that kept a copy. Nothing
              is listed anywhere: you ask for a name and the directory answers with signed records,
              each carrying its publisher's key. Opening one shows what it says about itself, what
              agrees with it, and the three things you can do — read it, install it, watch it.</p>
            <label class="field"><span data-i18n="console.package_name">Package name</span>
              <input id="pkg-search" type="search" autocomplete="off" spellcheck="false"
                     placeholder="nmesh" data-i18n-attr="placeholder:console.nmesh"></label>
            <div id="pkg-results"></div>
            <p class="muted small">A node's own details page answers the other half of the
              question: open any node and it says whether that machine publishes a version, or
              simply says which one it runs.</p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.what_you_are_watching">What you are watching</h2>
            <div class="sub" data-i18n="console.packages_this_node_checks_on_and">Packages this node checks on, and what it may install alone</div></div></div>
          <div class="card-body stack">
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="pkg.package">Package</th><th data-i18n="console.signed_by">Signed by</th><th data-i18n="console.agreeing">Agreeing</th>
                <th data-i18n="console.automatic">Automatic</th><th></th></tr></thead>
                <tbody id="watch-rows"></tbody></table>
            </div>
            <p id="watch-empty" class="empty" hidden>Nothing is being watched. Open a package and
              turn on <em data-i18n="console.watch_for_new_versions">Watch for new versions</em>.</p>
            <p class="muted small">A subscription names the package, never a publisher, so a
              new signer of one is found without anybody watching them. <strong data-i18n="console.agreeing">Agreeing</strong>
              counts the keys you chose one at a time — the key a release is pinned under, and any
              other you endorsed — that have signed a package carrying the same code, with its
              documentation left out of the comparison. One is that key on its own; ask for more
              and an install without asking waits until that many agree.</p>
            <p id="watch-status" class="msg"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.when_this_node_looks">When this node looks</h2>
            <div class="sub" data-i18n="console.how_often_it_goes_checking_and">How often it goes checking, and whether it bothers when idle</div></div></div>
          <div class="card-body">
            <div class="kv"><div data-i18n="console.sweep">Sweep</div><div id="update-cadence">—</div></div>
            <div class="kv"><div data-i18n="console.while_nobody_is_here">While nobody is here</div><div id="update-idle">—</div></div>
            <div class="kv"><div data-i18n="console.says_which_version_it_runs">Says which version it runs</div><div id="update-recommend">—</div></div>
            <p class="muted small">An announcement always wakes the node, whatever these say: what
              they control is the node going to look on its own, which on a phone is where the
              battery goes. Change them under <strong data-i18n="console.configuration">Configuration</strong>
              (<code>update_check_minutes</code>, <code>update_when_active</code>,
              <code>recommend_version</code>).</p>
          </div>
        </article>

        <p class="eyebrow" data-i18n="console.signing_keys_you_accept">Signing keys you accept</p>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.signing_keys_you_accept">Signing keys you accept</h2>
            <div class="sub" data-i18n="console.each_key_and_what_its_signature_is">Each key, and what its signature is accepted for</div></div></div>
          <div class="card-body stack">
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="console.key">Key</th><th data-i18n="console.accepted_for">Accepted for</th>
                <th data-i18n="console.install_automatically">Install automatically</th>
                <th data-i18n="console.counts_towards_a_quorum">Counts towards a quorum</th><th></th></tr></thead>
                <tbody id="publisher-rows"></tbody></table>
            </div>
            <p id="publisher-empty" class="empty" hidden data-i18n="console.no_key_pinned_this_node_installs">No key pinned — this node installs
              nothing from the mesh on its own. Find a package above and pin the key that signed
              it.</p>
            <p class="muted small" data-i18n="console.keys_are_pinned_from_the_package">Keys are pinned from the package they signed, one press and a
              confirmation: the key arrives inside the record and is checked against the signature
              it made, so there is nothing to copy across from anywhere and nothing to get wrong.</p>
            <p class="muted small">Being on this list is not one permission.
              <strong data-i18n="console.accepted_for">Accepted for</strong> is the first and strongest of the three: a key pinned
              from an app is a party to that app, and nothing signed by it may replace this node's
              own program. That is decided by the record it was pinned from, never by a box here —
              an app's author is not somebody you decided to take a program from.</p>
            <p class="muted small">The other two are separate statements again.
              <strong data-i18n="console.install_automatically">Install automatically</strong> hands that one key a scheduled restart: whoever
              holds it holds this machine, so it applies only to a key accepted for this node's
              code. <strong data-i18n="console.counts_towards_a_quorum">Counts towards a quorum</strong> is far weaker —
              it only lets the key's word count when several endorsed publishers have independently
              signed the <em data-i18n="console.same">same</em> release, which is how code from people you would not trust
              individually can still install itself. Set <code>release_quorum</code> in the
              configuration to say how many must agree; 0 turns that route off. Endorsing is done
              by hand, one key at a time, because that is what somebody minting two hundred
              publishers cannot get around.</p>
            <p id="pin-status" class="msg"></p>
          </div>
        </article>

        <p class="eyebrow" data-i18n="console.publishing_under_a_key">Publishing under a key</p>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.publisher_keys_held_here">Publisher keys held here</h2>
            <div class="sub" data-i18n="console.keys_this_node_can_sign_a_release">Keys this node can sign a release with</div></div></div>
          <div class="card-body stack">
            <p class="muted small">A publisher key is not this node's identity. The identity is
              unlocked for as long as the node runs, because handshakes need it; a publisher key
              lives on disk under a passphrase and is unlocked only for the moment it takes to
              sign. Of everything a key signs here, a release is the one that replaces somebody
              else's program, and it is the one signed least often.</p>
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="fleet.name">Name</th><th data-i18n="console.key">Key</th><th data-i18n="console.where_it_came_from">Where it came from</th>
                <th></th></tr></thead>
                <tbody id="key-rows"></tbody></table>
            </div>
            <p id="key-empty" class="empty" hidden data-i18n="console.no_publisher_key_here_this_node">No publisher key here — this node signs
              releases with its own identity.</p>
            <div class="form-grid">
              <label class="field"><span data-i18n="fleet.name">Name</span>
                <input id="key-label" placeholder="what this key is for" autocomplete="off" data-i18n-attr="placeholder:console.what_this_key_is_for"></label>
              <label class="field"><span data-i18n="console.passphrase">Passphrase</span>
                <input id="key-pass" type="password" autocomplete="new-password">
                <span class="hint" data-i18n="console.it_never_leaves_this_machine_lose_it">It never leaves this machine. Lose it and the key is
                  gone — there is no recovery, which is what makes a copied file useless.</span></label>
            </div>
            <div class="btn-row"><button id="key-create" class="primary" data-i18n="console.make_a_key">Make a key</button></div>
            <details><summary class="small" data-i18n="console.already_have_a_key_file">Already have a key file?</summary>
              <div class="stack">
                <p class="muted small" data-i18n="console.a_key_made_before_this_node_had">A key made before this node had somewhere to keep them is
                  a file nothing can name — and naming it by id is what lets a release be signed
                  with it, or offered to somebody. Give the path and the passphrase above.</p>
                <label class="field"><span data-i18n="console.path_on_this_machine">Path on this machine</span>
                  <input id="key-path" class="mono" placeholder="/path/to/publisher.key"
                         autocomplete="off" spellcheck="false" data-i18n-attr="placeholder:console.path_to_publisher_key"></label>
                <div class="btn-row"><button id="key-import" data-i18n="console.take_it_in">Take it in</button></div>
              </div>
            </details>
            <p id="key-status" class="msg"></p>
          </div>
        </article>

        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.sharing_a_key">Sharing a key</h2>
            <div class="sub" data-i18n="console.handing_one_to_somebody_else_and">Handing one to somebody else, and taking one they offer</div></div></div>
          <div class="card-body stack">
            <p class="muted small">Whoever holds this key can publish under it, and every node
              that pinned it will accept what they sign. It is worth doing when a <em data-i18n="console.team">team</em>
              publishes one thing under one identity; the alternative — everybody keeps their own
              key and consumers pin several — makes a compromise one signer rather than the
              project. Nothing here can tell the two situations apart, so both sides say yes
              explicitly and this node records who handed what to whom.</p>
            <p class="muted small" data-i18n="console.the_secret_is_sealed_to_a_key_the">The secret is sealed to a key the other side generates when
              they accept, so it cannot travel before somebody agrees to receive it, and only
              they can open it. They choose their own passphrase — never yours.</p>

            <div id="key-offers-in" class="stack"></div>

            <div class="form-grid">
              <label class="field"><span data-i18n="console.key_to_share">Key to share</span>
                <select id="share-key"></select></label>
              <label class="field"><span data-i18n="fleet.node_id">Node id</span>
                <input id="share-node" placeholder="who receives it" autocomplete="off"
                       spellcheck="false" class="mono" data-i18n-attr="placeholder:console.who_receives_it"></label>
              <label class="field"><span data-i18n="console.its_passphrase">Its passphrase</span>
                <input id="share-pass" type="password" autocomplete="current-password">
                <span class="hint" data-i18n="console.yours_to_unlock_the_key_here_it_is">Yours, to unlock the key here. It is not sent.</span></label>
            </div>
            <div class="btn-row"><button id="share-go" class="primary" data-i18n="console.offer_this_key">Offer this key</button></div>
            <p id="share-status" class="msg"></p>
            <div id="key-offers-out" class="stack"></div>
          </div>
        </article>

        <p class="eyebrow" data-i18n="console.giving_one">Giving one</p>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.publish_this_node_s_code">Publish this node's code</h2>
            <div class="sub" data-i18n="console.sign_what_is_installed_here_and">Sign what is installed here and offer it to the mesh</div></div></div>
          <div class="card-body stack">
            <p class="muted small">Publishing signs the tree and announces it — nothing is sent
              anywhere. The package moves only when someone who pinned <strong data-i18n="console.this_node_s">this node's</strong>
              key asks for it, and whoever receives it keeps it and can serve the next node. The
              version comes from the tree itself, so a release cannot announce one version and
              carry another.</p>
            <label class="field"><span data-i18n="console.release_notes">Release notes</span>
              <textarea id="publish-notes" rows="3" placeholder="what changed" data-i18n-attr="placeholder:console.what_changed"></textarea></label>
            <div class="form-grid">
              <label class="field"><span data-i18n="console.sign_with">Sign with</span>
                <select id="publish-signer"></select>
                <span class="hint" data-i18n="console.a_publisher_key_is_the_safer_choice">A publisher key is the safer choice: it is unlocked for this
                  one signature. The node identity is already unlocked and always will be.</span></label>
              <label class="field" id="publish-pass-field" hidden><span data-i18n="console.its_passphrase">Its passphrase</span>
                <input id="publish-pass" type="password" autocomplete="current-password"></label>
            </div>
            <div class="kv"><div data-i18n="console.this_node_s_identity_key">This node's identity key</div>
              <div><code id="publish-key" class="inline"></code></div></div>
            <div class="btn-row"><button id="publish-go" data-i18n="console.publish">Publish</button></div>
            <p id="publish-status" class="msg"></p>
          </div>
        </article>
      </div>

      <div data-sub="security" class="stack" hidden>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.console_password">Console password</h2>
            <div class="sub" data-i18n="console.the_only_credential_between_the">The only credential between the network and this node's controls</div></div></div>
          <div class="card-body">
            <p class="muted small">Changing it needs the current one, even from a signed-in session:
              a stolen session must never be able to lock you out of your own node. Every other
              session is signed out; this one stays. Lost it entirely?
              Run <code class="inline">./install.sh --reset-password</code> on the machine itself.</p>
            <div class="form-grid">
              <label class="field"><span data-i18n="console.current_password">Current password</span>
                <input id="pw-current" type="password" autocomplete="current-password"></label>
              <label class="field"><span data-i18n="console.new_password">New password</span>
                <input id="pw-new" type="password" autocomplete="new-password"></label>
              <label class="field"><span data-i18n="console.repeat_new_password">Repeat new password</span>
                <input id="pw-repeat" type="password" autocomplete="new-password"></label>
            </div>
            <div class="btn-row"><button id="pw-save" class="primary" data-i18n="console.change_password">Change password</button></div>
            <p id="pw-status" class="msg"></p>
          </div>
        </article>
      </div>

      <div data-sub="appearance" class="stack" hidden>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.this_browser">This browser</h2>
            <div class="sub" data-i18n="console.preferences_about_this_screen_kept">Preferences about this screen, kept here and nowhere else</div></div></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.these_are_not_settings_of_the_node">These are not settings of the node: they live in this
              browser, so a different machine signed into the same console keeps its own.
              Nothing here is sent anywhere.</p>
            <div class="form-grid">
              <label class="field" for="pref-theme"><span data-i18n="console.theme">Theme</span>
                <select id="pref-theme">
                  <option value="system" data-i18n="console.follow_the_system">Follow the system</option>
                  <option value="light" data-i18n="console.light">Light</option>
                  <option value="dark" data-i18n="console.dark">Dark</option>
                </select></label>
              <label class="check card-like"><input type="checkbox" role="switch" data-expert-toggle>
                <span><b data-i18n="console.expert_mode">Expert mode</b><br><span class="muted small" data-i18n="console.every_number_and_every_setting">Every number and
                  every setting, rather than the decisions they add up to. Only changes what
                  this browser shows — the node behaves the same either way.</span></span></label>
              <label class="field" for="pref-open"><span data-i18n="console.opening_another_app">Opening another app</span>
                <select id="pref-open">
                  <option value="auto" data-i18n="console.decide_by_screen_size">Decide by screen size</option>
                  <option value="window" data-i18n="console.in_a_separate_window">In a separate window</option>
                  <option value="tab" data-i18n="console.in_a_new_tab">In a new tab</option>
                </select>
                <span class="hint" data-i18n="console.following_a_link_into_chat_or_fleet">Following a link into Chat or Fleet — messaging a node
                  from its details, say. A window keeps what you were doing in view;
                  a phone gets a tab either way.</span></label>
            </div>
          </div>
        </article>
      </div>

      <div data-sub="config" class="stack" hidden>
        <article class="card" id="power-card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.energy_and_performance">Energy and performance</h2>
            <div class="sub" data-i18n="console.how_much_this_node_may_spend_to_stay">How much this node may spend to stay quick</div></div>
            <span id="power-pill" class="badge"></span></div>
          <div class="card-body">
            <nav class="segmented" role="tablist" aria-label="How the balance is chosen" data-i18n-attr="aria-label:console.how_the_balance_is_chosen">
              <button role="tab" id="power-tab-manual" data-power-mode="manual"
                      aria-selected="true" data-i18n="console.manual">Manual</button>
              <button role="tab" id="power-tab-adaptive" data-power-mode="adaptive"
                      aria-selected="false">Adaptive <span class="badge info" data-i18n="console.soon">Soon</span></button>
            </nav>
            <div data-power-panel="manual" class="stack">
              <label class="field" for="power-step"><span data-i18n="console.balance">Balance</span>
                <input id="power-step" type="range" min="1" max="10" step="1" value="6"
                       aria-describedby="power-text"></label>
              <div class="scale"><span data-i18n="console.saves_energy">Saves energy</span><b id="power-name"></b>
                <span data-i18n="console.performance">Performance</span></div>
              <p id="power-text" class="power-text"></p>
              <p id="power-custom" class="notice" hidden data-i18n="console.these_settings_were_tuned_by_hand">These settings were tuned by hand and
                match no step. Moving the bar replaces them with the step you choose.</p>
              <dl id="power-values" class="kv only-expert"></dl>
            </div>
            <div data-power-panel="adaptive" class="stack" hidden>
              <p class="muted small" data-i18n="console.coming_soon_the_node_moves_along_the">Coming soon: the node moves along the bar by itself, with
                what it is doing — on battery or on mains, busy or idle. You give it a tendency,
                and it keeps within it.</p>
              <label class="field" for="power-trend"><span data-i18n="console.tendency">Tendency</span>
                <input id="power-trend" type="range" min="1" max="5" step="1" value="3" disabled></label>
              <div class="scale"><span data-i18n="console.save_energy">Save energy</span><b data-i18n="console.neutral">Neutral</b><span data-i18n="console.performance">Performance</span></div>
            </div>
            <p id="power-status" class="msg" role="status"></p>
          </div>
        </article>
        <p class="muted small only-simple" data-i18n="console.expert_mode_shows_every_setting_in">Expert mode shows every setting in the node&rsquo;s
          configuration file, including the ones this bar is made of.</p>
        <article class="card only-expert">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.configuration_file">Configuration file</h2>
            <div class="sub" data-i18n="console.every_option_this_node_reads_from">Every option this node reads from its file</div></div>
            <span id="config-pill" class="badge"></span></div>
          <div class="card-body">
            <p class="muted small">Saved settings marked <b data-i18n="console.applies_now">applies now</b> take effect on the
              running node at once; the others are read when the node starts, and wait for a
              restart. Options passed on the command line still win over the file at the next
              start.</p>
            <p id="config-path" class="msg mono"></p>
            <div id="config-problems" class="notice warn" hidden></div>
            <h3 data-i18n="console.applies_now_2">Applies now</h3>
            <div id="config-fields" class="form-grid"></div>
            <h3 data-i18n="console.after_a_restart">After a restart</h3>
            <div id="config-fields-restart" class="form-grid"></div>
            <div class="btn-row">
              <button id="config-save" class="primary" data-i18n="console.save_configuration">Save configuration</button>
              <button id="config-reload" data-i18n="console.reload_from_file">Reload from file</button>
            </div>
            <p id="config-status" class="msg"></p>
          </div>
        </article>
      </div>

      <div data-sub="diagnostics" class="stack" hidden>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.what_is_running">What is running</h2>
            <div class="sub" data-i18n="console.every_background_job_this_node_keeps">Every background job this node keeps, and what wakes it</div></div>
            <span id="activity-pill" class="badge"></span></div>
          <div class="card-body">
            <p class="muted small">A process CPU figure says how much, never what. Each loop
              declares who it is when it starts and counts its own passes — two attribute writes,
              nothing on the path a packet takes. <b data-i18n="console.wakes_on">Wakes on</b> is the other half: since these
              loops stopped polling, what each one waits for is a real question, and this is the
              answer read off the loop itself rather than a second list kept in step by hand.</p>
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="console.job">Job</th><th data-i18n="console.does">Does</th><th data-i18n="console.wakes_on">Wakes on</th>
                <th class="num" data-i18n="console.passes">Passes</th><th class="num" data-i18n="console.idle">Idle</th></tr></thead>
                <tbody id="activity-rows"></tbody></table>
            </div>
            <p id="activity-empty" class="empty" hidden data-i18n="console.nothing_registered_the_node_is_not">Nothing registered — the node is not started.</p>
          </div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.protocol_trace">Protocol trace</h2>
            <div class="sub" data-i18n="console.what_this_node_actually_sends_and">What this node actually sends and receives, by message type</div></div>
            <span id="trace-pill" class="badge"></span></div>
          <div class="card-body">
            <p class="muted small">For questions the throughput graph cannot answer — like "why are
              two idle nodes talking at all?". <b data-i18n="console.no_payload_is_ever_recorded">No payload is ever recorded</b>, only routing
              metadata: type, size, TTL and node ids. It lives in memory, is bounded, and stops on
              its own.</p>
            <div class="toolbar">
              <button id="trace-start" class="primary" data-i18n="console.start_recording">Start recording</button>
              <button id="trace-stop" data-i18n="console.stop">Stop</button>
              <label class="field narrow"><span class="sr-only" data-i18n="console.seconds">Seconds</span>
                <input id="trace-seconds" type="number" min="1" max="3600" value="120" aria-label="Seconds to record" data-i18n-attr="aria-label:console.seconds_to_record"></label>
              <span class="grow"></span>
              <button id="trace-export" data-i18n="console.download">Download</button>
              <button id="trace-clear" data-i18n="console.clear">Clear</button>
            </div>
            <p id="trace-status" class="msg"></p>
            <div class="table-wrap"><table>
              <thead><tr><th data-i18n="console.message">Message</th><th class="num" data-i18n="console.packets">Packets</th><th class="num" data-i18n="console.bytes">Bytes</th><th class="num" data-i18n="console.rate">Rate</th></tr></thead>
              <tbody id="trace-summary"></tbody></table></div>
          </div>
        </article>
      </div>

      <div data-sub="logs" class="stack" hidden>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.recording">Recording</h2>
            <div class="sub" data-i18n="console.what_this_node_says_about_itself">What this node says about itself — kept only while somebody asks</div></div>
            <span id="nlog-pill" class="badge"></span></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.nothing_is_kept_until_it_is_started">Nothing is kept until it is started, and what was kept is dropped
              when the last one keeping it stops: an operator here, a trace that is running, or a
              console following this log from elsewhere. It lives in memory only, compressed, and
              is bounded by the size below.</p>
            <div class="toolbar">
              <button id="nlog-start" class="primary" data-i18n="console.start_recording">Start recording</button>
              <button id="nlog-stop" data-i18n="console.stop">Stop</button>
              <label class="field narrow"><span data-i18n="console.size_mb">Size, MB</span>
                <input id="nlog-size" type="number" min="1" max="512" step="1" aria-label="Ring size in megabytes" data-i18n-attr="aria-label:console.ring_size_in_megabytes"></label>
              <button id="nlog-resize" data-i18n="console.apply_size">Apply size</button>
              <span class="grow"></span>
              <button id="nlog-clear" data-i18n="console.clear">Clear</button>
            </div>
            <p id="nlog-state" class="msg"></p>
          </div>
        </article>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.live">Live</h2>
            <div class="sub" data-i18n="console.oldest_at_the_top_follows_the_end_as">Oldest at the top, follows the end as lines are written</div></div>
            <span id="nlog-live" class="badge"></span></div>
          <div class="card-body">
            <div class="toolbar">
              <button id="nlog-follow" aria-pressed="true" data-i18n="console.pause">Pause</button>
              <label class="field"><span data-i18n="console.level">Level</span>
                <select id="nlog-level">
                  <option value="" data-i18n="console.everything">Everything</option>
                  <option value="info" data-i18n="console.info_and_above">info and above</option>
                  <option value="warn" data-i18n="console.warnings_and_errors">warnings and errors</option>
                  <option value="error" data-i18n="console.errors_only">errors only</option>
                </select></label>
              <label class="field"><span data-i18n="console.source">Source</span>
                <input id="nlog-source" type="search" list="nlog-sources" placeholder="node, peers, app:…" data-i18n-attr="placeholder:console.node_peers_app"></label>
              <datalist id="nlog-sources"></datalist>
              <label class="field"><span data-i18n="console.contains">Contains</span>
                <input id="nlog-contains" type="search" placeholder="text or a field value" data-i18n-attr="placeholder:console.text_or_a_field_value"></label>
              <span class="grow"></span>
              <button id="nlog-older" data-i18n="console.load_older">Load older</button>
              <button id="nlog-save" data-i18n="console.download">Download</button>
              <button id="nlog-wipe" data-i18n="console.clear_view">Clear view</button>
            </div>
            <div id="nlog-view" class="logview" role="log" aria-live="off" tabindex="0"></div>
            <p id="nlog-note" class="muted small"></p>
          </div>
        </article>
      </div>

      <div data-sub="advanced" class="stack" hidden>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.content_addressed_transfer">Content-addressed transfer</h2>
            <div class="sub" data-i18n="console.raw_dht_package_exchange_not_the">Raw DHT package exchange — not the signed app store</div></div></div>
          <div class="card-body">
            <div class="form-grid">
              <label class="field"><span data-i18n="fleet.name">Name</span><input id="app-name"></label>
              <label class="field"><span data-i18n="console.version">Version</span><input id="app-version" value="1.0.0"></label>
            </div>
            <label class="field"><span data-i18n="term.files">Files</span><input id="app-files" type="file" multiple></label>
            <div class="btn-row"><button id="publish-btn" data-i18n="console.publish_content">Publish content</button></div>
            <code id="app-id-out" class="mono"></code>
            <hr>
            <div class="toolbar">
              <label class="field grow"><span class="sr-only" data-i18n="console.content_id">Content id</span>
                <input id="fetch-id" class="mono" placeholder="40-character content id" spellcheck="false" data-i18n-attr="placeholder:console.40_character_content_id"></label>
              <button id="fetch-btn" data-i18n="console.fetch">Fetch</button></div>
            <div id="app-files-out" class="chips"></div>
            <p id="app-status" class="msg"></p>
          </div>
        </article>
      </div>
    </section>
  </main>
</div>

<dialog id="node-dialog" class="wide" aria-labelledby="node-dialog-title">
  <div class="sheet">
    <header class="sheet-head"><h2 id="node-dialog-title" data-i18n="node.node">Node</h2>
      <button id="node-dialog-close" class="icon" aria-label="Close" data-i18n-attr="aria-label:common.close"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></header>
    <!-- The whole body is the shared node view — the same one /node serves. -->
    <div class="sheet-body"><div id="node-detail"></div></div>
  </div>
</dialog>

<dialog id="map-dialog" class="full" aria-labelledby="map-title">
  <div class="sheet">
    <header class="sheet-head">
      <h2 id="map-title" data-i18n="console.mesh_map">Mesh map</h2>
      <span class="row small muted gap-4 map-legend">
        <span class="row"><i class="dot self"></i>this node</span>
        <span class="row"><i class="dot direct"></i>direct link</span>
        <span class="row"><i class="dot routed"></i>routed session</span>
        <span class="row"><i class="dot reported"></i>reported by a machine you manage</span>
        <span class="row"><i class="seg lossy"></i>losing probes</span>
        <span class="row"><i class="seg failing"></i>failing</span>
        <span class="row"><i class="seg bundled"></i>MLO bundle</span>
        <span class="row"><i class="seg seeking"></i>MLO looking for a second link</span>
      </span>
      <span class="grow"></span>
      <span id="map-summary" class="badge"></span>
      <button id="map-close" class="icon" aria-label="Close" data-i18n-attr="aria-label:common.close"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    </header>
    <div class="sheet-body map-body">
      <div class="map-canvas">
        <svg id="map-svg" class="mesh-graph" viewBox="0 0 900 520" role="img"
             aria-label="Mesh map, draggable and zoomable" data-i18n-attr="aria-label:console.mesh_map_draggable_and_zoomable"></svg>
        <div class="map-zoom" role="group" aria-label="Zoom" data-i18n-attr="aria-label:console.zoom">
          <button id="map-in" class="icon sm" aria-label="Zoom in" data-i18n-attr="aria-label:console.zoom_in">+</button>
          <button id="map-out" class="icon sm" aria-label="Zoom out" data-i18n-attr="aria-label:console.zoom_out">−</button>
          <button id="map-fit" class="icon sm" aria-label="Fit the whole mesh" data-i18n-attr="aria-label:console.fit_the_whole_mesh">⤢</button>
        </div>
        <p id="map-hint" class="map-hint muted tiny" data-i18n="console.drag_to_move_pinch_or_scroll_to_zoom">Drag to move · pinch or scroll to zoom</p>
      </div>
      <aside class="map-side">
        <h3 data-i18n="console.links">Links</h3>
        <div id="map-links" class="stack"></div>
        <div id="map-reported" class="stack"></div>
        <div id="map-grow" class="map-grow stack" hidden>
          <h3 data-i18n="console.beyond_this_node">Beyond this node</h3>
          <p class="tiny muted">While this map is open, the machines you manage
            that granted <code>links</code> report what <i data-i18n="console.they">they</i> are
            connected to, and say so again whenever it changes. What comes back
            is their word, not a measurement: it is drawn dashed, it names who
            said it, and a machine that goes quiet leaves the map within
            seconds rather than lingering.</p>
          <div id="map-grow-list" class="stack"></div>
          <div class="row">
            <button id="map-grow-clear" class="sm" data-i18n="console.drop_what_was_reported">Drop what was reported</button></div>
        </div>
      </aside>
    </div>
  </div>
</dialog>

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


# Only what is genuinely this page's: the two drawings, the QR holder, and the
# app tiles. Everything else comes from the design system — if something here
# starts to look reusable, it belongs in `ui.py`, not in a second copy.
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
#panel-overview .split{align-items:start}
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
"""


CONSOLE_PAGE_JS = r"""
// ── console page ────────────────────────────────────────────────────────────
// Reads /api/state on a timer and paints; every control posts and re-reads.
// Nothing is cached across a reload: what the node says is the truth.

let STATE = null, PREVIOUS = null;
// `false`, or the context epoch a request is in flight for. Never a boolean
// once one is running: see tick().
let TICKING = false;
const RATES = [];                       // ~90 samples, the throughput window
// The last rate measured. A repaint triggered by a change did not measure one
// and must not invent a zero: nothing about the throughput changed because a
// link came up.
let RATE_NOW = {inbound:0, outbound:0};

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
  REFRESH.mount(tick);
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

// ---- polling ---------------------------------------------------------------
function onRoute(section, sub){
  // Leaving the panel that opened it stops the camera: a scanner still running
  // behind a hidden section is a light on somebody's phone with nothing on
  // screen to explain it.
  if(section !== "network" || sub !== "join") stopScan();
  // Who else can let somebody in. Read on entry rather than on a timer: the
  // grants behind it change when a human accepts one, not second by second.
  if(section === "network" && sub === "join"){ loadIssuers(); followJoin("tk-scan-status", true); }
  if(section === "network" && sub === "peers") refreshPeers();
  if(section === "network" && sub === "reach") loadTransportOptions();
  if(section === "settings" && sub === "appearance") paintPrefs();
  if(section === "apps") refreshApps();
  // Read on entry rather than on a timer: both files can be edited by hand, and
  // a stale form would offer to save values they no longer hold.
  if(section === "settings" && sub === "config") loadConfig();
  if(section === "settings" && sub === "diagnostics") loadTrace();
  if(section === "settings" && sub === "logs") NLOG.enter(); else NLOG.leave();
  if(section === "settings" && sub === "updates"){ refreshReleases(); refreshKeys(); }
  if(section === "settings" && sub === "identity") refreshPseudo();
}
// What the section on screen re-reads when the node says something moved,
// rather than only when you arrive on it. Its own list, and deliberately not
// the one above: a configuration file can be edited by hand and is read on
// entry, and a form repainted under the pointer throws away what was being
// typed. Everything here is the node's own truth, so standing still until the
// next visit was simply wrong — the name changed from chat did not appear on
// the page that edits it until a reload.
function refreshLive(){
  const section = ROUTER.section, sub = ROUTER.sub;
  if(section === "network" && sub === "peers") refreshPeers();
  if(section === "settings" && sub === "updates"){ refreshReleases(); refreshKeys(); }
  if(section === "settings" && sub === "identity") refreshPseudo();
}
// One reader of `/api/state`, two reasons to call it.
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
async function tick(sample){
  // Held per context, not as a plain flag: a tick for the node we just left
  // must not make the tick for the node we just entered look redundant. That
  // is how a switch used to leave the old machine's numbers on screen until
  // the next timer — for ever, with auto-refresh off.
  const epoch = CONTEXT.epoch;
  if(TICKING === epoch) return;
  TICKING = epoch;
  try{
    STATE = await CHANNEL.call("node.state");
    if(sample === false) STATE._rates = RATE_NOW;
    else trackRates(STATE);
    paintHeader(STATE); paintMetrics(STATE); paintFirstRun(STATE);
    paintFeed(STATE);
    drawChart(); drawGraph(STATE);
    paintApps(STATE); paintReach(STATE); paintMap(); paintRestart(STATE);
    paintBroken(STATE); paintJoinHint(STATE); paintAlerts(STATE);
    refreshLive();
  }catch(error){
    // The rail is a verdict about the node on screen, so it has to name the
    // one it is about: "Console unreachable" over a machine being managed from
    // a console that is answering fine reads as this console having died.
    if(!isStale(error)) railState("danger", CONTEXT.node
      ? (CONTEXT.label || shortId(CONTEXT.node)) + " is not answering"
      : "Console unreachable");
  }finally{ if(TICKING === epoch) TICKING = false; }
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

// The address field's example, from the schemes this node actually speaks. It
// said `tcp://host:port` whatever the node was running, which on a machine
// speaking only `lora://` is an instruction to type something that cannot work.
function paintJoinHint(state){
  const field = $("join-uri");
  if(!field) return;
  const scheme = (state.transports || [])[0];
  field.placeholder = scheme ? scheme + "://host:port" : "host:port";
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
                  "Its log says why. The rest of this page is still true.");
}

// ---- what wants attention -------------------------------------------------
// The board, not the log: these are always collected, because a node cannot
// know in advance which problem somebody will wish they had been told about.
// One row per problem with a count, never one per occurrence — three hundred
// refused handshakes are one sentence an operator can act on, and a page that
// scrolled them would be a page an attacker writes.
function paintAlerts(state){
  const board = state.alerts || {};
  const rows = board.alerts || [];
  $("alerts-card").hidden = rows.length === 0;
  $("alerts-count").textContent = board.unread
    ? board.unread + " unread" : String(rows.length || "");
  if(!rows.length) return;
  setHTML("alerts-list", rows.map((alert) =>
    '<div class="toolbar' + (alert.acknowledged ? " muted" : "") + '">' +
    badge(alert.level, alert.level === "error" ? "danger" : "warn") +
    '<span class="grow"><b>' + esc(alert.summary || alert.key) + "</b>" +
    (alert.detail ? ' <span class="muted small">' + esc(alert.detail) +
      "</span>" : "") + "</span>" +
    (alert.count > 1 ? '<span class="muted small">' + esc(alert.count) +
      " times</span>" : "") +
    '<span class="muted small">' + esc(alert.source || "") + "</span>" +
    '<span class="muted small">' + esc(fmtAgo(Date.now() / 1000 - alert.at)) +
    "</span>" +
    (alert.acknowledged ? "" : '<button data-alert-ack="' + esc(alert.key) +
      '">Seen</button>') +
    '<button data-alert-drop="' + esc(alert.key) + '">Dismiss</button>' +
    "</div>").join(""));
}
document.addEventListener("click", (event) => {
  const seen = event.target.closest("[data-alert-ack]");
  const gone = event.target.closest("[data-alert-drop]");
  if(!seen && !gone) return;
  const button = seen || gone;
  withBusy(button, async () => {
    await CHANNEL.ask(seen ? "alerts.ack" : "alerts.drop",
                      {key: button.dataset.alertAck || button.dataset.alertDrop});
    await tick(false);
  });
});
$("alerts-clear").addEventListener("click", (event) => {
  withBusy(event.target, async () => {
    await CHANNEL.ask("alerts.drop", {key: ""});
    await tick(false);
  });
});

// The rail is hidden on a phone and the same line shows in the ⋯ menu; written
// once so the two cannot disagree about whether this node is up.
function railState(kind, text){
  ["rail", "more"].forEach((where) => {
    $(where + "-dot").className = "dot " + kind;
    $(where === "rail" ? "rail-text" : "more-state").textContent = text;
  });
}

// ---- header and metrics ----------------------------------------------------
// Two counts, never one: a node may hold several links at once, so "3 links up"
// and "connected to 2 nodes" are both true at the same time. Each label below
// takes the one it actually names.
function paintHeader(state){
  const links = state.link_count || 0, nodes = state.node_count || 0;
  $("self-node").textContent = nodeLabel(state.id, state.pseudo);
  $("self-node").title = state.pseudo ? state.pseudo + "\n" + state.id : state.id;
  const pill = $("node-state");
  pill.textContent = state.running ? "Running · up " + fmtDuration(state.uptime) : "Stopped";
  pill.className = "badge " + (state.running ? "ok" : "danger");
  railState(state.running ? (links ? "live" : "ok") : "danger", state.running
    ? (links ? plural(links, "link") + " up" : "Online, not connected")
    : "Node stopped");
  $("nav-peers").textContent = nodes || "";
  // The running version. It was declared in the markup and assigned by nothing,
  // so Settings → Updates showed an empty badge next to the one question that
  // page exists to answer. Written only when it changes: this runs every tick.
  const versionPill = $("version-pill"), running = state.version || "";
  if(versionPill && versionPill.textContent !== running)
    versionPill.textContent = running;
  // "Looking for a neighbour" was true for a member with nobody around and a
  // lie for a node that has joined nothing — that one is not looking, it cannot
  // authenticate anybody — and it read as a network fault to the one reader who
  // most needed to be told otherwise. Neither the title nor the lede tries to
  // explain an empty node any more: `paintFirstRun` puts the reason and the
  // steps in the card directly below, where they can be said properly.
  $("overview-title").textContent = nodes
    ? "Connected to " + plural(nodes, "node")
    : "Nothing connected";
  $("overview-lede").textContent = nodes
    ? "Health, throughput, and the " + plural(links, "link") + " this node has authenticated."
    : "What this node is doing, and what it is talking to.";
}
// The first console a node shows has nothing on it: no throughput, no peers, an
// empty graph. That is not a fault and it is not an explanation either, and a
// person who has just installed this has no way to tell which of the two it is.
// So while nothing is connected, say where the node stands and what the next
// move is — and get out of the way the moment a link authenticates.
//
// Two situations, and they need different sentences. A node that cannot
// authenticate has to get into a network first; one that can is simply alone,
// which is a normal state with a different next step. A brand-new node and
// somebody about to found a network look identical from here — nothing in the
// store tells them apart — so both paths are offered rather than guessed at.
function paintFirstRun(state){
  const card = $("first-run");
  if(!card) return;
  card.hidden = (state.node_count || 0) > 0;
  const legend = $("map-legend-text");
  if(legend) legend.hidden = !card.hidden;
  if(card.hidden) return;
  const standing = (state.trust || {}).standing;
  const joined = standing === "member" || standing === "root";
  $("first-run-title").textContent = joined
    ? "Nothing is connected right now"
    : "Join a network, or start one";
  $("first-run-sub").textContent = joined
    ? "This node can prove who it is — it has nobody to prove it to"
    : "";
  const steps = joined ? [
    "Add an address for a node you know, under Network → Add a node.",
    "Or leave it: an address this node already knows is redialled on its own, "
      + "and a link that comes back fills this page in.",
  ] : [
    "Join: paste a join ticket from a member under Network → Add a node.",
    "Start: create a ticket on that page and give it to the first node you bring in.",
  ];
  // Through setHTML: this repaints on the cadence, and assigning innerHTML on a
  // timer replaces the list under the reader's finger and drops any selection.
  setHTML("first-run-steps", steps.map((step) => "<li>" + esc(step) + "</li>").join(""));
}
// What just happened, in a few lines. The node keeps a bounded ring of these
// (`activity.py`) written where it already knows something happened — a link, a
// refusal, a release — never per packet, and repeats coalesce onto one row so a
// peer that flaps twice a second cannot push everything else out of view.
//
// Hidden while empty, which on a healthy node that has been up a while is most
// of the time: an empty card is clutter with a heading on it.
function paintFeed(state){
  const rows = (state.recent || []).slice(0, 8);
  const card = $("feed-card");
  if(card) card.hidden = rows.length === 0;
  if(!rows.length) return;
  const now = state.server_time || (Date.now() / 1000);
  setHTML("feed-list", rows.map((row) =>
    '<li><i class="k ' + esc(row.kind) + '"></i>' +
    '<span class="when">' + esc(fmtDuration(Math.max(0, now - row.at))) + '</span>' +
    '<span class="what">' + esc(row.text) + "</span>" +
    (row.count > 1 ? '<span class="n">&times;' + esc(String(row.count)) + "</span>" : "") +
    "</li>").join(""));
}
function paintMetrics(state){
  const load = state.load || {};
  // The simple view keeps the four a person glances at; expert mode adds the
  // ones that only mean something to somebody who knows what a link is.
  const cards = [
    ["Connected nodes", state.node_count || 0, "accent"],
    ["Active links", state.link_count || 0, "only-expert"],
    ["Known nodes", state.routing_size || 0, "only-expert"],
    ["E2E sessions", (state.e2e_sessions || []).length, "only-expert"],
    ["Inbound", fmtRate(state._rates.inbound), ""],
    ["Outbound", fmtRate(state._rates.outbound), ""],
    // Of what left this node, how much was somebody else's. Relaying is the
    // one thing a node spends bandwidth on with nothing of its own to show for
    // it, and it was indistinguishable from its own traffic in every number
    // here. CPU and memory are this **process**, not the machine.
    ["Relayed", fmtBytes((state.total || {}).bytes_relayed || 0), "only-expert"],
    ["CPU (this node)", load.cpu_percent == null ? "—" : Math.round(load.cpu_percent) + "%", ""],
    ["Memory (this node)", fmtBytes(load.rss_bytes), "only-expert"],
  ];
  // The cards are the shape; the numbers are written into them. Rewriting the
  // markup every two seconds replaced eight elements that had not changed —
  // losing any text selected in them, and the element under a click about to
  // land.
  const values = {};
  cards.forEach(([label, value]) => { values["metric:" + label] = String(value); });
  paintLive("metrics", cards.map(([label]) => label).join("|"),
    () => cards.map(([label, , tone]) =>
      '<div class="stat ' + tone + '"><span class="v" data-v="metric:' + esc(label) +
      '"></span><span class="k">' + esc(label) + "</span></div>").join(""),
    values);
  $("rate-in").textContent = fmtRate(state._rates.inbound);
  $("rate-out").textContent = fmtRate(state._rates.outbound);
}

// ---- throughput ------------------------------------------------------------
// Drawn from the theme's own variables, so the graph follows the theme instead
// of being a dark rectangle in a light page.
// `getPropertyValue` hands back the token's *text*, which for a semantic token
// is another `var(...)` — something canvas cannot paint. Bouncing it through a
// real element makes the browser resolve it to an actual colour.
const PROBE = document.createElement("span");
PROBE.style.display = "none";
document.body.appendChild(PROBE);
function cssColour(name){
  PROBE.style.color = "var(" + name + ")";
  return getComputedStyle(PROBE).color || "#888";
}
function withAlpha(colour, alpha){
  const parts = colour.match(/[\d.]+/g);
  return parts && parts.length >= 3
    ? "rgba(" + parts[0] + "," + parts[1] + "," + parts[2] + "," + alpha + ")" : colour;
}
// The vertical scale, in round numbers. A chart whose top is "the peak" has an
// axis that means nothing — 1.37 MB/s is not a value anybody reads a line
// against — and it jumps with every new sample. The top is the next step of
// 1, 2, 2.5 or 5 above the peak, every label in one unit (the one `fmtBytes`
// would name the top in), so the gridlines carry figures a person can read and
// the scale only moves when the traffic changes by a real amount. Never under
// 1 kB/s, so an idle node draws a quiet floor rather than an axis of bytes.
const RATE_UNITS = ["B/s","kB/s","MB/s","GB/s","TB/s"];
function niceScale(peak, lines){
  lines = lines || 4;
  const value = Math.max(1024, Number(peak) || 0);
  let base = 1, unit = 0;
  while(value / base >= 1024 && unit < RATE_UNITS.length - 1){ base *= 1024; unit++; }
  const raw = value / base / lines;
  const power = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((m) => m >= raw);
  const count = Math.max(1, Math.ceil(value / base / step - 1e-9));
  const ticks = [];
  for(let index = 0; index <= count; index++) ticks.push(index * step * base);
  return {top: count * step * base, ticks, base, unit: RATE_UNITS[unit]};
}
// Short, so a narrow card keeps its drawing: "0.25 MB/s", never "0.250".
function tickLabel(value, scale){
  if(!value) return "0";
  return String(Number((value / scale.base).toFixed(2))) + " " + scale.unit;
}
function drawChart(){
  const canvas = $("chart");
  if(!canvas.clientWidth) return;
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth, height = Math.max(160, canvas.clientHeight);
  if(canvas.width !== Math.floor(width * ratio) || canvas.height !== Math.floor(height * ratio)){
    canvas.width = Math.floor(width * ratio); canvas.height = Math.floor(height * ratio);
  }
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);

  const grid = cssColour("--border"), accent = cssColour("--accent"), warn = cssColour("--warn");
  const muted = cssColour("--text-muted");
  const peak = Math.max(0, ...RATES.flatMap((point) => [point.inbound, point.outbound]));
  $("chart-peak").textContent = RATES.length ? fmtRate(peak) : "—";
  const scale = niceScale(peak);

  // Small type, the page's own face: the labels are there to be read against
  // a line, not to be the chart.
  const font = getComputedStyle(canvas).fontFamily || "sans-serif";
  context.font = "10px " + font;
  context.textBaseline = "middle";
  const labels = scale.ticks.map((value) => tickLabel(value, scale));
  const gutter = Math.ceil(Math.max(...labels.map((text) => context.measureText(text).width))) + 8;
  const top = 8, bottom = height - 18;
  const plotW = Math.max(10, width - gutter);
  const level = (value) => bottom - value * (bottom - top) / scale.top;

  context.lineWidth = 1;
  scale.ticks.forEach((value, index) => {
    const y = Math.round(level(value)) + .5;
    context.strokeStyle = grid;
    context.beginPath(); context.moveTo(gutter, y); context.lineTo(width, y); context.stroke();
    context.fillStyle = muted; context.textAlign = "right";
    context.fillText(labels[index], gutter - 6, y);
  });

  // Time runs along the bottom from the samples' own clock, so a paused
  // refresh or a slow node shows as the gap it is rather than being squeezed.
  const first = RATES.length ? RATES[0].t : 0, last = RATES.length ? RATES[RATES.length - 1].t : 0;
  const span = Math.max(1, last - first);
  const at = (point, index) => RATES.length < 2 ? gutter
    : gutter + (point.t != null ? (point.t - first) / span
                                : index / (RATES.length - 1)) * plotW;
  context.fillStyle = muted; context.textBaseline = "alphabetic";
  if(RATES.length >= 2){
    context.textAlign = "left";
    context.fillText("−" + fmtDuration(span), gutter, height - 3);
    context.textAlign = "right";
    context.fillText("now", width, height - 3);
  }
  const draw = (key, colour) => {
    if(RATES.length < 2) return;
    context.beginPath();
    RATES.forEach((point, index) => {
      const x = at(point, index), y = level(point[key]);
      index ? context.lineTo(x, y) : context.moveTo(x, y);
    });
    const fill = context.createLinearGradient(0, top, 0, bottom);
    fill.addColorStop(0, withAlpha(colour, .28)); fill.addColorStop(1, withAlpha(colour, 0));
    context.strokeStyle = colour; context.lineWidth = 2; context.lineJoin = "round";
    context.stroke();
    context.lineTo(at(RATES[RATES.length - 1], RATES.length - 1), bottom);
    context.lineTo(gutter, bottom); context.closePath();
    context.fillStyle = fill; context.fill();
  };
  draw("inbound", accent); draw("outbound", warn);
}
window.addEventListener("resize", debounce(drawChart, 120));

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
    if(caption) caption.textContent = node.since ? "up " + fmtDuration(node.since) : "";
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

// Multi-link operation, in words an operator reads without the manual.
const MLO_WORDS = {
  seeking: "looking for a second link",
  forming: "second link up, measuring",
  apart: "two links, too far apart to bundle",
  active: "bundled",
  degraded: "bundled, a link benched for losing",
  parallel: "several links, not bundled",
};
function mloWords(node){
  const state = node.state || {};
  if(!state.mlo) return "";
  if(state.mlo === "active") return "bundled on " + state.carrying + " links";
  if(state.mlo === "seeking" && state.retry_in)
    return MLO_WORDS.seeking + ", next try in " + fmtDuration(state.retry_in);
  if(state.mlo === "apart" && state.apart_ms != null)
    return "two links " + state.apart_ms + " ms apart, too far to bundle";
  return MLO_WORDS[state.mlo] || state.mlo;
}

function edgeLabelText(node){
  const quality = node.quality || {}, state = node.state || {};
  const loss = state.loss == null ? quality.loss : state.loss;
  const mlo = {active: "MLO ×" + (state.carrying || 2), degraded: "MLO, 1 benched",
               forming: "MLO measuring", seeking: "MLO seeking",
               apart: "MLO too far apart"}[state.mlo];
  return (node.transport || "?") +
    (node.rtt_ms == null ? "" : " · " + node.rtt_ms + " ms") +
    (loss ? " · " + Math.round(loss * 100) + "% loss" : "") +
    (mlo ? " · " + mlo : "") +
    ((state.profile || []).length ? " · " + state.profile.join(", ") : "");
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
  const summary = direct + " direct" + (routed ? " · " + routed + " routed" : "");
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
    text.textContent = kind === "self" ? "this node"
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
                               "Direct link to " + node.id,
                               node.since ? "up " + fmtDuration(node.since) : ""));
  routed.forEach((node) => dot(node.id, place.get(node.id), "routed",
                               "Routed session with " + node.id + " via " + node.via, null));
  grown.nodes.forEach((node) => dot(node.id, place.get(node.id), "reported",
                                    "Reported by " + node.from + ": " + node.id,
                                    "reported"));
  dot(state.id, centre, "self", "This node");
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
    badge("reported", "") + overlayBadges(node.id) + "</div>" +
    '<div class="tiny muted">said by ' + esc(shortId(node.from)) + " · " +
    esc(fmtAgo((Date.now() - node.at) / 1000)) + "</div>" +
    '<div class="btn-row"><button class="sm" data-link-details="' + esc(node.id) +
    '">Details</button></div></div>').join("") : "");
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
        '">MLO: ' + esc(mloWords(node)) + "</div>" : "") +
      '<div class="tiny muted">' +
      (node.rtt_ms == null ? "no probe yet" : node.rtt_ms + " ms" +
        (quality.jitter_ms ? " ±" + quality.jitter_ms : "")) +
      " · " + fmtBytes((counters.bytes_in || 0) + (counters.bytes_out || 0)) +
      (node.since ? " · up " + fmtDuration(node.since) : "") + "</div>" +
      (node.remote ? '<div class="tiny muted mono truncate">' + esc(node.remote) + "</div>" : "") +
      sparkHTML(quality.samples_ms, {width:240, height:22}) +
      '<div class="btn-row"><button class="sm" data-link-details="' + esc(node.id) +
      '">Details</button></div></div>';
  }).join("") : emptyHTML("No direct link",
                          "Nothing to watch until this node has a neighbour."));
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
  const [targets, overlay] = await Promise.all([askFleet("map_targets"),
                                                askFleet("map_overlay")]);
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
  const answer = await askFleet("map_links");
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
    const name = target.label || target.pseudo || shortId(id);
    const said = fresh.get(id);
    // Three states and they are different things: it is telling us its links
    // now, it has been asked and has not answered, or it never granted this.
    const state = said
      ? badge(plural(said.links, "link") + " · " + Math.round(said.age) + "s ago", "ok")
      : (following.has(id) ? badge("waiting", "warn") : badge("idle", ""));
    return '<div class="row"><span class="grow truncate">' + esc(name) + "</span>" +
      state + "</div>";
  }).join("") || '<p class="tiny muted">No machine here has granted <code>links</code>.</p>');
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
  $("map-hint").textContent = unit > 2.6
    ? "Zoom in for names · tap a node for its details"
    : "Drag to move · pinch or scroll to zoom";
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
$("self-node").addEventListener("click", () => STATE &&
  openNode(STATE.id, {id:STATE.id, connected:true, self:true, addresses:STATE.advertised || []}));

// ---- paged lists -----------------------------------------------------------
// One paging implementation for peers and installed packages: same controls,
// same empty states, same failure text.
const PAGES = {
  active:{scope:"active", query:"", limit:20, offset:0, total:0},
  known:{scope:"known", query:"", limit:20, offset:0, total:0},
  installed:{query:"", limit:20, offset:0, total:0},
};
const PAGE_URL = {installed:"/api/store/installed"};
async function fetchPage(kind){
  const page = PAGES[kind];
  // The node tables are an operation; the installed list is still a route.
  const data = page.scope
    ? await CHANNEL.call("node.list", {scope:page.scope, query:page.query,
                                       limit:page.limit, offset:page.offset})
    : await legacyPage(kind, page);
  page.total = data.total;
  return data.items || [];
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
  const first = page.total ? page.offset + 1 : 0;
  const last = Math.min(page.total, page.offset + page.limit);
  element.innerHTML = '<span class="grow num">' + first + "–" + last + " of " + page.total +
    '</span><button class="sm" data-page="prev"' + (page.offset === 0 ? " disabled" : "") +
    '>Previous</button><button class="sm" data-page="next"' +
    (page.offset + page.limit >= page.total ? " disabled" : "") + ">Next</button>";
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

// ---- peers -----------------------------------------------------------------
async function refreshPeers(){
  await Promise.all([paintNodes("active"), paintNodes("known")]);
}
// One node may hold several links at once — a LAN address and a punched UDP
// path, say. Listing them flat makes a node with five links look like five
// nodes, and hides the only number that matters at a glance: the best one it
// has. So the table is one row per *node*, opening onto its links.
// Per table, not shared: a node with three links in "active" may have one entry
// in "known", and pruning the shared set against the wrong table folded the row
// back on the next refresh.
const LINKS_OPEN = {active: new Set(), known: new Set()};

function groupByNode(items){
  const order = [], byNode = new Map();
  for(const item of items){
    let group = byNode.get(item.id);
    if(!group){
      group = {id:item.id, pseudo:item.pseudo || "", links:[], best:null, node:item};
      byNode.set(item.id, group);
      order.push(group);
    }
    group.links.push(item);
    const rtt = item.rtt_ms;
    // The best link is the yardstick, and its jitter is the one worth showing:
    // the jitter of a link nobody is using answers no question.
    if(rtt != null && (group.best == null || rtt < group.best.rtt_ms)) group.best = item;
  }
  return order;
}

// A row's *shape* is what it is a row of; its numbers are written in afterwards
// (see `rowValues` and `paintLive`). One row per link, keyed by the link, so a
// table repainted every second keeps the row under the reader's finger.
function rowKey(node, inner){
  return (inner ? "l:" : "n:") + node.id +
         (inner ? "|" + ((node.link || {}).scheme || node.transport || "?") +
                  "|" + ((node.link || {}).remote || "") : "");
}

function linkRowHTML(node, kind, inner){
  const transport = node.transport ||
    ((node.addresses || [])[0] || "").split(":", 1)[0] || "—";
  const key = rowKey(node, inner);
  return '<tr class="link-row"' + (inner ? ' data-inner' : ' data-clickable') +
    ' data-node-id="' + esc(node.id) + '">' +
    '<td class="mono">' + (inner ? '<span class="link-in"></span>' : "") +
      esc(inner ? (transport + " link") : nodeLabel(node.id, node.pseudo)) + "</td>" +
    '<td><span class="badge" data-base="badge" data-v="' + esc(key + ":state") +
      '"></span> <span data-v="' + esc(key + ":loss") + '"></span></td>' +
    "<td>" + esc(transport) +
      ((node.link && node.link.remote)
        ? '<div class="tiny muted mono truncate">' + esc(node.link.remote) + "</div>" : "") +
    "</td>" +
    '<td class="num"><span data-v="' + esc(key + ":rtt") + '"></span>' +
      '<div class="tiny muted" data-v="' + esc(key + ":jitter") + '"></div></td>' +
    '<td data-v="' + esc(key + ":seen") + '"></td>' +
    '<td class="tight">' + (inner ? "" :
      '<button class="sm" data-node-id="' + esc(node.id) + '">Details</button>') +
    "</td></tr>";
}

// The numbers of one row, whether it stands for a node or for one of its links.
function rowValues(node, inner, out){
  const key = rowKey(node, inner);
  const quality = (node.link || {}).quality || {};
  const loss = quality.loss == null ? null : Math.round(quality.loss * 100);
  // "silent" is not a worse "no key" — it is a different fact, and the one that
  // explains a row that never changes: this id has never once answered a lookup
  // of ours, so we have stopped asking after it and stopped naming it to
  // others. It says nothing about the node; anyone who can reach it still does.
  out[key + ":state"] = node.silent
    ? {text: "never answers", tone: "warn"}
    : {text: node.connected ? "authenticated" : (node.has_key ? "key known" : "no key"),
       tone: node.connected ? "ok" : (node.has_key ? "" : "warn")};
  out[key + ":loss"] = {html: loss ? badge(loss + "% loss", "warn") : ""};
  out[key + ":rtt"] = node.rtt_ms == null ? "—" : node.rtt_ms + " ms";
  out[key + ":jitter"] = quality.jitter_ms ? "±" + quality.jitter_ms + " ms" : "";
  out[key + ":seen"] = node.seen_ago == null ? "live" : fmtAgo(node.seen_ago);
  return out;
}

function groupRowHTML(group, unfolded){
  const open = unfolded.has(group.id);
  const best = group.best || group.links[0];
  const quality = (best.link || {}).quality || {};
  const schemes = [...new Set(group.links.map((link) => link.transport ||
    ((link.link || {}).scheme) || "?"))];
  const key = "g:" + group.id;
  return '<tr class="link-row group" data-clickable data-node-id="' + esc(group.id) +
    '"><td class="mono"><span class="cell-row">' +
    '<button class="icon sm fold" data-fold="' + esc(group.id) + '" aria-expanded="' +
    (open ? "true" : "false") + '" aria-label="' +
    (open ? "Hide" : "Show") + ' the links to ' + esc(nodeLabel(group.id, group.pseudo)) + '">' +
    '<svg class="ic turn" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 9.5 12 15.5l6-6"/></svg>' +
    "</button>" + esc(nodeLabel(group.id, group.pseudo)) + "</span></td>" +
    '<td><span class="badge ok">' + esc(plural(group.links.length, "link")) +
      '</span> <span data-v="' + esc(key + ":mlo") + '"></span></td>' +
    "<td>" + esc(schemes.join(", ")) + "</td>" +
    '<td class="num"><span data-v="' + esc(key + ":rtt") + '"></span>' +
      '<div class="tiny muted" data-v="' + esc(key + ":jitter") + '"></div></td>' +
    '<td data-v="' + esc(key + ":seen") + '"></td>' +
    '<td class="tight"><button class="sm" data-node-id="' + esc(group.id) +
    '">Details</button></td></tr>';
}

function groupValues(group, out){
  const key = "g:" + group.id;
  const best = group.best || group.links[0];
  const quality = (best.link || {}).quality || {};
  out[key + ":rtt"] = best.rtt_ms == null ? "—" : best.rtt_ms + " ms";
  out[key + ":jitter"] = quality.jitter_ms ? "±" + quality.jitter_ms + " ms" : "";
  out[key + ":seen"] = best.seen_ago == null ? "live" : fmtAgo(best.seen_ago);
  // What MLO makes of these links, as the node decided it: the topology carries
  // it per node, so it is read from there rather than guessed from the count.
  const drawn = (((STATE || {}).topology || {}).direct || []).find(
    (node) => node.id === group.id);
  const mlo = ((drawn || {}).state || {}).mlo;
  out[key + ":mlo"] = {html: mlo && mlo !== "parallel"
    ? badge({active: "MLO bundled", degraded: "MLO, 1 benched",
             forming: "MLO measuring", seeking: "MLO seeking",
             apart: "MLO too far apart"}[mlo] || mlo,
            {active: "ok", degraded: "warn"}[mlo] || "")
    : ""};
  return out;
}

async function paintNodes(kind){
  const body = $(kind + "-list");
  if(!body.childElementCount) body.innerHTML = spanRow(6, skeletonHTML(3));
  try{
    const items = await fetchPage(kind);
    $(kind + "-count").textContent = PAGES[kind].total;
    const groups = groupByNode(items);
    // A node that is *gone* has nothing to unfold. A node that momentarily
    // shows one link has not gone anywhere — a flapping second link used to
    // fold the row shut under the reader, and it stayed shut.
    const unfolded = LINKS_OPEN[kind];
    [...unfolded].forEach((id) => {
      if(!groups.some((entry) => entry.id === id)) unfolded.delete(id);
    });
    if(!groups.length){
      setHTML(body, spanRow(6, emptyHTML(
        PAGES[kind].query ? "No node matches that" :
          kind === "active" ? "Not connected to any node yet" : "No known node yet",
        PAGES[kind].query ? "Try a shorter prefix of the id, or an address." :
          kind === "active" ? "Add one from Network → Add a node."
                            : "Nodes appear here once this one has heard of them.")));
      body.dataset.shape = "";
    }else{
      // Which rows exist decides the markup; their numbers are written into it.
      // Rebuilding the table every second replaced the row under the reader's
      // finger and shut every row they had unfolded.
      const shape = JSON.stringify(groups.map((group) => [
        group.id, group.pseudo, group.links.length > 1 && unfolded.has(group.id),
        group.links.map((link) => rowKey(link, group.links.length > 1))]));
      const values = {};
      groups.forEach((group) => {
        if(group.links.length > 1){
          groupValues(group, values);
          if(unfolded.has(group.id))
            group.links.forEach((link) => rowValues(link, true, values));
        }else rowValues(group.links[0], false, values);
      });
      paintLive(body, shape, () => groups.map((group) =>
        group.links.length > 1
          ? groupRowHTML(group, unfolded) + (unfolded.has(group.id)
              ? group.links.map((link) => linkRowHTML(link, kind, true)).join("") : "")
          : linkRowHTML(group.links[0], kind, false)).join(""), values);
    }
    paintPager(kind, kind + "-pager", () => paintNodes(kind));
  }catch(error){
    // A reply from the node we just left is not this node failing: the switch
    // has already asked for everything again, and painting an error over it
    // would be the console reporting its own bookkeeping as a fault.
    if(isStale(error)) return;
    setHTML(body, spanRow(6, errorHTML("Node list unavailable",
      "The console could not read the routing table just now.")));
    body.dataset.shape = "";
  }
}
["active-list", "known-list"].forEach((id) => $(id).addEventListener("click", (event) => {
  const fold = event.target.closest("[data-fold]");
  if(fold){
    const kind = id.split("-")[0], node = fold.dataset.fold;
    if(LINKS_OPEN[kind].has(node)) LINKS_OPEN[kind].delete(node);
    else LINKS_OPEN[kind].add(node);
    paintNodes(kind);
    return;
  }
  const row = event.target.closest("[data-node-id]");
  if(row) openNode(row.dataset.nodeId);
}));
$("active-search").addEventListener("input", debounce(() => {
  PAGES.active.query = $("active-search").value.trim(); PAGES.active.offset = 0; paintNodes("active");
}));
$("known-search").addEventListener("input", debounce(() => {
  PAGES.known.query = $("known-search").value.trim(); PAGES.known.offset = 0; paintNodes("known");
}));
$("known-limit").addEventListener("change", () => {
  PAGES.known.limit = Math.max(1, Math.min(100, parseInt($("known-limit").value, 10) || 20));
  PAGES.known.offset = 0;
  paintNodes("known");
});
$("ping-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  try{
    const data = await CHANNEL.call("node.ping");
    toast(t("console.sent_probe_s", {sent: (data.sent || 0)}));
    setTimeout(tick, 800);
  }catch(_){ toast(t("console.ping_failed"), "danger"); }
}));
$("go-join").addEventListener("click", () => ROUTER.go("network", "join"));
$("standing-go").addEventListener("click", () => ROUTER.go("network", "join"));
$("first-run-go").addEventListener("click", () => ROUTER.go("network", "join"));

// ---- node details ----------------------------------------------------------
let DETAIL_ID = null;
// The dialog is a frame; what is inside it is the shared view, which is also
// what /node serves. One description of a node, wherever it is looked at.
async function openNode(id, seed){
  DETAIL_ID = id;
  const dialog = $("node-dialog");
  if(!dialog.open) dialog.showModal();
  $("node-dialog-title").textContent = nodeLabel(id, (seed && seed.pseudo) || MAP_NAMES[id] || "");
  await NODEVIEW.mount("node-detail", id, {
    selfId: STATE ? STATE.id : null,
    seed,
    onGone(){ dialog.close(); Promise.all([refreshPeers(), tick()]); },
  });
}
$("node-dialog-close").addEventListener("click", () => $("node-dialog").close());

// ---- reachability ----------------------------------------------------------
function paintReach(state){
  const network = state.network || {};
  // What is left here is about the *node*: can it see out at all, and how many
  // seeks are in flight. A public IP is a fact about IP, and it now lives in
  // the transport that dials with it.
  const summary = [
    ["Internet", network.internet == null ? "Checking…" : network.internet ? "Online" : "Offline"],
    ["Pending seeks", state.pending_seeks || 0],
  ];
  setHTML("network-summary", summary.map(([key, value]) =>
    '<div class="stat sm"><span class="v">' + esc(value) +
    '</span><span class="k">' + esc(key) + "</span></div>").join(""));
  const transports = state.transport_details || [];
  // Aggregated from the live links rather than reported per scheme: the peers
  // are where the bytes and the latency actually are.
  const byScheme = {};
  for(const peer of (state.peers || [])){
    const link = peer.link || {};
    const scheme = link.scheme || peer.transport || "?";
    const row = byScheme[scheme] || (byScheme[scheme] = {bytes:0, rtt:[], links:0});
    row.links++;
    row.bytes += ((link.counters || {}).bytes_in || 0) + ((link.counters || {}).bytes_out || 0);
    const rtt = (link.quality || {}).rtt_ms;
    if(rtt != null) row.rtt.push(rtt);
  }
  TRANSPORT_LIVE = byScheme;
  $("dyn-toggle").textContent = t(state.dynamic_address ? "console.dynamic_addressing_on" : "console.dynamic_addressing_off");
  paintBalance(state);
  paintMLO(state);
  const address = [
    ["Advertised", (state.advertised || []).join("\n") || "None"],
    ["Local IPs", (state.local_ips || []).join(", ") || "None"],
    ["Schemes", (state.transports || []).join(", ") || "None"],
  ];
  paintLive("addressing", "addressing",
    () => address.map(([key]) => "<dt>" + esc(key) + '</dt><dd class="mono pre" data-v="addr:' +
      esc(key) + '"></dd>').join(""),
    Object.fromEntries(address.map(([key, value]) => ["addr:" + key, value])));
  paintTransportLive(state);
  paintActivity(state);
  paintTrust(state);
  paintAbuse(state);
  paintRefusals(state);
}
// Worst first, and hidden entirely while there is nothing: an empty table is
// the normal state of this list and should read as one.
function paintAbuse(state){
  const rows = ((state.abuse || {}).nodes) || [];
  $("abuse-card").hidden = rows.length === 0;
  if(!rows.length) return;
  const cell = (key) => '<span data-v="' + esc(key) + '"></span>';
  const label = {ok:"watched", suspect:"not served", hostile:"refused"};
  const values = {};
  rows.forEach((row) => {
    values[row.node + ":standing"] = label[row.standing] || row.standing;
    values[row.node + ":score"] = row.score;
    // Both numbers, because they are two different claims: how many nodes said
    // it, and how many independent voices that came to. When a crowd turns out
    // to be one line of descent, showing only the first would be a number the
    // score does not agree with.
    values[row.node + ":accusers"] = row.voices < row.accusers
      ? row.accusers + " (" + row.voices + " independent)" : row.accusers;
    values[row.node + ":reason"] = row.reason || "—";
  });
  paintBehaviour(state);
  paintLive("abuse-list", rows.map((row) => row.node).join("|"),
    () => rows.map((row) =>
      '<tr><td class="mono">' + esc(shortId(row.node)) +
      "</td><td>" + cell(row.node + ":standing") +
      '</td><td class="num">' + cell(row.node + ":score") +
      '</td><td class="num">' + cell(row.node + ":accusers") +
      "</td><td>" + cell(row.node + ":reason") +
      '</td><td><button data-forgive="' + esc(row.node) + '">Clear</button></td></tr>'
    ).join(""),
    values);
}
// One line per rule: what it noticed last sweep, and whether it was told to
// stop talking. A rule that fires on most peers is measuring this node — its
// clock, its uplink — so it disarms itself, and saying so is the point: a
// detector that goes quiet without explaining looks exactly like one with
// nothing to report.
function paintBehaviour(state){
  const behaviour = state.behaviour || {};
  paintNotices(behaviour.notices || []);
  const rules = behaviour.rules || [];
  if(!rules.length) return;
  const rows = rules.map((rule) => [rule.id,
    rule.disarmed ? "disarmed — it fired on most peers, so it is measuring this node"
                  : (rule.fired ? rule.fired + " peer(s): " + rule.summary
                                : "nothing: " + rule.summary)]);
  paintLive("behaviour", rules.map((rule) => rule.id).join("|"),
    () => rows.map(([id]) => "<dt>" + esc(id) + '</dt><dd data-v="rule:' +
      esc(id) + '"></dd>').join(""),
    Object.fromEntries(rows.map(([id, text]) => ["rule:" + id, text])));
}
// A notice is a question for the operator, not a verdict — so the row offers
// the only answer this node cannot work out for itself. Each row carries what
// the rule actually saw: two families land here now, and one heading cannot
// say what both of them mean.
function paintNotices(notices){
  const host = $("notice-list");
  if(!host) return;
  $("notice-block").hidden = notices.length === 0;
  if(!notices.length) return;
  setHTML("notice-list", notices.map((notice) =>
    '<div class="toolbar"><code class="mono">' + esc(shortId(notice.node)) +
    '</code><span class="muted small grow">' + esc(notice.summary || "") +
    '</span><span class="muted small">' + esc(fmtAgo(Date.now() / 1000 - notice.at)) +
    '</span><button data-accepted="' + esc(notice.node) + '">That was me</button></div>'
  ).join(""));
}
document.addEventListener("click", (event) => {
  const accepted = event.target.closest("[data-accepted]");
  if(accepted){
    withBusy(accepted, async () => {
      await CHANNEL.ask("trust.accept_change",
        {node:accepted.dataset.accepted});
    });
    return;
  }
  const target = event.target.closest("[data-forgive]");
  if(!target) return;
  withBusy(target, async () => {
    const {ok} = await CHANNEL.ask("trust.forgive",
      {node:target.dataset.forgive});
    if(!ok) setMessage("manage-status", t("console.nothing_held_against_that_node"), true);
  });
});
// The membership, said out loud — and said in one place. `standing` is the
// node's own word for where this node stands (see `trust_status`); the console
// renders it and never re-derives it, because two expressions for one quantity
// is two chances to disagree about what the node is.
//
// "Only our own root" used to be one sentence covering three different
// situations — a founder, a node whose membership lapsed, and a node that never
// joined — of which two are broken and one is normal, and all three read the
// same. They are separate words now.
const STANDING_TEXT = {
  member:  {label: "Member of a network"},
  root:    {label: "This network's own root"},
  expired: {label: "Membership has run out",
            head: "This node's membership has run out.",
            what: "Nothing on the network will authenticate it any more, and every "
                + "link it tries is refused without a word. A membership that has "
                + "lapsed cannot be renewed — the way back in is a fresh invitation "
                + "from a node that is still a member.",
            level: "danger"},
  none:    {label: "Not a member of any network",
            head: "Not in a network.",
            what: "Every link is refused until it joins one or starts its own.",
            level: "danger"},
};
// The two broken standings, plus the deadline that has stopped being a
// countdown. Anything else returns nothing and the bar stays down.
function standingNotice(trust){
  if(trust.standing === "member" && trust.seconds_left
     && trust.seconds_left <= 3 * 86400){
    // Renewal starts a month out and asks again every six hours, so by three
    // days it has gone unanswered something like a hundred times. That is not a
    // countdown any more, it is a fault with a deadline on it.
    return {level: "warn",
            head: "This node's membership expires in " + fmtDuration(trust.seconds_left) + ".",
            what: "It has been asking the node that admitted it since a month before "
                + "the deadline, without an answer. Check that node is still reachable: "
                + "once the membership lapses, only a fresh invitation gets it back."};
  }
  const known = STANDING_TEXT[trust.standing];
  return known && known.level ? known : null;
}
// Across the top of whatever page the reader is on, not filed under Network: a
// node that cannot authenticate has no working page, and every symptom of it
// shows up somewhere else as something that looks like a broken network.
function paintStandingBar(state){
  const bar = $("standing-bar");
  if(!bar) return;
  const notice = standingNotice(state.trust || {});
  bar.hidden = !notice;
  if(!notice) return;
  bar.classList.toggle("warn", notice.level === "warn");
  $("standing-head").textContent = notice.head;
  $("standing-what").textContent = notice.what || "";
}
// Who is running, by name. The node keeps these counters anyway (`activity.py`)
// and this only renders them — sorted busiest first there, so the order does not
// reshuffle under a reader between two ticks.
function paintActivity(state){
  const jobs = state.activity || [];
  const pill = $("activity-pill");
  if(pill) pill.textContent = jobs.length ? jobs.length + " jobs" : "";
  const empty = $("activity-empty");
  if(empty) empty.hidden = jobs.length > 0;
  setHTML("activity-rows", jobs.map((job) =>
    "<tr><td><code>" + esc(job.name) + "</code></td>" +
    '<td class="muted small">' + esc(job.what) + "</td>" +
    '<td class="muted small">' + esc(job.wakes_on) + "</td>" +
    '<td class="num">' + esc(String(job.runs)) + "</td>" +
    '<td class="num muted">' + (job.idle_for == null ? "never"
      : fmtDuration(job.idle_for)) + "</td></tr>").join(""));
}
function paintTrust(state){
  const trust = state.trust || {};
  const known = STANDING_TEXT[trust.standing];
  let standing = known ? known.label : "Unknown";
  if(trust.standing === "member"){
    standing += trust.expires_at
      ? " — " + fmtDuration(trust.seconds_left) + " left" : " — no expiry";
  }
  paintStandingBar(state);
  const rows = [
    ["Standing", standing],
    ["Renewal", trust.standing !== "member" ? "Nothing to renew"
      : !trust.expires_at ? "Not needed"
      : trust.renewing ? "Under way — asking the issuer" : "Not due yet"],
    ["Issued by", trust.issuer ? shortId(trust.issuer) : "—"],
    ["Anchored on", trust.anchor ? shortId(trust.anchor) : "—"],
    ["Chain length", trust.chain_length || 0],
    ["Trusted anchors", trust.roots || 0],
    ["Revocations held", trust.revoked || 0],
  ];
  paintRoots(state);
  paintLive("trust", "trust",
    () => rows.map(([key]) => "<dt>" + esc(key) + '</dt><dd data-v="trust:' +
      esc(key) + '"></dd>').join(""),
    Object.fromEntries(rows.map(([key, value]) => ["trust:" + key, value])));
}
// Refusals are a table of *reasons*, so the row key is the reason: a count that
// climbs must climb in place rather than redraw the list under a reader.
function paintRefusals(state){
  const rows = state.handshake_refusals || [];
  $("refusals-card").hidden = rows.length === 0;
  if(!rows.length) return;
  const cell = (key) => '<span data-v="' + esc(key) + '"></span>';
  const values = {};
  rows.forEach((row) => {
    values[row.reason + ":peer"] = row.peer ? shortId(row.peer) : "—";
    values[row.reason + ":count"] = row.count;
    values[row.reason + ":at"] = row.at ? fmtAgo(Date.now() / 1000 - row.at) : "—";
  });
  paintLive("refusals-list", rows.map((row) => row.reason).join("|"),
    () => rows.map((row) =>
      "<tr><td>" + esc(row.reason) +
      '</td><td class="mono">' + cell(row.reason + ":peer") +
      '</td><td class="num">' + cell(row.reason + ":count") +
      "</td><td>" + cell(row.reason + ":at") + "</td></tr>").join(""),
    values);
}
async function post(path, body, message){
  try{
    const response = await api(path, "POST", body);
    if(!response.ok) throw new Error();
    toast(message);
    tick();
    return true;
  }catch(_){ toast(t("console.control_action_failed"), "danger"); return false; }
}
// The same, over the control channel — an operation instead of a path, and the
// node's own sentence when it refuses instead of "control action failed".
// Applied and written down are two claims. The node says when the second is
// false, and nothing else on the page would: the change works until a restart.
function warnUnsaved(data){
  if(data && data.persisted === false)
    toast(t("console.applied_not_saved"), "warn", data.note || "");
}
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
// The slider says how the two halves of a score are weighed; the line under it
// is the answer, computed by the node and not re-derived here — one rule, one
// implementation.
function paintBalance(state){
  const slider = $("balance");
  // Never yank the handle out from under a finger mid-drag.
  if(document.activeElement !== slider && !BALANCE_HELD)
    slider.value = state.transport_balance == null ? 50 : state.transport_balance;
  showBalance(Number(slider.value));
  const order = state.transport_preference || [];
  setHTML("balance-order", order.length
    ? "Tried in this order, all else equal: " + order.map((entry) =>
        '<span class="chip">' + esc(entry.scheme) +
        '<span class="muted">' + (entry.priority > 0 ? "+" : "") +
        esc(entry.priority) + "</span></span>").join(" ")
    : "");
}
// Every number here comes off `state.mlo`, which the node built from the same
// places the decisions were made. A page that works out a bundle's skew for
// itself is a page that can disagree with the bundle.
function msRange(value){
  if(value == null) return "—";
  return value >= 1000 ? (value / 1000) + " s" : value + " ms";
}
// Why nothing is bundled — which is the question this table raises whenever it
// is empty, and used to answer with a restatement of itself. A bundle is two
// links to one node and a node holds one until MLO opens the other, so what
// the operator wants to know is whether that is in hand.
function mloWaiting(mlo){
  if(!mlo.active)
    return '<span class="muted">Asleep: nothing is using this node, so no link is'
      + " bundled and no second one is opened.</span>";
  const waiting = mlo.waiting || [];
  if(!waiting.length)
    return '<span class="muted" data-i18n="console.no_node_is_reached_over_two_mlo">No node is reached over two MLO-ready links right now.</span>';
  const rows = waiting.map((row) => esc(row.pseudo || row.node.slice(0, 16)) + " "
    + (row.address
        ? '<span class="muted">via ' + esc(row.address) + "</span>"
        : '<span class="muted" data-i18n="console.no_other_address_on_an_mlo_ready">— no other address on an MLO-ready medium</span>'));
  return '<span class="muted" data-i18n="console.one_link_short_of_a_bundle">One link short of a bundle: </span>' + rows.join(", ");
}
function paintMLO(state){
  const ms = msRange;
  const mlo = state.mlo || {};
  const bundles = mlo.bundles || [];
  const carrying = bundles.filter((row) => row.active).length;
  const summary = [
    ["Bundles carrying", carrying],
    ["State", mlo.active ? (mlo.always ? "On (always)" : "On (in use)") : "Asleep"],
    ["Woken by", (mlo.awake_sources || []).join(", ") || "nothing"],
    ["Idle probe", ms((mlo.bounds_ms || {}).slow_min) + "–" + ms((mlo.bounds_ms || {}).slow_max)],
    ["Striping probe", ms((mlo.bounds_ms || {}).fast_min) + "–" + ms((mlo.bounds_ms || {}).fast_max)],
  ];
  setHTML("mlo-summary", summary.map(([key, value]) =>
    '<div class="stat sm"><span class="v">' + esc(value) +
    '</span><span class="k">' + esc(key) + "</span></div>").join(""));
  $("mlo-always").textContent = t(mlo.always ? "console.always_on_yes" : "console.always_on_no");
  // Never yank a number out from under somebody typing it.
  const bounds = mlo.bounds_ms || {};
  for(const [id, value] of [["mlo-skew", mlo.skew_ms], ["mlo-drop", mlo.drop_percent],
                            ["ka-fast-min", bounds.fast_min], ["ka-fast-max", bounds.fast_max],
                            ["ka-slow-min", bounds.slow_min], ["ka-slow-max", bounds.slow_max]])
    if(document.activeElement !== $(id) && value != null) $(id).value = value;
  const rows = [];
  for(const bundle of bundles){
    const name = bundle.pseudo || bundle.node.slice(0, 16);
    const members = bundle.members || [];
    members.forEach((member, index) => {
      rows.push("<tr><td>" + (index ? "" : esc(name)) + "</td>" +
        "<td>" + esc(member.remote || member.scheme || "?") + "</td>" +
        '<td class="num">' + (member.mean_ms == null ? "—" : esc(member.mean_ms) + " ms") + "</td>" +
        '<td class="num">' + (member.loss == null ? "—" : esc(Math.round(member.loss * 100)) + "%") + "</td>" +
        "<td>" + (member.carrying ? "carrying" : "benched") +
          '<span class="muted"> · probed every ' + esc(msRange(member.probe_ms)) +
          "</span></td>" +
        '<td class="num">' + (index ? "" : esc(bundle.reorder_ms) + " ms") + "</td></tr>");
    });
  }
  setHTML("mlo-list", rows.join("") || spanRow(6, mloWaiting(mlo)));
}
$("mlo-always").addEventListener("click", () => STATE &&
  run("network.mlo", {always: !((STATE.mlo || {}).always)},
      "Multi-link operation updated"));
for(const [id, field] of [["mlo-skew", "skew_ms"], ["mlo-drop", "drop_percent"],
                          ["ka-fast-min", "keepalive_fast_min"],
                          ["ka-fast-max", "keepalive_fast_max"],
                          ["ka-slow-min", "keepalive_slow_min"],
                          ["ka-slow-max", "keepalive_slow_max"]])
  $(id).addEventListener("change", async (event) => {
    const value = Number(event.target.value);
    try{
      const {ok, error} = await CHANNEL.ask("network.mlo", {[field]: value});
      $("mlo-status").textContent = ok ? "" : (error || "Refused");
      if(ok) toast(t("console.multi_link_operation_updated"), "ok");
    }catch(_){ toast(t("console.could_not_save_that"), "danger"); }
    finally{ tick(); }
  });
function showBalance(value){
  $("balance-value").textContent = value === 0 ? "Latency only"
    : value === 100 ? "Priority only"
    : value + "% priority · " + (100 - value) + "% latency";
}
let BALANCE_HELD = false;
$("balance").addEventListener("input", (event) => {
  BALANCE_HELD = true;
  showBalance(Number(event.target.value));
});
$("balance").addEventListener("change", async (event) => {
  const value = Number(event.target.value);
  try{
    const {ok, error, data} = await CHANNEL.ask("network.balance", {value});
    if(!ok){ toast(error || "Refused", "warn"); return; }
    toast(t("console.address_preference_updated"), "ok");
  }catch(_){ toast(t("console.could_not_save_the_balance"), "danger"); }
  finally{ BALANCE_HELD = false; tick(); }
});
$("net-recheck").addEventListener("click", () =>
  run("network.recheck", {}, "Network check requested"));
$("dyn-toggle").addEventListener("click", () => STATE &&
  run("network.dynamic", {enabled:!STATE.dynamic_address},
       "Dynamic addressing updated"));
$("reach-probe").addEventListener("click", (event) => withBusy(event.target, async () => {
  try{
    const data = await CHANNEL.call("network.probe");
    toast(data.sent ? "Sent " + data.sent + " reachability probe(s)"
                    : "No connected node can probe us", data.sent ? "" : "warn");
  }catch(_){ toast(t("console.probe_failed"), "danger"); }
}));
// The port the punching listener of a medium is bound to, or null when it is
// not up. A node answers `hole_punch` for every medium that *can* punch, up or
// not; only the port in it says that something is bound.
function punchPort(state, scheme){
  const info = ((state && state.transport_details) || [])
    .find((item) => item.scheme === scheme);
  const port = info && info.hole_punch ? info.hole_punch.udp_port : null;
  return port == null ? null : port;
}
// What removing a listener asks of the node, and whether it is the last one of
// its medium. The punching listener is not one of the transport manager's: the
// node answers "does not listen on that" to `unlisten`, and stops it by name.
function listenerRemoval(state, uri){
  const scheme = uri.split("://")[0];
  const port = punchPort(state, scheme);
  const others = ((state && state.listening) || []).filter((other) =>
    other !== uri && other.split("://")[0] === scheme);
  return {scheme, last: !others.length,
    ...(port !== null && uri.endsWith(":" + port)
      ? {op:"network.udp", params:{action:"stop"}}
      : {op:"network.unlisten", params:{uri}})};
}
$("transport-blocks").addEventListener("click", async (event) => {
  const block = event.target.closest("[data-scheme]");
  if(!block) return;
  const scheme = block.dataset.scheme;

  const remove = event.target.closest("[data-remove-listener]");
  if(remove){
    const uri = remove.dataset.removeListener, at = CONTEXT.epoch;
    const {op, params, last} = listenerRemoval(STATE, uri);
    if(last && !(await confirmAction({danger:true,
        title: t("console.last_listener_title", {scheme}),
        body: "<p>" + esc(t("console.last_listener_body", {uri, scheme})) + "</p>",
        confirmLabel: t("common.remove")}))) return;
    // The question was about the node on screen when it was asked.
    if(CONTEXT.epoch !== at) return;
    await withBusy(remove, () => run(op, params, t("console.listener_removed"),
                                     t("console.listener_not_removed")));
    return;
  }
  if(event.target.closest("[data-listen-add]")){
    const input = block.querySelector("[data-listen-uri]");
    const uri = input.value.trim();
    if(!uri){ toast(t("console.enter_a_listener_uri"), "warn"); return; }
    await withBusy(event.target, async () => {
      const {ok, error, data} = await CHANNEL.ask("network.listen", {uri});
      if(ok){
        input.value = ""; toast(t("console.listener_added")); warnUnsaved(data); tick();
      }
      else toast(error || "Listener failed", "danger");
    });
    return;
  }
  if(event.target.closest("[data-udp-toggle]")){
    if(!STATE) return;
    const on = punchPort(STATE, scheme) !== null;
    const port = parseInt(block.querySelector("[data-udp-port]").value, 10);
    if(!on && !(port > 0 && port < 65536)){ toast(t("console.enter_a_valid_udp_port"), "warn"); return; }
    await withBusy(event.target, () =>
      run("network.udp", on ? {action:"stop"} : {action:"start", port},
          on ? t("console.udp_stopped") : t("console.udp_started")));
    return;
  }
  const view = event.target.closest("[data-view]");
  if(view){
    const wanted = view.dataset.view;
    $$("[data-view]", block).forEach((button) =>
      button.setAttribute("aria-selected", button.dataset.view === wanted ? "true" : "false"));
    $$("[data-view-panel]", block).forEach((panel) => {
      panel.hidden = panel.dataset.viewPanel !== wanted;
    });
    return;
  }
  const flag = event.target.closest("[data-flag]");
  if(flag && STATE){
    const ops = {punch:"network.punch", keepalive:"network.punch_keepalive",
                 lan:"network.discovery"};
    const fields = {punch:"punch_enabled", keepalive:"punch_keepalive",
                    lan:"lan_discovery"};
    const name = flag.dataset.flag;
    run(ops[name], {enabled:!STATE[fields[name]]}, "Setting updated");
    return;
  }
  if(event.target.closest("[data-apply]")) await applyTransport(scheme, event.target);
});

// ---- transport settings ----------------------------------------------------
// Every field is rendered from what the transport declared: name, kind, bounds,
// choices, help. The console has no idea what a "reorder buffer" is, and that is
// the point — a medium added tomorrow gets this form for free.
let TRANSPORT_FORM = [], TRANSPORT_LIVE = {};

function fieldId(scheme, name){ return "opt-" + scheme + "-" + name.replace(/_/g, "-"); }

function optionHTML(scheme, field){
  const id = fieldId(scheme, field.name);
  const label = esc(field.label) + (field.unit ? ' <span class="muted">(' +
    esc(field.unit) + ")</span>" : "") +
    (field.restart ? " " + badge("restart", "warn") : "");
  const help = '<span class="hint">' + esc(field.help) + "</span>";
  if(field.kind === "bool")
    return '<label class="check card-like"><input type="checkbox" id="' + id + '"' +
      (field.value ? " checked" : "") + "><span><b>" + label + "</b><br>" +
      esc(field.help) + "</span></label>";
  if(field.kind === "multi")
    return '<div class="field"><span>' + label + "</span>" +
      '<div class="chips" id="' + id + '">' + (field.choices || []).map((choice) =>
        '<label class="check"><input type="checkbox" value="' + esc(choice.value) + '"' +
        ((field.value || []).includes(choice.value) ? " checked" : "") + "><span>" +
        esc(choice.label || choice.value) + "</span></label>").join("") + "</div>" +
      help + "</div>";
  if(field.kind === "choice")
    return '<label class="field"><span>' + label + '</span><select id="' + id + '">' +
      (field.choices || []).map((choice) =>
        '<option value="' + esc(choice.value) + '"' +
        (choice.value === field.value ? " selected" : "") + ">" +
        esc(choice.label || choice.value) + "</option>").join("") + "</select>" +
      help + "</label>";
  const type = (field.kind === "int" || field.kind === "float") ? "number" : "text";
  const step = field.kind === "float" ? ' step="any"' : "";
  return '<label class="field"><span>' + label + '</span><input id="' + id +
    '" type="' + type + '"' + step +
    (field.min == null ? "" : ' min="' + esc(field.min) + '"') +
    (field.max == null ? "" : ' max="' + esc(field.max) + '"') +
    (field.placeholder ? ' placeholder="' + esc(field.placeholder) + '"' : "") +
    ' value="' + esc(field.value == null ? "" : field.value) + '">' + help + "</label>";
}

function readOption(scheme, field){
  const element = $(fieldId(scheme, field.name));
  if(!element) return null;
  if(field.kind === "bool") return element.checked;
  if(field.kind === "multi")
    return $$("input:checked", element).map((input) => input.value);
  if(field.kind === "int") return parseInt(element.value, 10);
  if(field.kind === "float") return parseFloat(element.value);
  return element.value;
}

// One block per medium. What used to be three cards — a table of live
// transports, a form of declared settings, and a "Listeners & addressing" card
// that was in fact TCP and UDP settings under a neutral name — is one list of
// blocks: everything about tcp is in the tcp block, everything about udp is in
// the udp block, and a medium nobody has written yet gets the same shape for
// free. Only *addressing* stayed apart: what this node advertises is a fact
// about the node, not about one medium.

// Per-scheme extras the core cannot derive: controls that exist because of what
// that medium is. Anything a transport can declare belongs in its OPTIONS
// instead — this table is for the few things that are a node-level action on
// one medium rather than a value.
const SCHEME_EXTRAS = {
  udp: () =>
    '<div class="toolbar">' +
    '<label class="field"><span data-i18n="console.udp_port">UDP port</span>' +
    '<input type="number" min="1" max="65535" value="9001" data-udp-port aria-label="UDP port" data-i18n-attr="aria-label:console.udp_port"></label>' +
    "<button data-udp-toggle></button>" +
    '<button data-flag="punch"></button>' +
    '<button data-flag="keepalive"></button>' +
    '<button data-flag="lan"></button></div>' +
    '<p class="hint">Hole punching and the NAT keepalive are what make this node ' +
    "reachable from behind a router; LAN discovery answers beacons on the local " +
    "network. All three ride on this socket.</p>",
};

// Opening a transport answers "how is this medium doing" before it answers
// "what can I change about it". Both in one scroll made the second question
// bury the first, and the first is the one people open the block for.
function transportBlockHTML(scheme, options, open, view){
  const extras = SCHEME_EXTRAS[scheme];
  const settings = view === "settings";
  return '<details class="card" data-scheme="' + esc(scheme) + '"' + (open ? " open" : "") +
    "><summary>" + esc(scheme) +
    '<span class="grow"></span><span class="row" data-summary></span></summary>' +
    '<div class="card-body">' +
    '<div class="segmented" role="tablist" aria-label="' + esc(scheme) + ' view">' +
    '<button role="tab" data-view="status" aria-selected="' + (settings ? "false" : "true") +
    '">Status</button>' +
    '<button role="tab" data-view="settings" aria-selected="' + (settings ? "true" : "false") +
    '">Settings</button></div>' +

    '<div data-view-panel="status"' + (settings ? " hidden" : "") + ">" +
    '<div class="stats" data-stats></div>' +
    '<dl class="kv" data-facts></dl>' +
    "<h3>Listeners</h3>" +
    '<div class="chips" data-listeners></div>' +
    '<div class="toolbar"><label class="field grow"><span class="sr-only" data-i18n="console.listener_uri">Listener URI</span>' +
    '<input class="mono" data-listen-uri spellcheck="false" placeholder="' +
    esc(scheme) + '://0.0.0.0:9002"></label>' +
    "<button data-listen-add>Add listener</button></div>" +
    (extras ? extras() : "") + "</div>" +

    '<div data-view-panel="settings"' + (settings ? "" : " hidden") + ">" +
    (options.length
      ? '<div class="form-grid">' +
        options.map((field) => optionHTML(scheme, field)).join("") +
        '</div><div class="btn-row"><button class="primary" data-apply data-i18n="console.apply">Apply</button>' +
        '<span class="msg" id="opt-msg-' + esc(scheme) + '"></span></div>'
      : '<p class="hint" data-i18n="console.this_medium_declares_no_setting">This medium declares no setting.</p>') +
    "</div></div></details>";
}

// Facts that belong to one medium and to no other. The public IP is what a peer
// dials over TCP; the STUN address is what it dials over UDP; neither is a
// property of the node, which is where they used to be shown.
//
// Reachability is the exception, and knowingly so: the node decides it once,
// across every transport (`relay_capable`). Showing it on the IP transports is
// a presentation choice — where an operator looks for it — not a claim that it
// was measured per medium. Making it genuinely per-transport is backend work.
const SCHEME_FACTS = {
  tcp: (state) => [
    ["Public IP", (state.network || {}).public_ip || "Unknown"],
    ["Reachable from", state.relay_capable ? "the open internet" : "this network only"],
  ],
  udp: (state) => [
    ["Public UDP", (state.network || {}).stun_addr || "Unknown"],
    ["Reachable from", state.relay_capable ? "the open internet" : "this network only"],
  ],
};

// Rebuilt only when the set of transports or their declared settings changes:
// a redraw on every tick would wipe the field someone is typing in.
async function loadTransportOptions(){
  const holder = $("transport-blocks");
  const open = new Set($$("#transport-blocks details[open]")
    .map((element) => element.dataset.scheme));
  const views = {};
  $$("#transport-blocks [data-scheme]").forEach((block) => {
    const chosen = block.querySelector('[data-view][aria-selected="true"]');
    if(chosen) views[block.dataset.scheme] = chosen.dataset.view;
  });
  const declared = {};
  let persisted = true;
  try{
    const data = await CHANNEL.call("transports.options");
    TRANSPORT_FORM = data.transports || [];
    persisted = data.persisted !== false;
    TRANSPORT_FORM.forEach((entry) => { declared[entry.scheme] = entry.options; });
  }catch(error){
    if(isStale(error)) return;
    holder.innerHTML = errorHTML("Transports unavailable", "The node did not answer.");
    return;
  }
  const schemes = [...new Set([
    ...((STATE && STATE.transport_details) || []).map((item) => item.scheme),
    ...Object.keys(declared),
  ])].sort();
  holder.innerHTML = schemes.length
    ? schemes.map((scheme) =>
        transportBlockHTML(scheme, declared[scheme] || [], open.has(scheme),
                           views[scheme] || "status")).join("")
    : emptyHTML("No transport registered",
                "A node with no transport can neither listen nor dial.");
  if(!persisted && schemes.length)
    holder.insertAdjacentHTML("afterbegin",
      '<div class="notice warn"><span>This node has no configuration file, so a ' +
      "change applies now but is forgotten on restart.</span></div>");
  if(STATE) paintTransportLive(STATE);
}

// The volatile half, safe to run on every tick: counters, listeners and the
// state of the toggles. Never touches a settings input.
function paintTransportLive(state){
  const details = state.transport_details || [];
  const listening = state.listening || [];
  $$("#transport-blocks [data-scheme]").forEach((block) => {
    const scheme = block.dataset.scheme;
    const info = details.find((item) => item.scheme === scheme) || {};
    const live = TRANSPORT_LIVE[scheme] || {bytes:0, rtt:[], links:0};
    const rtt = live.rtt.length
      ? Math.round(live.rtt.reduce((a, b) => a + b, 0) / live.rtt.length * 10) / 10 : null;
    const mine = listening.filter((uri) => uri.split("://")[0] === scheme);
    const bound = punchPort(state, scheme);
    const links = info.links || 0;
    setHTML(block.querySelector("[data-summary]"),
      badge(plural(links, "link"), links ? "accent" : "") + " " +
      badge(plural(mine.length, "listener"), "") +
      (bound !== null && state.punch_enabled ? " " + badge("hole punching", "ok") : ""));
    setHTML(block.querySelector("[data-stats]"), [
      ["Links", links],
      ["Latency", rtt == null ? "—" : rtt + " ms"],
      ["Carried", fmtBytes(live.bytes)],
      ["Ports", (info.ports || []).length ? info.ports.join(", ") : "—"],
    ].map(([key, value]) => '<div class="stat sm"><span class="v">' + esc(value) +
      '</span><span class="k">' + esc(key) + "</span></div>").join(""));
    const facts = SCHEME_FACTS[scheme];
    setHTML(block.querySelector("[data-facts]"), facts
      ? facts(state).map(([key, value]) => "<dt>" + esc(key) + "</dt><dd>" +
          esc(value) + "</dd>").join("") : "");
    // These chips carry a button each: rebuilt on the cadence, "remove this
    // listener" was a button that could be replaced between the press and the
    // click.
    setHTML(block.querySelector("[data-listeners]"), mine.length ? mine.map((uri) =>
      '<span class="chip">' + esc(uri) + '<button class="icon sm" data-remove-listener="' +
      esc(uri) + '" aria-label="Remove listener ' + esc(uri) + '">' + icon("close") +
    "</button></span>").join("")
      : '<span class="small muted">Nothing bound — this node cannot be dialled over ' +
        esc(scheme) + ".</span>");
    // Keyed on what the node *declared*, not on the name of a medium. The
    // snapshot already carries `hole_punch` for whatever scheme can punch
    // (`node._transport_details`), so a page testing `scheme !== "udp"` was
    // deciding for itself something the node had already answered — and it was
    // the one hardcoded transport left in this interface. The medium describes
    // itself; the page interprets nothing (`AGENTS.md` §3).
    // …and only in a block that carries the controls. Every block runs this,
    // and the tcp one has no port field: reading through it threw, and the
    // throw ended the loop before the blocks after it were painted.
    const port = block.querySelector("[data-udp-port]");
    if(!info.hole_punch || !port) return;
    const on = bound !== null;
    block.querySelector("[data-udp-toggle]").textContent =
      on ? t("console.stop_udp") : t("console.start_udp");
    port.disabled = on;
    // The port that is bound while there is one; a field to fill in otherwise,
    // and then it is the operator's.
    if(on) port.value = bound;
    const labels = {punch:["Hole punching", state.punch_enabled],
                    keepalive:["NAT keepalive", state.punch_keepalive],
                    lan:["LAN discovery", state.lan_discovery]};
    $$("[data-flag]", block).forEach((button) => {
      const [name, value] = labels[button.dataset.flag] || ["", false];
      button.textContent = name + ": " + (value ? "on" : "off");
    });
  });
}

async function applyTransport(scheme, button){
  const entry = TRANSPORT_FORM.find((item) => item.scheme === scheme);
  if(!entry) return;
  const values = {};
  for(const field of entry.options){
    const value = readOption(scheme, field);
    if(value !== null && value === value) values[field.name] = value;
  }
  await withBusy(button, async () => {
    const {ok, error, data} = await CHANNEL.ask("transports.save", {scheme, values});
    const refused = Object.entries(data.rejected || {});
    if(!ok || refused.length){
      // Deliberately no redraw: what was typed stays on screen next to the
      // reason it was refused, which is the only way to fix it.
      setMessage("opt-msg-" + scheme,
        refused.map(([name, why]) => name + ": " + why).join(" · ") ||
        (error || "refused"), true);
      return;
    }
    await loadTransportOptions();
    setMessage("opt-msg-" + scheme,
      data.persisted ? "Applied and saved." : (data.note || "Applied."));
    toast(t("console.settings_applied", {scheme}), "ok");
  });
}

// ---- apps ------------------------------------------------------------------
function paintApps(state){
  const apps = state.apps || [];
  // `setHTML`, not `innerHTML`: this runs on the cadence, and a tile rewritten
  // when nothing about the app changed takes its own buttons with it — the one
  // being pressed included.
  setHTML("builtin-apps", apps.length ? apps.map(appTile).join("")
    : emptyHTML("No built-in app", "This build ships without optional applications."));
  const links = apps.filter((app) => app.running !== false && app.installed)
    .map((app) => '<a href="' + esc(app.path) + '">' + esc(app.name) + "</a>").join("");
  setHTML("app-links", links);
  setHTML("more-apps", links ? '<div class="sep"></div>' + links : "");
}
function appTile(app){
  const known = typeof app.enabled === "boolean";
  const state = !app.installed ? ["Not installed", ""]
    : app.running ? ["Running", "ok"] : [app.enabled ? "Starting…" : "Stopped", "warn"];
  const action = !app.installed ? "install" : (app.enabled ? "disable" : "enable");
  const label = !app.installed ? "Install" : (app.enabled ? "Disable" : "Enable");
  const buttons = [];
  if(known) buttons.push('<button class="' + (app.enabled ? "" : "primary") +
    '" data-builtin-id="' + esc(app.id) + '" data-builtin-action="' + action + '">' + label + "</button>");
  if(known && app.installed) buttons.push('<button class="danger" data-builtin-id="' +
    esc(app.id) + '" data-builtin-action="uninstall">Uninstall</button>');
  if(app.running !== false) buttons.push('<a class="btn" href="' + esc(app.path) + '">Open</a>');
  if(app.app_id && (app.permissions || []).length) buttons.push(
    '<button data-perm-open="' + esc(app.app_id) + '">Permissions</button>');
  return '<article class="app-tile"><div class="top">' +
    '<span class="app-ic" aria-hidden="true">' + esc((app.name || "A").slice(0, 2).toUpperCase()) +
    "</span><h3>" + esc(app.name) + "</h3>" + badge(state[0], state[1]) + "</div>" +
    "<p>" + esc(app.description || "Built-in application.") + "</p>" +
    permSummaryHTML(app) +
    '<div class="btn-row">' + buttons.join("") + "</div></article>";
}
// What an app asked to be allowed, in one line on its tile. The switches are in
// a dialog of their own: an app that asks for nothing beyond its own section
// shows no panel of switches it never needed — only what it asked is drawn.
function permSummaryHTML(app){
  const rows = Array.isArray(app.permissions) ? app.permissions : [];
  if(!app.installed || !rows.length) return "";
  const held = rows.filter((row) => row.granted).length;
  const waiting = rows.filter((row) => !row.granted && row.level !== "normal").length;
  return '<p class="perm-sum">' + plural(rows.length, "permission") + " asked · " +
    held + " held" + (waiting ? " · " + badge(waiting + " not given", "warn") : "") + "</p>";
}

// ---- permissions -----------------------------------------------------------
// Rendered from what the node says each app asked for (`apps.permissions`),
// never from a list held here: a permission this page has never heard of still
// appears, with the node's own words for it.
const PERM = {apps: [], open: ""};
const LEVEL_WORDS = {normal: ["ordinary", ""], sensitive: ["reads this node", "warn"],
                     dangerous: ["dangerous", "danger"]};

async function loadPermissions(){
  if(!CHANNEL.has("apps.permissions")){ PERM.apps = []; paintAttached(); return; }
  try{
    const data = await CHANNEL.call("apps.permissions");
    PERM.apps = data.apps || [];
  }catch(error){
    if(isStale(error)) return;
    PERM.apps = [];
  }
  paintAttached();
  if(PERM.open) paintPermDialog();
}
function paintAttached(){
  const others = PERM.apps.filter((app) => app.source !== "builtin");
  setHTML("attached-apps", others.length ? '<div class="table-wrap"><table>' +
    "<thead><tr><th>App</th><th>Id</th><th>Status</th><th>Asked</th><th class=\"tight\"></th></tr></thead><tbody>" +
    others.map((app) => {
      const live = app.attached || {};
      const state = live.clients ? (live.identified ? badge("connected as itself", "ok")
                                                    : badge("shared token only", "warn"))
                                 : badge(app.source === "installed" ? "installed" : "not connected");
      const held = (app.permissions || []).filter((row) => row.granted).length;
      return "<tr><td><strong>" + esc(app.title || app.name || "unnamed") + "</strong>" +
        (app.version ? ' <span class="muted tiny">' + esc(app.version) + "</span>" : "") +
        (live.hooks && live.hooks.length ? '<div class="tiny">' + badge("mods " +
          live.hooks.length + " operation" + (live.hooks.length === 1 ? "" : "s"), "danger") + "</div>" : "") +
        "</td><td><code class=\"inline\">" + esc(app.app_id) + "</code></td><td>" + state +
        "</td><td>" + (app.permissions || []).length + " · " + held + " held</td>" +
        '<td><button class="sm" data-perm-open="' + esc(app.app_id) + '">Permissions</button></td></tr>';
    }).join("") + "</tbody></table></div>"
    : emptyHTML("No other app", "An app that connects to this node's data connector and " +
                "declares a manifest appears here, with what it asks for."));
}
function permView(appId){
  const fromPerm = PERM.apps.find((app) => app.app_id === appId);
  if(fromPerm) return fromPerm;
  const builtin = ((STATE && STATE.apps) || []).find((app) => app.app_id === appId);
  return builtin ? {app_id: appId, title: builtin.name, name: builtin.id, source: "builtin",
                    permissions: builtin.permissions || []} : null;
}
function openPermissions(appId){
  PERM.open = appId;
  setMessage("perm-msg", "");
  paintPermDialog();
  const dialog = $("perm-dialog");
  if(!dialog.open) dialog.showModal();
  loadPermissions();
}
function paintPermDialog(){
  const view = permView(PERM.open);
  if(!view){ $("perm-dialog").close(); return; }
  $("perm-title").textContent = t("console.permissions_2", {name: (view.title || view.name || "App")});
  $("perm-intro").textContent = (view.description ? view.description + " " : "") +
    "Only what this app asked for is listed. Ordinary permissions are what every app has " +
    "and are on unless you turn them off; everything else is off until you turn it on.";
  const rows = view.permissions || [];
  setHTML("perm-body", rows.length ? rows.map((row) => {
    const words = LEVEL_WORDS[row.level] || [row.level, ""];
    return '<label class="perm-row' + (row.parent ? " child" : "") + '">' +
      '<input type="checkbox" data-perm="' + esc(row.name) + '"' +
      (row.granted ? " checked" : "") + ">" +
      '<span class="what"><span class="name">' + esc(row.title) + " " +
      badge(words[0], words[1]) + ' <code class="inline">' + esc(row.name) + "</code></span>" +
      (row.why ? '<span class="why">Why: ' + esc(row.why) + "</span>" : "") +
      '<span class="desc">' + esc(row.description) + "</span></span></label>";
  }).join("") : emptyHTML("Nothing asked", "This app asks for nothing beyond running."));
  const builtin = view.source === "builtin";
  $("perm-token").hidden = builtin || !CHANNEL.has("apps.token");
  $("perm-forget").hidden = builtin || !CHANNEL.has("apps.forget");
}
$("perm-body").addEventListener("change", async (event) => {
  const box = event.target.closest("[data-perm]");
  if(!box) return;
  const permission = box.dataset.perm, granted = box.checked;
  const view = permView(PERM.open) || {};
  const row = (view.permissions || []).find((entry) => entry.name === permission) || {};
  if(granted && row.level === "dangerous"){
    const agreed = await confirmAction({
      title:"Give " + (view.title || view.name) + " " + permission + "?",
      body:'<p class="muted small">' + esc(row.description || "") + "</p>" +
        '<p class="muted small">This lets the app act on this node as an operator would. ' +
        "Give it only to an app you would hand the console to.</p>",
      confirmLabel:"Give it", danger:true});
    if(!agreed){ box.checked = false; return; }
  }
  box.disabled = true;
  try{
    const {ok, error, data} = await CHANNEL.ask("apps.permit",
      {app:PERM.open, permission:permission, granted:granted});
    if(ok){
      const index = PERM.apps.findIndex((app) => app.app_id === PERM.open);
      if(index >= 0 && data.app) PERM.apps[index] = Object.assign({}, PERM.apps[index], data.app);
      toast(granted ? permission + " given" : permission + " taken back");
      tick();
    }else{
      box.checked = !granted;
      setMessage("perm-msg", error || "refused", true);
    }
  }catch(_){ box.checked = !granted; setMessage("perm-msg", t("console.refused"), true); }
  finally{ box.disabled = false; paintPermDialog(); paintAttached(); }
});
$("perm-token").addEventListener("click", async (event) => withBusy(event.target, async () => {
  const {ok, error, data} = await CHANNEL.ask("apps.token", {app:PERM.open});
  if(!ok){ setMessage("perm-msg", error || "refused", true); return; }
  setMessage("perm-msg", t("console.this_app_connects_to_with_the_token", {host: data.host, port: data.port}));
  await copyText(data.token);
}));
$("perm-forget").addEventListener("click", async () => {
  const agreed = await confirmAction({title:"Forget this app?",
    body:'<p class="muted small">Its manifest and every permission it was given are dropped. ' +
      "If it connects again it starts from nothing.</p>", confirmLabel:"Forget", danger:true});
  if(!agreed) return;
  const {ok, error} = await CHANNEL.ask("apps.forget", {app:PERM.open});
  if(!ok){ setMessage("perm-msg", error || "refused", true); return; }
  $("perm-dialog").close();
  loadPermissions();
});
$("perm-close").addEventListener("click", () => $("perm-dialog").close());
$("perm-done").addEventListener("click", () => $("perm-dialog").close());
$("perm-dialog").addEventListener("close", () => { PERM.open = ""; });
document.body.addEventListener("click", (event) => {
  const button = event.target.closest("[data-perm-open]");
  if(button) openPermissions(button.dataset.permOpen);
});

// ---- the internal API --------------------------------------------------------
// Every operation the node exposes, listed by the node (`apps.api`) — the same
// derivation the MCP app's tools come from, so the page and the tools cannot
// disagree about what exists.
const API = {rows: [], kind: "all"};
const API_KIND_WORDS = {node: "node", app: "app", web: "app page"};

async function loadApi(){
  if(!CHANNEL.has("apps.api")){ API.rows = []; paintApi(); return; }
  try{
    const data = await CHANNEL.call("apps.api");
    API.rows = data.endpoints || [];
    const conn = data.connector || {};
    $("api-how").textContent = conn.available
      ? "Apps reach these through the data connector on " + conn.host + ":" + conn.port +
        " (a CONTROL frame, under their own token); a page reaches them with " + conn.http +
        ". Nothing here is reachable from the network unless an app or the MCP server puts it there."
      : "This node has no data connector: only this console reaches these.";
  }catch(error){
    if(isStale(error)) return;
    API.rows = [];
  }
  paintApi();
  await loadMcp();
}
function paintApi(){
  const query = ($("api-search").value || "").trim().toLowerCase();
  const rows = API.rows.filter((row) => (API.kind === "all" || row.kind === API.kind) &&
    (!query || (row.op + " " + row.summary + " " + (row.permission || "")).toLowerCase().includes(query)));
  $("api-count").textContent = API.rows.length;
  setHTML("api-rows", rows.length ? rows.map((row) => {
    const flags = [badge(API_KIND_WORDS[row.kind] || row.kind)];
    if(row.changes) flags.push(badge("changes state", "warn"));
    if(row.background) flags.push(badge("job"));
    if(row.reach === "local") flags.push(badge("this machine only"));
    if(row.modded_by) flags.push(badge("modded by " + row.modded_by, "danger"));
    const need = row.permission === null ? badge("no app", "") :
      (row.permission === "" ? '<span class="muted small" data-i18n="console.any_app">any app</span>'
                             : '<code class="inline">' + esc(row.permission) + "</code>");
    return "<tr><td><code class=\"inline\">" + esc(row.op) + "</code><div class=\"tiny\">" +
      flags.join(" ") + "</div></td><td>" + esc(row.summary) + "</td><td>" + need +
      "</td><td>" + (row.tool ? '<code class="inline">' + esc(row.tool) + "</code>" : "") + "</td></tr>";
  }).join("") : spanRow(4, emptyHTML("Nothing matches", "Try another word.")));
}
$("api-search").addEventListener("input", debounce(paintApi, 120));
document.body.addEventListener("click", (event) => {
  const button = event.target.closest("[data-api-kind]");
  if(!button) return;
  API.kind = button.dataset.apiKind;
  $$("[data-api-kind]").forEach((entry) =>
    entry.setAttribute("aria-selected", entry === button ? "true" : "false"));
  paintApi();
});

async function mcpCall(op, args){
  return CHANNEL.ask("apps.call", {app:"mcp", op:op, args:args || {}});
}
async function loadMcp(){
  const running = ((STATE && STATE.apps) || []).some((app) => app.id === "mcp" && app.running);
  $("mcp-off").hidden = running;
  $("mcp-on").hidden = !running;
  $("mcp-state").textContent = running ? "on" : "off";
  $("mcp-state").className = "badge" + (running ? " ok" : "");
  if(!running) return;
  const {ok, data} = await mcpCall("status");
  if(!ok) return;
  const status = data.result || {};
  $("mcp-url").textContent = status.url || "";
  $("mcp-where").textContent = (status.host || "") + ":" + (status.port || "") +
    (status.loopback ? " — this machine only" : " — reachable beyond this machine");
  $("mcp-tools").textContent = status.tools ? status.tools + " (as of the last list)" : "listed when a client asks";
  $("mcp-exposed").hidden = !!status.loopback;
  setMessage("mcp-error", status.error || "", !!status.error);
  if(document.activeElement !== $("mcp-host")) $("mcp-host").value = status.host || "";
  if(document.activeElement !== $("mcp-port")) $("mcp-port").value = status.port || "";
}
// The client configuration is shown, never painted on its own: it carries the
// token, which is the server's whole authority.
$("mcp-show").addEventListener("click", async (event) => withBusy(event.target, async () => {
  const {ok, error, data} = await mcpCall("token");
  if(!ok){ toast(error || "refused", "danger"); return; }
  const answer = data.result || {};
  $("mcp-config").textContent = JSON.stringify({mcpServers:{nmesh:{type:"http",
    url:answer.url, headers:{Authorization:"Bearer " + answer.token}}}}, null, 2) +
    "\n\nA client that only speaks stdio: scripts/nmesh_mcp_stdio.py, with\n" +
    "NMESH_MCP_URL=" + answer.url + " and NMESH_MCP_TOKEN set to the token above.";
  $("mcp-config").hidden = false;
}));
$("mcp-rotate").addEventListener("click", async () => {
  const agreed = await confirmAction({title:"Replace the MCP token?",
    body:'<p class="muted small">Every client using the current token stops being able to call ' +
      "this node until it is given the new one.</p>", confirmLabel:"Replace", danger:true});
  if(!agreed) return;
  const {ok, error} = await mcpCall("rotate");
  toast(ok ? "New token issued" : (error || "refused"), ok ? "ok" : "danger");
  $("mcp-config").hidden = true;
});
$("mcp-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const host = $("mcp-host").value.trim(), port = parseInt($("mcp-port").value, 10);
  if(!["127.0.0.1", "::1", "localhost"].includes(host)){
    const agreed = await confirmAction({title:"Listen on " + host + "?",
      body:'<p class="muted small">The MCP server will be reachable by whoever reaches that ' +
        "address. With the token they can do everything the MCP app was granted.</p>",
      confirmLabel:"Listen there", danger:true});
    if(!agreed) return;
  }
  const {ok, error} = await mcpCall("configure", {host:host, port:port});
  toast(ok ? "MCP server moved" : (error || "refused"), ok ? "ok" : "danger");
  await loadMcp();
});
$("builtin-apps").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-builtin-action]");
  if(!button) return;
  const action = button.dataset.builtinAction, id = button.dataset.builtinId;
  if(action === "uninstall"){
    const agreed = await confirmAction({
      title:"Uninstall " + id + "?",
      body:'<p class="muted small">Its stored state on this node is erased. Anything that app ' +
        "keeps — conversations, fleet grants, uploaded keys — goes with it.</p>",
      confirmLabel:"Uninstall", danger:true});
    if(!agreed) return;
  }
  await withBusy(button, async () => {
    try{
      const {ok, error, data} = await CHANNEL.ask("apps.set", {app:id, action});
      if(ok){
        toast(id + " " + action + "d");
        // The answer carries the list: asking a second question could come
        // back disagreeing with the first.
        if(data.apps && STATE) STATE.apps = data.apps;
      }else toast(error || (action + " failed"), "danger");
    }catch(_){ toast(t("console.failed", {action}), "danger"); }
    finally{ if(STATE) paintApps(STATE); }
  });
});
async function refreshApps(){
  if(ROUTER.section !== "apps") return;
  if(ROUTER.sub === "api"){ await loadApi(); return; }
  // Only the installed set is a list here. Finding one is a question asked of
  // the directory, and a question has no page to repaint.
  if(ROUTER.sub !== "store"){
    await loadPermissions();
    await paintAppList("installed");
  }
}
async function paintAppList(kind){
  const body = $(kind + "-list");
  if(!body.childElementCount) body.innerHTML = spanRow(4, skeletonHTML(3));
  try{
    const items = await fetchPage(kind);
    $(kind + "-count").textContent = PAGES[kind].total;
    body.innerHTML = items.length ? items.map((app) => {
      const action = kind === "installed" ? "uninstall" : app.action;
      const cell = action
        ? '<button class="' + (action === "uninstall" ? "danger" : "primary") +
          ' sm" data-app-id="' + esc(app.app_id) + '" data-app-action="' + esc(action) + '">' +
          (action === "uninstall" ? "Delete" : action === "update" ? "Update" : "Install") + "</button>"
        : badge("Installed", "ok");
      return "<tr><td><b>" + esc(app.name) + "</b></td><td>" + esc(app.version) + "</td>" +
        '<td class="mono" title="' + esc(app.app_id) + '">' + esc(shortId(app.app_id)) + "</td>" +
        '<td class="tight">' + cell + "</td></tr>";
    }).join("") : spanRow(4, emptyHTML(
      PAGES[kind].query ? "Nothing matches that" : "No local package",
      "Find one under Apps → Find an app, and install it from its page."));
    paintPager(kind, kind + "-pager", () => paintAppList(kind));
  }catch(error){
    if(isStale(error)) return;
    body.innerHTML = spanRow(4, errorHTML("App list unavailable",
      "The installed set could not be read just now."));
  }
}
$("installed-search").addEventListener("input", debounce(() => {
  PAGES.installed.query = $("installed-search").value.trim();
  PAGES.installed.offset = 0; paintAppList("installed");
}));
mountPackageSearch({input:"app-search", results:"app-results", wide:"app-wide"});
[$("installed-list")].forEach((list) => list.addEventListener("click",
  async (event) => {
    const button = event.target.closest("[data-app-action]");
    if(!button) return;
    const action = button.dataset.appAction, appId = button.dataset.appId;
    if(action === "uninstall"){
      const agreed = await confirmAction({title:"Delete this app from this node?",
        body:'<p class="muted small" data-i18n="console.nothing_on_the_mesh_changes_it_can">Nothing on the mesh changes — it can be found and installed again.</p>',
        confirmLabel:"Delete", danger:true});
      if(!agreed) return;
    }
    await withBusy(button, async () => {
      try{
        const {ok, error} = await CHANNEL.ask("store." + action, {app:appId});
        toast(ok
          ? (action === "uninstall" ? "Local app deleted" : action + " complete")
          : (error || action + " failed"), ok ? "" : "danger");
      }catch(_){ toast(t("console.failed", {action}), "danger"); }
      finally{ await refreshApps(); }
    });
  }));
// What was picked, as bytes. Read here and sent over the channel a chunk at a
// time (`CHANNEL.upload`) rather than as one body: the relay to a node being
// managed carries 24 kB per request, so the whole-body route could only ever
// publish to the machine serving the page — which is exactly the thing this
// console is not supposed to have two of.
async function selectedFiles(input){
  const files = [];
  for(const file of input.files)
    files.push({path: file.name,
                bytes: new Uint8Array(await file.arrayBuffer())});
  return files;
}
$("store-publish-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const name = $("store-name").value.trim();
  const version = $("store-version").value.trim() || "1.0.0";
  const input = $("store-files");
  if(!name || !input.files.length){
    setMessage("store-status", t("console.a_name_and_at_least_one_file_are"), true); return;
  }
  setMessage("store-status", t("console.reading_files"));
  try{
    const files = await selectedFiles(input);
    await CHANNEL.upload("release", {name, version, notes:$("store-notes").value},
                         files, (sent, all) => setMessage("store-status",
      all ? "Sending… " + Math.round(sent * 100 / all) + "%" : "Signing…"));
    setMessage("store-status",
      t("console.published_and_filed_under_its_name"));
    input.value = "";
    toast(t("console.published", {name, version}));
  }catch(error){
    if(isStale(error)) return;
    setMessage("store-status",
               isRefused(error) ? error.message : "Publish failed", true);
  }
}));

// ---- updates ---------------------------------------------------------------
let UPDATE_OFFER = null;                  // the exact version on screen
let UPDATE_BRANCH = "";                   // the branch it came from, if any
async function checkForUpdates(event){
  await withBusy(event.target, async () => {
    const status = $("update-status"), notes = $("update-notes");
    status.textContent = t("console.asking_github");
    $("update-apply").hidden = true; notes.hidden = true; UPDATE_OFFER = null;
    try{
      const {ok, error, data} = await CHANNEL.ask("releases.check");
      // Two different failures, and the page has to say which: GitHub not
      // answering comes back *as the answer* (with the version that is
      // running), while a refusal is this node saying it will not look.
      if(!ok){ status.textContent = error || "Could not check."; return; }
      if(data.error){ status.textContent = data.error; return; }
      // Which of the two answered is worth saying every time: "up to date"
      // means something different against a branch than against a release.
      UPDATE_BRANCH = data.source === "branch" ? (data.branch || "") : "";
      const where = UPDATE_BRANCH ? " on branch " + UPDATE_BRANCH : "";
      if(!data.available){
        status.textContent = t("console.up_to_date_running_latest_is", {current: data.current, latest: data.latest, where});
        return;
      }
      if(!data.can_apply){
        status.textContent = t("console.is_available_but_this_install_cannot", {latest: data.latest, where, blocked: data.blocked});
        return;
      }
      UPDATE_OFFER = data.latest;
      status.textContent = t("console.is_available_you_run", {latest: data.latest, where, current: data.current});
      if(data.notes){ notes.textContent = data.notes; notes.hidden = false; }
      const apply = $("update-apply");
      apply.textContent = t("console.install_2", {latest: data.latest});
      apply.hidden = false;
    }catch(_){ status.textContent = t("console.could_not_check_for_updates"); }
  });
}
async function applyUpdate(event){
  if(!UPDATE_OFFER) return;
  // The version is named in the confirmation *and* in the request: the node
  // refuses to install anything other than what was on screen.
  const agreed = await confirmAction({
    title:"Install " + UPDATE_OFFER + "?",
    body:'<p class="muted small">The node replaces its own files and restarts. The previous ' +
      "files are kept, so a bad release can be rolled back on the machine itself." +
      (UPDATE_BRANCH ? " This installs the branch you follow as it stands now; if it has moved " +
        "past " + UPDATE_OFFER + ", the install is refused rather than silently newer." : "") +
      "</p>",
    confirmLabel:"Install " + UPDATE_OFFER});
  if(!agreed) return;
  await withBusy(event.target, async () => {
    const status = $("update-status");
    status.textContent = t("console.downloading_and_installing", {update_offer: UPDATE_OFFER});
    try{
      const {ok, error, data} = await CHANNEL.ask(
        "releases.apply", {version:UPDATE_OFFER, confirm:true});
      if(!ok){ status.textContent = error || "Update failed."; return; }
      // What it says is what the node reported doing, not what we hope: a node
      // nothing would bring back does not restart itself, and says so.
      status.textContent = data.restarting
        ? "Installed " + data.applied + ". The node is restarting — reload this page in a moment."
        : "Installed " + data.applied + ". Restart the node to run it (previous files in " +
          data.backup + ").";
      $("update-apply").hidden = true;
      UPDATE_OFFER = null;
    }catch(_){ status.textContent = t("console.update_failed"); }
  });
}
$("update-check").addEventListener("click", checkForUpdates);
$("update-apply").addEventListener("click", applyUpdate);

// ---- packages from the mesh ------------------------------------------------
// Nothing is listed here any more. The search field asks the directory a name;
// what comes back is drawn by PACKAGES (webassets/packages.py), which is also
// what the node view and /package mount — one description of a package, not
// three that drift.
function watchRowHTML(row){
  const pkg = row.package || {};
  const enough = row.agreeing >= row.quorum;
  return '<tr><td><strong>' + esc(row.name) + "</strong>" +
    (pkg.version ? '<div class="tiny muted">' + esc(pkg.version) + "</div>" : "") +
    // Three states, not two: no record held here yet, a record from a node that
    // only serves the bytes, or the key a publication proved. "Nobody yet"
    // covered all three and was false for the middle one — somebody signed that
    // release, the copy we hold simply does not say who.
    '</td><td>' + (pkg.signer_id
      ? "<code>" + esc(shortId(pkg.signer_id)) + "</code>"
      : '<span class="muted small">' +
        (pkg.id ? "not stated on the copy held here" : "nothing held yet") +
        "</span>") + "</td>" +
    // The label and the number are one claim: "2 of 3" is how many keys this
    // operator chose — endorsed, or the pin this release sits under — have
    // signed the same code, out of how many they asked to agree. A subscription
    // watches a package, so there is no one publisher to name in the row, only
    // whoever has signed the version it currently sees.
    "<td>" + esc(row.agreeing + " of " + row.quorum) +
    (enough ? "" : ' <span class="badge warn" data-i18n="console.holding">holding</span>') + "</td>" +
    "<td>" + (row.auto ? '<span class="badge ok" data-i18n="console.yes">yes</span>'
                       : '<span class="muted small" data-i18n="console.no">no</span>') + "</td>" +
    // Open takes the **record** id, Stop the **subscription** id, and both are
    // forty hex characters with nothing about them saying which. Opening
    // `row.id` asked /package for a subscription and got "package not found"
    // about a package this node holds. With no record held there is nothing to
    // open yet, so the button is not drawn.
    '<td class="tight">' + (pkg.id
      ? '<button class="sm" data-watch-open="' + esc(pkg.id) + '">Open</button> '
      : "") +
    '<button class="sm danger" data-watch-drop="' + esc(row.id) +
    '">Stop</button></td></tr>';
}
function publisherRowHTML(entry){
  return '<tr><td>' + (entry.name ? esc(entry.name) : '<span class="muted" data-i18n="console.unnamed">unnamed</span>') +
    "</td><td><code>" + esc(shortId(entry.id)) + "</code></td>" +
    // What this key is accepted for, which the record it was pinned from
    // decided. A row with no such answer would be a list of keys whose
    // strongest permission is the one nothing on screen mentions.
    "<td>" + (entry.code
      ? badge("this node's code", "warn")
      : '<span class="muted small" data-i18n="console.apps_signed_by_it">apps signed by it</span>') + "</td><td>" +
    // No box where there is nothing for it to allow: a scheduled restart is a
    // statement about node software, and a key that may not carry any has no
    // automatic install to turn on. A ticked box the node would refuse is
    // worse than no box.
    (entry.code
      ? '<label class="check"><input type="checkbox" data-auto="' + esc(entry.id) + '"' +
        (entry.auto ? " checked" : "") +
        '><span class="sr-only" data-i18n="console.install_automatically">Install automatically</span></label>'
      : '<span class="muted small" data-i18n="console.does_not_apply">does not apply</span>') +
    '</td><td><label class="check"><input type="checkbox" data-endorse="' + esc(entry.id) + '"' +
    (entry.endorsed ? " checked" : "") +
    '><span class="sr-only" data-i18n="console.counts_towards_a_quorum">Counts towards a quorum</span></label>' +
    '</td><td><button class="sm danger" data-unpin="' + esc(entry.id) + '">Unpin</button></td></tr>';
}
// ---- publisher keys, and handing one over ----------------------------------
// A private signing key is the one secret this product copies on purpose, so
// every step is a separate press and the node decides all of them. This file
// renders what it is told and asks before anything moves.
let KEYS = {keys:[], incoming:[], outgoing:[]};

function keyRowHTML(row){
  return "<tr><td>" + (row.label ? esc(row.label)
      : '<span class="muted" data-i18n="console.unnamed">unnamed</span>') +
    '</td><td><code>' + esc(shortId(row.id)) + "</code></td><td>" +
    (row.received_from
      ? '<span class="tiny">handed over by <code>' +
        esc(shortId(row.received_from)) + "</code></span>"
      : '<span class="tiny muted" data-i18n="console.made_here">made here</span>') +
    '</td><td class="tight"><button class="sm danger" data-key-forget="' +
    esc(row.id) + '">Forget</button></td></tr>';
}

// An offer is a decision, so it is drawn as one thing to read and two answers —
// never as a row in a table somebody scrolls past.
function offerInHTML(row){
  return '<article class="card"><div class="card-body stack">' +
    "<p><strong>A node offers this one a publisher key.</strong></p>" +
    '<dl class="kv"><dt data-i18n="console.key">Key</dt><dd><code class="inline">' + esc(row.key_id) +
    "</code></dd><dt>Offered by</dt><dd><code class=\"inline\">" +
    esc(row.from) + "</code></dd>" +
    (row.label ? "<dt>They call it</dt><dd>" + esc(row.label) + "</dd>" : "") +
    "<dt>Expires in</dt><dd>" + esc(fmtDuration(row.expires_in)) + "</dd></dl>" +
    '<p class="muted small">Accepting means this node can publish under that key, and every ' +
    "node that pinned it will accept what this one signs. Check the id against what they told " +
    "you over a channel you trust — an offer arriving is not evidence of who sent it.</p>" +
    '<label class="field"><span data-i18n="console.a_passphrase_to_keep_it_under">A passphrase to keep it under</span>' +
    '<input type="password" data-key-pass="' + esc(row.offer_id) + '" autocomplete="new-password">' +
    '<span class="hint" data-i18n="console.yours_chosen_here_never_theirs">Yours, chosen here. Never theirs.</span></label>' +
    '<div class="btn-row"><button class="primary" data-key-accept="' + esc(row.offer_id) +
    '">Accept the key</button><button class="danger" data-key-refuse="' +
    esc(row.offer_id) + '">Refuse</button></div></div></article>';
}

function offerOutHTML(row){
  return '<p class="msg">Offered <code class="inline">' + esc(shortId(row.key_id)) +
    "</code> to <code class=\"inline\">" + esc(shortId(row.to)) +
    "</code> — waiting for them to accept, " + esc(fmtDuration(row.expires_in)) +
    " left. The key is unlocked here until they answer or it expires.</p>";
}

async function refreshKeys(){
  try{
    const data = await CHANNEL.call("keys.overview");
    KEYS = {keys:data.keys || [], incoming:data.incoming || [],
            outgoing:data.outgoing || []};
    setHTML("key-rows", KEYS.keys.map(keyRowHTML).join(""));
    $("key-empty").hidden = KEYS.keys.length > 0;
    setHTML("key-offers-in", KEYS.incoming.map(offerInHTML).join(""));
    setHTML("key-offers-out", KEYS.outgoing.map(offerOutHTML).join(""));
    paintKeyPickers();
    setMessage("key-status", "");
  }catch(error){
    if(isStale(error)) return;
    setMessage("key-status", t("console.could_not_read_the_keys_held_here"), true);
  }
}

// Two pickers over one list. Rebuilt only when the set of keys changed, so a
// refresh does not throw away what somebody had selected.
function paintKeyPickers(){
  const options = KEYS.keys.map((row) =>
    '<option value="' + esc(row.id) + '">' +
    esc(row.label || shortId(row.id)) + "</option>").join("");
  const share = $("share-key");
  if(share && share.dataset.built !== options){
    const held = share.value;
    share.innerHTML = options ||
      '<option value="" data-i18n="console.no_publisher_key_on_this_node">no publisher key on this node</option>';
    share.dataset.built = options;
    if(held) share.value = held;
  }
  const signer = $("publish-signer");
  if(signer && signer.dataset.built !== options){
    const held = signer.value;
    signer.innerHTML = '<option value="">this node\'s identity</option>' + options;
    signer.dataset.built = options;
    if(held) signer.value = held;
  }
  const field = $("publish-pass-field");
  if(field) field.hidden = !(signer && signer.value);
}

$("publish-signer").addEventListener("change", () => {
  $("publish-pass-field").hidden = !$("publish-signer").value;
});

$("key-create").addEventListener("click", (event) => withBusy(event.target, async () => {
  const passphrase = $("key-pass").value;
  if(!passphrase){ setMessage("key-status", t("console.choose_a_passphrase_first"), true); return; }
  const agreed = await confirmAction({
    title:"Make a publisher key?",
    confirmLabel:"Make it",
    body:'<p class="muted small">It is written to this node\'s state directory, encrypted ' +
      "under the passphrase you just typed. There is no recovery: lose the passphrase and the " +
      "key is gone, which is exactly what makes a copy of the file useless to whoever took it.</p>"});
  if(!agreed) return;
  try{
    const {ok, error, data} = await CHANNEL.ask("keys.create",
      {passphrase, label:$("key-label").value});
    setMessage("key-status", ok
      ? "Made " + shortId(data.key.id) + ". Pin it on the nodes that should accept its releases."
      : (error || "Could not make a key"), !ok);
    if(ok){ $("key-pass").value = ""; $("key-label").value = ""; }
  }catch(_){ setMessage("key-status", t("console.the_node_did_not_answer"), true); }
  await refreshKeys();
}));

$("key-import").addEventListener("click", (event) => withBusy(event.target, async () => {
  const path = $("key-path").value.trim();
  const passphrase = $("key-pass").value;
  if(!path){ setMessage("key-status", t("console.give_the_path_to_the_key_file"), true); return; }
  if(!passphrase){ setMessage("key-status", t("console.type_its_passphrase_in_the_field"), true); return; }
  try{
    const {ok, error, data} = await CHANNEL.ask("keys.adopt",
      {path, passphrase, label:$("key-label").value});
    setMessage("key-status", ok ? "Took in " + shortId(data.key.id) + "."
      : (error || "Could not read that key"), !ok);
    if(ok){ $("key-pass").value = ""; $("key-label").value = ""; $("key-path").value = ""; }
  }catch(_){ setMessage("key-status", t("console.the_node_did_not_answer"), true); }
  await refreshKeys();
}));

$("key-rows").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-key-forget]");
  if(!button) return;
  const agreed = await confirmAction({
    title:"Forget this publisher key?", danger:true, confirmLabel:"Forget it",
    body:'<p class="muted small">The file is deleted from this machine and cannot be brought ' +
      "back from here. Anyone you handed it to still has their copy, and nodes that pinned it " +
      "still accept what those copies sign — forgetting a key is not revoking it.</p>"});
  if(!agreed) return;
  await withBusy(button, async () => {
    const {ok, error} = await CHANNEL.ask("keys.forget",
      {key:button.dataset.keyForget, confirm:true});
    setMessage("key-status", ok ? "Forgotten." : (error || "Could not forget it"), !ok);
    await refreshKeys();
  });
});

$("share-go").addEventListener("click", (event) => withBusy(event.target, async () => {
  const key_id = $("share-key").value, node = $("share-node").value.trim();
  const passphrase = $("share-pass").value;
  if(!key_id){ setMessage("share-status", t("console.there_is_no_key_to_share"), true); return; }
  if(!node){ setMessage("share-status", t("console.name_the_node_that_receives_it"), true); return; }
  if(!passphrase){ setMessage("share-status", t("console.type_the_key_s_passphrase"), true); return; }
  const agreed = await confirmAction({
    title:"Hand this key to " + shortId(node) + "?", danger:true,
    confirmLabel:"Offer the key",
    body:'<p class="muted small">They will be able to publish under this key, and every node ' +
      "that pinned it will accept what they sign. You cannot take it back: a key you have " +
      "shared is a key two machines hold, and un-sharing it means making a new one and asking " +
      "everybody to pin that instead.</p>" +
      '<div class="kv"><div data-i18n="console.receiving_node">Receiving node</div><div><code class="inline">' + esc(node) +
      "</code></div></div>" +
      '<p class="muted small">Nothing is sent until they accept. Until then this node holds the ' +
      "key unlocked, and forgets it when they answer or when the offer expires.</p>"});
  if(!agreed) return;
  try{
    const {ok, error} = await CHANNEL.ask("keys.offer",
      {node, key:key_id, passphrase,
       label:$("share-key").selectedOptions[0].textContent, confirm:true});
    setMessage("share-status", ok
      ? "Offered. It travels only once they accept."
      : (error || "Could not offer that key"), !ok);
    if(ok) $("share-pass").value = "";
  }catch(_){ setMessage("share-status", t("console.the_node_did_not_answer"), true); }
  await refreshKeys();
}));

$("key-offers-in").addEventListener("click", async (event) => {
  const refuse = event.target.closest("[data-key-refuse]");
  if(refuse){
    await CHANNEL.ask("keys.refuse", {offer:refuse.dataset.keyRefuse});
    toast(t("console.offer_refused"));
    await refreshKeys();
    return;
  }
  const accept = event.target.closest("[data-key-accept]");
  if(!accept) return;
  const offer_id = accept.dataset.keyAccept;
  const field = document.querySelector('[data-key-pass="' + offer_id + '"]');
  const passphrase = field ? field.value : "";
  if(!passphrase){ toast(t("console.choose_a_passphrase_to_keep_it_under"), "danger"); return; }
  const agreed = await confirmAction({
    title:"Accept this publisher key?", danger:true, confirmLabel:"Accept it",
    body:'<p class="muted small">This node will be able to publish releases under that key. ' +
      "Accept it only from somebody you would let publish in your name — an offer arriving " +
      "proves the sender holds the key, and nothing at all about who the sender is.</p>"});
  if(!agreed) return;
  await withBusy(accept, async () => {
    const {ok, error} = await CHANNEL.ask("keys.accept",
      {offer:offer_id, passphrase, confirm:true});
    setMessage("share-status", ok
      ? "Accepted — the key arrives in a moment, sealed to this node."
      : (error || "Could not accept"), !ok);
    if(field) field.value = "";
    await refreshKeys();
  });
});

// ---- the node's own name ---------------------------------------------------
async function refreshPseudo(){
  try{
    const data = await CHANNEL.call("pseudo.get");
    // Never overwrite a name being typed: this also runs on every tab entry.
    if(document.activeElement !== $("pseudo-input")) $("pseudo-input").value = data.pseudo || "";
    $("pseudo-id").value = data.id || "";
    $("pseudo-input").maxLength = data.max || 50;
  }catch(_){}
}

async function savePseudo(wanted){
  const {ok, error, data} = await CHANNEL.ask("pseudo.save", {pseudo:wanted});
  if(!ok){
    setMessage("pseudo-status", error || "The node refused that name.", true);
    return;
  }
  $("pseudo-input").value = data.pseudo || "";
  // The node keeps the name on its own — it signed a claim and its name store
  // holds it. The configuration file only matters when there is one: a file
  // still naming the old node wins at the next start, and that is the one
  // failure worth warning about.
  const stale = data.error ? " — but " + data.error +
    ", so the configuration file still names the old one." : "";
  setMessage("pseudo-status", data.pseudo
    ? "Now called " + data.pseudo + (stale || " — it survives a restart.")
    : "The name is gone; this node shows only its id.", !!data.error);
  tick();
}

$("pseudo-save").addEventListener("click", (event) =>
  withBusy(event.target, () => savePseudo($("pseudo-input").value)));
$("pseudo-clear").addEventListener("click", async (event) => {
  const agreed = await confirmAction({
    title:"Remove this node's name?",
    body:'<p class="muted small">It will show as its id everywhere until you give it ' +
      "another one. Nothing else changes.</p>",
    confirmLabel:"Remove the name"});
  if(agreed) await withBusy(event.target, () => savePseudo(""));
});
$("pseudo-input").addEventListener("keydown", (event) => {
  if(event.key === "Enter") $("pseudo-save").click();
});

function pseudoRowHTML(hit){
  return '<tr><td><strong>' + esc(hit.pseudo) + "</strong></td>" +
    '<td class="mono" title="' + esc(hit.id) + '">' + esc(shortId(hit.id)) + "</td>" +
    '<td class="tight"><button class="sm" data-node-id="' + esc(hit.id) +
    '">Details</button></td></tr>';
}

async function searchPseudo(wide){
  const query = $("pseudo-search").value.trim();
  if(!query){
    setHTML("pseudo-results", "");
    setMessage("pseudo-search-status", "");
    return;
  }
  try{
    const data = await CHANNEL.call(wide ? "pseudo.lookup" : "pseudo.search",
                                    {query});
    setHTML("pseudo-results", (data.results || []).map(pseudoRowHTML).join(""));
    setMessage("pseudo-search-status", (data.results || []).length ? "" :
      (wide ? "Nobody on this mesh answers to that."
            : "Nothing here by that name — try asking the network."));
  }catch(_){}
}

$("pseudo-search").addEventListener("input", debounce(() => searchPseudo(false), 200));
$("pseudo-wide").addEventListener("click", (event) =>
  withBusy(event.target, () => searchPseudo(true)));
$("pseudo-results").addEventListener("click", (event) => {
  const button = event.target.closest("[data-node-id]");
  if(button) openNode(button.dataset.nodeId);
});

async function refreshReleases(){
  try{
    const data = await CHANNEL.call("releases.overview");
    // Every field defaulted: one missing key used to throw inside this try,
    // and the catch below is silent — so a single absent field left both tables
    // painted with whatever they last held, for ever, with nothing said.
    const watching = data.subscriptions || [], publishers = data.publishers || [];
    setHTML("watch-rows", watching.map(watchRowHTML).join(""));
    $("watch-empty").hidden = watching.length > 0;
    setHTML("publisher-rows", publishers.map(publisherRowHTML).join(""));
    $("publisher-empty").hidden = publishers.length > 0;
    $("publish-key").textContent = data.publisher_key || "";
    // Read the sentence out loud against the value: "every 5 minutes" is a
    // cadence, "never" is the setting turned off, and they are not the same
    // number with a different label.
    $("update-cadence").textContent = data.check_minutes
      ? "every " + plural(data.check_minutes, "minute")
      : "never — it only acts on what is announced to it";
    $("update-idle").textContent = data.when_active
      ? "does not go looking" : "goes looking anyway";
    $("update-recommend").textContent = data.recommending
      ? "yes — other nodes can see the version this one settled on" : "no";
    // Standing, not feedback, and that is why it has its own line. These two
    // are conditions of the install and stay true until something changes
    // them; written into a status line they wiped out whatever the operator had
    // just been told, because every action on this page ends by calling this
    // function.
    // "Installed — restart to run it" only while it is still true: the node
    // running that very version has restarted onto it, and saying otherwise
    // left a sentence on the page about an install that was over.
    const log = data.log || [], last = log[log.length - 1];
    const blocked = !data.updatable && !!data.reason;
    const pending = last && last.outcome === "installed"
      && last.version !== data.current;
    setMessage("update-standing",
      blocked ? "This install cannot update itself: " + data.reason
      : pending
        ? "Installed " + last.version + " — restart the node to run it."
        : "", blocked);
  }catch(error){
    // Silent used to mean "both tables keep whatever they last held, for
    // ever, with nothing said" — which is the same failure as the missing
    // field this function already defends against, arriving by another road.
    if(isStale(error)) return;
    setMessage("update-standing",
               t("console.could_not_read_what_this_node_can"), true);
  }
}
mountPackageSearch({input:"pkg-search", results:"pkg-results", wide:"pkg-wide"});

$("watch-rows").addEventListener("click", async (event) => {
  const open = event.target.closest("[data-watch-open]");
  if(open){ openLinked("/package#" + open.dataset.watchOpen, "nmesh-package"); return; }
  const drop = event.target.closest("[data-watch-drop]");
  if(!drop) return;
  const agreed = await confirmAction({
    title:"Stop watching this package?",
    body:'<p class="muted small">Nothing installed is removed, and the package stays findable. ' +
      "This node simply stops checking for a newer version of it — and stops counting this " +
      "publisher towards what the others have to agree with.</p>",
    confirmLabel:"Stop watching", danger:true});
  if(!agreed) return;
  await withBusy(drop, async () => {
    const {ok, error} = await CHANNEL.ask("packages.subscribe",
      {record:drop.dataset.watchDrop, on:false});
    setMessage("watch-status", ok ? "" : (error || "Could not stop"), !ok);
    await refreshReleases();
  });
});
$("publisher-rows").addEventListener("click", async (event) => {
  const unpin = event.target.closest("[data-unpin]");
  if(!unpin) return;
  const agreed = await confirmAction({
    title:"Unpin this publisher?",
    body:'<p class="muted small">Their releases stay visible, but this node stops accepting ' +
      "code from them.</p>", confirmLabel:"Unpin", danger:true});
  if(!agreed) return;
  await CHANNEL.ask("releases.untrust", {publisher:unpin.dataset.unpin});
  await refreshReleases();
});
$("publisher-rows").addEventListener("change", async (event) => {
  const box = event.target.closest("[data-auto]");
  if(box){
    const {ok} = await CHANNEL.ask("releases.auto",
      {publisher:box.dataset.auto, auto:box.checked});
    if(!ok) box.checked = !box.checked;
    else toast(box.checked ? "Their releases will install automatically"
                           : "Automatic installs off for this publisher");
    return;
  }
  const endorse = event.target.closest("[data-endorse]");
  if(!endorse) return;
  const {ok} = await CHANNEL.ask("releases.endorse",
    {publisher:endorse.dataset.endorse, endorsed:endorse.checked});
  if(!ok) endorse.checked = !endorse.checked;
  else toast(endorse.checked ? "Their signature now counts towards a quorum"
                             : "Their signature no longer counts towards a quorum");
});
$("publish-go").addEventListener("click", (event) => withBusy(event.target, async () => {
  const agreed = await confirmAction({
    title:"Publish this node's code?",
    body:'<p class="muted small">The tree installed here is signed with this node\'s identity and ' +
      "offered to the mesh. Anyone who pinned this key can install it.</p>",
    confirmLabel:"Publish"});
  if(!agreed) return;
  // A tree is ~120 chunks onto the DHT: on a busy mesh this is not instant.
  // Whatever happens it must end in a message — a status left mid-sentence is
  // indistinguishable from a node that died.
  setMessage("publish-status", t("console.reading_hashing_and_signing_this_can", {}));
  try{
    const {ok, error, data} = await CHANNEL.ask("releases.publish",
      {notes:$("publish-notes").value,
       key_id:$("publish-signer").value,
       passphrase:$("publish-pass").value});
    setMessage("publish-status", ok
      ? "Published " + data.version + " — " + data.files + " files, "
        + fmtBytes(data.package_bytes) + " to send when someone asks."
      : (error || "Publish failed"), !ok);
    if(ok){ $("publish-pass").value = ""; await refreshReleases(); }
  }catch(_){
    setMessage("publish-status", t("console.publishing_did_not_finish_the_node", {}), true);
  }
}));

// ---- configuration file ----------------------------------------------------
// The form is built from what the node reports, never from a list hard-coded
// here: a setting added on the node side shows up on its own, and one the node
// refuses to expose cannot be typed into existence from this page. Each setting
// also says whether the running node takes it (`live`), and the form is split
// on that rather than marked field by field: "after a restart" is a property of
// a group a person can see at a glance, not a footnote under each label.
let CONFIG_FIELDS = [];
const configFieldId = (name) => "cfg-" + name.replace(/_/g, "-");

const configInputValue = (setting, input) =>
  setting.kind === "bool" ? input.checked : input.value;
// Only what the person changed. Sending the whole form made every save answer
// for every field: one value the node would not take back as it had shown it
// refused the language and the name with it, and a form left open overwrote what
// had been changed elsewhere since.
function changedSettings(fields, read){
  const changed = {};
  for(const setting of fields){
    if(!setting.editable) continue;
    const value = read(setting);
    if(value !== undefined && value !== setting.shown) changed[setting.name] = value;
  }
  return changed;
}

function paintConfig(data){
  const pill = $("config-pill"), problems = $("config-problems");
  $("config-fields").innerHTML = ""; $("config-fields-restart").innerHTML = "";
  CONFIG_FIELDS = [];
  paintPower(data);
  if(!data || !data.available){
    pill.textContent = t("console.unavailable"); pill.className = "badge";
    $("config-path").textContent = (data && data.reason) || "No configuration file for this node.";
    $("config-save").disabled = true; $("config-reload").disabled = true;
    return;
  }
  const settings = data.settings || [];
  const live = settings.filter((setting) => setting.live).length;
  pill.textContent = t("console.apply_now_at_restart", {live, live2: (settings.length - live)});
  pill.className = "badge";
  $("config-path").textContent = data.path;
  $("config-save").disabled = false; $("config-reload").disabled = false;
  if(data.problems && data.problems.length){
    problems.textContent = t("console.problems_in_the_file", {problems: data.problems.join(" · ")});
    problems.hidden = false;
  }else problems.hidden = true;
  const profiled = new Set(Object.keys(((data.profiles || [])[0] || {}).values || {}));
  for(const setting of settings){
    CONFIG_FIELDS.push(setting);
    const id = configFieldId(setting.name);
    const label = document.createElement("label");
    label.className = "field";
    const title = document.createElement("span");
    title.textContent = (setting.name === "language" ? t("language.label")
      : setting.name.replace(/_/g, " ")) + (setting.editable ? "" : " (file only)");
    // The bar above moves these; a hand edit here makes the node "custom".
    if(profiled.has(setting.name)){
      const mark = document.createElement("span");
      mark.className = "badge"; mark.textContent = t("console.energy_bar");
      title.append(" ", mark);
    }
    label.appendChild(title);
    let input;
    if(setting.kind === "bool"){
      input = document.createElement("input"); input.type = "checkbox";
      input.checked = !!setting.value;
      label.className = "check";
      // The name over its explanation, beside the box: three columns of a
      // word, a box and a paragraph read as three unrelated things.
      const words = document.createElement("span");
      words.className = "field";
      words.appendChild(title);
      label.replaceChildren(input, words);
    }else if(setting.kind === "list"){
      input = document.createElement("textarea");
      input.className = "mono"; input.rows = 3;
      input.value = (setting.value || []).join("\n");
      label.appendChild(input);
    }else if(setting.kind === "choice"){
      input = document.createElement("select");
      for(const choice of setting.choices || []){
        const option = document.createElement("option");
        option.value = choice;
        option.textContent = choice ? t("language.name." + choice) : t("language.auto");
        option.selected = choice === (setting.value || "");
        input.appendChild(option);
      }
      label.appendChild(input);
    }else{
      input = document.createElement("input");
      input.type = setting.kind === "int" ? "number" : "text";
      // The node validates and says why it refused; a browser range guessed
      // from "it is probably a port" refused values that are correct — 0 turns
      // the update sweep off, and this form could not type it.
      if(setting.kind === "int") input.min = 0;
      input.value = setting.value == null ? "" : String(setting.value);
      label.appendChild(input);
    }
    input.id = id;
    // What the form showed before anybody touched it, read back through the
    // control itself: a browser may hold a value in another shape than it came.
    setting.shown = configInputValue(setting, input);
    // Not editable here means not editable here: `launch` chooses what the node
    // executes, and `data` is the installer's business.
    if(!setting.editable) input.disabled = true;
    const help = document.createElement("small");
    help.className = "hint";
    help.textContent = (setting.name === "language" ? t("language.help") : setting.help) +
      (setting.flag ? "  ·  " + setting.flag : "");
    (setting.kind === "bool" ? label.lastChild : label).appendChild(help);
    $(setting.live ? "config-fields" : "config-fields-restart").appendChild(label);
  }
}
async function loadConfig(){
  try{ paintConfig(await CHANNEL.call("config.get")); }
  catch(error){
    if(isStale(error)) return;
    setMessage("config-status", t("console.could_not_read_the_configuration"), true);
  }
}
const settingLabel = (name) => name.replace(/_/g, " ");
// What a save did, said in the order it matters: what is in force now, what
// still waits, and anything the node would not take.
function savedSentence(data){
  const parts = [];
  if((data.applied || []).length)
    parts.push("In force now: " + data.applied.map(settingLabel).join(", ") + ".");
  if((data.pending || []).length)
    parts.push("After a restart: " + data.pending.map(settingLabel).join(", ") + "." +
      (data.can_restart ? " Restart from the ⋯ menu — the node comes back on its own." : ""));
  if((data.problems || []).length)
    parts.push("The node did not take: " + data.problems.join(" · ") + ".");
  return parts.join(" ") || "Saved — nothing had changed.";
}
$("config-save").addEventListener("click", (event) => withBusy(event.target, async () => {
  const settings = changedSettings(CONFIG_FIELDS, (setting) => {
    const input = $(configFieldId(setting.name));
    return input ? configInputValue(setting, input) : undefined;
  });
  if(!Object.keys(settings).length){
    setMessage("config-status", savedSentence({})); return;
  }
  setMessage("config-status", t("console.saving"));
  try{
    const {ok, error, detail, data} = await CHANNEL.ask("config.save", {settings});
    if(!ok){
      // The sentence and the fields: a refusal names which settings were
      // refused so the rest of what was typed can stay on screen.
      setMessage("config-status", (error || "Save failed") +
        (detail.rejected ? ": " + detail.rejected.join(" · ") : ""), true);
      return;
    }
    setMessage("config-status", savedSentence(data), (data.problems || []).length > 0);
    toast(t("config.saved"));
    await loadConfig();
  }catch(_){ setMessage("config-status", t("console.save_failed"), true); }
}));
$("config-reload").addEventListener("click", loadConfig);

// ---- energy and performance --------------------------------------------------
// One bar, ten steps, each a set of live settings the node defines
// (`src/power.py`). Which step the node is on is read off its values, never
// stored beside them: a node tuned by hand is "custom", and the bar says so
// rather than sitting on a step that no longer describes it.
const POWER = {profiles:[], step:null, available:false};
const POWER_NAMES = {
  keepalive_fast_min_ms:"Fastest probe while busy", keepalive_fast_max_ms:"Slowest still busy",
  keepalive_slow_min_ms:"Fastest probe at rest", keepalive_slow_max_ms:"Slowest probe at rest",
  mlo_always:"Combine links even when idle", dynamic_address:"Move to a faster address",
  update_check_minutes:"Look for updates every", update_when_active:"Only while in use",
};
function powerValue(name, value){
  if(typeof value === "boolean") return value ? "yes" : "no";
  if(name.endsWith("_ms")) return value >= 1000 ? fmtNum(value / 1000) + " s" : value + " ms";
  if(name === "update_check_minutes") return value >= 60 ? fmtNum(value / 60) + " h" : value + " min";
  return String(value);
}
function powerProfile(step){
  return POWER.profiles.find((row) => row.step === step) || null;
}
// What the bar shows for a step, before or after it is chosen. Dragging
// previews; letting go applies.
function paintPowerStep(step){
  const row = powerProfile(step);
  const input = $("power-step");
  input.value = String(step);
  input.setAttribute("aria-valuetext", row ? step + " of 10, " + row.name : String(step));
  $("power-name").textContent = row ? step + " · " + row.name : "";
  $("power-text").textContent = row ? row.text : "";
  setHTML("power-values", row ? Object.entries(row.values).map(([name, value]) =>
    "<dt>" + esc(POWER_NAMES[name] || settingLabel(name)) + "</dt><dd class=\"num\">" +
    esc(powerValue(name, value)) + "</dd>").join("") : "");
}
function paintPower(data){
  const card = $("power-card");
  POWER.available = CHANNEL.has("config.profile") && !!(data && (data.profiles || []).length);
  card.hidden = !POWER.available;
  if(!POWER.available) return;
  POWER.profiles = data.profiles || [];
  POWER.step = data.available ? (data.profile == null ? null : data.profile) : null;
  const custom = data.available && POWER.step == null;
  $("power-custom").hidden = !custom;
  const pill = $("power-pill");
  pill.textContent = custom ? "custom" : (POWER.step ? powerProfile(POWER.step).name : "not stored");
  pill.className = "badge" + (custom ? " warn" : (POWER.step ? " accent" : ""));
  paintPowerStep(POWER.step || 6);
  if(!data.available)
    setMessage("power-status", t("console.this_node_has_no_configuration_file", {}));
}
$("power-step").addEventListener("input", (event) =>
  paintPowerStep(parseInt(event.target.value, 10)));
$("power-step").addEventListener("change", async (event) => {
  const step = parseInt(event.target.value, 10);
  if(step === POWER.step) return;
  const input = event.target;
  input.disabled = true;
  setMessage("power-status", t("console.applying"));
  try{
    const {ok, error, data} = await CHANNEL.ask("config.profile", {step});
    if(!ok){ setMessage("power-status", error || "That step could not be applied", true); return; }
    const row = powerProfile(step);
    setMessage("power-status", (data.problems || []).length
      ? "Applied, except: " + data.problems.join(" · ")
      : (row ? row.name : "Step " + step) + " is in force" +
        (data.saved === false ? " — not stored, this node has no configuration file." : "."),
      (data.problems || []).length > 0);
    await loadConfig();
  }catch(error){
    if(!isStale(error)) setMessage("power-status", t("console.that_step_could_not_be_applied"), true);
  }finally{ input.disabled = false; }
});
// Manual is the only mode that does anything yet; Adaptive is shown so the
// shape of what is coming is visible, with its control disabled and said so.
$$("[data-power-mode]").forEach((tab) => tab.addEventListener("click", () => {
  const mode = tab.dataset.powerMode;
  $$("[data-power-mode]").forEach((other) =>
    other.setAttribute("aria-selected", String(other === tab)));
  $$("[data-power-panel]").forEach((panel) => { panel.hidden = panel.dataset.powerPanel !== mode; });
}));

// ---- invitations -----------------------------------------------------------
// One artifact, whichever way round the two machines are: a direct endpoint when
// this node has one, a relay to reach it through when it does not, and the same
// single-use code either way. That is what removes the second exchange — there
// used to be a ticket for the reachable case and a block of base64 for the
// other, and an operator had to know which situation they were in first.

// …and it need not be *this* node's network. The `invite` capability exists
// because the node that will honour a code is the node that mints it, so a mesh
// reached through another machine is invited into by asking that machine.
async function loadIssuers(){
  // Through `FEED`, so a read that failed leaves the list of networks we can
  // invite into as it was. An error body has no issuers in it either, and
  // assigning it here would quietly take away every choice but this node.
  const data = await FEED.read("/api/invite/issuers").catch(() => null);
  if(!data || !Array.isArray(data.issuers)) return;
  const select = $("inv-from");
  const keep = select.value;
  const rows = [["", "This node"]].concat((data.issuers || []).map((entry) =>
    [entry.id, (entry.label || entry.pseudo || shortId(entry.id)) +
               " — that node's network"]));
  const wanted = rows.map((pair) =>
    '<option value="' + esc(pair[0]) + '">' + esc(pair[1]) + "</option>").join("");
  if(select.innerHTML !== wanted) select.innerHTML = wanted;
  if(rows.some((pair) => pair[0] === keep)) select.value = keep;
}

function ticketRoutes(data){
  const routes = [];
  if(data.uri) routes.push(data.scope === "lan"
    ? "directly, on this network only" : "directly, from anywhere");
  if(data.relay_uri) routes.push("through another node, when that fails");
  if(!routes.length) return "";
  const untried = data.uri && data.confirmed === false
    ? " Nobody has connected to this node yet, so the address is untried: if the "
      + "other machine cannot reach it, check that its port is open here."
    : "";
  const unheld = data.relay_uri && data.relay_confirmed === false
    ? " " + t("console.relay_not_confirmed") : "";
  return "It works " + routes.join(", and ") + "." + untried + unheld;
}

$("tk-make").addEventListener("click", (event) => withBusy(event.target, async () => {
  setMessage("tk-status", t("console.creating"));
  $("tk-qr").innerHTML = ""; $("tk-out").hidden = true; $("tk-routes").textContent = "";
  const issuer = $("inv-from").value;
  try{
    // Locally through the plane; on another node through the fleet app, which
    // is the one that carries the `invite` capability.
    let data, ok, error;
    if(issuer){
      const answer = await apiJson("/api/fleet/invite", "POST",
        {node:issuer, ttl:Number($("tk-ttl").value), ticket:true});
      ok = answer.ok && !answer.data.error;
      data = answer.data || {};
      error = data.error;
    }else{
      const answer = await CHANNEL.ask("join.ticket", {ttl:Number($("tk-ttl").value)});
      ok = answer.ok; data = answer.data || {}; error = answer.error;
    }
    if(!ok){ setMessage("tk-status", error || "Could not create an invitation", true); return; }
    // A node minting on our behalf answers with the code and, when it can, the
    // scannable form. Either is the whole secret; neither is worth showing twice.
    const text = data.ticket || data.code || "";
    $("tk-text").textContent = text;
    $("tk-out").hidden = !text;
    // The SVG comes from the node, built from the string it just minted.
    $("tk-qr").innerHTML = qrHTML(data.qr_svg);
    $("tk-routes").textContent = data.ticket ? ticketRoutes(data)
      : ((data.uris || []).length
         ? "A code for " + (data.uris || []).join(", ") + "."
         : "A code. That node had no address to put beside it.");
    const minutes = Math.round((data.ttl || 0) / 60);
    setMessage("tk-status", t("console.valid_for_single_use", {
      duration: minutes >= 60 ? plural(minutes / 60, "hour") : plural(minutes, "minute")}));
  }catch(_){ setMessage("tk-status", t("console.could_not_create_an_invitation"), true); }
}));
$("tk-copy").addEventListener("click", () => copyText($("tk-text").textContent));
// A join fails in a handful of ways and every one of them used to reach the
// reader as "Join failed" — or, worse, as "Joined." for a join that was about
// to be refused. The node names which one it was (see `console_join`); this
// adds the only thing it cannot know, which is what the person does next.
const JOIN_NEXT = {
  "that address could not be reached":
    "Check the other node is running, and reachable from this network.",
  "the other node closed the link":
    "It may be full, or it may already hold this node as hostile.",
  "the handshake was never finished":
    "Something answered but proved nothing — a stale address, or not an NMesh node.",
  "this node refused the answer":
    "That ticket belongs to a different network than the one this node is in.",
};
function joinFailure(answer){
  const reason = answer.error || "the join failed";
  const detail = (answer.detail || {}).detail || "";
  const parts = [reason.charAt(0).toUpperCase() + reason.slice(1) + "."];
  if(detail) parts.push("(" + detail + ")");
  if(JOIN_NEXT[reason]) parts.push(JOIN_NEXT[reason]);
  if(reason === "the relay in that invitation did not answer")
    parts.push(t("console.join_next_relay"));
  if(reason === "the relay could not reach the node that invited you")
    parts.push(t("console.join_next_inviter"));
  return parts.join(" ");
}
// A join that outlasts its request goes on in the node, which keeps the outcome.
// Nothing here says "joined" before the node does. `quiet` is a look on arrival:
// it picks up a join still running and repeats a failure, and says nothing else.
let JOIN_FOLLOW = 0;
async function followJoin(where, quiet){
  const turn = ++JOIN_FOLLOW;
  for(let missed = 0; missed < 10;){
    let answer = null;
    try{ answer = await CHANNEL.ask("join.status"); }catch(_){}
    if(turn !== JOIN_FOLLOW) return;
    if(answer && answer.ok){
      const join = answer.data || {};
      if(!join.running){ showJoinResult(where, join, quiet); return; }
      missed = 0; quiet = false;
      setMessage(where, join.current ? t("console.join_trying", {address: join.current})
        : t("console.joining_the_handshake_is_post"));
    }else missed += 1;
    await new Promise((done) => setTimeout(done, 1000));
    if(turn !== JOIN_FOLLOW) return;
  }
  if(!quiet) setMessage(where, t("console.join_result_unknown"), true);
}
function showJoinResult(where, join, quiet){
  if(join.connected){
    if(quiet) return;
    if(where === "tk-scan-status") $("tk-in").value = "";
    setMessage(where, join.node ? t("console.joined_node", {node: shortId(join.node)})
      : t("console.joined_the_network"));
    toast(t("console.joined_the_network"));
    tick(false);
    return;
  }
  if(!join.reason) return;
  const tried = (join.tried || []).slice(0, 4).map((row) => row.uri + " — " + row.error);
  setMessage(where, joinFailure({error: join.reason, detail: {detail: join.detail}}) +
    (tried.length > 1 ? " " + t("console.join_tried", {list: tried.join("; ")}) : ""), true);
}
// One field, and the page works out what was pasted into it. An invitation is
// base32 and short; a block is base64 and long. Making somebody choose between
// two buttons is making them classify a string before they can use it.
function looksLikeTicket(text){
  return /^[A-Za-z2-7 \t\n-]+$/.test(text) && text.replace(/[\s-]/g, "").length <= 128;
}
$("tk-join").addEventListener("click", (event) => withBusy(event.target, async () => {
  const text = $("tk-in").value.trim();
  if(!text){ setMessage("tk-scan-status", t("console.paste_or_scan_an_invitation_first"), true); return; }
  setMessage("tk-scan-status", t("console.joining_the_handshake_is_post"));
  try{
    const answer = looksLikeTicket(text)
      ? await CHANNEL.ask("join.network", {ticket:text})
      : await CHANNEL.ask("join.use_block", {block:text.replace(/\s+/g, "")});
    const {ok, data} = answer;
    if(!ok){
      // A block this node does not recognise as one of ours may still be a
      // relay block, which the node ingests on a route of its own.
      if(!looksLikeTicket(text) && await joinThroughRelay(text)) return;
      setMessage("tk-scan-status", joinFailure(answer), true);
      return;
    }
    if(data.pending || data.candidates != null){ followJoin("tk-scan-status"); return; }
    JOIN_FOLLOW += 1;
    $("tk-in").value = "";
    setMessage("tk-scan-status", data.through === "relay"
      ? t("console.joined_through_a_relay")
      : data.node ? t("console.joined_node", {node: shortId(data.node)})
      : t("console.joined_the_network"));
    toast(t("console.joined_the_network"));
    tick(false);
  }catch(_){ setMessage("tk-scan-status",
    t("console.the_console_stopped_answering_while", {}), true); }
}));
async function joinThroughRelay(block){
  try{
    const {ok} = await apiJson("/api/relay/join", "POST", {block});
    if(!ok) return false;
    setMessage("tk-scan-status",
      t("console.looking_for_a_relay_that_can_reach"));
    followJoin("tk-scan-status");
    return true;
  }catch(_){ return false; }
}

// Scanning uses the browser's own BarcodeDetector — no library, consistent with
// a project that takes a dependency only when there is no alternative. Where it
// is missing, say so plainly instead of failing silently: pasting still works.
let SCAN_STOP = null;
async function startScan(){
  const video = $("tk-video"), status = "tk-scan-status";
  if(!("BarcodeDetector" in window)){
    setMessage(status, t("console.this_browser_cannot_scan_qr_codes"), true);
    return;
  }
  let formats = [];
  try{ formats = await window.BarcodeDetector.getSupportedFormats(); }catch(_){}
  if(formats.length && !formats.includes("qr_code")){
    setMessage(status, t("console.this_browser_cannot_scan_qr_codes"), true);
    return;
  }
  let stream;
  try{
    stream = await navigator.mediaDevices.getUserMedia({video:{facingMode:"environment"}});
  }catch(_){
    // Denied, no camera, or a page not served over HTTPS/localhost.
    setMessage(status, t("console.no_camera_available_it_needs_your", {}), true);
    return;
  }
  const detector = new window.BarcodeDetector({formats:["qr_code"]});
  video.srcObject = stream; video.hidden = false;
  $("tk-scan").hidden = true; $("tk-scan-stop").hidden = false;
  await video.play().catch(() => {});
  setMessage(status, t("console.point_the_camera_at_the_ticket_s_qr"));
  let running = true;
  const timer = setInterval(async () => {
    if(!running) return;
    try{
      const found = await detector.detect(video);
      if(found && found.length){
        $("tk-in").value = found[0].rawValue || "";
        setMessage(status, t("console.ticket_scanned_check_it_then_press"));
        stopScan();
      }
    }catch(_){ /* a frame that could not be read is not an error worth showing */ }
  }, 350);
  SCAN_STOP = () => {
    running = false; clearInterval(timer);
    stream.getTracks().forEach((track) => track.stop());
    video.srcObject = null; video.hidden = true;
    $("tk-scan").hidden = false; $("tk-scan-stop").hidden = true;
    SCAN_STOP = null;
  };
}
function stopScan(){ if(SCAN_STOP) SCAN_STOP(); }
$("tk-scan").addEventListener("click", startScan);
$("tk-scan-stop").addEventListener("click", stopScan);

// ---- console password ------------------------------------------------------
$("pw-save").addEventListener("click", (event) => withBusy(event.target, async () => {
  const current = $("pw-current").value, fresh = $("pw-new").value, repeat = $("pw-repeat").value;
  if(!current || !fresh){
    setMessage("pw-status", t("console.both_the_current_and_the_new"), true); return;
  }
  // Checked here as a courtesy; the node checks everything again for real.
  if(fresh !== repeat){ setMessage("pw-status", t("console.the_two_new_passwords_do_not_match"), true); return; }
  setMessage("pw-status", t("console.changing"));
  try{
    const {ok, status, data} = await apiJson("/api/password", "POST", {current, new:fresh});
    if(!ok){
      // The same throttle as the sign-in, so the same sentence.
      setMessage("pw-status", status === 429 || status === 503
        ? loginRefusal(status, data) : data.error || t("console.could_not_change_the_password"), true);
      return;
    }
    setMessage("pw-status", t("console.password_changed") +
      (data.sessions_revoked ? " " + t("console.other_sessions_signed_out", {count: data.sessions_revoked}) : ""));
    toast(t("console.console_password_changed"), "ok");
    // Never leave a password sitting in a form field.
    $("pw-current").value = ""; $("pw-new").value = ""; $("pw-repeat").value = "";
  }catch(_){ setMessage("pw-status", t("console.could_not_change_the_password"), true); }
}));

// ---- protocol trace --------------------------------------------------------
// Polled only while it is recording: a diagnostic that keeps asking questions
// when nobody is looking is just more traffic to explain.
let TRACE_POLL = null;
function paintTrace(data){
  const status = data.status || {}, summary = data.summary || {};
  const pill = $("trace-pill");
  pill.textContent = status.running ? "recording" : (status.events ? "stopped" : "off");
  pill.className = "badge " + (status.running ? "ok" : "");
  const bits = summary.bits_per_second || 0;
  const rate = bits >= 1000 ? (bits / 1000).toFixed(1) + " kbit/s" : bits.toFixed(0) + " bit/s";
  setMessage("trace-status", status.events
    ? status.events + " packets over " + summary.window_seconds + "s — " + rate +
      (status.dropped ? " (" + status.dropped + " dropped, buffer full)" : "") +
      (status.running ? " · " + Math.round(status.seconds_left) + "s left" : "")
    : (status.running ? "Recording — nothing seen yet." : "Not recording."));
  const rows = summary.rows || [];
  setHTML("trace-summary", rows.length ? rows.map((row) =>
    "<tr><td>" + (row.direction === "in" ? "← " : "→ ") + esc(row.type) + "</td>" +
    '<td class="num">' + esc(row.packets) + "</td>" +
    '<td class="num">' + esc(fmtBytes(row.bytes)) + "</td>" +
    '<td class="num">' + esc(fmtRate(row.bytes_per_second)) + "</td></tr>").join("")
    : spanRow(4, emptyHTML("Nothing recorded",
        "Start a recording to see which message types this node exchanges.")));
}
async function loadTrace(){
  try{
    const data = await CHANNEL.call("trace.status");
    paintTrace(data);
    if(!data.status || !data.status.running) stopTracePolling();
  }catch(_){ stopTracePolling(); }
}
function stopTracePolling(){ if(TRACE_POLL){ clearInterval(TRACE_POLL); TRACE_POLL = null; } }
async function traceAction(action, extra){
  try{
    const {ok, error} = await CHANNEL.ask("trace.set", Object.assign({action}, extra || {}));
    if(!ok){ setMessage("trace-status", error || "Trace command failed", true); return; }
    await loadTrace();
    if(action === "start" && !TRACE_POLL) TRACE_POLL = setInterval(loadTrace, 2000);
    if(action !== "start") stopTracePolling();
  }catch(_){ setMessage("trace-status", t("console.trace_command_failed"), true); }
}
$("trace-start").addEventListener("click", () =>
  traceAction("start", {seconds:Number($("trace-seconds").value) || 120}));
$("trace-stop").addEventListener("click", () => traceAction("stop"));
$("trace-clear").addEventListener("click", () => traceAction("clear"));
// Through the channel, not a navigation: a navigation cannot carry the header
// that says which node is being driven, so it downloaded *this* machine's trace
// while the page described another one.
$("trace-export").addEventListener("click", (event) => withBusy(event.target, async () => {
  try{
    const data = await CHANNEL.call("trace.export");
    saveBytes("nmesh-trace.json",
              new TextEncoder().encode(JSON.stringify(data, null, 1)),
              "application/json");
  }catch(error){
    if(!isStale(error)) toast(t("console.the_trace_could_not_be_read"), "danger");
  }
}));

// ---- the node's own log, live ---------------------------------------------
// Two questions, and they are the ring's two readers. When the view opens or a
// filter changes: the end of the log, newest first (`logs.query`), painted
// oldest at the top. Then, on a cadence: everything after where that left off
// (`logs.since`), appended at the bottom. The cursor is the node's own — `head`
// from the first answer, `seq` from every one after — so a filter that matches
// nothing still moves forward instead of asking for the whole ring again, and a
// node that restarted (`run`) is read from the start of its new life with a
// line saying so. Through the channel like everything else, so it follows a
// node four hops away the same way, only less often: there every question is a
// signed frame that node verifies and counts against us.
//
// Lines are built with `textContent`, never markup. What an app writes to the
// log is the app's text, and a log view is the last place a script should run.
const NLOG_HOLDERS = {operator:"an operator (Start)", trace:"a running trace",
                      watch:"a console or app following it"};
const NLOG = {
  EVERY: 1000,
  REMOTE_EVERY: 2500,
  STATUS_EVERY: 5000,
  PAGE: 200,
  MAX_LINES: 3000,
  seq: 0, run: "", timer: null, gen: 0, on: false, following: true,
  busy: false, statusAt: 0, status: null, sources: "",

  filters(){
    return {level: $("nlog-level").value,
            source: $("nlog-source").value.trim(),
            contains: $("nlog-contains").value.trim()};
  },
  enter(){ if(!this.on){ this.on = true; this.reload(); } },
  leave(){ this.on = false; this.halt(); },
  // A switch of node: everything on screen was the other machine's.
  forget(){
    this.halt();
    this.status = null; this.statusAt = 0; this.seq = 0; this.run = "";
    this.sources = "";
    $("nlog-view").textContent = "";
    if(this.on) this.reload();
  },
  halt(){
    this.gen += 1;
    if(this.timer){ clearTimeout(this.timer); this.timer = null; }
  },
  live(){ return this.on && this.following && !document.hidden; },
  schedule(delay){
    if(this.timer){ clearTimeout(this.timer); this.timer = null; }
    if(!this.live()) return;
    const gen = this.gen;
    const wait = delay == null
      ? (CONTEXT.remote ? this.REMOTE_EVERY : this.EVERY) : delay;
    this.timer = setTimeout(() => {
      this.timer = null;
      if(gen === this.gen) this.tick();
    }, wait);
  },

  // The end of the log, then follow from it.
  async reload(){
    this.halt();
    const gen = this.gen;
    $("nlog-view").textContent = "";
    await this.readStatus();
    if(gen !== this.gen) return;
    try{
      const data = await CHANNEL.call("logs.query",
        Object.assign({limit: this.PAGE}, this.filters()));
      if(gen !== this.gen) return;
      this.run = data.run || "";
      this.seq = data.head || 0;
      this.append((data.lines || []).slice().reverse(), true);
      this.note(data.more ? "Older lines are kept — Load older reaches them." : "");
    }catch(error){
      if(isStale(error)) return;
      this.note(error.message || "The log could not be read", true);
    }
    this.paintEmpty();
    this.paintLive();
    this.schedule();
  },

  async tick(){
    if(this.busy){ this.schedule(); return; }
    const gen = this.gen;
    let again = null;
    this.busy = true;
    try{
      if(Date.now() - this.statusAt >= this.STATUS_EVERY) await this.readStatus();
      if(gen !== this.gen) return;
      if(this.status && !this.status.running){ this.paintEmpty(); return; }
      const data = await CHANNEL.call("logs.since",
        Object.assign({seq: this.seq, run: this.run, limit: 500}, this.filters()));
      if(gen !== this.gen) return;
      if(data.restarted && this.run)
        this.gap("The node restarted — its log starts again here.");
      else if(data.lost)
        this.gap(plural(data.lost, "line") + " went past before they could be read.");
      this.run = data.run || this.run;
      if(typeof data.seq === "number") this.seq = data.seq;
      this.append(data.lines || [], false);
      this.paintEmpty();
      this.paintLive();
      // A page cut at the limit: the rest is waiting, so ask again at once
      // rather than a whole interval behind.
      if(data.more) again = 0;
    }catch(error){
      if(isStale(error)) return;
      this.paintLive("not answering");
    }finally{
      this.busy = false;
      if(gen === this.gen) this.schedule(again);
    }
  },

  async readStatus(){
    try{
      const status = await CHANNEL.call("logs.status");
      this.status = status;
      this.statusAt = Date.now();
      this.paintStatus(status);
      if(status.running){
        const {sources} = await CHANNEL.call("logs.sources");
        const joined = (sources || []).join("\n");
        if(joined !== this.sources){
          this.sources = joined;
          const list = $("nlog-sources");
          list.textContent = "";
          (sources || []).forEach((name) => {
            const option = document.createElement("option");
            option.value = name;
            list.appendChild(option);
          });
        }
      }
    }catch(error){
      if(!isStale(error)) this.paintLive("not answering");
    }
  },

  paintStatus(status){
    const holders = status.held_by || [];
    const mine = holders.includes("operator");
    const pill = $("nlog-pill");
    pill.textContent = status.running ? "recording" : "off";
    pill.className = "badge " + (status.running ? "ok" : "");
    if(document.activeElement !== $("nlog-size"))
      $("nlog-size").value = Math.max(1, Math.round(status.megabytes || 8));
    $("nlog-start").disabled = mine;
    $("nlog-stop").disabled = !mine;
    if(!status.running){
      setMessage("nlog-state", t("console.not_recording_nothing_is_kept_until", {}));
      return;
    }
    const who = holders.map((name) => NLOG_HOLDERS[name] || name);
    setMessage("nlog-state",
      t("console.log_held", {who: who.join(", "), lines: plural(status.records || 0, "line"),
                             used: fmtBytes(status.used_bytes || 0), size: status.megabytes}) +
      (status.ratio ? " " + t("console.log_ratio", {ratio: status.ratio}) : "") +
      (status.dropped ? "; " + t("console.log_dropped", {older: plural(status.dropped, "older line")}) : "") +
      "." + (mine ? "" : " " + t("console.log_stop_not_yours", {who: who.join(" · ")})));
  },

  paintLive(trouble){
    const pill = $("nlog-live");
    if(trouble){ pill.textContent = trouble; pill.className = "badge warn"; return; }
    pill.textContent = this.following ? "following" : "paused";
    pill.className = "badge " + (this.following ? "ok" : "");
  },

  paintEmpty(){
    const view = $("nlog-view");
    if(view.querySelector(".ll, .gap")){
      const empty = view.querySelector(".empty");
      if(empty) empty.remove();
      return;
    }
    const filtered = Object.values(this.filters()).some((value) => value);
    const [title, detail] = !this.status || !this.status.running
      ? ["Not recording", "Start recording above, and lines appear here as they are written."]
      : filtered
        ? ["Nothing matches", "Nothing kept matches these filters yet; new lines that do appear here."]
        : ["Nothing said yet", "Lines appear here as the node writes them."];
    if(view.dataset.empty === title && view.querySelector(".empty")) return;
    view.dataset.empty = title;
    view.innerHTML = emptyHTML(title, detail);
  },

  note(text, bad){ setMessage("nlog-note", text, bad); },

  row(line){
    const element = document.createElement("div");
    element.className = "ll " + (["debug", "info", "warn", "error"]
      .includes(line.level) ? line.level : "info");
    element.dataset.seq = String(line.seq || 0);
    const when = document.createElement("time");
    const at = new Date((line.at || 0) * 1000);
    when.textContent = at.toLocaleTimeString([], {hour12:false}) + "." +
      String(at.getMilliseconds()).padStart(3, "0");
    when.title = at.toLocaleString();
    const level = document.createElement("span");
    level.className = "lvl";
    level.textContent = line.level || "";
    const source = document.createElement("span");
    source.className = "src";
    source.textContent = line.source + (line.topic ? "/" + line.topic : "");
    source.title = source.textContent;
    const message = document.createElement("span");
    message.className = "msg";
    message.textContent = line.message || "";
    const fields = Object.entries(line.fields || {});
    if(fields.length){
      const extra = document.createElement("span");
      extra.className = "fields";
      extra.textContent = " " + fields.map(([key, value]) => key + "=" + value).join(" ");
      message.appendChild(extra);
    }
    element.append(when, level, source, message);
    return element;
  },

  append(lines, toEnd){
    if(!lines.length) return;
    const view = $("nlog-view");
    const atEnd = toEnd || view.scrollTop + view.clientHeight >= view.scrollHeight - 24;
    const empty = view.querySelector(".empty");
    if(empty){ empty.remove(); delete view.dataset.empty; }
    const batch = document.createDocumentFragment();
    lines.forEach((line) => batch.appendChild(this.row(line)));
    view.appendChild(batch);
    while(view.childElementCount > this.MAX_LINES) view.removeChild(view.firstChild);
    if(atEnd) view.scrollTop = view.scrollHeight;
  },

  gap(text){
    const element = document.createElement("div");
    element.className = "gap";
    element.textContent = text;
    $("nlog-view").appendChild(element);
  },

  async older(button){
    const view = $("nlog-view");
    const first = view.querySelector(".ll");
    if(!first){ this.reload(); return; }
    await withBusy(button, async () => {
      try{
        const data = await CHANNEL.call("logs.query", Object.assign(
          {limit: this.PAGE, before_seq: Number(first.dataset.seq) || 0},
          this.filters()));
        const lines = (data.lines || []).slice().reverse();
        if(!lines.length){ this.note("Nothing older is kept."); return; }
        const height = view.scrollHeight;
        const batch = document.createDocumentFragment();
        lines.forEach((line) => batch.appendChild(this.row(line)));
        view.insertBefore(batch, view.firstChild);
        view.scrollTop += view.scrollHeight - height;
        this.note(data.more ? "Older lines are kept — Load older again reaches them."
                            : "That is the oldest line kept.");
      }catch(error){
        if(!isStale(error)) this.note(error.message || "The log could not be read", true);
      }
    });
  },

  save(){
    const rows = [...$("nlog-view").querySelectorAll(".ll, .gap")].map((row) =>
      row.classList.contains("gap") ? "-- " + row.textContent
        : [...row.children].map((cell) => cell.textContent).join("  "));
    if(!rows.length){ toast(t("console.nothing_to_download_yet"), "warn"); return; }
    saveBytes("nmesh-log.txt", new TextEncoder().encode(rows.join("\n") + "\n"),
              "text/plain");
  },

  async act(action, button, extra){
    await withBusy(button, async () => {
      const {ok, error, data} = await CHANNEL.ask("logs.set",
        Object.assign({action}, extra || {}));
      if(!ok){ setMessage("nlog-state", error || "That did not work", true); return; }
      this.status = data; this.statusAt = Date.now();
      this.paintStatus(data);
      if(action === "start" || action === "clear") this.reload();
      else this.paintEmpty();
    });
  },
};
$("nlog-start").addEventListener("click", (event) => NLOG.act("start", event.target));
$("nlog-stop").addEventListener("click", (event) => NLOG.act("stop", event.target));
$("nlog-resize").addEventListener("click", (event) => NLOG.act("resize", event.target,
  {megabytes: Math.max(1, Math.round(Number($("nlog-size").value) || 0))}));
$("nlog-clear").addEventListener("click", async (event) => {
  if(!await confirmAction({title:"Clear this node's log?",
      body:'<p class="muted small" data-i18n="console.what_is_kept_is_dropped_recording">What is kept is dropped; recording goes on.</p>',
      confirmLabel:"Clear", danger:true})) return;
  NLOG.act("clear", event.target);
});
$("nlog-follow").addEventListener("click", (event) => {
  NLOG.following = !NLOG.following;
  event.target.textContent = NLOG.following ? "Pause" : "Follow";
  event.target.setAttribute("aria-pressed", String(NLOG.following));
  NLOG.paintLive();
  if(NLOG.following) NLOG.schedule(0); else NLOG.schedule();
});
$("nlog-older").addEventListener("click", (event) => NLOG.older(event.target));
$("nlog-save").addEventListener("click", () => NLOG.save());
$("nlog-wipe").addEventListener("click", () => {
  $("nlog-view").textContent = "";
  NLOG.paintEmpty();
});
let NLOG_TYPING = null;
["nlog-level", "nlog-source", "nlog-contains"].forEach((id) =>
  $(id).addEventListener("input", () => {
    clearTimeout(NLOG_TYPING);
    NLOG_TYPING = setTimeout(() => { if(NLOG.on) NLOG.reload(); }, 300);
  }));
// A hidden tab asks nothing; coming back catches up at once.
document.addEventListener("visibilitychange", () => {
  if(NLOG.on && !document.hidden) NLOG.schedule(0);
});

// ---- manual connection, relay, trust ---------------------------------------
$("cx-request").addEventListener("click", (event) => withBusy(event.target, async () => {
  try{
    const {data} = await apiJson("/api/connect/request", "POST");
    $("cx-request-out").value = data.block;
    await copyText(data.block);
    setMessage("connect-status", t("console.send_this_block_to_the_other_side"));
  }catch(_){ setMessage("connect-status", t("console.could_not_create_a_request"), true); }
}));
$("cx-accept").addEventListener("click", (event) => withBusy(event.target, async () => {
  const block = $("cx-accept-in").value.trim();
  if(!block){ setMessage("connect-status", t("console.paste_a_request_first"), true); return; }
  try{
    const {ok, data} = await apiJson("/api/connect/accept", "POST", {block});
    if(!ok){ setMessage("connect-status", data.error || "Accept failed", true); return; }
    $("cx-accept-out").value = data.block;
    await copyText(data.block);
    setMessage("connect-status", t("console.send_this_invite_block_back"));
  }catch(_){ setMessage("connect-status", t("console.accept_failed"), true); }
}));
$("cx-complete").addEventListener("click", (event) => withBusy(event.target, async () => {
  const block = $("cx-reply-in").value.trim();
  if(!block){ setMessage("connect-status", t("console.paste_the_reply_first"), true); return; }
  try{
    const {ok, data} = await apiJson("/api/connect/complete", "POST", {block});
    if(ok) followJoin("connect-status");
    else setMessage("connect-status", data.error || "Connect failed", true);
  }catch(_){ setMessage("connect-status", t("console.connect_failed"), true); }
}));
$("gen-invite").addEventListener("click", (event) => withBusy(event.target, async () => {
  try{
    const data = await CHANNEL.call("join.invite");
    $("invite-out").textContent = data.code;
    await copyText(data.code);
  }catch(_){ setMessage("invite-status", t("console.invite_generation_failed"), true); }
}));
$("show-cert").addEventListener("click", (event) => withBusy(event.target, async () => {
  try{ $("cert-out").value = (await CHANNEL.call("node.rootcert")).cert_hex; }
  catch(_){ setMessage("invite-status", t("console.certificate_unavailable"), true); }
}));
$("trust-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const cert_hex = $("trust-in").value.trim();
  if(!cert_hex){ setMessage("invite-status", t("console.paste_a_certificate"), true); return; }
  const {ok} = await CHANNEL.ask("trust.add", {cert:cert_hex});
  setMessage("invite-status", ok ? "Certificate trusted." : "Invalid certificate", !ok);
  if(ok) $("trust-in").value = "";
}));
$("revoke-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const node = $("revoke-node").value.trim().toLowerCase();
  if(!node){ setMessage("manage-status", t("console.a_node_id_is_required"), true); return; }
  if(!await confirmAction({title:"Take back this membership?",
      body:'<p>Every node that hears this stops accepting that node’s chain, and the links it '
        + 'holds here end now. Only an invitation can let it back in.</p>'
        + '<p class="mono small">' + esc(node) + "</p>",
      confirmLabel:"Revoke", danger:true})) return;
  const {ok} = await CHANNEL.ask("trust.revoke",
    {node, reason:Number($("revoke-reason").value)});
  setMessage("manage-status",
    ok ? "Membership revoked and announced."
       : "Nothing to revoke — this node did not issue that membership.", !ok);
  if(ok) $("revoke-node").value = "";
}));
// Anchors are rendered from the state snapshot, so the list follows a root
// adopted by a join without the page having to be told twice.
function paintRoots(state){
  const roots = (state.trust || {}).root_ids || [];
  const host = $("roots-list");
  if(!host) return;
  if(!roots.length){
    host.innerHTML = '<p class="muted small" data-i18n="console.none_yet_this_node_trusts_only">None yet — this node trusts only itself.</p>';
    return;
  }
  host.innerHTML = roots.map((id) =>
    '<div class="toolbar"><code class="mono grow">' + esc(shortId(id)) +
    '</code><button class="danger" data-untrust="' + esc(id) + '">Stop trusting</button></div>'
  ).join("");
}
document.addEventListener("click", (event) => {
  const target = event.target.closest("[data-untrust]");
  if(!target) return;
  withBusy(target, async () => {
    const node = target.dataset.untrust;
    if(!await confirmAction({title:"Stop trusting this anchor?",
        body:'<p>Every membership that chains up to it stops authenticating here, including nodes '
          + 'you reach through it today. This node only; nothing is announced.</p>'
          + '<p class="mono small">' + esc(node) + "</p>",
        confirmLabel:"Stop trusting", danger:true})) return;
    const {ok} = await CHANNEL.ask("trust.untrust", {node});
    setMessage("manage-status", ok ? "Anchor dropped." : "Not an anchor of this node.", !ok);
  });
});
$("join-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const uri = $("join-uri").value.trim(), code = $("join-code").value.trim();
  if(!uri || !code){ setMessage("invite-status", t("console.an_address_and_an_invite_code_are"), true); return; }
  const answer = await CHANNEL.ask("join.network", {uri, code});
  const {ok, data} = answer;
  if(!ok){ setMessage("invite-status", joinFailure(answer), true); return; }
  setMessage("invite-status", data.node
    ? t("console.joined_node", {node: shortId(data.node)}) : t("console.joined_the_network"));
  tick(false);
}));

// ---- raw content transfer --------------------------------------------------
$("publish-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const name = $("app-name").value.trim();
  const version = $("app-version").value.trim() || "1.0.0";
  const input = $("app-files");
  if(!name || !input.files.length){
    setMessage("app-status", t("console.a_name_and_files_are_required"), true); return;
  }
  setMessage("app-status", t("console.reading_files"));
  try{
    const files = await selectedFiles(input);
    const done = await CHANNEL.upload("app", {name, version}, files,
      (sent, all) => setMessage("app-status",
        all ? "Sending… " + Math.round(sent * 100 / all) + "%" : "Publishing…"));
    $("app-id-out").textContent = done.app_id || "";
    setMessage("app-status", t("console.content_published"));
  }catch(error){
    if(isStale(error)) return;
    setMessage("app-status",
               isRefused(error) ? error.message : "Publish failed", true);
  }
}));
$("fetch-btn").addEventListener("click", (event) => withBusy(event.target, async () => {
  const app_id = $("fetch-id").value.trim();
  if(!app_id){ setMessage("app-status", t("console.enter_a_content_id"), true); return; }
  setMessage("app-status", t("console.fetching_content"));
  try{
    const {ok, status, data} = await apiJson("/api/app/fetch", "POST", {app_id});
    if(!ok){
      setMessage("app-status", status === 404 ? "Content not found" : (data.error || "Fetch failed"), true);
      return;
    }
    $("app-files-out").innerHTML = Object.entries(data.files || {}).map(([path, b64]) =>
      '<a class="chip" download="' + esc(path) + '" href="data:application/octet-stream;base64,' +
      b64 + '">' + esc(path) + "</a>").join("");
    setMessage("app-status", t("console.fetched", {name: data.name, version: data.version}));
  }catch(_){ setMessage("app-status", t("console.fetch_failed"), true); }
}));

// ---- managing another node -------------------------------------------------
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
  const options = [["", "This node"]].concat(TARGETS.map((target) =>
    [target.id, (target.label || shortId(target.id)) +
     (target.connected || target.passwordless ? "" : " — password needed")]));
  const keep = select.value;
  select.innerHTML = options.map((pair) =>
    '<option value="' + esc(pair[0]) + '">' + esc(pair[1]) + "</option>").join("");
  select.value = TARGETS.some((target) => target.id === keep) ? keep : CONTEXT.node;
}

// Everything on this page describes one node. A switch invalidates all of it at
// once — the caches, the panels, and anything still in flight — because the
// alternative is a number nobody re-derived still standing under the new
// machine's name. Registered rather than called inline, so a view added later
// is reset by the same list as the rest.
CONTEXT.subscribe(() => {
  STATE = null; PREVIOUS = null; RATES.length = 0; TICKING = false;
  BROKEN_SAID = "";              // a verdict about the machine we just left
  // And the rail, which is the one thing on the chrome that outlived a switch:
  // it is only ever repainted by a tick that *succeeded*, so a node that had
  // stopped answering left its verdict standing over the machine you came back
  // to until the next good read — and with the interval off, for ever.
  railState("", "Reading the node…");
  RATE_NOW = {inbound:0, outbound:0};
  MAP_NAMES = {}; MAP_PICK = null; UPDATE_OFFER = null; UPDATE_BRANCH = "";
  // …and what was said about that offer. The offer was dropped and its words
  // were not: the last machine's "0.4.57 is available" stood under this one's
  // name with an Install button beside it that, its offer gone, did nothing.
  setMessage("update-status", ""); setMessage("update-standing", "");
  $("update-notes").hidden = true; $("update-apply").hidden = true;
  TRANSPORT_FORM = []; TRANSPORT_LIVE = {}; CONFIG_FIELDS = [];
  stopTracePolling();
  // The log on screen is that machine's: start again from the new one's end.
  NLOG.forget();
  // A camera is not something to leave running behind a hidden panel.
  stopScan();
  ["active", "known", "installed"].forEach((kind) => {
    PAGES[kind].offset = 0; PAGES[kind].query = "";
    LINKS_OPEN[kind] && LINKS_OPEN[kind].clear();
    $(kind + "-list").innerHTML = "";
  });
  setHTML("app-results", ""); setHTML("pkg-results", "");
  $("app-search").value = ""; $("pkg-search").value = "";
  // A node card describes a peer of the machine we just left.
  if($("node-dialog").open) $("node-dialog").close();
  $("ctx-node").value = CONTEXT.node;
  // The stream, the repaint and what the shared views hold are not this page's
  // to remember any more: `CONTEXT.set` restarts the one and runs the other
  // once everybody has dropped what they held, and each shared view drops its
  // own (`ui.js`, `channel.js`, `nodeview.js`). What is left here is this
  // page's: the section on screen, and who we could switch to next.
  onRoute(ROUTER.section, ROUTER.sub);
  loadTargets();
});

function askForContext(node){
  const target = TARGETS.find((entry) => entry.id === node);
  if(!target){ $("ctx-node").value = CONTEXT.node; return; }
  if(target.connected){ CONTEXT.set(node, target.label, target.caps); return; }
  const name = target.label || shortId(node);
  const free = !!target.passwordless;
  $("modal-title").textContent = t("console.manage", {name});
  $("modal-body").innerHTML =
    '<p class="muted small">' + (free
      ? "That node granted this one <b>manage</b> and <b>passwordless</b>: the grant " +
        "is the key, and its console asks for nothing more. Take the right back on " +
        "that node and the session ends with it."
      : "That node granted this one the <b>manage</b> capability. " +
        "It still wants its own console password — the grant opens the channel, the " +
        "password opens the session. It is used once, over the encrypted mesh link, and " +
        "never stored here.") + "</p>" +
    '<p class="mono tiny muted">' + esc(node) + "</p>" +
    (free ? "" :
      '<label class="field"><span>Console password of ' + esc(name) + "</span>" +
      '<input id="ctx-pass" type="password" autocomplete="off"></label>') +
    '<div class="btn-row"><button id="ctx-go" class="primary" data-i18n="console.connect">Connect</button>' +
    '<button id="ctx-no" data-i18n="common.cancel">Cancel</button></div><p id="ctx-msg" class="msg"></p>';
  const finish = () => { $("modal").close(); $("ctx-node").value = CONTEXT.node; };
  $("ctx-go").addEventListener("click", (event) => withBusy(event.target, async () => {
    const password = free ? null : $("ctx-pass").value;
    if(!free && !password){ setMessage("ctx-msg", t("console.a_password_is_needed"), true); return; }
    setMessage("ctx-msg", t("console.connecting_over_the_mesh"));
    const {ok, data} = await apiJson("/api/remote/connect", "POST", {node, password});
    if(!free) $("ctx-pass").value = "";
    if(!ok || !data.ok){
      setMessage("ctx-msg", data.error ||
        (free ? "That node refused the grant." : "That node refused the password."), true);
      return;
    }
    $("modal").close();
    CONTEXT.set(node, target.label, target.caps);
    toast(t("console.managing", {name}), "warn");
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
[["Overview", "overview", ""],
 ["Peers", "network", "peers"],
 ["Reachability", "network", "reach"],
 ["Add a node", "network", "join"],
 ["Installed apps", "apps", "installed"],
 ["App store", "apps", "store"],
 ["Updates", "settings", "updates"],
 ["Console password", "settings", "security"],
 ["Configuration", "settings", "config"],
 ["Protocol trace", "settings", "diagnostics"],
 ["Logs", "settings", "logs"],
 ["Advanced transfer", "settings", "advanced"],
].forEach(([label, section, sub]) =>
  PALETTE.add(label, "Go to", () => ROUTER.go(section, sub)));
PALETTE.add("Ping active nodes", "Action", () => $("ping-btn").click());
PALETTE.add("Create a join ticket", "Action", () => {
  ROUTER.go("network", "join"); $("tk-make").click();
});
PALETTE.add("Check for updates", "Action", () => {
  ROUTER.go("settings", "updates"); $("update-check").click();
});
PALETTE.add("Switch theme", "Action", () => THEME.toggle());
PALETTE.add("Back to this node", "Action", () => CONTEXT.leave());
PALETTE.add("Open the mesh map", "Action", () => $("map-open").click());
PALETTE.add("Transport settings", "Go to", () => ROUTER.go("network", "reach"));
// Per-browser preferences. They are read where they are used (THEME, OPEN), so
// there is nothing to apply here beyond storing the choice.
function paintPrefs(){
  $("pref-theme").value = THEME.stored() || "system";
  $("pref-open").value = OPEN.read();
}
$("pref-theme").addEventListener("change", (event) => {
  THEME.choose(event.target.value);
  toast(t("console.theme_updated"));
});
$("pref-open").addEventListener("change", (event) => {
  OPEN.set(event.target.value);
  toast(t(event.target.value === "tab" ? "console.links_open_in_a_new_tab"
    : event.target.value === "window" ? "console.links_open_in_a_separate_window"
    : "console.links_open_to_suit_the_screen"));
});
// ---- restarting the node ---------------------------------------------------
// A node comes back either because a supervisor starts it again or because it
// re-execs itself. The node answers whether either is available, and when
// neither is, the item says why rather than disappearing — an operator looking
// for "restart" deserves to find out it is not available and what would make it
// so.
function paintRestart(state){
  const able = !!state.can_restart;
  const item = $("more-restart");
  item.disabled = !able;
  item.textContent = CONTEXT.node
    ? "Restart " + (CONTEXT.label || shortId(CONTEXT.node)) : "Restart this node";
  const why = $("more-restart-why");
  why.hidden = able;
  why.textContent = able ? ""
    : ("Nothing would start this node again" +
       (state.restart_blocked ? " — " + state.restart_blocked : "") + ".");
}

async function restartNode(){
  const who = CONTEXT.node ? (CONTEXT.label || shortId(CONTEXT.node)) : "this node";
  const agreed = await confirmAction({
    title:"Restart " + who + "?",
    danger:true,
    confirmLabel:"Restart",
    body:'<p class="muted small">Every link drops and the node comes back a few ' +
      "seconds later, reconnecting on its own. Sessions and known nodes are kept; " +
      "anything queued for a peer that is not reachable is kept too.</p>" +
      (CONTEXT.node ? '<p class="muted small">This console goes back to the local ' +
        "node while that one is away.</p>" : ""),
  });
  if(!agreed) return;
  const {ok, error, data} = await CHANNEL.ask("node.restart", {confirm:true});
  if(!ok || !data.restarting){
    toast(t("console.not_restarting"), "danger", error || "The node refused.");
    return;
  }
  toast(t("console.restarting", {who}), "warn", "It should be back in a few seconds.");
  // The node we were driving is the one going away, so stop driving it.
  if(CONTEXT.node) CONTEXT.leave();
}

$("more-restart").addEventListener("click", restartNode);
PALETTE.add("Restart this node", "Action", restartNode);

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
