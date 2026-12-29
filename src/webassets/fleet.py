"""
Fleet sub-page (/fleet).

Remote management: the nodes this one manages, the nodes that manage *it*,
deployment over SSH, an interactive shell, and the log of what happened. Served
by the console, behind the same session, under the same strict CSP.

The machines come first: *which ones can I act on*, each with one obvious
action, and *who can act on this one*. Everything done less often — Docker, a
terminal, installing on a new machine, the logs, the activity — sits behind
**Tools**. A grant is shown as one of three levels; the rights it is made of are
one fold away, and the wire and the ledger only ever know the rights.
"""

from . import ui

FLEET_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#f6f8fa" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0a0e13" media="(prefers-color-scheme: dark)">
<title data-i18n="fleet.nmesh_fleet">NMesh Fleet</title>
<script src="/theme.js"></script>
<script src="/i18n.js"></script>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/fleet.css">
</head>
<body data-app-name="NMesh Fleet"
      data-ctx-needs="full"
      data-ctx-local="These are the machines of this node: reaching the other one's needs full control of it."
      data-ctx-local-key="fleet.reaching_the_other_needs_full">

<div id="login" class="gate hidden">
  <form id="login-form">
    <div class="mark" aria-hidden="true" data-i18n="console.nm">NM</div>
    <div><p class="eyebrow" translate="no">Fleet</p><h1 data-i18n="fleet.sign_in">Sign in</h1></div>
    <p class="muted small" data-i18n="fleet.fleet_uses_the_console_password_of">Fleet uses the console password of this node.</p>
    <label class="field"><span data-i18n="console.console_password">Console password</span>
      <input id="password" type="password" autocomplete="current-password" autofocus></label>
    <button type="submit" class="primary wide" data-i18n="fleet.sign_in">Sign in</button>
    <p id="err" class="msg error" role="alert"></p>
  </form>
</div>

<a class="skip" href="#main" data-i18n="console.skip_to_content">Skip to content</a>
<div id="shell" class="shell hidden">
  <aside class="rail">
    <a class="brand" href="/fleet"><span class="mark" aria-hidden="true" data-i18n="console.nm">NM</span>
      <span><b>NMesh</b><span translate="no">Fleet</span></span></a>
    <nav id="nav" class="nav" role="tablist" aria-label="Fleet sections" data-i18n-attr="aria-label:fleet.fleet_sections">
      <button role="tab" data-tab="nodes" data-label="Machines" aria-selected="true" data-i18n-attr="data-label:fleet.machines"><span class="lbl" data-i18n="fleet.machines">Machines</span><span id="nav-managed" class="tail"></span></button>
      <button role="tab" data-tab="access" data-label="Access" aria-selected="false" data-i18n-attr="data-label:fleet.access"><span class="lbl" data-i18n="fleet.who_controls_this_node">Who can act on this machine</span><span id="nav-pending" class="tail"></span></button>
      <button role="tab" data-tab="deploy" data-label="Install" aria-selected="false" data-i18n-attr="data-label:fleet.install"><span class="lbl" data-i18n="fleet.discover_deploy">Install on a new machine</span></button>
      <details id="nav-tools" class="tools"><summary data-i18n="fleet.tools">Tools</summary>
        <div>
          <button role="tab" data-tab="docker" data-label="Docker" aria-selected="false"><span class="lbl" translate="no">Docker</span><span id="nav-docker" class="tail"></span></button>
          <button role="tab" data-tab="shell" data-label="Terminal" aria-selected="false" data-i18n-attr="data-label:term.terminal"><span class="lbl" data-i18n="term.terminal">Terminal</span></button>
          <button role="tab" data-tab="logs" data-label="Logs" aria-selected="false" data-i18n-attr="data-label:fleet.logs"><span class="lbl" data-i18n="fleet.logs">Logs</span><span id="nav-logs" class="tail"></span></button>
          <button role="tab" data-tab="activity" data-label="Activity" aria-selected="false" data-i18n-attr="data-label:fleet.activity"><span class="lbl" data-i18n="fleet.activity">Activity</span></button>
        </div>
      </details>
    </nav>
    <div class="rail-foot">
      <div class="rail-state"><span id="rail-dot" class="dot ok"></span><span id="rail-text" translate="no">Fleet</span></div>
      <a class="btn ghost wide" href="/" data-i18n="fleet.back_to_console">Back to console</a>
    </div>
  </aside>

  <main id="main">
    <header class="topbar">
      <div class="who"><span class="badge" data-i18n="console.this_node">This node</span>
        <button id="me" class="ghost sm mono" title="This node's id" data-i18n-attr="title:fleet.this_node_s_id"></button></div>
      <span class="grow"></span>
      <div class="menu-wrap">
        <button id="notif-open" class="icon" data-menu="notif" aria-haspopup="true"
                aria-expanded="false" aria-label="Notifications" data-i18n-attr="aria-label:fleet.notifications">
          <svg class="ic" width="17" height="17" viewBox="0 0 20 20" fill="none"
               stroke="currentColor" stroke-width="1.6" aria-hidden="true">
            <path d="M5 8a5 5 0 0 1 10 0c0 4 1.4 5.2 1.4 5.2H3.6S5 12 5 8Z"
                  stroke-linejoin="round"/><path d="M8.2 16a2 2 0 0 0 3.6 0"/></svg>
          <span id="notif-count" class="count" hidden></span></button>
        <div id="notif" class="menu" role="region" hidden aria-label="Notifications" data-i18n-attr="aria-label:fleet.notifications">
          <div class="menu-head"><span class="grow" data-i18n="fleet.notifications">Notifications</span>
            <button id="notif-clear" class="ghost sm" data-menu-close data-i18n="fleet.mark_all_read">Mark all read</button></div>
          <div id="notif-list"></div>
        </div>
      </div>
      <div id="refresh" class="refresh">
        <label class="sr-only" for="refresh-secs" data-i18n="fleet.auto_refresh_in_seconds_0_turns_it">Auto-refresh, in seconds (0 turns it off)</label>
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
      <button id="palette-open" class="ghost sm"><span data-i18n="common.search">Search</span> <span class="kbd" translate="no">⌘K</span></button>
      <button id="theme-toggle" class="icon" aria-label="Switch theme" data-i18n-attr="aria-label:console.switch_theme"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 14.8A8.6 8.6 0 0 1 9.2 3.5a8.6 8.6 0 1 0 11.3 11.3Z"/></svg></button>
      <div class="menu-wrap more-wrap">
        <button class="icon" data-menu="more" aria-haspopup="true" aria-expanded="false"
                aria-label="More" data-i18n-attr="aria-label:console.more">⋯</button>
        <div id="more" class="menu" role="region" hidden aria-label="More" data-i18n-attr="aria-label:console.more">
          <div class="menu-head"><span class="grow" translate="no">Fleet</span></div>
          <button class="item" id="more-search" data-menu-close data-i18n="console.search_commands">Search &amp; commands</button>
          <div class="sep"></div>
          <a href="/" data-i18n="fleet.back_to_console">Back to console</a>
        </div>
      </div>
    </header>
""" + ui.CTX_BAR + """
    <!-- ── The machines we act on ───────────────────────────────────────── -->
    <section id="panel-nodes" class="content panel" role="tabpanel" data-panel="nodes">
      <div class="page-head">
        <div class="grow"><h1 data-i18n="fleet.nodes_you_control">Your machines</h1>
          <p class="lede" data-i18n="fleet.each_of_these_accepted_a_request">Each of these accepted this machine, and decided what you can do there.</p></div>
        <div class="actions">
          <button id="add-open" class="primary" data-i18n="fleet.request_access_to_a_node">Ask a machine for access</button></div>
      </div>
      <div id="passwords" class="stack"></div>
      <div id="nodes" class="cards"></div>
      <!-- Groups: this console's own names for sets of machines. They say
           nothing to any machine in them — they are a way of pointing at several
           at once from here. -->
      <details class="card"><summary data-i18n="fleet.groups">Groups</summary>
        <div class="card-body stack">
          <p class="muted small" data-i18n="fleet.a_group_is_yours_alone">A group is a name you give to several machines, to update them together. The machines are not told, and it gives nobody any right.</p>
          <div id="groups" class="stack"></div>
          <div class="btn-row"><button id="group-new" class="ghost" data-i18n="fleet.new_group">New group</button></div>
        </div>
      </details>
    </section>

    <!-- ── Who can act on this one ──────────────────────────────────────── -->
    <section id="panel-access" class="content panel" role="tabpanel" data-panel="access" hidden>
      <div class="page-head">
        <div class="grow"><h1 data-i18n="fleet.who_controls_this_node">Who can act on this machine</h1>
          <p class="lede" data-i18n="fleet.every_node_listed_here_can_act_on">Nobody gets in without a yes given here, and you can take it back at any time.</p></div>
      </div>
      <div id="inbox" class="stack"></div>
      <div id="operators" class="cards"></div>
    </section>

    <!-- ── Docker ───────────────────────────────────────────────────────── -->
    <section id="panel-docker" class="content panel" role="tabpanel" data-panel="docker" hidden>
      <div class="page-head">
        <div class="grow"><h1 translate="no">Docker</h1>
          <p class="lede" data-i18n="fleet.the_stacks_and_containers_of_one">What runs in Docker on one machine at a time.</p></div>
        <div class="actions">
          <label class="field"><span class="sr-only" data-i18n="fleet.machine">Machine</span><select id="dk-node"></select></label>
          <button id="dk-refresh" class="ghost" data-i18n="common.refresh">Refresh</button>
        </div>
      </div>
      <div id="dk-summary"></div>

      <nav id="dk-tabs" class="subnav" role="tablist" aria-label="Docker views" data-i18n-attr="aria-label:fleet.docker_views">
        <button role="tab" data-subtab="stacks" aria-selected="true"><span data-i18n="fleet.stacks">Stacks</span> <span id="dk-n-stacks" class="tail"></span></button>
        <button role="tab" data-subtab="containers" aria-selected="false"><span data-i18n="fleet.containers">Containers</span> <span id="dk-n-containers" class="tail"></span></button>
        <button role="tab" data-subtab="images" aria-selected="false" data-i18n="fleet.images">Images</button>
        <button role="tab" data-subtab="storage" aria-selected="false" data-i18n="fleet.volumes_networks">Volumes &amp; networks</button>
        <button role="tab" data-subtab="portainer" aria-selected="false"><span translate="no">Portainer</span> <span id="dk-n-portainer" class="tail"></span></button>
      </nav>

      <div data-sub="stacks" class="stack">
        <div class="toolbar">
          <label class="search"><span class="sr-only" data-i18n="fleet.filter_stacks">Filter stacks</span>
            <input id="dk-stack-filter" type="search" placeholder="Filter stacks" autocomplete="off" data-i18n-attr="placeholder:fleet.filter_stacks"></label>
          <span id="dk-checked" class="muted small grow"></span>
          <button id="dk-check" class="ghost" data-i18n="console.check_for_updates">Check for updates</button>
          <button id="dk-update-all" class="primary" hidden data-i18n="fleet.update_all">Update all</button>
          <button id="dk-stack-new" class="ghost" data-i18n="fleet.deploy_a_stack">Deploy a stack</button>
        </div>
        <div id="dk-stacks" class="stack"></div>
      </div>

      <div data-sub="containers" class="stack" hidden>
        <div class="toolbar">
          <label class="search"><span class="sr-only" data-i18n="fleet.filter_containers">Filter containers</span>
            <input id="dk-ct-filter" type="search" placeholder="Filter containers" autocomplete="off" data-i18n-attr="placeholder:fleet.filter_containers"></label>
          <div class="segmented" role="group" aria-label="Which containers" data-i18n-attr="aria-label:fleet.which_containers">
            <button data-dk-scope="all" aria-selected="true" data-i18n="console.all">All</button>
            <button data-dk-scope="loose" aria-selected="false" data-i18n="fleet.outside_a_stack">Outside a stack</button>
          </div>
          <span class="grow"></span>
          <button id="dk-container-new" class="ghost" data-i18n="fleet.run_a_container">Run a container</button>
        </div>
        <article class="card"><div class="card-body tight"><div id="dk-containers"></div></div></article>
      </div>

      <div data-sub="images" class="stack" hidden>
        <form id="dk-pull-form" class="toolbar">
          <label class="field grow"><span class="sr-only" data-i18n="fleet.image">Image</span>
            <input id="dk-pull" class="mono" placeholder="ghcr.io/owner/image:tag"
                   autocomplete="off" spellcheck="false"></label>
          <button type="submit" class="primary" data-i18n="fleet.pull">Download</button>
        </form>
        <article class="card"><div class="card-body tight"><div id="dk-images"></div></div></article>
      </div>

      <div data-sub="storage" class="stack" hidden>
        <article class="card"><div class="card-head"><div class="grow"><h2 data-i18n="fleet.volumes">Volumes</h2></div></div>
          <div class="card-body tight"><div id="dk-volumes"></div></div></article>
        <article class="card"><div class="card-head"><div class="grow"><h2 data-i18n="fleet.networks">Networks</h2></div></div>
          <div class="card-body tight"><div id="dk-networks"></div></div></article>
      </div>

      <div data-sub="portainer" class="stack" hidden>
        <div id="dk-portainer" class="stack"></div>
      </div>
    </section>

    <!-- ── Install on a new machine ──────────────────────────────────────── -->
    <section id="panel-deploy" class="content panel" role="tabpanel" data-panel="deploy" hidden>
      <div class="page-head">
        <div class="grow"><h1 data-i18n="fleet.discover_deploy">Install on a new machine</h1>
          <p class="lede" data-i18n="fleet.find_then_install">Find machines you can reach over SSH, pick the ones you want, and NMesh is installed on them. They then appear among your machines.</p></div>
      </div>

      <article class="card">
        <div class="card-head"><div class="grow"><h2 data-i18n="fleet.1_scan">1 · Find the machines</h2></div></div>
        <div class="card-body">
          <div class="toolbar">
            <label class="field"><span data-i18n="fleet.scan_from">Search from</span><select id="scan-from"></select></label>
            <label class="field grow"><span data-i18n="fleet.targets">Where</span>
              <input id="scan-nets" class="mono" placeholder="192.168.1.0/24, nas.lan:2222" spellcheck="false" autocomplete="off">
              <span class="hint" data-i18n="fleet.a_subnet_a_machine_or_nothing_to">Leave empty to search every network that machine is on.</span></label>
            <button id="scan-btn" class="primary" data-i18n="fleet.scan">Search</button>
          </div>
          <div id="scan-nets-found" class="chips"></div>
          <p id="scan-note" class="msg"></p>
          <div id="hosts" class="stack"></div>
        </div>
      </article>

      <article id="deploy" class="card hidden">
        <div class="card-head"><div class="grow"><h2 data-i18n="fleet.2_install">2 · Install</h2></div>
          <span id="deploy-count" class="badge accent"></span></div>
        <div class="card-body">
          <div class="form-grid">
            <label class="field"><span data-i18n="fleet.ssh_user">SSH user</span>
              <input id="ssh-user" autocomplete="off" placeholder="root" spellcheck="false"></label>
            <label class="field"><span data-i18n="fleet.password">Password</span>
              <input id="ssh-pass" type="password" autocomplete="new-password"></label>
          </div>
          <div class="toolbar">
            <label class="field grow"><span data-i18n="fleet.ssh_key">SSH key</span><select id="ssh-key"></select></label>
            <input id="key-file" type="file" hidden>
            <button type="button" id="key-add" data-i18n="fleet.upload_a_key">Load a key…</button>
            <button type="button" id="key-del" class="danger" data-i18n="common.remove">Remove</button>
          </div>
          <p id="key-note" class="msg"></p>
          <label class="field"><span data-i18n="fleet.key_passphrase">Key passphrase</span>
            <input id="ssh-kpass" type="password" autocomplete="new-password" placeholder="optional" data-i18n-attr="placeholder:fleet.optional"></label>
          <p class="muted small" data-i18n="fleet.give_a_password_a_key_or_both_both">Give a password, a key, or both. They are used for this installation only, and never written on the new machine.</p>

          <div class="field"><span data-i18n="fleet.capabilities_the_new_machines_grant">What you will be able to do on the new machines</span>
            <div id="deploy-caps" class="rights"></div>
            <p id="deploy-caps-msg" class="msg"></p></div>

          <details class="card" id="deploy-options"><summary data-i18n="fleet.install_options">Install options</summary>
            <div class="card-body stack">
              <label class="check"><input id="deploy-auto" type="checkbox" checked>
                <span data-i18n="fleet.keep_them_updated_from_the">Update by themselves, from the publishers this machine accepts</span></label>
              <p class="muted small" data-i18n="fleet.the_new_machines_pin_the_same">Choose now: nobody will be in front of a new machine to add a publisher later.</p>
              <label class="check"><input id="dep-fleet" type="checkbox" checked>
                <span data-i18n="fleet.start_the_fleet_app_on_it_so_it_can">Start Fleet on it, so that it can be managed from here</span></label>
              <label class="check"><input id="dep-update" type="checkbox" checked>
                <span data-i18n="fleet.let_it_run_its_own_system_updates">Let NMesh run the system updates of that machine</span></label>
              <label class="check"><input id="dep-docker" type="checkbox" checked>
                <span data-i18n="fleet.let_it_drive_docker">Let NMesh drive Docker there, if the machine has it</span></label>
              <div class="notice danger" data-i18n="fleet.docker_is_root_there">Docker access is the same as full control of that machine. Untick it if you do not need it.</div>

              <fieldset class="field bare">
                <legend class="field"><span data-i18n="fleet.where_nmesh_goes_on_each_machine">How it is installed</span></legend>
                <div class="form-grid">
                  <label class="check card-like"><input type="radio" name="dep-mode" value="system" checked>
                    <span data-i18n="fleet.system_install">For the whole system (recommended). NMesh gets an account of its own and starts with the machine. Needs an administrator account.</span></label>
                  <label class="check card-like"><input type="radio" name="dep-mode" value="user">
                    <span data-i18n="fleet.user_install">For the SSH user only. No administrator needed, but every program of that user can read the identity key of NMesh.</span></label>
                </div>
              </fieldset>
              <label class="check"><input id="ssh-sudo" type="checkbox" checked>
                <span data-i18n="fleet.this_user_can_use_sudo">The SSH user is an administrator (sudo)</span></label>
              <div class="form-grid">
                <label class="field"><span data-i18n="fleet.otherwise_an_account_that_can">Otherwise, an account that is</span>
                  <input id="sudo-user" autocomplete="off" spellcheck="false" disabled></label>
                <label class="field"><span data-i18n="fleet.its_password">Its password</span>
                  <input id="sudo-pass" type="password" autocomplete="new-password" placeholder="optional" disabled data-i18n-attr="placeholder:fleet.optional"></label>
              </div>
              <div class="split">
                <label class="field"><span data-i18n="fleet.install_directory">Install directory</span>
                  <input id="dep-prefix" class="mono" placeholder="/opt/nmesh" autocomplete="off" spellcheck="false"></label>
                <label class="field"><span data-i18n="fleet.state_directory">State directory</span>
                  <input id="dep-data" class="mono" placeholder="/var/lib/nmesh" autocomplete="off" spellcheck="false"></label>
                <label class="field"><span data-i18n="fleet.service_name">Service name</span>
                  <input id="dep-service" class="mono" placeholder="nmesh" autocomplete="off" spellcheck="false"></label>
              </div>
            </div>
          </details>

          <div class="btn-row"><button id="deploy-btn" class="primary"></button></div>
          <p id="deploy-state" class="msg"></p>
        </div>
      </article>
    </section>

    <!-- ── Shell ────────────────────────────────────────────────────────── -->
    <section id="panel-shell" class="content panel" role="tabpanel" data-panel="shell" hidden>
      <div class="page-head">
        <div class="grow"><h1 data-i18n="term.terminal">Terminal</h1>
          <p class="lede" data-i18n="fleet.what_you_type_runs_there">What you type here runs on the machine you choose.</p></div>
      </div>
      <article class="card">
        <div class="card-head">
          <label class="field grow"><span class="sr-only" data-i18n="fleet.machine">Machine</span><select id="shell-node"></select></label>
          <span id="shell-state" class="badge" data-i18n="term.idle">idle</span>
          <button id="shell-open" class="primary" data-i18n="term.open">Open</button>
          <button id="shell-full" class="ghost" data-i18n="fleet.full_screen">Full screen</button>
          <button id="shell-kill" class="danger" data-i18n="common.close">Close</button>
        </div>
        <div class="card-body tight">
          <div id="term" class="term" tabindex="0" role="application"
               aria-label="Remote shell" data-i18n-attr="aria-label:term.remote_shell"></div>
          <form id="term-form" class="toolbar padded">
            <label class="field grow"><span class="sr-only" data-i18n="fleet.send_a_whole_line">Send a whole line</span>
              <input id="term-in" class="mono" placeholder="Or type a whole line here, then Enter"
                     autocomplete="off" spellcheck="false" data-i18n-attr="placeholder:fleet.or_type_a_whole_line_here_and_press"></label>
            <button type="submit" class="primary" data-i18n="common.send">Send</button>
          </form>
        </div>
      </article>
    </section>

    <!-- ── Logs ─────────────────────────────────────────────────────────── -->
    <section id="panel-logs" class="content panel" role="tabpanel" data-panel="logs" hidden>
      <div class="page-head">
        <div class="grow"><h1 data-i18n="fleet.logs">Logs</h1>
          <p class="lede" data-i18n="fleet.lines_collected_from_the_machines">What your machines wrote in their logs. The latest lines are kept here, in memory only.</p></div>
      </div>

      <article class="card">
        <div class="card-head"><div class="grow"><h2><span data-i18n="fleet.lines">Lines</span> <span id="logs-count" class="badge"></span></h2>
          <div class="sub" data-i18n="fleet.newest_first_by_the_time_this_node">Newest first, by the time they arrived here.</div></div></div>
        <div class="card-body">
          <div class="row wrap gap-4">
            <label class="field"><span data-i18n="fleet.machine">Machine</span>
              <select id="logs-node"><option value="" data-i18n="fleet.every_machine">Every machine</option></select></label>
            <label class="field"><span data-i18n="console.level">Level</span>
              <select id="logs-level">
                <option value="" data-i18n="console.everything">Everything</option>
                <option value="debug" data-i18n="fleet.debug_and_above">debug and above</option>
                <option value="info" data-i18n="console.info_and_above">info and above</option>
                <option value="warn" data-i18n="console.warnings_and_errors">warnings and errors</option>
                <option value="error" data-i18n="console.errors_only">errors only</option>
              </select></label>
            <label class="field"><span data-i18n="console.source">Source</span>
              <input id="logs-source" type="search" ></label>
            <label class="field"><span data-i18n="console.contains">Contains</span>
              <input id="logs-contains" type="search" ></label>
            <label class="field"><span data-i18n="fleet.since">Since</span>
              <input id="logs-since" type="datetime-local"></label>
            <label class="field"><span data-i18n="fleet.until">Until</span>
              <input id="logs-until" type="datetime-local"></label>
            <span class="grow"></span>
            <button id="logs-fetch" data-i18n="fleet.ask_this_machine_now">Ask this machine now</button>
          </div>
          <div id="logs-policy" class="small muted"></div>
          <div class="table-wrap"><table>
            <thead><tr><th data-i18n="fleet.when">When</th><th data-i18n="fleet.machine">Machine</th><th data-i18n="console.level">Level</th><th data-i18n="console.source">Source</th>
              <th data-i18n="fleet.line">Line</th></tr></thead>
            <tbody id="logs-rows"></tbody></table></div>
        </div>
      </article>

      <details class="card"><summary data-i18n="fleet.collection">What is collected</summary>
        <div class="card-body">
          <div class="row wrap gap-4">
            <label class="field"><span data-i18n="fleet.default_behaviour">For a machine with no setting of its own</span>
              <select id="logs-default-policy">
                <option value="always" data-i18n="fleet.always_follow">Collect all the time</option>
                <option value="active" data-i18n="fleet.only_while_a_page_is_open_on_it">Collect while its log is on screen</option>
                <option value="never" data-i18n="fleet.never_ask_when_needed">Collect nothing, ask when needed</option>
              </select></label>
            <label class="field"><span data-i18n="fleet.megabytes_kept_per_machine">Megabytes kept per machine</span>
              <input id="logs-default-size" type="number" min="0.1" step="0.5"></label>
            <span class="grow"></span>
            <button id="logs-forget" class="danger" data-i18n="fleet.forget_everything_collected">Erase what was collected</button>
          </div>
          <div id="logs-collection" class="small muted"></div>
        </div>
      </details>
    </section>

    <!-- ── Activity ─────────────────────────────────────────────────────── -->
    <section id="panel-activity" class="content panel" role="tabpanel" data-panel="activity" hidden>
      <div class="page-head">
        <div class="grow"><h1 data-i18n="fleet.activity">Activity</h1>
          <p class="lede" data-i18n="fleet.what_this_node_asked_what_it_was">What was asked, by you or of you, and how it ended.</p></div>
      </div>
      <article class="card"><div class="card-body tight"><div id="log" class="log"></div></div></article>
    </section>
  </main>
