"""
The invitation block, whole and by itself: making an invitation and using one,
connecting two nodes by hand, and the codes and certificates underneath. What
stands around it (the choice between inviting and joining) is in
`console_machines.py`; nothing outside this file reaches into it except by the
ids it carries.
"""

HTML = """        <p class="eyebrow" data-i18n="console.one_invitation_both_ways_round">One invitation, both ways round</p>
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
"""

JS = r"""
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
"""
