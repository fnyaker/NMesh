"""
Advanced, Diagnostics: what this node carries, what it is doing, what it sends
and receives, and its log.
"""

HTML = """        <div id="metrics" class="stats"></div>
        <article class="card">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.throughput">Throughput</h2>
            <div class="sub" data-i18n="console.nmesh_packet_bytes_excluding">NMesh packet bytes, excluding transport overhead</div></div></div>
          <div class="card-body">
            <canvas id="chart" height="240" role="img" aria-label="Inbound and outbound bytes per second" data-i18n-attr="aria-label:console.inbound_and_outbound_bytes_per"></canvas>
            <div class="chart-legend small">
              <span class="row"><i class="dot in"></i><span data-i18n="console.received">Received</span> <b id="rate-in" class="num"></b></span>
              <span class="row"><i class="dot out"></i><span data-i18n="console.sent">Sent</span> <b id="rate-out" class="num"></b></span>
              <span class="row muted"><span data-i18n="console.peak">Peak</span> <b id="chart-peak" class="num"></b></span>
            </div>
          </div>
        </article>
        <article id="feed-card" class="card" hidden>
          <div class="card-head"><div class="grow"><h2 data-i18n="console.happening_now">Happening now</h2>
            <div class="sub" data-i18n="console.the_last_things_this_node_did_or_was">The last things this machine did, or was told</div></div></div>
          <div class="card-body"><ul id="feed-list" class="feed"></ul></div>
        </article>
        <article class="card" data-part="tasks">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.what_is_running">What is running</h2>
            <div class="sub" data-i18n="console.every_background_job_this_node_keeps">Every background task this machine keeps, and what wakes it</div></div>
            <span id="activity-pill" class="badge"></span></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.what_is_running_what">Each background task, how often it ran, and what it is waiting for.</p>
            <div class="table-wrap">
              <table><thead><tr><th data-i18n="console.job">Task</th><th data-i18n="console.does">Does</th><th data-i18n="console.wakes_on">Wakes on</th>
                <th class="num" data-i18n="console.passes">Passes</th><th class="num" data-i18n="console.idle">Idle</th></tr></thead>
                <tbody id="activity-rows"></tbody></table>
            </div>
            <p id="activity-empty" class="empty" hidden data-i18n="console.nothing_registered_the_node_is_not">No task — the program is not started.</p>
          </div>
        </article>
        <article class="card" data-part="trace">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.protocol_trace">Packet trace</h2>
            <div class="sub" data-i18n="console.what_this_node_actually_sends_and">What this machine actually sends and receives, by message type</div></div>
            <span id="trace-pill" class="badge"></span></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.trace_what">Records the type, size and destination of each packet, never its content. It stays in memory and stops by itself.</p>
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
        <article class="card" data-part="logs">
          <div class="card-head"><div class="grow"><h2 data-i18n="console.log_heading">Log</h2>
            <div class="sub" data-i18n="console.what_this_node_says_about_itself">What this machine says about itself — kept only while somebody asks</div></div>
            <span id="nlog-pill" class="badge"></span></div>
          <div class="card-body">
            <p class="muted small" data-i18n="console.nothing_is_kept_until_it_is_started">Nothing is kept until recording starts, and what was kept is dropped when nobody needs it any more: an operator here, a running trace, or a console following this log from elsewhere. It stays in memory only, compressed, and never takes more than the size below.</p>
            <div class="toolbar">
              <button id="nlog-start" class="primary" data-i18n="console.start_recording">Start recording</button>
              <button id="nlog-stop" data-i18n="console.stop">Stop</button>
              <label class="field narrow"><span data-i18n="console.size_mb">Size, MB</span>
                <input id="nlog-size" type="number" min="1" max="512" step="1" aria-label="Memory for the log, in megabytes" data-i18n-attr="aria-label:console.ring_size_in_megabytes"></label>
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
              <button id="nlog-follow" data-i18n="console.pause">Pause</button>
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
"""