</div>

<dialog id="modal" aria-labelledby="modal-title">
  <div class="sheet">
    <header class="sheet-head"><h2 id="modal-title"></h2>
      <button id="modal-close" class="icon" aria-label="Close" data-i18n-attr="aria-label:common.close"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button></header>
    <div id="modal-body" class="sheet-body"></div>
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
<script src="/fleet.js"></script>
</body>
</html>
"""


FLEET_PAGE_CSS = """
.log{max-height:64vh;overflow:auto;font-size:var(--fs-sm)}
.log .line{display:grid;grid-template-columns:76px 62px minmax(0,1fr);gap:var(--s-3);
  padding:var(--s-2) var(--s-4);border-bottom:1px solid var(--border)}
.log .line:last-child{border-bottom:0}
.log time{color:var(--text-faint);font-variant-numeric:tabular-nums}
.log b{font-size:var(--fs-2xs);text-transform:uppercase;letter-spacing:.05em;align-self:center;
  color:var(--text-muted)}
.log .warn b{color:var(--warn)} .log .err b{color:var(--danger)}

.host{display:flex;align-items:center;gap:var(--s-3);padding:var(--s-2) var(--s-3);
  border:1px solid var(--border);border-radius:var(--r-md);background:var(--surface);
  cursor:pointer;font-size:var(--fs-sm)}
.host:has(input:checked){border-color:var(--accent);background:var(--accent-soft)}
.host .fp{font-size:var(--fs-2xs);color:var(--text-faint)}
/* A notification row: dot, two lines, time. Fixed shape whatever the text, so
   the dropdown scrolls instead of the entries reflowing. */
.menu .notif{align-items:flex-start;gap:var(--s-3)}
.menu .notif>.dot{margin-top:7px}
.menu .notif>.grow{display:flex;flex-direction:column;gap:1px;min-width:0}
.menu .notif b{font-weight:620}
.menu .notif .tiny{font-weight:400;line-height:1.4;overflow-wrap:anywhere}
.menu .notif>.tiny{margin-top:2px}

/* What sits behind a machine's one obvious action. */
.fold>summary{cursor:pointer;color:var(--text-muted);font-size:var(--fs-sm);font-weight:560;
  min-height:var(--tap);display:flex;align-items:center;gap:var(--s-2);list-style:none}
.fold>summary::-webkit-details-marker{display:none}
.fold>summary::before{content:"";width:6px;height:6px;flex:none;
  border-right:1.6px solid var(--text-faint);border-bottom:1.6px solid var(--text-faint);
  transform:rotate(-45deg)}
.fold[open]>summary::before{transform:rotate(45deg)}
.fold>.stack{padding-top:var(--s-2)}
.fold .btn-row{flex-wrap:wrap}
/* The rail folds what is done less often; the strip of a phone opens it upwards. */
.nav .tools>summary{cursor:pointer;list-style:none;display:flex;align-items:center;min-height:34px;
  padding:0 var(--s-3);color:var(--text-faint);font:560 var(--fs-sm)/1 var(--font)}
.nav .tools>summary::-webkit-details-marker{display:none}
.nav .tools>summary::before{content:"";width:6px;height:6px;margin-right:var(--s-2);
  border-right:1.6px solid;border-bottom:1.6px solid;transform:rotate(-45deg)}
.nav .tools[open]>summary::before{transform:rotate(45deg)}
.nav .tools>div{padding-left:var(--s-3)}
@media (max-width:900px){
  .nav .tools{flex:1 1 0;min-width:0;position:relative}
  .nav .tools>summary{min-height:var(--tabbar-h);justify-content:center;padding:0 2px;
    font-size:var(--fs-2xs);font-weight:640;color:var(--text-muted)}
  .nav .tools:has([aria-selected="true"])>summary{color:var(--accent)}
  .nav .tools>div{position:absolute;right:var(--s-2);bottom:calc(100% + var(--s-2));min-width:180px;
    padding:var(--s-2);background:var(--surface);border:1px solid var(--border);
    border-radius:var(--r-md);box-shadow:var(--shadow-2)}
  .nav .tools button{min-height:44px;font-size:var(--fs-sm)}
}
/* A choice of rights: three levels, then the rights themselves. */
.rights{display:flex;flex-direction:column;gap:var(--s-3)}
.levels{display:grid;gap:var(--s-2);grid-template-columns:repeat(auto-fit,minmax(min(180px,100%),1fr))}
.levels .check b{display:block}
.check .risk{display:inline-block;color:var(--danger);font-size:var(--fs-xs);font-weight:600}
.exposed{display:flex;flex-direction:column;gap:2px;font-size:var(--fs-xs);color:var(--text-muted)}
.exposed .open{color:var(--warn);font-weight:600}
#nodes,#operators{grid-template-columns:repeat(auto-fill,minmax(min(330px,100%),1fr))}
#logs-count:empty{display:none}
.node-card .who-can{margin:0;display:grid;gap:var(--s-2)}
.node-card .who-can>div{display:flex;align-items:center;flex-wrap:wrap;gap:var(--s-2)}
.node-card .who-can dt{color:var(--text-muted);font-size:var(--fs-sm);flex:1 1 150px}
.node-card .who-can dd{margin:0}
.node-card .stats{grid-template-columns:repeat(auto-fit,minmax(110px,1fr))}
.upd{display:flex;flex-direction:column;gap:4px}
.cap-pick{display:grid;gap:var(--s-2);grid-template-columns:repeat(auto-fit,minmax(200px,1fr))}

/* Docker. A stack is a card whose title carries who owns it and where it
   stands; the counts on the sub-tabs are plain numbers, hidden while empty. */
#panel-docker .card-head h2.row{gap:var(--s-2);font-size:var(--fs-md)}
#panel-docker .card-head h2 .badge{font-weight:500}
#dk-tabs .tail{color:var(--text-faint);font-size:var(--fs-xs);margin-left:var(--s-1)}
#dk-tabs .tail:empty{display:none}
#panel-docker td .badge{white-space:nowrap}
#panel-docker td.mono{overflow-wrap:anywhere;min-width:12ch}
#panel-docker .flush{margin:0}
#panel-docker progress.meter{flex:1 1 auto;max-width:240px}
#panel-docker .fp{overflow-wrap:anywhere}
#panel-docker .notice .btn-row,#panel-docker .notice button{flex:none}
"""


FLEET_PAGE_JS = r"""
// ── fleet page ──────────────────────────────────────────────────────────────
// One polled snapshot drives every panel. Actions post and let the next poll
// tell the truth, so two operators looking at the same node see the same thing.

let VER = 0, ST = {};
let PICKED = {}, HOSTS = [], KEYS = [];
let SCAN_AT = null;              // when the selected node last reported a scan
let SCAN_RID = null;             // …and the request that asked for the next one
let DEPLOY_RID = null;           // the remote deployment we are waiting on

SESSION.onLost = () => {
  REFRESH.stop();
  if(TERM_SESSION) TERM_SESSION.halt();
  $("shell").classList.add("hidden");
  $("login").classList.remove("hidden");
};
SESSION.load();

// A sentence of the catalogue, ready to go between two tags.
const say = (key, params) => esc(t(key, params));

// ---- rights ----------------------------------------------------------------
// A grant is a list of rights, and that is what travels and what is stored. What
// a person reads is a level: three lists with a name. A grant that is none of
// them is "customised", never rounded to the nearest one.
//
// The levels are the console's when it says them (`levels` in the snapshot),
// each with its list; these are the same three for a console that does not.
const LEVELS = [
  {name:"see", caps:["status", "logs", "links"],
   label:t("fleet.level_see"), does:t("fleet.level_see_does")},
  {name:"maintain", caps:["status", "logs", "links", "update", "invite", "scan", "manage"],
   label:t("fleet.level_maintain"), does:t("fleet.level_maintain_does")},
  {name:"full", caps:["full"],
   label:t("fleet.level_full"), does:t("fleet.level_full_does")},
];
function levels(){
  const said = ST.levels;
  return LEVELS.map((level) => {
    const row = Array.isArray(said) ? said.find((entry) => entry && entry.name === level.name)
                                    : asRecord(said)[level.name];
    const caps = asTexts(Array.isArray(row) ? row : asRecord(row).caps);
    return caps.length ? Object.assign({}, level, {caps}) : level;
  });
}
// What each right is, in the reader's words. A right this page has no words for
// is shown under its own name, with what the console says of it.
const RIGHTS = {
  status:[t("fleet.right_status"), t("fleet.right_status_does")],
  logs:[t("fleet.logs"), t("fleet.right_logs_does")],
  links:[t("fleet.right_links"), t("fleet.right_links_does")],
  invite:[t("fleet.right_invite"), t("fleet.right_invite_does")],
  update:[t("fleet.right_update"), t("fleet.right_update_does")],
  scan:[t("fleet.right_scan"), t("fleet.right_scan_does")],
  provision:[t("fleet.right_provision"), t("fleet.right_provision_does")],
  shell:[t("term.terminal"), t("fleet.right_shell_does")],
  docker:["Docker", t("fleet.right_docker_does")],
  manage:[t("fleet.right_manage"), t("fleet.right_manage_does")],
  govern:[t("fleet.right_govern"), t("fleet.right_govern_does")],
  passwordless:[t("fleet.right_passwordless"), t("fleet.right_passwordless_does")],
  apps:[t("fleet.right_apps"), t("fleet.right_apps_does")],
  full:[t("fleet.level_full"), t("fleet.level_full_does")],
};
// Rights that are the whole machine under a smaller name: a terminal, the docker
// socket, and a program installed as an administrator each lead to the rest.
const AS_GOOD_AS_FULL = ["shell", "docker", "provision"];
// A word a machine sent is looked up through here: only our own entries count, or
// one named `constructor` finds something nobody wrote.
const known = (table, word) => Object.prototype.hasOwnProperty.call(table, word);
const rightName = (cap) => known(RIGHTS, cap) ? RIGHTS[cap][0] : String(cap);
const rightNames = (caps) => asTexts(caps).map(rightName).join(", ");
function levelOf(caps){
  const held = asTexts(caps);
  if(held.includes("full")) return LEVELS[2];
  return levels().find((level) => level.caps.length === held.length &&
    level.caps.every((cap) => held.includes(cap))) || null;
}
function levelBadge(caps){
  const held = asTexts(caps), level = levelOf(held);
  if(!held.length) return badge(t("fleet.level_none"));
  const risky = held.includes("full") || AS_GOOD_AS_FULL.some((cap) => held.includes(cap));
  return '<span title="' + esc(rightNames(held)) + '">' +
    badge(level ? level.label : t(risky ? "fleet.level_custom_full" : "fleet.level_custom"),
          risky ? "danger" : "accent") + "</span>";
}
// The picker: three levels, and the rights themselves behind "Customise". What
// is ticked is the answer — a level only ticks for you — so the two cannot
// disagree. `offered` is the rights there are to choose from; a level that needs
// one that is not among them is shown and cannot be taken.
let PICKERS = 0;
function rightsPicker(box, checked, offered){
  const all = asRows(ST.capabilities).map((cap) => asText(cap.name)).filter(Boolean);
  const names = offered ? asTexts(offered) : all;
  const described = (cap) => known(RIGHTS, cap) ? RIGHTS[cap][1]
    : asText((asRows(ST.capabilities).find((entry) => entry.name === cap) || {}).description);
  const group = "level-" + (++PICKERS);
  box.innerHTML = '<div class="levels" role="radiogroup" aria-label="' + say("fleet.level") + '">' +
    levels().map((level) => '<label class="check card-like"><input type="radio" name="' + group +
      '" value="' + level.name + '"' + (level.caps.every((cap) => names.includes(cap)) ? "" : " disabled") +
      "><span><b>" + esc(level.label) + "</b>" + esc(level.does) + "</span></label>").join("") +
    '</div><details class="fold"><summary>' + say("fleet.customise") + '</summary><div class="cap-pick">' +
    names.map((cap) => '<label class="check card-like" title="' + esc(cap) + '">' +
      '<input type="checkbox" value="' + esc(cap) + '"' +
      (asTexts(checked).includes(cap) ? " checked" : "") + "><span><b>" + esc(rightName(cap)) +
      "</b><br>" + esc(described(cap)) + (AS_GOOD_AS_FULL.includes(cap)
        ? '<br><span class="risk">' + say("fleet.same_as_full") + "</span>" : "") +
      "</span></label>").join("") + '</div></details><div class="notice danger"></div>';
  const paint = () => {
    const held = capsOf(box), level = levelOf(held);
    $$('input[type="radio"]', box).forEach((radio) => { radio.checked = !!level && radio.value === level.name; });
    const risky = AS_GOOD_AS_FULL.filter((cap) => held.includes(cap));
    box.querySelector(".notice").textContent = held.includes("full") ? t("fleet.full_control_warning")
      : risky.length ? t("fleet.these_are_full_control", {rights: rightNames(risky)}) : "";
    if(held.length && !level) box.querySelector(".fold").open = true;
  };
  box.onchange = (event) => {
    if(event.target.type === "radio"){
      const level = levels().find((entry) => entry.name === event.target.value);
      $$('input[type="checkbox"]', box).forEach((tick) => {
        tick.checked = !!level && level.caps.includes(tick.value);
      });
    }
    paint();
  };
  paint();
}
function capsOf(container){
  return $$('input[type="checkbox"]:checked', container).map((input) => input.value);
}
// A choice of rights with nothing ticked is not a choice this page can send: the
// button waits, and the line beside it says what for.
function needsARight(box, button, note){
  const check = () => {
    const none = !capsOf(box).length;
    button.disabled = none;
    setMessage(note, none ? t("fleet.tick_at_least_one_right") : "");
  };
  box.addEventListener("change", check);
  check();
}
// One request that changes something, and what the console said about it. `ok` is
// the console's own word, never the mere fact that it answered; `error` is always
// a sentence to show when it is not.
// What is left open is left open: a card is drawn again when its machine reports,
// and what somebody unfolded to read must not fold under them.
const OPENED = new Set();
function keepFold(key, open){
  if(!open) OPENED.delete(key); else if(OPENED.size < 500) OPENED.add(key);
}
// Noted at the click: `toggle` comes a moment later, and a card drawn again in
// between closed what had just been opened.
document.addEventListener("click", (event) => {
  const held = event.target.closest("summary") && event.target.closest("[data-fold]");
  if(held && event.target.closest("summary").parentElement === held) keepFold(held.dataset.fold, !held.open);
}, true);
document.addEventListener("toggle", (event) => {
  const key = event.target.dataset && event.target.dataset.fold;
  if(key && event.target.isConnected) keepFold(key, event.target.open);
}, true);
function fold(key, inside, label){
  return '<details class="fold" data-fold="' + esc(key) + '"' + (OPENED.has(key) ? " open" : "") +
    "><summary>" + esc(label || t("console.more")) + '</summary><div class="stack">' + inside +
    "</div></details>";
}
async function ask(path, body, fallback){
  const failed = fallback || t("fleet.that_change_was_refused");
  try{
    const {ok, data} = await apiJson(path, "POST", body);
    const said = data && typeof data === "object" ? data : {};
    const good = ok && said.ok !== false && !said.error;
    return {ok:good, data:said, error:good ? "" : String(said.error || failed)};
  }catch(error){
    if(isStale(error)) throw error;
    return {ok:false, data:{}, error:t("console.console_is_not_reachable")};
  }
}
function machineName(id){
  if(id && id === ST.me) return t("fleet.this_machine");
  const node = (ST.managed || []).concat(ST.operators || [])
    .find((entry) => entry && entry.id === id);
  return String((node && (node.label || node.pseudo)) || shortId(id));
}
// What came over the mesh, read as what it was supposed to be: a row that is not
// one is left out, and a list or a word of the wrong type is empty rather than an
// exception that takes every other row with it.
const asRecord = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : {};
const asRows = (value) => (Array.isArray(value) ? value : [])
  .filter((row) => row && typeof row === "object");