JS = r"""
// ---- what just happened ----------------------------------------------------
// A few lines, from a bounded ring the node keeps (`activity.py`), written where
// it already knows something happened — a link, a refusal, a release — never per
// packet, and repeats coalesce onto one row so a peer that flaps twice a second
// cannot push everything else out of view. Hidden while empty.
function paintFeed(state){
  const rows = (state.recent || []).slice(0, 8);
  const card = $("feed-card");
  if(card) card.hidden = rows.length === 0;
  if(!rows.length) return;
  const now = state.server_time || (Date.now() / 1000);
  setHTML("feed-list", rows.map((row) =>
    '<li><i class="k ' + esc(row.kind) + '"></i>' +
    '<span class="when">' + esc(fmtDuration(Math.max(0, now - row.at))) + '</span>' +
    '<span class="what">' + esc(saidIn(row, "text")) + "</span>" +
    (row.count > 1 ? '<span class="n">&times;' + esc(String(row.count)) + "</span>" : "") +
    "</li>").join(""));
}
function paintMetrics(state){
  const load = state.load || {}, total = state.total || {};
  const rates = state._rates || RATE_NOW;
  paintStats("metrics", [
    ["nodes", t("console.connected_machines"), state.node_count || 0],
    ["links", t("console.links"), state.link_count || 0],
    ["known", t("console.known_machines"), state.routing_size || 0],
    ["sessions", t("console.encrypted_sessions"), (state.e2e_sessions || []).length],
    // Of what left this node, how much was somebody else's. Relaying is the
    // one thing a node spends bandwidth on with nothing of its own to show for
    // it, and it was indistinguishable from its own traffic in every number
    // here. CPU and memory are this **process**, not the machine.
    ["relayed", t("console.relayed_for_others"), fmtBytes(total.bytes_relayed || 0)],
    ["cpu", t("console.cpu_of_this_node"), load.cpu_percent == null ? "—" : Math.round(load.cpu_percent) + "%"],
    ["memory", t("console.memory_of_this_node"), fmtBytes(load.rss_bytes)],
  ]);
  $("rate-in").textContent = fmtRate(rates.inbound);
  $("rate-out").textContent = fmtRate(rates.outbound);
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
    context.fillText(t("console.now"), width, height - 3);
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
// Who is running, by name. The node keeps these counters anyway (`activity.py`)
// and this only renders them — sorted busiest first there, so the order does not
// reshuffle under a reader between two ticks.
function paintActivity(state){
  const jobs = state.activity || [];
  $("activity-pill").textContent = jobs.length ? t("console.jobs_count", {count: jobs.length}) : "";
  $("activity-empty").hidden = jobs.length > 0;
  setHTML("activity-rows", jobs.map((job) =>
    "<tr><td><code>" + esc(job.name) + "</code></td>" +
    '<td class="muted small">' + esc(wordsOr("job." + keyPart(job.name), job.what)) + "</td>" +
    '<td class="muted small">' + esc(wordsOr("job_wakes." + keyPart(job.name), job.wakes_on)) + "</td>" +
    '<td class="num">' + esc(String(job.runs)) + "</td>" +
    '<td class="num muted">' + esc(job.idle_for == null ? t("console.never")
      : fmtDuration(job.idle_for)) + "</td></tr>").join(""));
}
// ---- protocol trace --------------------------------------------------------
// Polled only while it is recording: a diagnostic that keeps asking questions
// when nobody is looking is just more traffic to explain.
let TRACE_POLL = null;
function paintTrace(data){
  const status = data.status || {}, summary = data.summary || {};
  const pill = $("trace-pill");
  pill.textContent = t(status.running ? "console.recording"
    : status.events ? "console.stopped" : "console.off");
  pill.className = "badge " + (status.running ? "ok" : "");
  $("trace-start").disabled = !!status.running;
  $("trace-stop").disabled = !status.running;
  const bits = Number(summary.bits_per_second) || 0;
  const rate = bits >= 1000 ? (bits / 1000).toFixed(1) + " kbit/s" : bits.toFixed(0) + " bit/s";
  setMessage("trace-status", status.events
    ? [t("console.trace_seen", {count: status.events, seconds: summary.window_seconds, rate}),
       status.dropped ? t("console.trace_dropped", {count: status.dropped}) : "",
       status.running ? t("console.trace_left", {duration: fmtDuration(status.seconds_left)}) : ""]
        .filter(Boolean).join(" ")
    : t(status.running ? "console.trace_nothing_yet" : "console.not_recording"));
  const rows = summary.rows || [];
  setHTML("trace-summary", rows.length ? rows.map((row) =>
    "<tr><td>" + (row.direction === "in" ? "← " : "→ ") + esc(row.type) + "</td>" +
    '<td class="num">' + esc(row.packets) + "</td>" +
    '<td class="num">' + esc(fmtBytes(row.bytes)) + "</td>" +
    '<td class="num">' + esc(fmtRate(row.bytes_per_second)) + "</td></tr>").join("")
    : spanRow(4, emptyHTML(t("console.nothing_recorded"), t("console.nothing_recorded_what"))));
}
// Followed for as long as it records and is on screen, whichever page started
// it: opening the screen again picks it up, leaving it stops asking.
async function loadTrace(){
  const at = CONTEXT.epoch;
  try{
    const data = await CHANNEL.call("trace.status");
    paintTrace(data);
    stopTracePolling();
    if(data.status && data.status.running && ON_SHOW === SCREENS["advanced/diagnostics"])
      TRACE_POLL = setTimeout(loadTrace, 2000);
  }catch(_){ if(CONTEXT.epoch === at) stopTracePolling(); }
}
function stopTracePolling(){ if(TRACE_POLL){ clearTimeout(TRACE_POLL); TRACE_POLL = null; } }
async function traceAction(action, extra){
  if(await runQuietly("trace.set", Object.assign({action}, extra || {}),
                      "trace-status", t("console.trace_command_failed"))) await loadTrace();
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
const NLOG_HOLDERS = {operator:"console.held_by_operator", trace:"console.held_by_trace",
                      watch:"console.held_by_watch"};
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
      this.note(data.more ? t("console.older_lines_kept") : "");
    }catch(error){
      if(isStale(error)) return;
      this.note(isRefused(error) ? error.message : t("console.the_log_could_not_be_read"), true);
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
        this.gap(t("console.log_restarted"));
      else if(data.lost)
        this.gap(t("console.log_lost", {count: data.lost}));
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
      this.paintLive(t("console.not_answering"));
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
      if(!isStale(error)) this.paintLive(t("console.not_answering"));
    }
  },

  paintStatus(status){
    const holders = status.held_by || [];
    const mine = holders.includes("operator");
    const pill = $("nlog-pill");
    pill.textContent = t(status.running ? "console.recording" : "console.off");
    pill.className = "badge " + (status.running ? "ok" : "");
    if(document.activeElement !== $("nlog-size"))
      $("nlog-size").value = Math.max(1, Math.round(status.megabytes || 8));
    $("nlog-start").disabled = mine;
    $("nlog-stop").disabled = !mine;
    if(!status.running){
      setMessage("nlog-state", t("console.not_recording_nothing_is_kept_until"));
      return;
    }
    const who = holders.map((name) => NLOG_HOLDERS[name] ? t(NLOG_HOLDERS[name]) : name);
    setMessage("nlog-state", [
      t("console.log_held", {who: who.join(", "), lines: plural(status.records || 0, "line"),
                             used: fmtBytes(status.used_bytes || 0), size: status.megabytes}),
      status.ratio ? t("console.log_ratio", {ratio: status.ratio}) : "",
      status.dropped ? t("console.log_dropped", {older: plural(status.dropped, "older line")}) : "",
      mine ? "" : t("console.log_stop_not_yours")].filter(Boolean).join(" "));
  },

  paintLive(trouble){
    const pill = $("nlog-live");
    if(trouble){ pill.textContent = trouble; pill.className = "badge warn"; return; }
    pill.textContent = t(this.following ? "console.following" : "console.paused");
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
    const [title, detail] = (!this.status || !this.status.running
      ? ["console.not_recording", "console.not_recording_what"]
      : filtered ? ["console.nothing_matches", "console.nothing_matches_filters"]
                 : ["console.nothing_said_yet", "console.nothing_said_yet_what"]).map((key) => t(key));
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
        if(!lines.length){ this.note(t("console.nothing_older_kept")); return; }
        const height = view.scrollHeight;
        const batch = document.createDocumentFragment();
        lines.forEach((line) => batch.appendChild(this.row(line)));
        view.insertBefore(batch, view.firstChild);
        view.scrollTop += view.scrollHeight - height;
        this.note(t(data.more ? "console.older_lines_kept" : "console.oldest_line_kept"));
      }catch(error){
        if(!isStale(error)) this.note(isRefused(error) ? error.message : t("console.the_log_could_not_be_read"), true);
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
      const data = await runQuietly("logs.set", Object.assign({action}, extra || {}),
                                    "nlog-state", t("console.that_did_not_work"));
      if(!data) return;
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
  if(!await confirmHere({title: t("console.clear_log_q"),
      lines: [t("console.what_is_kept_is_dropped_recording")], confirmLabel: t("console.clear")})) return;
  NLOG.act("clear", event.target);
});
$("nlog-follow").addEventListener("click", (event) => {
  NLOG.following = !NLOG.following;
  event.target.textContent = t(NLOG.following ? "console.pause" : "console.follow");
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
SCREENS["advanced/diagnostics"] = {
  paint(state){ paintMetrics(state); drawChart(); paintFeed(state); paintActivity(state); },
  enter(){ loadTrace(); NLOG.enter(); },
  leave(){ stopTracePolling(); NLOG.leave(); },
  forget(){ stopTracePolling(); paintTrace({}); $("trace-status").textContent = ""; NLOG.forget(); },
};
"""