const asText = (value) => typeof value === "string" || typeof value === "number" ? String(value) : "";
const asTexts = (value) => (Array.isArray(value) ? value : []).map(asText).filter(Boolean);
function asFields(row, words, lists){
  const out = Object.assign({}, row);
  for(const name of words) out[name] = asText(row[name]);
  for(const name of lists || []) out[name] = asTexts(row[name]);
  return out;
}
// One card per entry, each drawn on its own. Part of what is on a card was said
// by the machine it describes, and one that says nonsense must cost its own card
// and no other — least of all the button that gets rid of it.
function eachCard(items, draw, broken){
  return (Array.isArray(items) ? items : [])
    .filter((entry) => entry && typeof entry === "object")
    .map((entry) => {
      try{ return draw(entry); }
      catch(error){ console.error(error); return broken(entry); }
    }).join("");
}
function brokenCard(entry, why, act, label){
  return '<article class="card node-card"><div class="card-head"><div class="grow"><h2>' +
    esc(entry.label || entry.pseudo || shortId(String(entry.id || ""))) +
    '</h2><div class="sub mono truncate">' + esc(entry.id) + "</div></div>" +
    badge(t("fleet.unreadable"), "danger") + '</div><div class="card-body">' +
    '<p class="small muted">' + esc(why) + '</p><div class="btn-row">' +
    '<button class="danger" data-' + act + '="' + esc(entry.id) + '">' + esc(label) +
    "</button></div></div></article>";
}
// ---- polling ---------------------------------------------------------------
// Whether what is on screen is still being confirmed. Said in the rail rather
// than by emptying the page: a list that went blank reads as "there is nothing",
// which is a different and much worse claim than "I have not heard lately".
function feedState(live){
  $("rail-dot").className = "dot " + (live ? "ok" : "warn");
  $("rail-text").textContent = live ? "Fleet" : t("ui.not_answering");
}
async function poll(){
  let data;
  // Through `FEED`, which merges what changed into what is held and hands back
  // nothing when an answer is unusable. Assigning the answer straight over `ST`
  // is what emptied this page: a 502 has a body too, and its body has no
  // machines in it.
  try{ data = await FEED.read("/api/fleet/state", {since: VER}); }
  catch(_){ data = null; }
  if(!data){
    feedState(false);
    return;                      // keep what is on screen: it was true a moment ago
  }
  feedState(true);
  const first = !ST.capabilities;
  // Every picker asks each machine what it allows, so one whose answer is not a
  // list must not take the others out of all of them.
  ST = Object.assign({}, data, {managed: asRows(data.managed).map((node) =>
    Array.isArray(node.allows) ? node : Object.assign({}, node, {allows:[]}))});
  if(typeof data.log_seq === "number") VER = data.log_seq;
  $("me").textContent = shortId(data.me);
  $("me").title = data.me || "";
  if(first){
    // A machine installed from here has nobody in front of it to grant
    // anything later, and whoever deploys it already has root on it.
    rightsPicker($("deploy-caps"), ["full"]);
    updateCount();
    readLogPolicies();
  }
  // Each on its own: a part that cannot be drawn is not a page that stops there.
  for(const paint of [paintInbox, paintPasswords, paintGroups, paintNodes, paintOperators,
                      paintPickers, paintDocker, paintLog, paintJobs, paintLogNodes]){
    try{ paint(); }catch(error){ console.error(error); }
  }
  if(first) paintHosts(null);
  // A scan asked of a remote node answers asynchronously: its result lands in
  // ST.scans on a later poll, so the deploy tab has to redraw here.
  const stamp = scanStamp();
  if(stamp !== SCAN_AT){ SCAN_AT = stamp; HOSTS = []; paintHosts(null); }
  // …or in a job that failed, which brings no result to wait for.
  const scan = SCAN_RID && (ST.jobs || []).find((entry) => entry && entry.rid === SCAN_RID);
  if(scan && scan.state !== "running"){
    if(scan.state !== "ok") setMessage("scan-note", scan.state === "timeout"
      ? t("fleet.that_machine_did_not_answer") : scanRefused(scan.detail), true);
    SCAN_RID = null;
  }
  if(DEPLOY_RID){
    const job = (ST.jobs || []).find((entry) => entry && entry.rid === DEPLOY_RID);
    if(job && job.state !== "running"){
      const reason = asText(job.detail) || jobState(job);
      setMessage("deploy-state", job.state === "ok" ? t("fleet.install_done", {detail: reason})
        : job.state === "timeout" ? t("fleet.install_unanswered")
        : t("fleet.deployment_refused_because", {reason}), job.state !== "ok");
      DEPLOY_RID = null;
    }
  }
}

// ---- decisions waiting on a human ------------------------------------------
const nameOf = (entry) => asText(entry.label) || asText(entry.pseudo) || shortId(String(entry.id || ""));
function paintInbox(){
  const list = ST.pending_in || [];
  $("nav-pending").textContent = list.length || "";
  setHTML("inbox", eachCard(list, (request) => {
    const have = request.have || [];
    if(!Array.isArray(have) || !Array.isArray(request.caps || [])) throw new TypeError("rights");
    return '<article class="card"><div class="card-head"><div class="grow"><h2>' +
      say(have.length ? "fleet.asks_for_more" : "fleet.asks_to_act_here", {name: nameOf(request)}) +
      '</h2><div class="sub mono truncate">' + esc(request.id) + "</div></div>" +
      badge(t("fleet.waiting_for_you"), "warn") + "</div>" +
      '<div class="card-body"><dl class="kv">' +
      "<dt>" + say("fleet.asks_for") + "</dt><dd>" + levelBadge(request.caps) + "</dd>" +
      (have.length ? "<dt>" + say("fleet.already_has") + "</dt><dd>" + levelBadge(have) + "</dd>" : "") +
      '</dl><div class="btn-row"><button class="primary" data-approve="' + esc(request.id) +
      '">' + say("fleet.review") + '</button><button class="danger" data-deny="' + esc(request.id) +
      '">' + say("fleet.deny") + "</button></div></div></article>";
  }, (request) => brokenCard(request, t("fleet.this_request_cannot_be_read"), "deny",
                             t("fleet.deny"))));
}
// A machine provisioned from here sent the console password it generated. The
// list says which ones did; the password itself is fetched on a click and the
// console forgets it as it answers.
function paintPasswords(){
  setHTML("passwords", asRows(ST.passwords).map((entry) =>
    '<article class="card"><div class="card-head"><div class="grow">' +
    "<h2>" + say("fleet.password_waiting", {name: asText(entry.label) || asText(entry.host) ||
      shortId(entry.node)}) + "</h2></div></div>" +
    '<div class="card-body"><p class="small muted">' + say("fleet.password_shown_once") + "</p>" +
    '<div class="btn-row"><button class="primary" data-reveal-password="' + esc(entry.node) +
    '">' + say("fleet.show_it") + "</button></div></div></article>").join(""));
}
async function passwordDialog(id){
  const {ok, data, error} = await ask("/api/fleet/password", {node:id});
  if(!ok){ toast(error, "danger"); return poll(); }
  $("modal-title").textContent = t("fleet.console_of", {id: (data.label || data.host || shortId(id))});
  $("modal-body").innerHTML =
    '<div class="notice warn">' + say("fleet.note_it_now") + "</div>" +
    '<div class="copyable"><code class="mono">' + esc(data.password) +
    '</code><button class="sm" data-copy="' + esc(data.password) + '">' + say("common.copy") +
    "</button></div>";
  $("modal").showModal();
  poll();
}
function approveDialog(id){
  const request = (ST.pending_in || []).find((entry) => entry.id === id);
  if(!request) return;
  $("modal-title").textContent = t("fleet.accept", {name: nameOf(request)});
  $("modal-body").innerHTML =
    '<p class="mono tiny muted">' + esc(id) + "</p>" +
    '<p class="small">' + say("fleet.what_it_will_be_able_to_do") + "</p>" +
    '<div id="ap-caps" class="rights"></div>' +
    '<div class="btn-row"><button id="ap-ok" class="primary">' + say("fleet.grant_access") + "</button>" +
    '<button id="ap-no">' + say("common.cancel") + "</button></div>" +
    '<p id="ap-msg" class="msg"></p>';
  const box = $("ap-caps");
  rightsPicker(box, request.caps, request.caps);
  needsARight(box, $("ap-ok"), "ap-msg");
  $("ap-ok").addEventListener("click", (event) => withBusy(event.target, async () => {
    const caps = capsOf(box);
    if(!caps.length) return;
    const {ok, error} = await ask("/api/fleet/approve", {node:id, caps});
    poll();
    if(!ok){ setMessage("ap-msg", error, true); return; }
    $("modal").close(); toast(t("fleet.access_granted"), "ok");
  }));
  $("ap-no").addEventListener("click", () => $("modal").close());
  $("modal").showModal();
}

// ---- nodes we manage -------------------------------------------------------
function statusHTML(status){
  if(!status) return '<p class="small muted">' + say("fleet.no_status_yet") + "</p>";
  const memory = status.memory || {}, disks = status.disks || [];
  const root = disks[0] || null, host = status.host || {};
  const load = (status.load && status.load.length) ? status.load[0].toFixed(2) : "—";
  // The status document comes from a managed node over the mesh, so every
  // field in it is network input — including the ones that look like numbers.
  const cell = (key, value, meter) =>
    '<div class="stat sm"><span class="v">' + esc(value) +
    '</span><span class="k">' + esc(key) + "</span>" + (meter || "") + "</div>";
  const meter = (used, total) => {
    const share = total > 0 ? Math.min(100, Math.round(100 * used / total)) : 0;
    return '<progress class="meter ' + (share >= 88 ? "hot" : "") +
      '" value="' + share + '" max="100">' + share + "%</progress>";
  };
  let out = '<div class="stats">' +
    cell(t("fleet.running_for"), fmtDuration(status.uptime)) +
    cell(t("fleet.load_on", {count: status.cpu_count || "?"}), load) +
    cell(t("fleet.memory"), fmtBytes(memory.used) + " / " + fmtBytes(memory.total),
         meter(memory.used, memory.total));
  if(root) out += cell(t("fleet.free_on", {disk: root.mount}), fmtBytes(root.free),
                       meter(root.total - root.free, root.total));
  out += "</div>";
  if(host.distro || host.package_manager)
    out += '<p class="small muted">' + esc([host.distro || host.system, host.package_manager, host.arch]
      .filter(Boolean).join(" · ")) + "</p>" + (host.can_update === false
        ? '<p class="small muted">' + say("fleet.cannot_update_itself") + "</p>" : "");
  return out;
}
// The one part of a card the machine itself wrote. What it cannot be read as is
// said in its place, and everything around it — every button — stays.
function statusPart(status){
  try{ return statusHTML(status); }
  catch(_){
    return '<p class="small muted">' + say("fleet.this_status_cannot_be_read") + "</p>";
  }
}
// The line under a machine's name: nothing to read while nothing is wrong.
function healthLine(status){
  try{
    if(!status) return t("fleet.no_status_yet");
    const root = (status.disks || [])[0], memory = status.memory || {};
    if(root && root.total > 0 && root.free / root.total < 0.12)
      return t("fleet.disk_nearly_full", {free: fmtBytes(root.free)});
    if(memory.total > 0 && memory.used / memory.total > 0.92) return t("fleet.memory_nearly_full");
    return t("fleet.up_for", {time: fmtDuration(status.uptime)});
  }catch(_){ return t("fleet.this_status_cannot_be_read"); }
}
// An update runs for minutes. Show where it has got to, not just that a log is
// scrolling somewhere — and keep the last outcome visible once it is over.
function updateHTML(nodeId){
  const run = (ST.updates || {})[nodeId];
  if(!run) return "";
  const step = run.total ? (run.index + "/" + run.total) : String(run.index || "");
  if(run.running){
    const share = run.total ? Math.round(100 * Math.max(0, run.index - 1) / run.total) : 0;
    return '<div class="upd"><progress class="meter" value="' + share + '" max="100">' +
      share + '%</progress><span class="small muted">' +
      say("fleet.updating_step", {step, name: run.name || ""}) + "</span></div>";
  }
  return '<p class="small muted">' + (run.ok
    ? badge(t("fleet.last_update_done", {time: fmtDuration(run.elapsed)}), "ok")
    : badge(t("fleet.last_update_failed", {step}), "danger")) + "</p>";
}
// ---- what was asked, and never answered --------------------------------------
// A job ends "timeout" when the machine said nothing in the time it had. That is
// neither a success nor a refusal, so it is said as what it is, on the machine's
// own card, with the one thing to do about it.
const JOB_WORDS = {
  status:t("fleet.right_status"), update:t("fleet.update"), logs:t("fleet.logs"), docker:"Docker",
  invite:t("fleet.right_invite"), scan:t("fleet.right_scan"), shell:t("term.terminal"),
  provision:t("fleet.right_provision"),
};
const jobWord = (job) => known(JOB_WORDS, job.kind) ? JOB_WORDS[job.kind] : asText(job.kind);
const jobState = (job) => job.state === "running" ? t("fleet.in_progress")
  : job.state === "ok" ? t("fleet.done")
  : job.state === "timeout" ? t("fleet.no_answer") : t("fleet.failed");
function unanswered(nodeId){
  const last = {};
  asRows(ST.jobs).forEach((job) => { if(job.node === nodeId) last[asText(job.kind)] = job; });
  return Object.values(last).filter((job) => job.state === "timeout");
}
function unansweredHTML(nodeId){
  return unanswered(nodeId).map((job) =>
    '<div class="notice warn"><span class="grow">' + say("fleet.no_answer_to", {what: jobWord(job)}) +
    '</span><button class="sm" data-retry="' + esc(asText(job.rid)) + '">' + say("common.retry") +
    "</button></div>").join("");
}
async function retryJob(rid){
  const job = asRows(ST.jobs).find((entry) => entry.rid === rid);
  if(!job) return;
  const node = job.node;
  switch(job.kind){
    case "status": return askStatus(node);
    case "update": return updateMachine(node);
    case "logs": return fetchLog(node);
    case "invite": return inviteDialog(node);
    case "scan": return scanThere(node);
    case "shell": return shellOn(node);
    case "docker": return dockerOpen(node);
    default: ROUTER.go("deploy");
  }
}
// Which groups a node is in, derived from the one membership list rather than
// stored a second time on the node — two places saying it is two chances for
// them to disagree.
function groupChips(nodeId){
  const names = groupsOf(nodeId);
  if(!names.length) return "";
  return '<div class="chips">' + names.map(
    (name) => '<span class="chip">' + esc(name) + "</span>").join("") + "</div>";
}
// What Update will also bring up there. Said on the card, because "Update" not
// saying which stacks it touches is the same button meaning two things.
function stacksLine(node){
  const stacks = node.update_stacks || [];
  if(!stacks.length) return "";
  return '<p class="small muted">' + say("fleet.update_also_brings_up", {names: stacks.join(", ")}) + "</p>";
}
// The one thing most likely wanted from a machine, by what it allows; the rest is
// one fold away.
function machineAction(node){
  const can = (cap) => (node.allows || []).includes(cap), id = '="' + esc(node.id) + '">';
  if(can("update")) return ["update", '<button class="primary" data-update' + id + say("fleet.update") + "</button>"];
  if(can("shell")) return ["shell", '<button class="primary" data-shell' + id + say("fleet.open_a_terminal") + "</button>"];
  if(can("status")) return ["status", '<button class="primary" data-status' + id + say("fleet.check_now") + "</button>"];
  return ["rights", '<button class="primary" data-rights' + id + say("fleet.ask_for_more") + "</button>"];
}
function machineMore(node, taken){
  const can = (cap) => (node.allows || []).includes(cap), id = '="' + esc(node.id) + '">';
  const one = (name, allowed, label) => allowed && name !== taken
    ? "<button data-" + name + id + esc(label) + "</button>" : "";
  return '<div class="btn-row">' +
    one("status", can("status"), t("fleet.check_now")) +
    one("shell", can("shell"), t("fleet.open_a_terminal")) +
    one("docker", can("docker"), "Docker") +
    one("logs", can("logs"), t("fleet.logs")) +
    one("invite", can("invite"), t("fleet.right_invite")) +
    one("scan", can("scan"), t("fleet.scan_its_network")) +
    one("groups", true, t("fleet.groups")) +
    one("details", true, t("fleet.details")) + "</div>";
}
function paintNodes(){
  const managed = ST.managed || [], waiting = asRows(ST.pending_out);
  $("nav-managed").textContent = managed.length || "";
  let html = waiting.map((entry) =>
    '<article class="card node-card"><div class="card-head"><div class="grow">' +
    "<h2>" + esc(nameOf(entry)) + '</h2><div class="sub mono truncate">' +
    esc(entry.id) + "</div></div>" + badge(t("fleet.waiting_for_its_answer"), "warn") + "</div>" +
    '<div class="card-body"><p class="small muted">' + say("fleet.somebody_there_has_to_accept") +
    '</p><div class="btn-row"><button class="danger" data-revoke="' +
    esc(entry.id) + '">' + say("fleet.cancel_the_request") + "</button></div></div></article>").join("");
  html += eachCard(managed, (node) => {
    const caps = node.caps || [], operator = asRows(ST.operators).find((entry) => entry.id === node.id);
    const [taken, action] = machineAction(node);
    const id = esc(node.id);
    if(!Array.isArray(caps)) throw new TypeError("rights");
    return '<article class="card node-card"><div class="card-head"><div class="grow">' +
      "<h2>" + esc(nameOf(node)) + '</h2><div class="sub">' + esc(healthLine(node.status)) +
      "</div></div>" + action + "</div>" +
      '<div class="card-body">' + unansweredHTML(node.id) + updateHTML(node.id) +
      // Two grants, never one: what was given there, and what was given here.
      '<dl class="who-can"><div><dt>' + say("fleet.what_you_can_do_there") + "</dt><dd>" +
      levelBadge(caps) + '</dd><button class="sm ghost" data-rights="' + id + '">' +
      say("fleet.change") + "</button></div><div><dt>" + say("fleet.what_it_can_do_here") + "</dt><dd>" +
      levelBadge(operator && operator.caps) + "</dd>" + (operator
        ? '<button class="sm ghost" data-operator="' + id + '">' + say("fleet.change") + "</button>" : "") +
      "</div></dl>" +
      fold("machine " + node.id, '<p class="mono tiny muted truncate">' + id + "</p>" +
        groupChips(node.id) + statusPart(node.status) + stacksLine(node) + logsLine(node) +
        machineMore(node, taken) + '<div class="btn-row"><button class="danger" data-revoke="' + id +
        '">' + say("fleet.cut_off") + "</button></div>") +
      "</div></article>";
  }, (node) => brokenCard(node, t("fleet.this_machine_cannot_be_read"), "revoke",
                          t("fleet.cut_off")));
  setHTML("nodes", html || emptyHTML(t("fleet.no_machine_yet"), t("fleet.ask_one_or_install_one")));
}
function addDialog(){
  $("modal-title").textContent = t("fleet.request_access_to_a_node");
  $("modal-body").innerHTML =
    '<p class="muted small">' + say("fleet.somebody_there_has_to_accept") + "</p>" +
    '<label class="field"><span>' + say("fleet.id_of_the_machine") + '</span><input id="add-id" class="mono" ' +
    'autocomplete="off" spellcheck="false"><span class="hint">' + say("fleet.where_to_find_the_id") +
    "</span></label>" +
    '<label class="field"><span>' + say("fleet.label_optional") + '</span><input id="add-label" ' +
    'autocomplete="off"></label>' +
    '<div class="field"><span>' + say("fleet.capabilities_to_ask_for") + "</span>" +
    '<div id="add-caps" class="rights"></div></div>' +
    '<div class="btn-row"><button id="add-go" class="primary">' + say("fleet.send_request") + "</button>" +
    '<button id="add-no">' + say("common.cancel") + "</button></div>" +
    '<p id="add-msg" class="msg"></p>';
  rightsPicker($("add-caps"), levels()[0].caps);
  $("add-go").addEventListener("click", (event) => withBusy(event.target, async () => {
    const id = $("add-id").value.trim().toLowerCase();
    if(!/^[0-9a-f]{40}$/.test(id)){
      setMessage("add-msg", t("fleet.a_node_id_is_40_hexadecimal"), true); return;
    }
    const caps = capsOf($("add-caps"));
    if(!caps.length){ setMessage("add-msg", t("fleet.tick_at_least_one_right"), true); return; }
    const {ok, error} = await ask("/api/fleet/enrol",
      {node:id, caps, label:$("add-label").value.trim()}, t("fleet.that_request_was_refused"));
    if(!ok){ setMessage("add-msg", error, true); return; }
    $("modal").close(); toast(t("fleet.request_sent_it_is_theirs_to_accept"), "ok"); poll();
  }));
  $("add-no").addEventListener("click", () => $("modal").close());
  $("modal").showModal();
  $("add-id").focus();
}

// ---- who can act on this machine --------------------------------------------
function paintOperators(){
  setHTML("operators", eachCard(ST.operators || [], (operator) => {
    const id = esc(operator.id);
    if(!Array.isArray(operator.caps || [])) throw new TypeError("rights");
    return '<article class="card node-card"><div class="card-head"><div class="grow">' +
      "<h2>" + esc(nameOf(operator)) + '</h2><div class="sub mono truncate">' + id + "</div></div>" +
      levelBadge(operator.caps) + "</div>" +
      '<div class="card-body"><p class="small muted">' + esc(rightNames(operator.caps)) + "</p>" +
      '<div class="btn-row"><button class="primary" data-operator="' + id + '">' +
      say("fleet.change_what_it_can_do") + '</button><button data-details="' + id + '">' +
      say("fleet.details") + '</button><button class="danger" data-revoke="' + id + '">' +
      say("fleet.cut_off") + "</button></div></div></article>";
  }, (operator) => brokenCard(operator, t("fleet.this_machine_cannot_be_read"), "revoke",
                              t("fleet.cut_off"))) ||
    emptyHTML(t("fleet.nobody_can_act_here"), t("fleet.a_request_would_show_here")));
}
// Deciding what somebody else holds *here*. In a sheet of its own: the cards are
// drawn again whenever anything moves, and a choice half made must stay made.
function operatorDialog(id){
  const operator = asRows(ST.operators).find((entry) => entry.id === id);
  if(!operator) return;
  $("modal-title").textContent = t("fleet.what_can_do_here", {name: nameOf(operator)});
  $("modal-body").innerHTML =
    '<p class="mono tiny muted">' + esc(id) + '</p><div id="op-caps" class="rights"></div>' +
    '<p class="muted small">' + say("fleet.to_take_every_right_away_cut_it_off") + "</p>" +
    '<div class="btn-row"><button id="op-ok" class="primary">' + say("console.apply") + "</button>" +
    '<button id="op-no">' + say("common.cancel") + "</button></div>" +
    '<p id="op-msg" class="msg"></p>';
  const box = $("op-caps");
  rightsPicker(box, operator.caps);
  needsARight(box, $("op-ok"), "op-msg");
  $("op-ok").addEventListener("click", (event) => withBusy(event.target, async () => {
    const caps = capsOf(box);
    if(!caps.length) return;
    const {ok, error} = await ask("/api/fleet/caps-set", {node:id, caps});
    poll();
    if(!ok){ setMessage("op-msg", error, true); return; }
    $("modal").close(); toast(t("fleet.rights_updated"), "ok");
  }));
  $("op-no").addEventListener("click", () => $("modal").close());
  $("modal").showModal();
}
// Changing what *we* hold on a node we manage. The two halves are not
// symmetric, and the dialog says so: dropping is ours to do, asking is theirs
// to answer.
function rightsDialog(id){
  const node = (ST.managed || []).find((entry) => entry.id === id);
  if(!node) return;
  const held = node.caps || [];
  $("modal-title").textContent = t("fleet.what_you_can_do_on", {name: nameOf(node)});
  $("modal-body").innerHTML =
    '<p class="muted small">' + say("fleet.more_is_asked_less_is_immediate") + "</p>" +
    '<div id="rt-caps" class="rights"></div>' +
    '<div class="btn-row"><button id="rt-ok" class="primary">' + say("console.apply") + "</button>" +
    '<button id="rt-no">' + say("common.cancel") + "</button></div>" +
    '<p id="rt-msg" class="msg"></p>';
  const box = $("rt-caps");
  rightsPicker(box, held);
  $("rt-ok").addEventListener("click", (event) => withBusy(event.target, async () => {
    const want = capsOf(box);
    const drop = held.filter((cap) => !want.includes(cap));
    const wish = want.filter((cap) => !held.includes(cap));
    // With the last right goes the relationship, so that is a question of its own
    // — and what is asked for beside it is then a first request, not an extra one.
    const last = drop.length > 0 && drop.length === held.length;
    if(last && !await confirmAction({title:t("fleet.give_up_the_last_right", {name: machineName(id)}),
        body:'<p class="small">' + esc(t("fleet.giving_up_the_last_right_ends")) +
          '</p><p class="mono tiny muted">' + esc(id) + "</p>",
        confirmLabel:t("fleet.give_it_up"), danger:true})) return;
    for(const [path, caps, done] of [
        ["/api/fleet/caps-drop", drop, t("fleet.rights_given_up")],
        [last ? "/api/fleet/enrol" : "/api/fleet/caps-request", wish,
         t("fleet.rights_asked_for", {caps: rightNames(wish)})]]){
      if(!caps.length) continue;
      const {ok, error} = await ask(path, {node:id, caps, label:node.label || ""});
      poll();
      if(!ok){ setMessage("rt-msg", error, true); return; }
      toast(done, caps === drop ? "ok" : "");
    }
    $("modal").close();
  }));
  $("rt-no").addEventListener("click", () => $("modal").close());
  $("modal").showModal();
}

// ---- pickers and activity --------------------------------------------------
function paintPickers(){
  const managed = ST.managed || [];
  const shells = managed.filter((node) => (node.allows || []).includes("shell"))
       .map((node) => [node.id, node.label || node.pseudo || shortId(node.id)]);
  // A machine whose shell is open stays named, whatever the list says now: with it
  // gone the picker would show the next one, over a terminal still on this one.
  const at = TERM_SESSION && TERM_SESSION.node;
  if(at && !shells.some((pair) => pair[0] === at))
    shells.push([at, optionName($("shell-node"), at)]);
  fill($("shell-node"), shells);
  if(TERM_SESSION && TERM_SESSION.ended !== $("shell-node").value) TERM_SESSION.forget();
  const dockerAble = dockerNodes();
  fill($("dk-node"), dockerAble.map(
    (node) => [node.id, node.label || node.pseudo || shortId(node.id)]));
  if(dockerAble.some((node) => node.id === DK.node)) $("dk-node").value = DK.node;
  else if(dockerPick(dockerAble.length ? dockerAble[0].id : "") && ROUTER.section === "docker")
    dockerLoad();
  const from = $("scan-from").value;
  fill($("scan-from"), [[ST.me, t("fleet.this_machine")]].concat(
    managed.filter((node) => (node.allows || []).includes("scan"))
           .map((node) => [node.id, node.label || node.pseudo || shortId(node.id)])));
  if(from && from !== $("scan-from").value) scanFromChanged();
}
// Rewritten only when the options actually differ. This runs on every poll, and
// replacing the options of a `<select>` closes it — so a dropdown opened to pick
// a node shut itself a second later, every second, on the page whose whole job
// is picking a node. Compared by `setHTML`, in the form the page holds: a name with
// an apostrophe is not written back the way it was written.
function fill(select, pairs){
  const keep = select.value, first = select.firstChild;
  setHTML(select, pairs.map((pair) =>
    '<option value="' + esc(pair[0]) + '">' + esc(pair[1]) + "</option>").join(""));
  if(select.firstChild === first) return;
  if(pairs.some((pair) => pair[0] === keep)) select.value = keep;
}
function paintLog(){
  const lines = ST.log || [];
  const box = $("log");
  if(!lines.length){
    // An empty panel that says nothing looks broken; say that nothing has
    // happened yet, which is the actual state.
    if(!box.childElementCount)
      box.innerHTML = emptyHTML(t("fleet.nothing_has_happened_yet"));
    return;
  }
  if(box.querySelector(".empty")) box.innerHTML = "";
  const atEnd = box.scrollTop + box.clientHeight >= box.scrollHeight - 40;
  for(const line of lines){
    const element = document.createElement("div");
    element.className = "line " + esc(line.level);
    element.innerHTML = "<time>" + esc(fmtTime(line.at)) + "</time><b>" + esc(line.level) +
      "</b><span>" + esc(line.text) + "</span>";
    box.appendChild(element);
  }
  while(box.childElementCount > 500) box.removeChild(box.firstChild);
  if(atEnd) box.scrollTop = box.scrollHeight;
}
// What this node does about that machine's log, said on the machine's own card
// rather than only in a settings page: the decision is about *this* machine,
// and an operator reading its card is where they make it.
function logsLine(node){
  if(!(node.allows || []).includes("logs") || !LOGS.defaults) return "";
  const policy = asRecord((LOGS.policies || {})[node.id]);
  const held = ((LOGS.status || {}).nodes || {})[node.id];
  const own = asTexts(policy.own).includes("policy") ? asText(policy.policy) : "";
  const option = (value, label) => '<option value="' + value + '"' +
    (value === own ? " selected" : "") + ">" + esc(label) + "</option>";
  return '<label class="field"><span>' + say("fleet.log_of_this_machine") + "</span>" +
    '<select data-log-policy="' + esc(node.id) + '">' +
    option("", t("fleet.same_as_the_others", {rule: logRule(LOGS.defaults.policy)})) +
    ["always", "active", "never"].map((name) => option(name, logRule(name))).join("") + "</select>" +
    (held ? '<span class="hint">' + say("fleet.lines_kept", {count: held.records}) + "</span>" : "") +
    "</label>";
}
const LOG_RULES = {always:t("fleet.always_follow"), active:t("fleet.only_while_a_page_is_open_on_it"),
                   never:t("fleet.never_ask_when_needed")};
const logRule = (policy) => known(LOG_RULES, policy) ? LOG_RULES[policy] : asText(policy);
// The rules, without the lines: what a card says about a machine's log has to be
// true before anybody has opened the log itself.
async function readLogPolicies(){
  try{
    const {ok, data} = await apiJson("/api/fleet/logs?limit=1");
    if(!ok || !data || !data.defaults) return;
    LOGS = Object.assign({}, LOGS, {policies:data.policies, defaults:data.defaults, status:data.status});
    paintNodes();
  }catch(_){ /* the cards say nothing about it until it is known */ }
}
document.addEventListener("change", async (event) => {
  const picker = event.target.closest("[data-log-policy]");
  if(!picker) return;
  const node = picker.dataset.logPolicy, rule = picker.value;
  const {ok, error} = await ask("/api/fleet/logs-policy",
    rule ? {node, policy: rule} : {node, inherit: true}, t("fleet.that_could_not_be_changed"));
  if(ok) toast(t("common.saved"), "ok");
  else{
    // Back to what is written on the page: nothing changed, so nothing is redrawn.
    for(const option of picker.options) option.selected = option.defaultSelected;
    toast(error, "danger");
  }
  await readLogPolicies();
});

// ---- the logs of the machines we manage ------------------------------------
// Read from what this node has already collected, never from the network: a
// page scrolling a log must not become traffic towards forty machines. The one
// button that *does* ask is the one labelled as asking.
let LOGS = {lines:[], policies:{}, defaults:null, status:{}};
let LOGS_TIMER = null;

function logsFilters(){
  const stamp = (id) => {
    const raw = $(id).value;
    if(!raw) return 0;
    const at = Date.parse(raw);
    return Number.isFinite(at) ? Math.floor(at / 1000) : 0;
  };
  return {node: $("logs-node").value, level: $("logs-level").value,
          source: $("logs-source").value.trim(),
          contains: $("logs-contains").value.trim(),
          since_time: stamp("logs-since"), until_time: stamp("logs-until")};
}
// `apiJson` answers `{ok, status, data}`, and this assigned that envelope as
// though it were the answer: `lines`, `policies` and `status` were never there,
// so the panel said "Nothing collected yet" over a node holding thousands of
// lines, and the per-machine lines on the cards never knew a policy. Read the
// body, and only a body that is one — an error keeps what is on screen.
async function refreshLogs(force){
  if(ROUTER.section !== "logs" && !force) return;
  const filters = logsFilters();
  const query = Object.entries(filters)
    .filter(([_k, value]) => value !== "" && value !== 0)
    .map(([key, value]) => key + "=" + encodeURIComponent(value)).join("&");
  try{
    const {ok, data} = await apiJson("/api/fleet/logs" + (query ? "?" + query : ""));
    if(!ok || !data || !Array.isArray(data.lines)) return;
    LOGS = data;
  }catch(_){ return; }            // keep what is on screen; it was true a moment ago
  paintLogs();
}
function paintLogs(){
  const lines = LOGS.lines || [];
  $("logs-count").textContent = lines.length
    ? t("fleet.shown_of", {shown: lines.length, total: LOGS.matched || lines.length}) : "";
  $("nav-logs").textContent = (LOGS.following || []).length || "";
  setHTML("logs-rows", lines.length ? lines.map(logRow).join("")
    : '<tr><td colspan="5">' + emptyHTML(t("fleet.no_line_yet"), t("fleet.pick_a_machine_and_ask")) +
      "</td></tr>");
  const held = LOGS.status || {};
  $("logs-collection").textContent = Object.keys(held.nodes || {}).length
    ? t("fleet.kept_in_memory", {machines: Object.keys(held.nodes).length,
        size: fmtBytes(held.used_bytes || 0), lines: held.records || 0})
    : t("fleet.nothing_is_kept_yet");
  const chosen = $("logs-node").value;
  const policy = LOGS.policies && LOGS.policies[chosen];
  const problems = held.problems || {};
  const refusing = Object.keys(problems);
  $("logs-policy").textContent = (policy
    ? [t("fleet.rule_for_this_machine", {rule: logRule(policy.policy), size: policy.megabytes + " MB"}),
       problems[chosen] ? t("fleet.it_sends_nothing", {reason: problems[chosen]}) : ""]
    : refusing.map((id) => machineName(id) + " — " + t("fleet.it_sends_nothing", {reason: problems[id]})))
    .filter(Boolean).join(" ");
  const defaults = LOGS.defaults || {};
  if(document.activeElement !== $("logs-default-policy") && defaults.policy)
    $("logs-default-policy").value = defaults.policy;
  if(document.activeElement !== $("logs-default-size") && defaults.megabytes)
    $("logs-default-size").value = defaults.megabytes;
}
function logRow(line){
  const fields = line.fields || {};
  const said = fields.said_at ? " · " + say("fleet.written_at", {time: fmtTime(fields.said_at)}) : "";
  const extra = Object.entries(fields)
    .filter(([key]) => key !== "said_at" && key !== "seq")
    .map(([key, value]) => key + "=" + value).join(" ");
  return "<tr><td class=\"mono small\" title=\"" + esc(fmtTime(line.at)) + said +
    "\">" + esc(fmtTime(line.at)) + "</td>" +
    "<td class=\"small\" title=\"" + esc(line.node || "") + "\">" + esc(machineName(line.node || "")) + "</td>" +
    "<td>" + badge(esc(line.level), line.level === "error" ? "danger"
      : line.level === "warn" ? "warn" : "") + "</td>" +
    "<td class=\"mono small\">" + esc(line.source || "") + "</td>" +
    "<td>" + esc(line.message || "") +
    (extra ? ' <span class="muted small">' + esc(extra) + "</span>" : "") +
    "</td></tr>";
}
function paintLogNodes(){
  // The machines we manage, as a filter. Kept in step with the ledger rather
  // than with what has spoken: a machine that has said nothing is exactly the
  // one an operator goes looking for.
  fill($("logs-node"), [["", t("fleet.every_machine")]].concat(
    (ST.managed || []).map((node) =>
      [node.id, node.label || node.pseudo || shortId(node.id)])));
}
// While the panel is open and the tab is on screen, every two seconds: it reads
// what this node already holds, so it costs no traffic towards the machines.
// Reading a node's log is also what *keeps* an `active` follow alive on that
// machine, so a page left open is a page still receiving — which is the
// behaviour the policy promises.
setInterval(() => {
  if(ROUTER.section === "logs" && !document.hidden) refreshLogs();
}, 2000);
for(const id of ["logs-node", "logs-level", "logs-source", "logs-contains",
                 "logs-since", "logs-until"]){
  $(id).addEventListener("input", () => {
    clearTimeout(LOGS_TIMER);
    LOGS_TIMER = setTimeout(refreshLogs, 200);
  });
}
async function saveLogDefault(body, fallback){
  const {ok, error} = await ask("/api/fleet/logs-policy", body, fallback);
  if(ok) toast(t("common.saved"), "ok"); else toast(error, "danger");
  await readLogPolicies();
  refreshLogs();
}
$("logs-default-policy").addEventListener("change", () => saveLogDefault(
  {policy: $("logs-default-policy").value}, t("fleet.the_default_could_not_be_changed")));
$("logs-default-size").addEventListener("change", () => saveLogDefault(
  {megabytes: Number($("logs-default-size").value) || 0}, t("fleet.the_size_could_not_be_changed")));
async function fetchLog(node){
  const {ok, error} = await ask("/api/fleet/logs-fetch", {node}, t("fleet.that_machine_could_not_be_asked"));
  if(ok) toast(t("fleet.asked_for_its_log", {name: machineName(node)}));
  else toast(error, "danger");
  setTimeout(refreshLogs, 1200);
}
$("logs-fetch").addEventListener("click", async (event) => {
  const node = $("logs-node").value;
  if(!node){ toast(t("fleet.choose_a_machine_first"), "warn"); return; }
  await withBusy(event.target, () => fetchLog(node));
});
$("logs-forget").addEventListener("click", async (event) => {
  const agreed = await confirmAction({
    title: t("fleet.erase_every_log"),
    body: '<p class="small">' + say("fleet.only_the_copies_kept_here") + "</p>",
    confirmLabel: t("fleet.erase"), danger: true});
  if(!agreed) return;
  await withBusy(event.target, async () => {
    const {ok, error} = await ask("/api/fleet/logs-forget", {});
    if(ok) toast(t("fleet.collected_logs_dropped"), "ok"); else toast(error, "danger");
  });
  refreshLogs();
});

// ---- notifications ---------------------------------------------------------
// These used to be chips laid straight into the topbar, which grew the bar every
// time a job or a request showed up — the one place on the page whose height
// must not move. They live in a dropdown now: the bar carries a bell and a
// count, and the count is a badge floating over the button, so two digits do
// not widen anything either.
//
// "Unread" is keyed on rid *and* state, so a job finishing is news even though
// its start already was. The set is bounded like everything else here.
const NOTIF_SEEN = new Set();
const NOTIF_MAX = 20, NOTIF_SEEN_MAX = 200;

function notifications(){
  const items = asRows(ST.pending_in).map((request) => ({
    key: "req:" + request.id,
    kind: "warn",
    title: t("fleet.access_request"),
    detail: t((request.have || []).length ? "fleet.asks_for_more" : "fleet.asks_to_act_here",
              {name: nameOf(request)}),
    at: request.at || 0,
    tab: "access",
  }));
  (ST.jobs || []).filter((job) => job && typeof job === "object").slice(-NOTIF_MAX).forEach((job) => items.push({
    key: job.rid + ":" + job.state,
    kind: job.state === "running" ? "" : job.state === "ok" ? "ok"
      : job.state === "timeout" ? "warn" : "danger",
    title: jobWord(job) + " · " + machineName(job.node),
    detail: job.detail && job.state !== "running" && job.state !== "timeout"
      ? job.detail : jobState(job),
    at: job.at || 0,
    tab: "activity",
  }));
  // Newest first; a request waiting on a human outranks a job either way.
  items.sort((a, b) => (b.at || 0) - (a.at || 0));
  return items.slice(0, NOTIF_MAX);
}

function paintJobs(){
  const items = notifications();
  const unread = items.filter((item) => !NOTIF_SEEN.has(item.key)).length;
  const count = $("notif-count");
  count.textContent = unread > 9 ? "9+" : String(unread);
  count.hidden = unread === 0;
  $("notif-open").setAttribute("aria-label",
    unread ? t("fleet.notifications_unread", {count: unread}) : t("fleet.notifications"));
  if(MENU.open === "notif") paintNotifList(items);
}

function paintNotifList(items){
  const list = items || notifications();
  // Repainted while the menu is open, so it has to leave alone what has not
  // changed: these rows are buttons, and one replaced under a finger is a tap
  // that lands on nothing.
  setHTML("notif-list", list.length ? list.map((item) =>
    '<button class="item notif" data-notif-tab="' + esc(item.tab) + '" data-menu-close>' +
    '<i class="dot ' + esc(item.kind) + '"></i>' +
    '<span class="grow"><b class="truncate">' + esc(item.title) + "</b>" +
    '<span class="tiny muted">' + esc(item.detail) + "</span></span>" +
    (item.at ? '<span class="tiny muted flex-none">' + esc(fmtTime(item.at)) + "</span>" : "") +
    "</button>").join("")
    : '<div class="none">' + say("fleet.nothing_waiting_jobs_and_access") + "</div>");
}

function markNotifRead(){
  const items = notifications();
  if(NOTIF_SEEN.size + items.length > NOTIF_SEEN_MAX) NOTIF_SEEN.clear();
  items.forEach((item) => NOTIF_SEEN.add(item.key));
  paintJobs();
}

MENU.onShow.notif = () => { paintNotifList(); markNotifRead(); };
// How a managed node is named here: the label this operator gave it if there is
// one, otherwise the node's own signed pseudo — and either way the id, because
// a name is never what you check before acting on a machine.
function managedLabel(id){
  if(!id) return "";
  if(id === ST.me) return t("fleet.this_machine");
  const node = (ST.managed || []).find((entry) => entry.id === id);
  return nodeLabel(id, (node && (node.label || node.pseudo)) || "");
}

// ---- discovery -------------------------------------------------------------
const scanRefused = (reason) => reason
  ? t("fleet.scan_refused_because", {reason: String(reason)}) : t("fleet.scan_failed");
async function runScan(event){
  const from = $("scan-from").value;
  const targets = $("scan-nets").value.split(",").map((part) => part.trim()).filter(Boolean);
  await withBusy(event ? event.target : $("scan-btn"), async () => {
    setMessage("scan-note", t("fleet.scanning_this_takes_a_moment"));
    const {ok, data, error} = await ask("/api/fleet/scan", {node:from, targets}, t("fleet.scan_failed"));
    // Another machine is chosen by now: these hosts are not the ones it can reach.
    if($("scan-from").value !== from) return;
    if(!ok){
      setMessage("scan-note", data.error ? scanRefused(data.error) : error, true);
    }else if(Array.isArray(data.hosts)){
      HOSTS = data.hosts; KEYS = data.keys || []; SCAN_AT = null; SCAN_RID = null; paintHosts(data);
    }else if(data.rid){
      // Remote: the answer comes back through the poll, so arm the watcher.
      SCAN_AT = scanStamp(); SCAN_RID = data.rid; HOSTS = [];
      paintHosts(null);
      setMessage("scan-note", t("fleet.scan_running_on_the_remote_node"));
    }else setMessage("scan-note", t("fleet.scan_failed"), true);
  });
}
function scanFromChanged(){
  HOSTS = []; PICKED = {}; SCAN_RID = null; SCAN_AT = scanStamp(); paintHosts(null);
}
function scanStamp(){
  const entry = (ST.scans || {})[$("scan-from").value];
  return entry ? entry.at : null;
}
function paintNets(nets){
  $("scan-nets-found").innerHTML = (nets || []).map((net) =>
    '<span class="chip">' + esc(net.scan || net.cidr) +
    (net.interface ? ' <span class="muted">' + esc(net.interface) + "</span>" : "") +
    (net.narrowed ? " " + badge(t("fleet.part_of", {network: net.cidr}), "warn") : "") + "</span>").join("");
}
function paintHosts(meta){
  // A local scan answers in the POST body; a remote one lands in the polled
  // snapshot. Either way the stored result is the source of truth.
  const stored = (ST.scans || {})[$("scan-from").value] || {};
  if(!HOSTS.length) HOSTS = (meta && meta.hosts) || stored.hosts || [];
  // Another machine's scan is another machine's word: rows, or nothing.
  HOSTS = asRows(HOSTS).map((host) =>
    Object.assign(asFields(host, ["ip", "port", "banner"]), {keys:asRows(host.keys)}));
  paintNets(asRows((meta && meta.networks) || stored.networks));
  const notes = [];
  if(meta && meta.ssh_client === false) notes.push(t("fleet.no_ssh_client_there"));
  else if(HOSTS.length) notes.push(t("fleet.machines_found", {count: HOSTS.length}));
  else if(SCAN_AT || meta) notes.push(t("fleet.no_machine_found"));
  const rejected = asTexts((meta && meta.rejected) || stored.rejected);
  if(rejected.length) notes.push(t("fleet.could_not_understand", {text: rejected.join(", ")}));
  const cut = (meta && meta.truncated) || stored.truncated || 0;
  if(cut) notes.push(t("fleet.results_left_out", {count: asText(cut)}));
  setMessage("scan-note", notes.join(" "));
  PICKED = {};
  $("hosts").innerHTML = HOSTS.length ? HOSTS.map((host, index) => {
    const fingerprint = (host.keys || []).map((key) => key.fingerprint).filter(Boolean)[0] || "";
    return '<label class="host"><input type="checkbox" data-host="' + index + '">' +
      '<span class="mono">' + esc(host.ip) + ":" + esc(String(host.port)) + "</span>" +
      '<span class="muted grow truncate">' + esc(host.banner || "") + "</span>" +
      (fingerprint ? '<span class="fp mono">' + esc(fingerprint) + "</span>"
                   : badge(t("fleet.no_host_key"), "warn")) + "</label>";
  }).join("") : (SCAN_AT || meta ? "" : emptyHTML(t("fleet.nothing_searched_yet")));
  paintKeys();
  $("deploy").classList.toggle("hidden", HOSTS.length === 0);
  updateCount();
}
$("hosts").addEventListener("change", (event) => {
  const index = event.target.dataset.host;
  if(index === undefined) return;
  if(event.target.checked) PICKED[index] = true; else delete PICKED[index];
  updateCount();
});
function updateCount(){
  const count = Object.keys(PICKED).length;
  $("deploy-count").textContent = t("fleet.machines_chosen", {count});
  $("deploy-btn").textContent = t("fleet.install_on", {count});
  // Sent with no right at all, the far side would fall back on its own default —
  // the opposite of what nothing ticked says.
  const none = !capsOf($("deploy-caps")).length;
  $("deploy-btn").disabled = count === 0 || none;
  setMessage("deploy-caps-msg", none ? t("fleet.tick_at_least_one_right") : "");
}
$("deploy-caps").addEventListener("change", updateCount);

// ---- ssh keys --------------------------------------------------------------
function keyLabel(key){
  return key.name + (key.encrypted ? " · " + t("fleet.key_passphrase") : "") +
    (key.source !== "uploaded" && key.comment ? " — " + key.comment : "");
}
function paintKeys(){
  fill($("ssh-key"), [["", t("fleet.no_key_password_only")]].concat(
    KEYS.map((key) => [key.id || ("file:" + key.path), keyLabel(key)])));
  const chosen = $("ssh-key").value;
  $("key-del").disabled = !(KEYS.length && chosen && chosen.indexOf("file:") !== 0);
}
async function loadKeys(){
  // A read that failed must not empty this: the rest of the page then offers
  // password-only deployment as though the node held no key at all, which is
  // a false statement about a machine's credentials.
  const data = await FEED.read("/api/fleet/keys").catch(() => null);
  if(data && Array.isArray(data.keys)) KEYS = data.keys;
  paintKeys();
}
async function uploadKey(file){
  if(!file) return;
  if(file.size > 128 * 1024){ setMessage("key-note", t("fleet.that_file_is_too_large_for_a_key"), true); return; }
  const text = await file.text();
  if(!text.includes("PRIVATE KEY")){
    setMessage("key-note", t("fleet.that_does_not_look_like_a_private"), true); return;
  }
  const {ok, data, error} = await ask("/api/fleet/keys", {name:file.name, data:text},
                                      t("fleet.that_key_could_not_be_kept"));
  if(Array.isArray(data.keys)) KEYS = data.keys;
  paintKeys();
  if(ok && data.key){ $("ssh-key").value = data.key.id; paintKeys(); }
  setMessage("key-note", ok ? t("fleet.key_added", {name: (data.key && data.key.name) || file.name})
                            : error, !ok);
}
async function removeKey(){
  const id = $("ssh-key").value;
  if(!id || id.indexOf("file:") === 0) return;
  const agreed = await confirmAction({title:t("fleet.remove_this_key"),
    body:'<p class="small">' + say("fleet.the_key_is_deleted_here") + "</p>",
    confirmLabel:t("common.remove"), danger:true});
  if(!agreed) return;
  const {ok, data, error} = await ask("/api/fleet/keys-remove", {id});
  if(Array.isArray(data.keys)) KEYS = data.keys;
  paintKeys();
  if(ok) toast(t("fleet.key_removed"), "ok"); else toast(error, "danger");
}
function syncSudoFields(){
  const own = $("ssh-sudo").checked;
  $("sudo-user").disabled = own; $("sudo-pass").disabled = own;
  if(own){ $("sudo-user").value = ""; $("sudo-pass").value = ""; }
}

// ---- deployment ------------------------------------------------------------
// A password sent to a machine is sent to whoever answers at its address. So the
// keys it showed are put in front of somebody first, and what is agreed to is
// pinned: the installation then talks to that key or to nobody. Asked once per
// machine and key in the life of this page; a key the console says it already
// knows (`known`) is not a question.
const AGREED_KEYS = new Set();
const keysOf = (host) => (host.keys || []).filter((key) => asText(key.line) && asText(key.fingerprint));
const keyMark = (host) => host.ip + " " + host.port + " " + keysOf(host).map((key) => key.fingerprint).join(" ");
async function agreeOnKeys(hosts){
  const blank = hosts.filter((host) => !keysOf(host).length);
  if(blank.length){
    setMessage("deploy-state", t("fleet.no_key_to_recognise",
      {names: blank.map((host) => host.ip).join(", ")}), true);
    return false;
  }
  const fresh = hosts.filter((host) => !AGREED_KEYS.has(keyMark(host)) &&
    !(host.known === true || keysOf(host).every((key) => key.known === true)));
  if(!fresh.length) return true;
  const agreed = await confirmAction({title:t("fleet.do_you_recognise_these"),
    body:'<p class="small">' + say("fleet.compare_the_fingerprints") + "</p>" +
      fresh.map((host) => '<p class="small"><b class="mono">' + esc(host.ip) + ":" + esc(host.port) + "</b>" +
        keysOf(host).map((key) => '<br><span class="mono tiny fp">' + esc(key.fingerprint) + "</span>").join("") +
        "</p>").join(""),
    confirmLabel:t("fleet.they_match_install"), danger:true});
  if(agreed) fresh.forEach((host) => AGREED_KEYS.add(keyMark(host)));
  return agreed;
}
async function deploy(event){
  const hosts = Object.keys(PICKED).map((index) => HOSTS[index]);
  const targets = hosts.map((host) => ({ip:host.ip, port:host.port, label:host.ip,
    known_hosts:keysOf(host).map((key) => key.line)}));
  if(!targets.length || !capsOf($("deploy-caps")).length) return;
  const body = {
    node:$("scan-from").value, targets,
    username:$("ssh-user").value.trim(),
    password:$("ssh-pass").value || null,
    key_id:$("ssh-key").value || null,
    key_passphrase:$("ssh-kpass").value || null,
    can_sudo:$("ssh-sudo").checked,
    sudo_user:$("ssh-sudo").checked ? null : ($("sudo-user").value.trim() || null),
    sudo_password:$("ssh-sudo").checked ? null : ($("sudo-pass").value || null),
    mode:(document.querySelector('input[name="dep-mode"]:checked') || {}).value || "system",
    caps:capsOf($("deploy-caps")),
    auto_update:$("deploy-auto").checked,
    // What the install itself should be. Blank means "whatever install.sh
    // would have chosen", which is the only sensible default for a path.
    options:{
      docker:$("dep-docker").checked,
      allow_update:$("dep-update").checked,
      install_dir:$("dep-prefix").value.trim(),
      data_dir:$("dep-data").value.trim(),
      service:$("dep-service").value.trim(),
      node_flags:$("dep-fleet").checked ? ["--fleet"] : [],
    },
  };
  if(!body.username){ setMessage("deploy-state", t("fleet.an_ssh_user_is_required"), true); return; }
  if(!body.password && !body.key_id){
    setMessage("deploy-state", t("fleet.give_a_password_a_key_or_both"), true); return;
  }
  // Said here as well as on the node: a system install with no way to reach
  // root fails after the operator has already typed everything.
  if(body.mode === "system" && !body.can_sudo && !body.sudo_user){
    setMessage("deploy-state",
      t("fleet.a_system_install_needs_root_tick"),
      true);
    $("deploy-options").open = true;
    return;
  }
  if(!await agreeOnKeys(hosts)) return;
  await withBusy(event ? event.target : $("deploy-btn"), async () => {
    setMessage("deploy-state", t("fleet.deploying_watch_activity"));
    const {ok, data, error} = await ask("/api/fleet/provision", body,
                                        t("fleet.deployment_failed_to_start"));
    // Drop the secrets from the DOM as soon as the run has been handed over.
    $("ssh-pass").value = ""; $("ssh-kpass").value = "";
    if(!ok){
      setMessage("deploy-state", data.error
        ? t("fleet.deployment_refused_because", {reason: error}) : error, true);
    }else if(Array.isArray(data.results)){
      const good = data.results.filter((result) => result.ok).length;
      const bad = asRows(data.results).filter((result) => !result.ok);
      setMessage("deploy-state", [t("fleet.done_succeeded", {good, length: data.results.length})]
        .concat(bad.map((result) => asText(result.host) + ": " + (asText(result.error) || t("fleet.failed"))))
        .join(" · "), bad.length > 0);
    }else if(data.rid){
      // Remote: the outcome arrives through the polled job list.
      DEPLOY_RID = data.rid;
      setMessage("deploy-state", t("fleet.running_on_the_remote_node"));
    }else setMessage("deploy-state", t("fleet.deployment_failed_to_start"), true);
    poll();
  });
}

// ---- groups ----------------------------------------------------------------
// This console's own names for sets of machines. A group says nothing to any
// node in it — it is a way of pointing at several at once from here, which is
// why the whole of it lives in our ledger and none of it travels.

function groupsOf(nodeId){
  return (ST.groups || []).filter((group) => (group.nodes || []).includes(nodeId))
                          .map((group) => group.name);
}
function paintGroups(){
  const groups = ST.groups || [];
  const managed = new Set((ST.managed || []).map((node) => node.id));
  setHTML("groups", groups.length ? '<div class="chips">' + groups.map((group) => {
    const live = (group.nodes || []).filter((id) => managed.has(id));
    return '<span class="chip"><b>' + esc(group.name) + "</b>" +
      '<span class="muted">' + say("fleet.machines_count", {count: live.length}) + "</span>" +
      '<button class="sm" data-group-update="' + esc(group.name) + '"' +
      (live.length ? "" : " disabled") + ">" + say("fleet.update_the_group") + "</button>" +
      '<button class="sm ghost" data-group-edit="' + esc(group.name) + '">' + say("common.edit") + "</button>" +
      "</span>";
  }).join("") + "</div>" : "");
}
function groupDialog(name){
  const existing = (ST.groups || []).find((group) => group.name === name);
  const members = new Set(existing ? existing.nodes || [] : []);
  $("modal-title").textContent = existing ? t("fleet.group_named", {name}) : t("fleet.new_group");
  $("modal-body").innerHTML =
    '<label class="field"><span>' + say("fleet.name") + '</span><input id="gp-name" autocomplete="off" value="' +
    esc(name || "") + '"></label>' +
    '<div class="field"><span>' + say("fleet.machines") + '</span><div id="gp-nodes" class="cap-pick"></div></div>' +
    '<div class="btn-row"><button id="gp-ok" class="primary">' + say("common.save") + "</button>" +
    (existing ? '<button id="gp-del" class="danger">' + say("fleet.delete_group") + "</button>" : "") +
    '<button id="gp-no">' + say("common.cancel") + '</button></div><p id="gp-msg" class="msg"></p>';
  $("gp-nodes").innerHTML = (ST.managed || []).map((node) =>
    '<label class="check card-like"><input type="checkbox" value="' + esc(node.id) + '"' +
    (members.has(node.id) ? " checked" : "") + "><span><b>" + esc(nameOf(node)) + "</b><br>" +
    esc(shortId(node.id)) + "</span></label>").join("") || emptyHTML(t("fleet.no_machine_yet"));
  $("gp-ok").addEventListener("click", (event) => withBusy(event.target, async () => {
    const wanted = $("gp-name").value.trim();
    if(!wanted){ setMessage("gp-msg", t("fleet.a_group_needs_a_name"), true); return; }
    if(wanted !== name && (ST.groups || []).some((group) => group.name === wanted)){
      setMessage("gp-msg", t("fleet.another_group_has_that_name"), true); return;
    }
    const nodes = $$("#gp-nodes input:checked").map((box) => box.value);
    // Renaming is a create and a delete, in that order: the name *is* the key,
    // and a new name that is refused must not have cost the old group.
    let {ok, error} = await ask("/api/fleet/groups", {op:"set", group:wanted, nodes},
                                t("fleet.that_group_name_was_refused"));
    if(ok && existing && wanted !== name)
      ({ok, error} = await ask("/api/fleet/groups", {op:"remove", group:name}));
    poll();
    if(!ok){ setMessage("gp-msg", error, true); return; }
    $("modal").close(); toast(t("fleet.group_saved"), "ok");
  }));
  if(existing){
    $("gp-del").addEventListener("click", (event) => withBusy(event.target, async () => {
      const {ok, error} = await ask("/api/fleet/groups", {op:"remove", group:name});
      poll();
      if(!ok){ setMessage("gp-msg", error, true); return; }
      $("modal").close(); toast(t("fleet.group_deleted"), "ok");
    }));
  }
  $("gp-no").addEventListener("click", () => $("modal").close());
  $("modal").showModal();
  $("gp-name").focus();
}
function nodeGroupsDialog(id){
  const held = new Set(groupsOf(id));
  $("modal-title").textContent = t("fleet.groups_for", {name: machineName(id)});
  $("modal-body").innerHTML =
    '<div id="ng-list" class="cap-pick"></div>' +
    '<label class="field"><span>' + say("fleet.or_a_new_group") + '</span><input id="ng-new" autocomplete="off"></label>' +
    '<div class="btn-row"><button id="ng-ok" class="primary">' + say("console.apply") + "</button>" +
    '<button id="ng-no">' + say("common.cancel") + '</button></div><p id="ng-msg" class="msg"></p>';
  $("ng-list").innerHTML = (ST.groups || []).map((group) =>
    '<label class="check card-like"><input type="checkbox" value="' + esc(group.name) + '"' +
    (held.has(group.name) ? " checked" : "") + "><span><b>" + esc(group.name) +
    "</b><br>" + say("fleet.machines_count", {count: (group.nodes || []).length}) + "</span></label>").join("")
    || '<p class="muted small">' + say("fleet.no_group_yet_name_one_below") + "</p>";
  $("ng-ok").addEventListener("click", (event) => withBusy(event.target, async () => {
    const groups = $$("#ng-list input:checked").map((box) => box.value);
    const fresh = $("ng-new").value.trim();
    if(fresh && !groups.includes(fresh)) groups.push(fresh);
    const {ok, data, error} = await ask("/api/fleet/groups", {op:"node", node:id, groups});
    poll();
    // The answer is the groups this machine is in now. One missing from it was
    // refused — a name that is not usable, or one group too many.
    const kept = Array.isArray(data.groups) ? asTexts(data.groups) : groups;
    const lost = groups.filter((name) => !kept.includes(name));
    if(!ok || lost.length){
      setMessage("ng-msg", ok ? t("fleet.not_added_to", {names: lost.join(", ")}) : error, true);
      return;
    }
    $("modal").close(); toast(t("fleet.groups_updated"), "ok");
  }));
  $("ng-no").addEventListener("click", () => $("modal").close());
  $("modal").showModal();
}

// ---- docker ----------------------------------------------------------------
// One machine at a time, because everything here is about one machine. Quick
// reads are waited on by the console; the ones that pull images — an update, a
// check, a deploy — hand back a rid and are asked about until they answer,
// because a browser will not hold a request open for minutes and an operation
// that says nothing until it ends is one nobody can tell from a hang.

const DK = {node:"", overview:null, stacks:null, containers:null, images:null,
            volumes:null, networks:null, stats:{}, check:null, checkedAt:0,
            running:{}, results:{}, scope:"all", probe:null, error:"", loading:false, turn:0};

function dockerNodes(){
  return (ST.managed || []).filter((node) => (node.allows || []).includes("docker"));
}
// The machine is an argument to everything below, taken when the operator acted.
// `DK.node` is only what the panel shows, and by the time an answer is in — or a
// question answered — it can be another one.
async function dockerCall(node, op, extra){
  if(!node) throw new Error(t("fleet.choose_a_machine_first"));
  const answer = await apiJson("/api/fleet/docker", "POST",
                               Object.assign({node, op}, extra || {}));
  if(!answer.ok) throw new Error((answer.data && answer.data.error) || t("fleet.that_change_was_refused"));
  return dockerAnswer(op, answer.data);
}
// What a machine answered, in the shapes the panel draws.
const DOCKER_ROW = {
  stacks: (row) => Object.assign(asFields(row, ["name", "why", "owner"], ["files"]),
    {services: asRows(row.services).map((entry) => asFields(entry,
      ["service", "name", "image", "container", "state", "status"]))}),
  containers: (row) => asFields(row, ["id", "name", "image", "image_id", "project", "state"], ["ports"]),
  images: (row) => asFields(row, ["id"], ["tags"]),
  volumes: (row) => asFields(row, ["name", "driver"]),
  networks: (row) => asFields(row, ["name", "driver", "subnet", "attached"]),
};
function dockerAnswer(op, data){
  const answer = Object.assign({}, asRecord(data));
  answer.info = asRecord(answer.info);
  answer.items = asRows(answer.items).map(DOCKER_ROW[op] || ((row) => row));
  if(op === "overview" && answer.info.portainer !== undefined){
    const held = asFields(asRecord(answer.info.portainer), ["url"]);
    if(held.server) held.server = asFields(asRecord(held.server),
      ["id", "name", "image", "edition", "url", "state"]);
    answer.info.portainer = held;
  }
  return answer;
}
// A slow operation: started, then asked about every two seconds until the node
// has answered. Thirty minutes is the far side's own ceiling on a compose run.
async function dockerSlow(node, op, extra){
  const started = await dockerCall(node, op, extra);
  if(!started.rid) return started;
  for(let tries = 0; tries < 900; tries++){
    await new Promise((resolve) => setTimeout(resolve, 2000));
    const answer = await dockerCall(node, "answer", {rid:started.rid});
    if(!answer.pending) return answer;
    const job = asRows(ST.jobs).find((entry) => entry.rid === started.rid);
    if(job && job.state === "timeout") break;
  }
  throw new Error(t("fleet.that_machine_did_not_answer"));
}
// Something long running, drawn as running wherever it shows, for as long as
// it runs — and only on the machine it was started on. Two machines have a stack
// of the same name as often as not, so what runs and how it ended are kept under
// both.
const dkOn = (node, key) => node + " " + key;
async function dockerRun(node, key, label, op, extra){
  DK.running[dkOn(node, key)] = {label, since:Date.now()};
  paintDocker();
  try{ return await dockerSlow(node, op, extra); }
  finally{ delete DK.running[dkOn(node, key)]; paintDocker(); }
}
function dockerBusy(key){ return DK.running[dkOn(DK.node, key)] || null; }
// How the end of something is announced: with the machine's name once the panel
// has moved on to another.
function dockerSay(node, text, kind, detail){
  toast(node === DK.node ? text : machineName(node) + " · " + text, kind, detail);
}
// The line a confirmation carries, so that a yes is a yes about one machine.
const dockerOn = (node) =>
  '<p class="small"><b>' + esc(t("fleet.on_machine", {name: machineName(node)})) + "</b></p>";

// The panel is about one machine at a time. Moving to another drops everything
// read from the last, and `turn` is what lets an answer still on its way find out
// that it has been dropped too.
function dockerPick(node){
  if(node === DK.node) return false;
  DK.node = node;
  Object.assign(DK, {overview:null, stacks:null, containers:null, images:null,
                     volumes:null, networks:null, stats:{}, check:null, checkedAt:0,
                     probe:null, error:"", loading:false, turn:DK.turn + 1});
  $("dk-node").value = node;
  paintDocker();
  return true;
}
// Read again after something was done to a machine, if it is still the one shown.
async function dockerAgain(node){ if(node === DK.node) await dockerLoad(); }
async function dockerLoad(){
  const node = DK.node, turn = DK.turn;
  if(!node || DK.loading) return;
  DK.loading = true;
  DK.error = "";
  paintDocker();
  let read = null, problem = "";
  try{
    read = {overview:(await dockerCall(node, "overview")).info, stacks:[], containers:[]};
    if(turn === DK.turn) DK.overview = read.overview;
    if(read.overview.engine){
      const [stacks, containers] = await Promise.all(
        [dockerCall(node, "stacks"), dockerCall(node, "containers")]);
      read.stacks = stacks.items;
      read.containers = containers.items;
      problem = stacks.info.portainer_problem || "";
    }
  }catch(error){
    if(turn === DK.turn) DK.error = String(error.message || error);
    read = null;
  }
  if(turn !== DK.turn) return;
  DK.loading = false;
  if(read) Object.assign(DK, read);
  if(problem) toast(t("fleet.portainer_did_not_answer"), "warn", problem);
  paintDocker();
  if(DK.overview && DK.overview.engine){
    dockerSample();
    dockerLoadTab(ROUTER.sub);
  }
}
// Usage figures take about a second a container to read, so the list is shown
// first and they join it when they arrive.
async function dockerSample(){
  const turn = DK.turn;
  try{
    const answer = await dockerCall(DK.node, "stats");
    if(turn === DK.turn){ DK.stats = answer.info; paintDocker(); }
  }catch(_){ /* the list stands without them */ }
}
// The lists only one tab needs are read when that tab is opened, not on every
// refresh of the panel: each is a round trip to somebody else's machine.
async function dockerLoadTab(sub, force){
  if(!DK.node || !DK.overview || !DK.overview.engine) return;
  const node = DK.node, turn = DK.turn;
  const wanted = {images:["images"], storage:["volumes", "networks"]}[sub] || [];
  for(const op of wanted){
    if(DK[op] !== null && !force) continue;
    try{
      const items = (await dockerCall(node, op)).items;
      if(turn !== DK.turn) return;
      DK[op] = items;
    }catch(error){
      if(turn !== DK.turn) return;
      toast(String(error.message || error), "danger");
    }
  }
  paintDocker();
}

// ---- what is drawn -----------------------------------------------------------
// Which stacks *Update* also brings up on that node. Read from the ledger, not
// from a checkbox: it is a choice this console remembers about a machine, and
// the node card's Update button reads the same one. While a change is on its way
// the choice being written stands in for it (`CHOSEN`): each request carries the
// whole list, so the second of two quick ticks has to start from the first.
const CHOSEN = {};
function dockerChosen(id){
  if(CHOSEN[id]) return CHOSEN[id].stacks;
  const node = (ST.managed || []).find((entry) => entry.id === id);
  return new Set((node && node.update_stacks) || []);
}
async function chooseStack(id, stack, wanted){
  const stacks = new Set(dockerChosen(id));
  if(wanted) stacks.add(stack); else stacks.delete(stack);
  const held = CHOSEN[id] || (CHOSEN[id] = {last:Promise.resolve()});
  held.stacks = stacks;
  // One at a time, in the order they were ticked.
  const mine = held.last = held.last.then(() => ask("/api/fleet/stacks", {node:id, stacks:[...stacks]}));
  const {ok, error} = await mine;
  if(!ok) toast(error, "danger");
  if(CHOSEN[id] !== held || held.last !== mine) return;
  await poll();
  if(held.last === mine) delete CHOSEN[id];
  paintDocker();
}
function stat(value, key, tone){
  return '<div class="stat' + (tone ? " " + tone : "") + '"><span class="v">' +
    esc(String(value)) + '</span><span class="k">' + esc(key) + "</span></div>";
}
const STATE_WORDS = {
  running:[t("fleet.state_running"), "ok"], restarting:[t("fleet.state_restarting"), "warn"],
  paused:[t("fleet.state_paused"), "warn"], created:[t("fleet.state_created"), ""],
  exited:[t("fleet.state_stopped"), "danger"], dead:[t("fleet.state_dead"), "danger"],
};
function stateBadge(state){
  const [word, tone] = known(STATE_WORDS, state) ? STATE_WORDS[state] : [state || t("common.unknown"), ""];
  return badge(word, tone);
}
// What a check said about one container, as a word and a colour.
const UPDATE_WORDS = {
  outdated:[t("fleet.update_available"), "warn"], pulled:[t("fleet.newer_image_here"), "info"],
  current:[t("fleet.up_to_date"), "ok"], pinned:[t("fleet.pinned"), ""], local:[t("fleet.local_image"), ""],
  unknown:[t("fleet.could_not_check"), ""],
};
function updateBadge(id){
  const state = DK.check && DK.check.containers && DK.check.containers[id];
  if(!state) return "";
  const [word, tone] = known(UPDATE_WORDS, state) ? UPDATE_WORDS[state] : [state, ""];
  return badge(word, tone);
}
function stackNeedsUpdate(stack){
  if(!DK.check) return false;
  return (stack.services || []).some((row) =>
    ["outdated", "pulled"].includes(DK.check.containers[row.container]));
}
function portainerWord(info){
  const pt = (info && info.portainer) || {};
  if(pt.connected) return [t("state.connected"), "ok"];
  if(pt.server) return [t("fleet.not_connected"), "warn"];
  if(pt.agent) return [t("fleet.agent_only"), ""];
  return [t("common.none"), ""];
}
function useText(id){
  const use = DK.stats[id];
  return use && Number.isFinite(use.cpu) ? use.cpu.toFixed(1) + "% · " + fmtBytes(use.memory) : "";
}

function paintDockerSummary(){
  const nodes = dockerNodes();
  if(!nodes.length){
    setHTML("dk-summary", emptyHTML(t("fleet.no_machine_allows_docker"),
      t("fleet.docker_is_asked_for")));
    return;
  }
  if(DK.error){
    setHTML("dk-summary", errorHTML(t("fleet.docker_could_not_be_read"), DK.error));
    return;
  }
  const info = DK.overview;
  if(!info){
    setHTML("dk-summary", DK.loading ? skeletonHTML(1) : "");
    return;
  }
  if(!info.engine){
    setHTML("dk-summary", errorHTML(t("fleet.no_docker_to_drive_there"),
      t("fleet.install_docker_there", {command: "install.sh --docker"}) +
      (asText(info.problem) ? " (" + asText(info.problem) + ")" : "")));
    return;
  }
  const [ptWord, ptTone] = portainerWord(info);
  let updates = t("fleet.not_checked"), tone = "";
  if(DK.check){
    const waiting = Object.values(DK.check.containers || {})
      .filter((state) => state === "outdated" || state === "pulled").length;
    updates = waiting ? t("fleet.to_update", {count: waiting}) : t("fleet.up_to_date");
    tone = waiting ? "warn" : "ok";
  }
  setHTML("dk-summary", '<div class="stats">' +
    stat((info.running || 0) + " / " + (info.containers || 0), t("fleet.containers_running"), "accent") +
    stat(DK.stacks ? DK.stacks.length : (info.stacks || 0), t("fleet.stacks")) +
    stat(updates, t("fleet.updates"), tone) +
    stat(info.version || "—", "Docker") +
    stat(info.compose || t("fleet.not_installed"), "Docker Compose", info.compose ? "" : "warn") +
    stat(ptWord, "Portainer", ptTone) + "</div>");
}

function stackOwner(stack){
  if(stack.owner === "portainer")
    return badge("Portainer", "accent");
  return badge("Compose");
}
function stackStateBadge(stack){
  if(!stack.total || !stack.running) return badge(t("fleet.state_stopped"), stack.total ? "danger" : "");
  if(stack.running === stack.total) return badge(t("fleet.state_running"), "ok");
  return badge(t("fleet.partly_running", {running: stack.running, total: stack.total}), "warn");
}
// Where the stack comes from, said in the words an operator would look for.
function stackSource(stack){
  if(stack.owner === "portainer")
    return t(stack.portainer_api ? "fleet.held_by_portainer" : "fleet.held_by_portainer_not_connected");
  if(!(stack.files || []).length) return t("fleet.no_compose_file_known");
  return stack.files.join(", ") + (stack.files_ok ? "" : " — " + t("fleet.not_readable"));
}
const headed = (keys) => '<div class="table-wrap"><table><thead><tr>' +
  keys.map((key) => "<th>" + (key ? say(key) : "") + "</th>").join("") + "</tr></thead><tbody>";
function serviceRows(stack){
  if(!(stack.services || []).length)
    return '<p class="muted small flush">' + say("fleet.nothing_of_it_runs_on_this_machine") + "</p>";
  return headed(["fleet.service", "fleet.image", "fleet.state", "fleet.usage", "fleet.version", ""]) +
    stack.services.map((row) =>
      "<tr><td><b>" + esc(row.service || row.name) + "</b>" +
      '<div class="tiny muted mono truncate">' + esc(row.name) + "</div></td>" +
      '<td class="mono tiny">' + esc(row.image) + "</td>" +
      "<td>" + stateBadge(row.state) + '<div class="tiny muted">' + esc(row.status || "") +
      "</div></td>" +
      '<td class="mono tiny nowrap">' + esc(useText(row.container)) + "</td>" +
      "<td>" + updateBadge(row.container) + "</td>" +
      '<td class="tight"><button class="sm ghost" data-dk="logs" data-id="' +
      esc(row.container) + '" data-label="' + esc(row.service || row.name) +
      '">' + say("fleet.logs") + "</button></td></tr>").join("") + "</tbody></table></div>";
}
function stackCard(stack){
  const key = "stack:" + stack.name;
  const busy = dockerBusy(key);
  const name = esc(stack.name);
  const running = stack.running > 0;
  const off = busy ? " disabled" : "";
  const result = DK.results[dkOn(DK.node, stack.name)];
  const chosen = dockerChosen(DK.node).has(stack.name);
  const act = (action, label, kind) => '<button class="sm ' + (kind || "") + '" data-dk="stack" data-action="' +
    action + '" data-stack="' + name + '"' + off + ">" + say(label) + "</button>";
  const update = (kind) => '<button class="sm ' + kind + '" data-dk="update" data-stack="' + name + '"' + off +
    ">" + say("fleet.update") + "</button>";
  return '<article class="card"><div class="card-head"><div class="grow">' +
    '<h2 class="row wrap">' + name + " " + stackOwner(stack) + " " + stackStateBadge(stack) +
    (stackNeedsUpdate(stack) ? " " + badge(t("fleet.update_available"), "warn") : "") + "</h2></div>" +
    (running ? update("primary") : act("start", "fleet.start", "primary")) + "</div>" +
    '<div class="card-body stack">' + serviceRows(stack) +
    (busy ? '<div class="row"><progress class="meter"></progress><span class="small nowrap" ' +
      'data-since="' + busy.since + '">' + esc(busy.label) + "</span></div>" : "") +
    (!busy && result ? '<div class="notice ' + (result.ok ? "ok" : "danger") + '">' +
      '<span class="grow">' + esc(result.text) + "</span>" +
      (result.output ? '<button class="sm ghost" data-dk="output" data-stack="' + name +
        '">' + say("fleet.details") + "</button>" : "") + "</div>" : "") +
    fold("stack " + DK.node + " " + stack.name,
      '<p class="muted small flush">' + esc(stackSource(stack)) + "</p>" +
      '<div class="btn-row">' + (running ? act("restart", "fleet.restart") + act("stop", "fleet.stop", "danger")
        : update("")) + '<button class="sm" data-dk="file" data-stack="' + name + '">' +
      say("fleet.compose_file") + "</button></div>" +
      '<label class="check"><input type="checkbox" role="switch" data-dk-pick="' + name + '"' +
      (chosen ? " checked" : "") + "><span>" + say("fleet.update_with_the_machine") + "</span></label>") +
    "</div></article>";
}
function paintDockerStacks(){
  const all = DK.stacks;
  if(all === null){
    setHTML("dk-stacks", DK.loading ? skeletonHTML(3) : "");
    return;
  }
  const filter = $("dk-stack-filter").value.trim().toLowerCase();
  const shown = all.filter((stack) => !filter || stack.name.toLowerCase().includes(filter) ||
    (stack.services || []).some((row) => (row.image + " " + row.service).toLowerCase().includes(filter)));
  setHTML("dk-stacks", shown.map(stackCard).join("") ||
    (all.length ? emptyHTML(t("fleet.nothing_matches"))
      : emptyHTML(t("fleet.no_stack_on_this_machine"), t("fleet.a_stack_is"))));
  const behind = all.filter(stackNeedsUpdate);
  $("dk-update-all").hidden = !behind.length;
  $("dk-update-all").textContent = t("fleet.update_stacks", {count: behind.length});
  $("dk-check").disabled = !!dockerBusy("check");
  $("dk-check").textContent = dockerBusy("check") ? t("fleet.checking") : t("console.check_for_updates");
  $("dk-checked").textContent = DK.check
    ? t("fleet.checked_at", {time: fmtTime(DK.checkedAt / 1000)}) : "";
}

function containerRow(entry){
  const running = entry.state === "running";
  const key = "ct:" + entry.id;
  const off = dockerBusy(key) ? " disabled" : "";
  const row = (what, action, label, kind) => '<button class="sm ' + kind + '" data-dk="' + what +
    '" data-action="' + action + '" data-id="' + esc(entry.id) + '" data-label="' +
    esc(entry.name || shortId(entry.id)) + '" data-project="' + esc(entry.project) + '"' +
    (what === "logs" ? "" : off) + ">" + say(label) + "</button>";
  return "<tr><td><b class=\"truncate\">" + esc(entry.name || shortId(entry.id)) + "</b>" +
    (entry.ports.length ? '<div class="tiny muted mono">' + esc(entry.ports.join("  ")) +
      "</div>" : "") + "</td>" +
    '<td class="mono tiny">' + esc(entry.image) + "</td>" +
    "<td>" + (entry.project ? badge(entry.project) : '<span class="muted tiny">—</span>') + "</td>" +
    "<td>" + stateBadge(entry.state) + "</td>" +
    '<td class="mono tiny nowrap">' + esc(useText(entry.id)) + "</td>" +
    "<td>" + (dockerBusy(key) ? badge(t("fleet.updating"), "info") : updateBadge(entry.id)) + "</td>" +
    '<td class="tight">' + (running ? row("logs", "", "fleet.logs", "ghost")
      : row("act", "start", "fleet.start", "")) +
    fold("container " + DK.node + " " + entry.id, '<div class="btn-row">' +
      (running ? row("act", "restart", "fleet.restart", "") + row("act", "stop", "fleet.stop", "danger")
               : row("logs", "", "fleet.logs", "ghost")) +
      // Inside a stack, the stack's Update is the one that knows its owner.
      (entry.project ? "" : row("recreate", "", "fleet.update", "")) +
      row("remove", "", "common.remove", "danger") + "</div>") + "</td></tr>";
}
function paintDockerContainers(){
  const all = DK.containers;
  if(all === null){ setHTML("dk-containers", DK.loading ? skeletonHTML(4) : ""); return; }
  const filter = $("dk-ct-filter").value.trim().toLowerCase();
  const shown = all.filter((entry) => (DK.scope === "all" || !entry.project) &&
    (!filter || (entry.name + " " + entry.image + " " + entry.project).toLowerCase().includes(filter)));
  $$("[data-dk-scope]").forEach((button) =>
    button.setAttribute("aria-selected", button.dataset.dkScope === DK.scope ? "true" : "false"));
  setHTML("dk-containers", shown.length ? headed(["fleet.name", "fleet.image", "fleet.stack",
    "fleet.state", "fleet.usage", "fleet.version", ""]) + shown.map(containerRow).join("") + "</tbody></table></div>"
    : emptyHTML(t(all.length ? "fleet.nothing_matches" : "fleet.no_container_on_this_machine")));
}

function paintDockerImages(){
  if(DK.images === null){ setHTML("dk-images", skeletonHTML(3)); return; }
  const used = new Set((DK.containers || []).map((entry) => entry.image_id));
  setHTML("dk-images", DK.images.length ? '<div class="table-wrap"><table><thead><tr>' +
    "<th>" + say("fleet.image") + '</th><th class="num">' + say("fleet.size") + "</th><th>" +
    say("fleet.created") + "</th><th></th></tr></thead><tbody>" +
    DK.images.map((image) => {
      const name = image.tags[0] || image.id;
      return '<tr><td class="mono tiny">' + esc(name) +
        (image.tags.length > 1 ? '<div class="muted">' + esc(image.tags.slice(1).join(", ")) +
          "</div>" : "") + "</td>" +
        '<td class="num">' + fmtBytes(image.size) + "</td>" +
        '<td class="nowrap">' + (image.created
          ? esc(new Date(image.created * 1000).toLocaleDateString()) : "—") + "</td>" +
        '<td class="tight">' + (used.has(image.id) ? badge(t("fleet.in_use"), "ok")
          : '<button class="sm danger" data-dk="rmi" data-image="' + esc(name) +
            '">' + say("common.remove") + "</button>") + "</td></tr>";
    }).join("") + "</tbody></table></div>" : emptyHTML(t("fleet.no_image_on_this_machine")));
}
function paintDockerStorage(){
  setHTML("dk-volumes", DK.volumes === null ? skeletonHTML(2) : DK.volumes.length
    ? headed(["fleet.name", "fleet.driver"]) +
      DK.volumes.map((volume) => '<tr><td class="mono tiny">' + esc(volume.name) + "</td><td>" +
        esc(volume.driver) + "</td></tr>").join("") + "</tbody></table></div>"
    : emptyHTML(t("fleet.no_volume")));
  setHTML("dk-networks", DK.networks === null ? skeletonHTML(2) : DK.networks.length
    ? headed(["fleet.name", "fleet.driver", "fleet.subnet", "fleet.containers"]) +
      DK.networks.map((network) => "<tr><td><b>" + esc(network.name) + "</b></td><td>" +
        esc(network.driver) + '</td><td class="mono tiny">' + esc(network.subnet || "—") +
        '</td><td class="num">' + esc(network.attached) + "</td></tr>").join("") +
      "</tbody></table></div>"
    : emptyHTML(t("fleet.no_network")));
}

// The Portainer tab is a conversation in three states: none here, found but
// not connected, connected. Rebuilt only when that state changes, so a token
// half typed is never wiped by a poll.
function portainerKey(){
  const pt = (DK.overview && DK.overview.portainer) || {};
  return JSON.stringify([DK.node, !!DK.overview, pt.connected, pt.url, pt.pinned,
                         pt.server && pt.server.id, pt.agent, DK.probe]);
}
let PT_DRAWN = "";
function paintDockerPortainer(){
  const key = portainerKey();
  const pt = (DK.overview && DK.overview.portainer) || null;
  $("dk-n-portainer").textContent = pt && pt.connected ? t("state.connected")
    : pt && pt.server ? t("fleet.not_connected") : "";
  if(key === PT_DRAWN) return;
  PT_DRAWN = key;
  if(!pt){ setHTML("dk-portainer", DK.loading ? skeletonHTML(2) : ""); return; }
  const server = pt.server;
  let html = "";
  if(server){
    html += '<article class="card"><div class="card-head"><div class="grow"><h2>' +
      say("fleet.portainer_runs_here") + "</h2></div>" + stateBadge(server.state) + "</div>" +
      '<div class="card-body"><dl class="kv">' +
      "<dt>" + say("fleet.container") + "</dt><dd>" + esc(server.name) + "</dd>" +
      "<dt>" + say("fleet.image") + '</dt><dd class="mono">' + esc(server.image) + "</dd>" +
      "<dt>" + say("fleet.edition") + "</dt><dd>" + esc(server.edition) + "</dd>" +
      "<dt>" + say("fleet.address_here") + '</dt><dd class="mono">' +
      esc(server.url || t("fleet.publishes_no_port")) + "</dd></dl></div></article>";
  }else if(pt.agent){
    html += '<div class="notice">' + say("fleet.a_portainer_agent_runs_here") + "</div>";
  }
  if(pt.connected){
    html += '<article class="card"><div class="card-head"><div class="grow"><h2>' + say("state.connected") +
      '</h2><div class="sub">' + say("fleet.portainer_updates_its_own_stacks") + "</div></div>" +
      badge(t("state.connected"), "ok") + "</div>" +
      '<div class="card-body"><dl class="kv"><dt>' + say("fleet.address") + '</dt><dd class="mono">' + esc(pt.url) +
      "</dd><dt>" + say("fleet.certificate") + "</dt><dd>" + say(pt.pinned ? "fleet.certificate_pinned"
        : pt.url.startsWith("http:") ? "fleet.certificate_none" : "fleet.certificate_checked") +
      "</dd></dl></div>" +
      '<div class="card-foot"><button class="danger" data-dk="pt-forget">' + say("fleet.forget") + "</button></div>" +
      "</article>";
  }else{
    const suggested = (server && server.url) || "";
    const probe = DK.probe;
    html += '<article class="card"><div class="card-head"><div class="grow"><h2>' +
      say("fleet.connect_portainer") + '</h2><div class="sub">' + say("fleet.why_connect_portainer") +
      "</div></div></div>" +
      '<div class="card-body stack">' +
      '<div class="toolbar"><label class="field grow"><span>' + say("fleet.address_as_that_machine_reaches_it") +
      '</span><input id="pt-url" class="mono" value="' + esc((probe && probe.url) || suggested) +
      '" placeholder="127.0.0.1:9443" autocomplete="off" spellcheck="false"></label>' +
      '<button class="ghost" data-dk="pt-probe">' + say("fleet.read_its_certificate") + "</button></div>" +
      (probe ? '<div class="notice ok"><span class="grow">' +
        say("fleet.portainer_answers", {version: probe.version}) + (probe.fingerprint
          ? '<br><span class="mono fp">' + esc((probe.fingerprint.match(/../g) || []).join(":")) + "</span>" : "") +
        "</span></div>" +
        (probe.fingerprint ? '<label class="check"><input id="pt-pin" type="checkbox" checked>' +
          "<span>" + say("fleet.trust_this_certificate") + "</span></label>" : "") : "") +
      '<label class="field"><span>' + say("fleet.access_token") + '</span><input id="pt-token" type="password" ' +
      'autocomplete="new-password" placeholder="ptr_…">' +
      '<span class="hint">' + say("fleet.where_the_token_is") + "</span></label>" +
      '<div class="btn-row"><button class="primary" data-dk="pt-connect">' + say("console.connect") + "</button></div>" +
      '<p id="pt-msg" class="msg"></p></div></article>';
  }
  if(!server && !pt.agent && !pt.connected)
    html = '<div class="notice">' + say("fleet.no_portainer_here") + "</div>" + html;
  setHTML("dk-portainer", html);
}

function paintDocker(){
  $("nav-docker").textContent = dockerNodes().length || "";
  $("dk-n-stacks").textContent = DK.stacks ? DK.stacks.length : "";
  $("dk-n-containers").textContent = DK.containers ? DK.containers.length : "";
  paintDockerSummary();
  const engine = !!(DK.overview && DK.overview.engine) || DK.loading;
  $("dk-tabs").hidden = !engine && !!DK.overview;
  paintDockerStacks();
  paintDockerContainers();
  paintDockerImages();
  paintDockerStorage();
  paintDockerPortainer();
  tickDocker();
}
// The elapsed time on a running job, rewritten in place: a whole repaint a
// second would close whatever the operator had open.
function tickDocker(){
  $$("#panel-docker [data-since]").forEach((element) => {
    const seconds = Math.round((Date.now() - Number(element.dataset.since)) / 1000);
    const label = element.dataset.label || element.textContent.replace(/ · \d+:\d\d$/, "");
    element.dataset.label = label;
    element.textContent = label + " · " + Math.floor(seconds / 60) + ":" +
      String(seconds % 60).padStart(2, "0");
  });
}
setInterval(tickDocker, 1000);

// ---- what is done ------------------------------------------------------------

function stackByName(name){
  return (DK.stacks || []).find((stack) => stack.name === name);
}
// Updating is the one act here that restarts services, so it says what it will
// do before doing it: on which machine, through whom, and which containers.
async function updateStack(node, stack, quiet){
  if(!stack) return false;
  const name = stack.name;
  if(!quiet){
    const services = (stack.services || []).map((row) =>
      "<li><b>" + esc(row.service || row.name) + '</b> <span class="mono tiny">' +
      esc(row.image) + "</span></li>").join("");
    const agreed = await confirmAction({title:t("fleet.update_title", {name}),
      body:dockerOn(node) + (services ? '<ul class="small">' + services + "</ul>" : "") +
        '<p class="muted small">' + say("fleet.down_for_a_few_seconds") + "</p>",
      confirmLabel:t("fleet.update")});
    if(!agreed) return false;
  }
  const key = dkOn(node, name);
  try{
    const answer = await dockerRun(node, "stack:" + name, t("fleet.updating"), "stack",
                                   {stack:name, action:"update"});
    const info = answer.info;
    const steps = asRows(info.steps);
    const text = info.through === "engine"
      ? (info.updated ? t("fleet.containers_updated", {count: info.updated}) : t("fleet.already_up_to_date"))
      : t("fleet.stack_updated");
    DK.results[key] = {ok:true, text, output:info.output ||
      steps.map((step) => step.service + ": " + step.result).join("\n")};
    if(!quiet) dockerSay(node, name + ": " + text, "ok");
    return true;
  }catch(error){
    DK.results[key] = {ok:false, text:String(error.message || error), output:""};
    dockerSay(node, t("fleet.could_not_be_updated", {name}), "danger", String(error.message || error));
    return false;
  }finally{
    await dockerAgain(node);
    if(node === DK.node && DK.check) checkUpdates(true);
  }
}
async function updateAll(){
  const node = DK.node;
  const behind = (DK.stacks || []).filter(stackNeedsUpdate);
  const agreed = await confirmAction({title:t("fleet.update_stacks", {count: behind.length}),
    body:dockerOn(node) + '<p class="small">' + esc(behind.map((stack) => stack.name).join(", ")) + "</p>" +
      '<p class="muted small">' + say("fleet.down_for_a_few_seconds") + "</p>",
    confirmLabel:t("fleet.update_all")});
  if(!agreed) return;
  let done = 0;
  for(const stack of behind){ if(await updateStack(node, stack, true)) done++; }
  dockerSay(node, t("fleet.done_succeeded", {good: done, length: behind.length}),
            done === behind.length ? "ok" : "warn");
}
async function checkUpdates(quiet){
  const node = DK.node, turn = DK.turn;
  try{
    const answer = await dockerRun(node, "check", t("fleet.checking"), "check", {});
    const found = {containers:asRecord(answer.info.containers)};
    if(turn === DK.turn){ DK.check = found; DK.checkedAt = Date.now(); }
    if(!quiet){
      const behind = Object.values(found.containers)
        .filter((state) => state === "outdated" || state === "pulled").length;
      dockerSay(node, behind ? t("fleet.to_update", {count: behind})
                             : t("fleet.up_to_date"), behind ? "warn" : "ok");
    }
  }catch(error){ if(!quiet) dockerSay(node, String(error.message || error), "danger"); }
  paintDocker();
}
// Stopping, restarting and removing end something that is running, so each asks,
// with the machine and the thing by name: two machines have a stack called the
// same more often than not.
const DOCKER_ASKS = {
  stop:["fleet.stop_title", "fleet.stop_body", "fleet.stop"],
  restart:["fleet.restart_title", "fleet.restart_body", "fleet.restart"],
  remove:["fleet.remove_title", "fleet.remove_body", "common.remove"],
};
const DOCKER_DONE = {start:"fleet.started", stop:"fleet.stopped", restart:"fleet.restarted", remove:"fleet.removed"};
function dockerAgreed(node, action, name, stack){
  if(!known(DOCKER_ASKS, action)) return true;
  const [title, body, label] = DOCKER_ASKS[action];
  return confirmAction({title:t(title, {name}),
    body:dockerOn(node) + (stack ? '<p class="small">' + say("fleet.in_the_stack", {name: stack}) + "</p>" : "") +
      '<p class="muted small">' + say(body) + "</p>",
    confirmLabel:t(label), danger:true});
}
async function dockerAct(button, node, op, extra, action, name, stack){
  if(!await dockerAgreed(node, action, name, stack)) return;
  return withBusy(button, async () => {
    try{
      await dockerCall(node, op, Object.assign({action}, extra));
      dockerSay(node, known(DOCKER_DONE, action) ? t(DOCKER_DONE[action], {name}) : name, "ok");
    }catch(error){ dockerSay(node, name, "danger", String(error.message || error)); }
    await dockerAgain(node);
  });
}
const stackAct = (name, action, button) => dockerAct(button, DK.node, "stack", {stack:name}, action, name, "");
const containerAct = (data, action, button) =>
  dockerAct(button, DK.node, "act", {id:data.id}, action, data.label || shortId(data.id), data.project);
async function recreateContainer(id, label){
  const node = DK.node;
  const agreed = await confirmAction({title:t("fleet.update_title", {name: label}),
    body:dockerOn(node) + '<p class="small">' + say("fleet.recreate_body") + "</p>",
    confirmLabel:t("fleet.update")});
  if(!agreed) return;
  try{
    const info = (await dockerRun(node, "ct:" + id, t("fleet.updating"), "recreate", {id})).info;
    dockerSay(node, label + ": " + t(info.result === "updated" ? "fleet.updated"
      : info.result === "pinned" ? "fleet.pinned" : "fleet.up_to_date"), "ok");
  }catch(error){ dockerSay(node, label, "danger", String(error.message || error)); }
  await dockerAgain(node);
}
function textDialog(title, sub, text){
  $("modal-title").textContent = title;
  $("modal-body").innerHTML = (sub ? '<p class="muted small mono">' + esc(sub) + "</p>" : "") +
    '<pre class="term" id="dk-text"></pre>' +
    '<div class="btn-row"><button id="dk-text-copy" class="ghost">' + say("common.copy") + "</button></div>";
  // Written as text, never as markup: these are bytes a container or a file chose.
  $("dk-text").textContent = text;
  $("dk-text-copy").addEventListener("click", () => copyText(text));
  $("modal").showModal();
}
async function dockerLogs(id, label){
  const node = DK.node;
  $("modal-title").textContent = t("fleet.logs_2", {id: (label || shortId(id))});
  $("modal-body").innerHTML = '<pre class="term" id="dk-log">' + say("common.loading") + "</pre>" +
    '<div class="btn-row"><button id="dk-log-more" class="ghost">' + say("common.refresh") + "</button></div>";
  $("modal").showModal();
  // This dialog's own box: a slow answer must not land in the one opened after it.
  const box = $("dk-log");
  const read = async () => {
    try{
      const answer = await dockerCall(node, "logs", {id, tail:400});
      box.textContent = answer.text || t("fleet.no_line_yet");
      box.scrollTop = box.scrollHeight;
    }catch(error){ box.textContent = String(error.message || error); }
  };
  $("dk-log-more").addEventListener("click", read);
  await read();
}
async function stackFile(name){
  const node = DK.node;
  try{
    const info = (await dockerCall(node, "stack_file", {stack:name})).info;
    if(node === DK.node) textDialog(name + " · " + t("fleet.compose_file"), info.path || "", asText(info.text));
  }catch(error){ dockerSay(node, String(error.message || error), "danger"); }
}
async function portainerProbe(button){
  const url = $("pt-url").value.trim();
  if(!url){ setMessage("pt-msg", t("fleet.an_address_is_needed"), true); return; }
  const node = DK.node, turn = DK.turn;
  return withBusy(button, async () => {
    try{
      const {info} = await dockerCall(node, "portainer_probe", {url});
      if(turn !== DK.turn) return;
      DK.probe = asFields(info, ["url", "version", "fingerprint"]);
      paintDocker();
    }catch(error){ if(turn === DK.turn) setMessage("pt-msg", String(error.message || error), true); }
  });
}
async function portainerConnect(button){
  const node = DK.node, turn = DK.turn;
  const url = $("pt-url").value.trim();
  const token = $("pt-token").value;
  if(!url || !token){ setMessage("pt-msg", t("fleet.an_address_and_a_token_are_needed"), true); return; }
  const pin = $("pt-pin") && $("pt-pin").checked && DK.probe && DK.probe.url === url
    ? DK.probe.fingerprint : "";
  return withBusy(button, async () => {
    try{
      const answer = await dockerCall(node, "portainer", {url, token, fingerprint:pin});
      dockerSay(node, t("fleet.portainer_connected_environments", {count: answer.items.length}), "ok");
      if(turn !== DK.turn) return;
      // Never echoed back: the token now lives in that node's drawer.
      if($("pt-token")) $("pt-token").value = "";
      DK.probe = null;
      await dockerLoad();
    }catch(error){
      if(turn === DK.turn) setMessage("pt-msg", String(error.message || error), true);
      else dockerSay(node, String(error.message || error), "danger");
    }
  });
}
async function portainerForget(button){
  const node = DK.node;
  const agreed = await confirmAction({title:t("fleet.forget_portainer"),
    body:dockerOn(node) + '<p class="muted small">' + say("fleet.its_stacks_keep_running") + "</p>",
    confirmLabel:t("fleet.forget"), danger:true});
  if(!agreed) return;
  return withBusy(button, async () => {
    try{
      await dockerCall(node, "portainer", {clear:true});
      dockerSay(node, t("fleet.portainer_forgotten"));
    }catch(error){ dockerSay(node, String(error.message || error), "danger"); }
    await dockerAgain(node);
  });
}

// ---- what a new container is made of --------------------------------------------
// Read the way docker reads it, and strictly: a line that is not understood stops
// the whole thing and is shown. The address in front of a port decides who can
// reach the service, so it is never guessed at and never dropped.
const lines = (text) => String(text).split("\n").map((line) => line.trim()).filter(Boolean);
function portAddress(text){
  if(text === undefined) return "";
  if(text.toLowerCase() === "localhost") return "127.0.0.1";
  if(/^\d{1,3}(\.\d{1,3}){3}$/.test(text) && text.split(".").every((part) => Number(part) < 256)) return text;
  const inside = (/^\[([0-9a-f:.]+)\]$/i.exec(text) || [])[1];
  if(!inside || !inside.includes(":")) return null;
  try{ new URL("ws://[" + inside + "]/"); return inside; }catch(_){ return null; }
}
function parsePorts(text){
  const ports = [], bad = [], seen = new Set();
  for(const line of lines(text)){
    const read = /^(?:(\[[^\]]+\]|[^:\s]+):)?(\d{1,5}):(\d{1,5})(?:[/:](tcp|udp))?$/i.exec(line);
    const address = read ? portAddress(read[1]) : null;
    const host = read ? Number(read[2]) : 0, container = read ? Number(read[3]) : 0;
    const proto = ((read && read[4]) || "tcp").toLowerCase();
    const fits = (port) => port >= 1 && port <= 65535;
    // One entry for each port of the container is all a machine keeps, so a second
    // one is said here rather than lost there.
    if(address === null || !fits(host) || !fits(container) || seen.has(container + proto) ||
       ports.length >= 32){ bad.push(line); continue; }
    seen.add(container + proto);
    ports.push(address ? {host, container, proto, address} : {host, container, proto});
  }
  return {ports, bad};
}
function parseVolumes(text){
  const volumes = [], bad = [];
  for(const line of lines(text)){
    const read = /^(\/[^:]{0,511}|[A-Za-z0-9][\w.-]{0,127}):(\/[^:]{0,511})(?::(ro|rw))?$/.exec(line);
    if(!read || volumes.length >= 32) bad.push(line);
    else volumes.push({host:read[1], container:read[2], ro:read[3] === "ro"});
  }
  return {volumes, bad};
}
function parseVariables(text){
  const env = {}, bad = [];
  for(const line of lines(text)){
    const read = /^([A-Za-z_][A-Za-z0-9_]{0,63})=(.{0,1024})$/.exec(line);
    if(!read || Object.keys(env).length >= 64) bad.push(line); else env[read[1]] = read[2];
  }
  return {env, bad};
}
// Who will be able to reach each port, in words, before anything is started.
function exposureHTML(ports, machine){
  return ports.map((port) => {
    const near = /^127\.|^::1$/.test(port.address || ""), all = !port.address || /^(0\.0\.0\.0|::)$/.test(port.address);
    const what = {port: port.host + "/" + port.proto, name: machine, address: port.address || ""};
    return '<span class="' + (near ? "" : "open") + '">' + say(near ? "fleet.port_for_the_machine_only"
      : all ? "fleet.port_for_everyone" : "fleet.port_on_one_address", what) + "</span>";
  }).join("");
}

// ---- a window that waits for its answer -----------------------------------------
// Something is typed, sent, and takes minutes. The window stays until the machine
// has said how it went: closed before, a refusal had nowhere to be read and took
// what was typed with it. Closed by hand, it goes on, and the end is a toast; what
// was typed is kept until it has succeeded (`DRAFTS`), in this page only.
const DRAFTS = {};
function keepDraft(kind, node, ids){
  const held = DRAFTS[kind + node] || {};
  ids.forEach((id) => { if(held[id] !== undefined) $(id).value = held[id]; });
  return {
    save(){ DRAFTS[kind + node] = Object.fromEntries(ids.map((id) => [id, $(id).value])); },
    drop(){ delete DRAFTS[kind + node]; },
  };
}
async function waitHere(node, note, draft, work, done){
  const here = () => note.isConnected && $("modal").open;
  draft.save();
  setMessage(note.id, t("fleet.in_progress"));
  let problem = "";
  try{ await work(); }catch(error){ problem = String(error.message || error); }
  if(!problem){
    draft.drop();
    if(here()) $("modal").close();
    dockerSay(node, done, "ok");
  }else if(here()) setMessage(note.id, problem, true);
  else dockerSay(node, t("fleet.failed"), "danger", problem);
  await dockerAgain(node);
}

function runDialog(){
  const node = DK.node;
  const area = (id, key, hint, rows, sample) => '<label class="field"><span>' + say(key) + "</span>" +
    '<textarea id="' + id + '" class="mono" rows="' + rows + '" placeholder="' + sample +
    '" spellcheck="false"></textarea><span class="hint">' + say(hint) + "</span></label>";
  $("modal-title").textContent = t("fleet.run_a_container");
  $("modal-body").innerHTML = dockerOn(node) +
    '<label class="field"><span>' + say("fleet.image") + '</span><input id="rn-image" class="mono" ' +
    'placeholder="ghcr.io/owner/image:tag" autocomplete="off" spellcheck="false"></label>' +
    '<label class="field"><span>' + say("fleet.name") + '</span><input id="rn-name" class="mono" ' +
    'autocomplete="off" spellcheck="false"></label>' +
    area("rn-ports", "fleet.ports", "fleet.ports_hint", 2, "127.0.0.1:8080:80") +
    '<div id="rn-exposed" class="exposed"></div>' +
    '<details class="fold"><summary>' + say("console.more") + '</summary><div class="stack">' +
    area("rn-vols", "fleet.volumes", "fleet.host_path_or_volume_name_container", 2, "/srv/data:/data") +
    area("rn-env", "fleet.environment", "fleet.key_value_one_per_line", 3, "TZ=Europe/Paris") +
    '<label class="field"><span>' + say("fleet.restart_policy") + '</span><select id="rn-restart">' +
    [["unless-stopped", "fleet.unless_stopped"], ["always", "fleet.always"], ["on-failure", "fleet.on_failure"],
     ["no", "fleet.never_restart"]].map(([value, key]) =>
      '<option value="' + value + '">' + say(key) + "</option>").join("") + "</select></label></div></details>" +
    '<div class="btn-row"><button id="rn-go" class="primary">' + say("fleet.run") + "</button>" +
    '<button id="rn-no">' + say("common.cancel") + '</button></div><p id="rn-msg" class="msg"></p>';
  const draft = keepDraft("run", node, ["rn-image", "rn-name", "rn-ports", "rn-vols", "rn-env", "rn-restart"]);
  const exposed = () => {
    const {ports, bad} = parsePorts($("rn-ports").value);
    setHTML("rn-exposed", exposureHTML(ports, machineName(node)) + (bad.length
      ? '<span class="open">' + say("fleet.not_understood", {text: bad.join(" · ")}) + "</span>" : ""));
  };
  const typed = $("rn-ports");
  typed.addEventListener("input", exposed);
  exposed();
  $("rn-go").addEventListener("click", (event) => withBusy(event.target, async () => {
    const image = $("rn-image").value.trim(), name = $("rn-name").value.trim();
    if(!image){ setMessage("rn-msg", t("fleet.an_image_is_required"), true); return; }
    const {ports, bad} = parsePorts($("rn-ports").value);
    const read = parseVolumes($("rn-vols").value), vars = parseVariables($("rn-env").value);
    const wrong = bad.concat(read.bad, vars.bad);
    if(wrong.length){ setMessage("rn-msg", t("fleet.not_understood", {text: wrong.join(" · ")}), true); return; }
    const spec = {name, image, ports, volumes:read.volumes, env:vars.env, restart:$("rn-restart").value};
    await waitHere(node, $("rn-msg"), draft,
      () => dockerRun(node, "run", t("fleet.in_progress"), "deploy", {spec}), t("fleet.is_running", {image}));
  }));
  $("rn-no").addEventListener("click", () => $("modal").close());
  $("modal").showModal();
  $("rn-image").focus();
}

function stackDialog(){
  const node = DK.node;
  const connected = !!(DK.overview && DK.overview.portainer && DK.overview.portainer.connected);
  const compose = !!(DK.overview && DK.overview.compose);
  $("modal-title").textContent = t("fleet.deploy_a_stack");
  $("modal-body").innerHTML = dockerOn(node) +
    (connected ? '<div class="segmented" role="group" aria-label="' + say("fleet.deployed_by") + '">' +
      '<button data-sk-through="compose" aria-selected="' + (compose ? "true" : "false") +
      '"' + (compose ? "" : " disabled") + ">Compose</button>" +
      '<button data-sk-through="portainer" aria-selected="' + (compose ? "false" : "true") +
      '">Portainer</button></div>' : "") +
    '<label class="field"><span>' + say("fleet.name") + '</span><input id="sk-name" class="mono" ' +
    'autocomplete="off" spellcheck="false">' +
    '<span class="hint">' + say("fleet.lowercase_letters_digits_and") + "</span></label>" +
    '<label class="field"><span translate="no">docker-compose.yml</span>' +
    '<textarea id="sk-body" class="mono" rows="14" spellcheck="false" ' +
    'placeholder="services:&#10;  web:&#10;    image: nginx:alpine"></textarea></label>' +
    '<div class="btn-row"><button id="sk-go" class="primary">' + say("fleet.deploy") + "</button>" +
    '<button id="sk-no">' + say("common.cancel") + '</button></div><p id="sk-msg" class="msg"></p>';
  const draft = keepDraft("stack", node, ["sk-name", "sk-body"]);
  let through = connected && !compose ? "portainer" : "compose";
  $$("[data-sk-through]").forEach((button) => button.addEventListener("click", () => {
    through = button.dataset.skThrough;
    $$("[data-sk-through]").forEach((one) =>
      one.setAttribute("aria-selected", one === button ? "true" : "false"));
  }));
  if(!compose && !connected)
    setMessage("sk-msg", t("fleet.that_machine_has_no_docker_compose"), true);
  $("sk-go").addEventListener("click", (event) => withBusy(event.target, async () => {
    const name = $("sk-name").value.trim();
    const body = $("sk-body").value;
    if(!/^[a-z0-9][a-z0-9_-]{0,62}$/.test(name) || !body.trim()){
      setMessage("sk-msg", t("fleet.a_lowercase_name_and_a_compose_file"), true); return;
    }
    await waitHere(node, $("sk-msg"), draft,
      () => dockerRun(node, "deploy:" + name, t("fleet.in_progress"), "deploy_stack",
                      {stack:name, compose:body, portainer:through === "portainer"}),
      t("fleet.stack_deployed", {name}));
  }));
  $("sk-no").addEventListener("click", () => $("modal").close());
  $("modal").showModal();
  $("sk-name").focus();
}

// ---- shell -----------------------------------------------------------------
// The emulator, the session driver and the key mapping are shared with the
// full-screen page (`webassets/terminal.py`): one terminal, drawn in two
// places. What is here is this panel's wiring and nothing else.
let TERM_SESSION = null;

async function openShell(){
  const node = $("shell-node").value;
  if(!TERM_SESSION) TERM_SESSION = new ShellSession($("term"), {
    state: (session) => paintShellState(session, $("shell-node"), $("shell-state")),
  });
  if(!node){ TERM_SESSION.say(t("term.no_node_has_granted_a_shell")); return; }
  if(await TERM_SESSION.open(node)) TERM_SESSION.focus();
}

// ---- wiring ----------------------------------------------------------------
document.body.addEventListener("click", async (event) => {
  const button = event.target.closest("button");
  if(!button) return;
  const data = button.dataset;
  if(data.approve) return approveDialog(data.approve);
  if(data.rights) return rightsDialog(data.rights);
  if(data.details) return nodeDialog(data.details);
  if(data.operator) return operatorDialog(data.operator);
  if(data.retry) return withBusy(button, () => retryJob(data.retry));
  if(data.deny){
    const request = asRows(ST.pending_in).find((entry) => entry.id === data.deny);
    const agreed = await confirmAction({title:t("fleet.deny_the_request_of", {name: nameOf(request || {id:data.deny})}),
      body:'<p class="small">' + say("fleet.nothing_is_granted") + "</p>",
      confirmLabel:t("fleet.deny"), danger:true});
    if(!agreed) return;
    const {ok, error} = await ask("/api/fleet/deny", {node:data.deny});
    if(ok) toast(t("fleet.request_denied"), "ok");
    else toast(t("fleet.that_change_was_refused"), "danger", error);
    return poll();
  }
  if(data.revoke){
    const asked = asRows(ST.pending_out).find((entry) => entry.id === data.revoke);
    const held = (ST.managed || []).concat(asRows(ST.operators)).some((entry) => entry && entry.id === data.revoke);
    const waiting = asked && !held, name = asked ? nameOf(asked) : machineName(data.revoke);
    const agreed = await confirmAction({title:t(waiting ? "fleet.cancel_the_request_to" : "fleet.cut_off_title", {name}),
      body:'<p class="small">' + say(waiting ? "fleet.nothing_is_granted" : "fleet.both_ways_end") + "</p>" +
        '<p class="mono tiny muted">' + esc(data.revoke) + "</p>",
      confirmLabel:t(waiting ? "fleet.cancel_the_request" : "fleet.cut_off"), danger:true});
    if(!agreed) return;
    const {ok, error} = await ask("/api/fleet/revoke", {node:data.revoke});
    if(ok) toast(t(waiting ? "fleet.request_cancelled" : "fleet.relationship_revoked", {name}), "ok");
    else toast(t("fleet.that_change_was_refused"), "danger", error);
    return poll();
  }
  if(data.copy) return void copyText(data.copy);
  if(data.invite) return inviteDialog(data.invite);
  if(data.revealPassword) return passwordDialog(data.revealPassword);
  if(data.logs){
    // The machine's own card sends the operator to the panel, filtered to it.
    $("logs-node").value = data.logs;
    ROUTER.go("logs");
    refreshLogs();
    return;
  }
  if(data.status) return withBusy(button, () => askStatus(data.status));
  if(data.update) return updateMachine(data.update);
  if(data.scan) return scanThere(data.scan);
  if(data.shell) return shellOn(data.shell);
  if(data.docker) return dockerOpen(data.docker);
  if(data.groups) return nodeGroupsDialog(data.groups);
  if(data.groupEdit) return groupDialog(data.groupEdit);
  if(data.groupUpdate){
    const group = (ST.groups || []).find((entry) => entry.name === data.groupUpdate);
    const agreed = await confirmAction({title:t("fleet.update_title", {name: data.groupUpdate}),
      body:'<p class="small">' + esc(((group && group.nodes) || []).map(machineName).join(", ")) + "</p>" +
        '<p class="muted small">' + say("fleet.an_update_takes_minutes") + "</p>",
      confirmLabel:t("fleet.update")});
    if(!agreed) return;
    const {ok, data:said, error} = await ask("/api/fleet/update-group", {group:data.groupUpdate});
    const started = asTexts(said.started).length || asRows(said.started).length;
    if(ok) toast(t("fleet.update_started_on_nodes", {count: started}), started ? "ok" : "warn");
    else toast(error, "danger");
    return poll();
  }
});
// ---- one machine, one act ---------------------------------------------------------
async function askStatus(id){
  const {ok, error} = await ask("/api/fleet/status", {node:id}, t("fleet.that_machine_could_not_be_asked"));
  if(!ok) toast(machineName(id), "danger", error);
  poll();
}
async function updateMachine(id){
  const node = (ST.managed || []).find((entry) => entry.id === id);
  const name = machineName(id);
  const agreed = await confirmAction({title:t("fleet.update_title", {name}),
    body:'<p class="small">' + say("fleet.an_update_takes_minutes") + "</p>" + (node ? stacksLine(node) : ""),
    confirmLabel:t("fleet.update")});
  if(!agreed) return;
  const {ok, error} = await ask("/api/fleet/update", {node:id});
  if(ok) toast(t("fleet.update_started_on", {name})); else toast(name, "danger", error);
  poll();
}
function scanThere(id){
  $("scan-from").value = id;
  scanFromChanged();
  ROUTER.go("deploy");
  return runScan();
}
async function shellOn(id){
  ROUTER.go("shell");
  if(TERM_SESSION && TERM_SESSION.node === id) return TERM_SESSION.focus();
  if(!await switchShell(TERM_SESSION, $("shell-node"), id)) return;
  return openShell();
}
function dockerOpen(id){
  dockerPick(id);
  ROUTER.go("docker");
  return dockerLoad();
}
// ---- an invitation minted by somebody else ---------------------------------
// The node that will honour the invitation is the one that mints it, so this is
// an ask, not a local action: it goes over the mesh, that node checks the
// `invite` right, and what comes back is a live single-use code.
//
// Shown once. The console holds it until the page collects it and then forgets
// it — a code re-served to every poll is a code sitting on the screen of
// whoever opens this page next.
const INVITE_WINDOWS = [["300", t("fleet.five_minutes")], ["3600", t("fleet.one_hour")]];

function inviteDialog(id){
  const who = managedLabel(id);
  $("modal-title").textContent = t("fleet.invite_somebody_to_s_mesh", {who});
  $("modal-body").innerHTML =
    '<p class="muted small">' + say("fleet.one_person_joins_through", {who}) + "</p>" +
    '<label class="field"><span>' + say("fleet.stays_live_for") + '</span><select id="inv-ttl">' +
    INVITE_WINDOWS.map((pair) => '<option value="' + pair[0] + '">' + esc(pair[1]) +
      "</option>").join("") + "</select></label>" +
    '<div class="btn-row"><button id="inv-go" class="primary">' + say("fleet.create") + "</button>" +
    '<button id="inv-no">' + say("common.cancel") + "</button></div>" +
    '<p id="inv-msg" class="msg"></p><div id="inv-out"></div>';
  $("modal").showModal();
  $("inv-no").addEventListener("click", () => $("modal").close());
  $("inv-go").addEventListener("click", (event) => withBusy(event.target, async () => {
    setMessage("inv-msg", t("fleet.asking", {who}));
    // Always scannable when that node can manage it: one invitation carries
    // both routes in, and a node with neither answers with the code alone
    // rather than refusing.
    const {ok, data, error} = await ask("/api/fleet/invite",
      {node:id, ttl:parseInt($("inv-ttl").value, 10) || 300, ticket:true},
      t("fleet.that_request_was_refused"));
    if(!ok){ setMessage("inv-msg", error, true); return; }
    setMessage("inv-msg", "");
    $("inv-out").innerHTML = inviteHTML(data);
  }));
}

function inviteHTML(invite){
  const uris = (invite.uris || []).map((uri) =>
    '<div class="mono tiny truncate">' + esc(uri) + "</div>").join("");
  const line = (text) => '<div class="copyable"><code class="mono">' + esc(text) +
    '</code><button class="sm" data-copy="' + esc(text) + '">' + say("common.copy") + "</button></div>";
  return '<div class="notice warn">' + say("fleet.note_it_now") + "</div>" +
    line(invite.code) + (invite.ticket ? line(invite.ticket) : "") +
    qrHTML(invite.qr_svg) +
    (uris ? '<p class="small muted">' + say("fleet.reachable_at") + "</p>" + uris : "");
}

// The console's description of a node, in fleet's own sheet: the same view, so
// a machine looks the same whether it is being managed or being talked to. The
// fleet button is dropped — you are already here.
function nodeDialog(id){
  $("modal-title").textContent = machineName(id);
  $("modal-body").innerHTML = '<div id="fleet-node-view"></div>';
  $("modal").showModal();
  return NODEVIEW.mount("fleet-node-view", id, {
    local:true,
    hide:["fleet"],
    onGone(){ $("modal").close(); poll(); },
  });
}
$("add-open").addEventListener("click", addDialog);
$("modal-close").addEventListener("click", () => $("modal").close());
$("scan-from").addEventListener("change", scanFromChanged);
$("scan-btn").addEventListener("click", runScan);
$("key-add").addEventListener("click", () => $("key-file").click());
$("key-file").addEventListener("change", (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  uploadKey(file);
});
$("key-del").addEventListener("click", removeKey);
$("ssh-key").addEventListener("change", paintKeys);
// ---- docker & groups wiring -------------------------------------------------

$("group-new").addEventListener("click", () => groupDialog(""));
$("dk-node").addEventListener("change", () => {
  dockerPick($("dk-node").value);
  dockerLoad();
});
$("dk-refresh").addEventListener("click", (event) => withBusy(event.target, async () => {
  DK.images = null; DK.volumes = null; DK.networks = null;
  await dockerLoad();
}));
// Read when the panel is opened, not on every poll: this is a round trip to
// somebody else's machine, and a tab nobody is looking at should cost nothing.
ROUTER.onChange = (section, sub) => {
  if(section === "docker" && DK.node){
    if(DK.overview === null) dockerLoad(); else dockerLoadTab(sub);
  }
  if(section === "logs") refreshLogs();
  // The section being read is never behind a closed fold; on a phone the fold is a
  // menu over the page, so it goes once something in it was chosen.
  const tools = $("nav-tools");
  tools.open = matchMedia("(max-width:900px)").matches ? false
    : tools.open || !!tools.querySelector('[data-tab="' + section + '"]');
};
$("panel-docker").addEventListener("click", (event) => {
  const scope = event.target.closest("[data-dk-scope]");
  if(scope){ DK.scope = scope.dataset.dkScope; paintDocker(); return; }
  const button = event.target.closest("[data-dk]");
  if(!button) return;
  const data = button.dataset;
  const act = {
    update: () => updateStack(DK.node, stackByName(data.stack)),
    stack: () => stackAct(data.stack, data.action, button),
    file: () => stackFile(data.stack),
    output: () => {
      const result = DK.results[dkOn(DK.node, data.stack)];
      if(result) textDialog(data.stack + " · " + t("fleet.update"), "", result.output || result.text);
    },
    logs: () => dockerLogs(data.id, data.label),
    act: () => containerAct(data, data.action, button),
    remove: () => containerAct(data, "remove", button),
    recreate: () => recreateContainer(data.id, data.label),
    rmi: () => removeImage(data.image, button),
    "pt-probe": () => portainerProbe(button),
    "pt-connect": () => portainerConnect(button),
    "pt-forget": () => portainerForget(button),
  }[data.dk];
  if(act) act();
});
// The switch that decides what Update also brings up. Written the moment it
// changes, because a preference that needs a second button to save it is one
// that is routinely lost.
$("panel-docker").addEventListener("change", (event) => {
  const box = event.target.closest("[data-dk-pick]");
  if(box) chooseStack(DK.node, box.dataset.dkPick, box.checked);
});
$("dk-stack-filter").addEventListener("input", paintDocker);
$("dk-ct-filter").addEventListener("input", paintDocker);
$("dk-check").addEventListener("click", () => checkUpdates(false));
$("dk-update-all").addEventListener("click", updateAll);
$("dk-stack-new").addEventListener("click", () => stackDialog());
$("dk-container-new").addEventListener("click", () => runDialog());
$("dk-pull-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const image = $("dk-pull").value.trim();
  if(!image) return;
  $("dk-pull").value = "";
  const node = DK.node;
  toast(t("fleet.pulling", {image}));
  try{
    const info = (await dockerRun(node, "pull", t("fleet.pulling", {image}), "pull", {image})).info;
    dockerSay(node, t("fleet.pulled", {image: (info.image || image)}), "ok");
  }catch(error){ dockerSay(node, String(error.message || error), "danger"); }
  if(node === DK.node) await dockerLoadTab("images", true);
});
async function removeImage(image, button){
  const node = DK.node;
  const agreed = await confirmAction({title:t("fleet.remove_title", {name: image}),
    body:dockerOn(node) + '<p class="muted small">' + say("fleet.the_daemon_refuses_while_a_container") + "</p>",
    confirmLabel:t("common.remove"), danger:true});
  if(!agreed) return;
  return withBusy(button, async () => {
    try{
      await dockerCall(node, "remove_image", {image});
      dockerSay(node, t("fleet.removed", {name: image}), "ok");
    }catch(error){ dockerSay(node, String(error.message || error), "danger"); }
    if(node === DK.node) await dockerLoadTab("images", true);
  });
}

$("ssh-sudo").addEventListener("change", syncSudoFields);
$("deploy-btn").addEventListener("click", deploy);
$("shell-open").addEventListener("click", openShell);
$("shell-node").addEventListener("change", () =>
  switchShell(TERM_SESSION, $("shell-node"), $("shell-node").value));
$("shell-full").addEventListener("click", () => {
  // A tab, never a window: this button exists because a terminal in a panel is
  // a terminal in a box, and a 700px pop-up is the same box with a title bar.
  // `node` is the shell's target. The node this page is *driving*, when it
  // follows one, travels beside it as `ctx` — a different question, and a
  // claim the terminal checks against this console before believing.
  const node = $("shell-node").value;
  const query = [];
  if(node) query.push("node=" + encodeURIComponent(node));
  if(CONTEXT.node && CONTEXT.caps.includes("full"))
    query.push("ctx=" + encodeURIComponent(CONTEXT.node));
  window.open("/term" + (query.length ? "?" + query.join("&") : ""),
              "_blank", "noopener");
});
$("shell-kill").addEventListener("click", async () => {
  if(TERM_SESSION) await TERM_SESSION.stop();
});
$("term-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const line = $("term-in").value;
  $("term-in").value = "";
  // A return, as Enter sends: a line feed is not what a raw-mode program reads
  // as the end of a line.
  if(TERM_SESSION) await TERM_SESSION.typed(pasteText(line) + "\r", true);
});
// Keystrokes, the clipboard and the pointer are the session's own (see
// `ShellSession.bind`): one keyboard path for both places a shell is drawn, so
// a key that works in the full-screen terminal works here too.
// The panel changes size without the window moving — a tab switch, a rail
// folding away — and a pty told the old size draws every box to the wrong
// place. So the element is watched, not the window.
if(window.ResizeObserver){
  new ResizeObserver(debounce(() => {
    if(TERM_SESSION) TERM_SESSION.fit();
  }, 150)).observe($("term"));
}

[[t("fleet.nodes_you_control"), "nodes"], [t("fleet.who_controls_this_node"), "access"],
 [t("fleet.discover_deploy"), "deploy"], ["Docker", "docker"], [t("term.terminal"), "shell"],
 [t("fleet.logs"), "logs"], [t("fleet.activity"), "activity"],
].forEach(([label, section]) => PALETTE.add(label, "Fleet", () => ROUTER.go(section)));
PALETTE.add(t("fleet.request_access_to_a_node"), "Fleet", addDialog);
PALETTE.add(t("common.theme"), "Fleet", () => THEME.toggle());
PALETTE.add(t("fleet.back_to_console"), "Fleet", () => { window.location = "/"; });
$("palette-open").addEventListener("click", () => PALETTE.open());
$("more-search").addEventListener("click", () => PALETTE.open());
$("notif-clear").addEventListener("click", () => markNotifRead());
$("notif-list").addEventListener("click", (event) => {
  const row = event.target.closest("[data-notif-tab]");
  if(row) ROUTER.go(row.dataset.notifTab);
});

// ---- auth and boot ---------------------------------------------------------
async function enter(token){
  const headers = {};
  if(token) headers.Authorization = "Bearer " + token;
  const response = await fetch("/api/fleet/state?since=0", {headers});
  if(!response.ok) return false;
  if(token) SESSION.set(token);
  $("login").classList.add("hidden");
  $("shell").classList.remove("hidden");
  mountShell();
  CONTEXT.confirm();
  // No handler passed: the one set beside the panels is the handler, and a
  // fresh one here would replace it.
  ROUTER.start();
  await poll();
  await loadKeys();
  // The interval in the top bar drives this page too. It used to be markup with
  // nothing behind it while the page polled at a rate of its own — a control
  // that does nothing is worse than no control.
  REFRESH.mount(poll);
  if(TERM_SESSION) TERM_SESSION.resume();
  return true;
}
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  setMessage("err", "");
  await withBusy(event.submitter || $("login-form").querySelector("button"), async () => {
    const {token, error} = await signIn($("password").value);
    if(!token){ setMessage("err", error, true); return; }
    $("password").value = "";
    try{ await enter(token); }
    catch(_){ setMessage("err", t("login.unreachable"), true); }
  });
});
(function boot(){
  let token = null;
  try{ token = sessionStorage.getItem("nmesh_token"); }catch(_){}
  enter(token).then((ok) => { if(!ok) $("login").classList.remove("hidden"); });
})();
"""
