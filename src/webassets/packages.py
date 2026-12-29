"""
Packages — one search, one detail card, mounted wherever a package appears.

The console used to answer "what can I install?" with two lists. Settings →
Updates printed every publisher that had announced a release and asked the
operator to paste a public key in by hand. Apps → Store printed a gossiped
catalogue of everything anybody had ever published. Both were lists nobody
asked for, and a list is a thing to flood.

This replaces both with a question. You type part of a name, or you open a
node's details and see what *that* machine offers; either way the answer is a
signed record carrying its publisher's key — so pinning is a confirmation of
something that arrived with the thing it signed, not a hex string copied from a
channel nobody can vouch for.

## What the card says, in the order somebody reads it

1. **What is this, and whose is it.** Name, version, publisher — and whether
   this is a publication or somebody saying "this is the release I run".
2. **What it says about itself.** The few signed lines a publisher wrote: the
   only description available before anything is fetched, so it is shown before
   any button.
3. **What else agrees.** How many publishers have signed a package carrying the
   same *code* — documentation excluded, so different release notes do not
   break agreement. Every publisher of it, which is **not** the quorum's
   number: that one counts only the keys this operator chose, and it is printed
   beside the box that spends it. One word over both quantities is how the card
   came to read "2" above a row reading "0 of 1".
4. **What you can do.** Download it to open by hand, install it, watch it. In
   that order, because reading before running is the whole argument for showing
   a download button at all.

The numbers behind all that — who signed it, who holds it, when it was said, how
many publishers agree, how many keys an unattended install waits for — are for
expert mode (``.only-expert``). What stays on the simple card is what it is, what
its author says, whether its key is trusted here, and what can be done.

Mounted by the console (Updates and Apps), by the node view, and served at
``/package#<id>`` for the window or tab an operator may prefer — the same rule
:mod:`.nodeview` follows, and for the same reason: one description of a package,
not four that drift.
"""

from . import ui

# ---------------------------------------------------------------------------
# Styles
# ---------------------------------------------------------------------------

CSS = """
.pkg-search{display:flex;flex-direction:column;gap:var(--s-3)}
.pkg-search .search{max-width:none;width:100%}
.pkg-hits{display:flex;flex-direction:column;gap:var(--s-2)}
.pkg-hit{display:flex;align-items:center;gap:var(--s-3);width:100%;text-align:left;
  padding:var(--s-3);border:1px solid var(--line);border-radius:var(--r-2);
  background:var(--surface);cursor:pointer;min-width:0}
.pkg-hit:hover{border-color:var(--accent);background:var(--surface-2)}
.pkg-hit .grow{min-width:0}
.pkg-hit b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pkg-hit .tiny{color:var(--text-muted)}
.pkg-mark{width:34px;height:34px;flex:none;border-radius:10px;display:grid;
  place-items:center;background:var(--accent-soft);color:var(--accent)}

/* -- the card ----------------------------------------------------------- */
.pkg-card{display:flex;flex-direction:column;gap:var(--s-4);min-width:0}
.pkg-head{display:flex;align-items:flex-start;gap:var(--s-3);min-width:0}
.pkg-title{font-size:var(--fs-xl);font-weight:640;letter-spacing:-.02em;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pkg-sub{display:flex;flex-wrap:wrap;gap:var(--s-2);margin-top:4px}
/* The signed description. A few lines, so it reads as prose rather than as a
   field — and pre-wrap, because whoever wrote it chose where the lines end. */
.pkg-notes{white-space:pre-wrap;font-size:var(--fs-sm);color:var(--text);
  background:var(--surface-2);border:1px solid var(--line);
  border-radius:var(--r-2);padding:var(--s-3);margin:0;max-height:16em;
  overflow:auto}
.pkg-notes.empty{color:var(--text-muted);font-style:italic}
.pkg-facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));
  gap:var(--s-3)}
.pkg-fact{min-width:0}
.pkg-fact .k{font-size:var(--fs-xs);color:var(--text-muted);
  text-transform:uppercase;letter-spacing:.04em}
.pkg-fact .v{font-size:var(--fs-md);font-weight:600;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}
.pkg-actions{display:flex;flex-wrap:wrap;gap:var(--s-2);align-items:center}
.pkg-watch{display:flex;flex-wrap:wrap;gap:var(--s-3);align-items:center;
  padding:var(--s-3);border:1px solid var(--line);border-radius:var(--r-2);
  background:var(--surface-2)}
/* One line, label then box: the label is four words, and as a `.field` it
   wrapped to three lines and pulled the checkboxes out of alignment. */
.pkg-quorum{display:flex;flex-wrap:wrap;align-items:center;gap:var(--s-2);
  font-size:var(--fs-sm);white-space:nowrap}
.pkg-quorum input{width:5em}
/* Every line under the controls takes the whole row. "1 of 2" is short enough
   to sit in the gap beside the last checkbox, where it reads as that
   checkbox's label rather than as the count it is. */
.pkg-watch p{flex:1 0 100%;margin:0}
"""


# ---------------------------------------------------------------------------
# The shared view
# ---------------------------------------------------------------------------

JS = r"""
// ── the package directory ───────────────────────────────────────────────────
// Nothing here lists anything. `search` asks the directory a name, `forNode`
// asks it about one identity, and `card` draws one signed record. Every
// decision — is it trusted, does anything agree with it, may it be installed —
// is made by the node and read off the row: this file renders.

const PACKAGES = {
  // The record last drawn, so the buttons know what they act on without
  // re-reading the address bar — and how it was mounted, so a repaint draws
  // the same card rather than a fresh one with every button back on it.
  current: null,
  opts: {},

  // Every call goes through one of these two, and **neither throws**. A
  // rejected fetch — the console closing a connection, the network going —
  // used to unwind out of `mount`, which had already drawn a skeleton and
  // never drew anything else. "It loads for ever" is what a caller that can
  // throw looks like from the outside.
  async ask(path, method, body){
    try{
      return await apiJson(path, method, body);
    }catch(_){
      return {ok:false, data:{error:t("pkg.console_did_not_answer")}};
    }
  },

  // The control plane, with the same promise.
  async op(name, params){
    try{
      const answer = await CHANNEL.ask(name, params);
      return {ok:answer.ok, data:answer.data,
              error:answer.error || (answer.ok ? "" : t("pkg.refused"))};
    }catch(_){
      return {ok:false, data:{}, error:t("pkg.console_did_not_answer")};
    }
  },

  // Asking what this node already knows and asking the *network* are two
  // operations, not one flag: the second costs a Kademlia round plus a query
  // to every target it finds, and the node gives them different ceilings.
  async search(query, wide){
    const {ok, data} = await this.op(wide ? "packages.lookup" : "packages.search",
                                     {query});
    return ok ? (data.results || []) : [];
  },

  async forNode(id, wide){
    const {ok, data} = await this.op(wide ? "packages.lookup" : "packages.held",
                                     {node:id});
    return ok ? (data.results || []) : [];
  },

  // The record, as the node holds it — never the descriptor it points at. The
  // card draws nothing from the descriptor, and fetching it made opening a
  // package a *job* on a node being driven from elsewhere: up to a minute of
  // the two a remote console may run at once, spent before anything was
  // drawn, and the update check beside it refused for want of a slot.
  // Downloading and installing fetch what they need when they are pressed.
  //
  // Answers `{row}` or `{error}`: "not found" was the only thing a failure
  // could say, whatever had actually gone wrong.
  async read(id){
    const {ok, data, error} = await this.op("packages.entry", {record:id});
    return ok ? {row:data} : {error};
  },

  kindLabel(row){
    return t(row.kind === "core" ? "pkg.program_of_the_machine" : "pkg.app");
  },

  // The one sentence a record makes. "Serves" is not a lesser version of
  // "publishes": both mean the bytes are here and can be had from here, and
  // only one of them also carries the key they were signed with.
  roleLabel(row){
    return t(row.published ? "pkg.published_here" : "pkg.passed_on");
  },

  // A hit is a button: the whole row opens the card, because a row with one
  // link inside it is a row people click everywhere except the link.
  hitHTML(row){
    return '<button class="pkg-hit" data-pkg-open="' + esc(row.id) + '">' +
      '<span class="pkg-mark" aria-hidden="true">' +
        icon(row.kind === "core" ? "server" : "window") + "</span>" +
      '<span class="grow"><b>' + esc(row.name) + "</b>" +
      '<span class="tiny">' + esc(row.version) + " · " +
        esc(this.kindLabel(row)) + '<span class="only-expert"> · ' +
        esc(this.roleLabel(row)) + "</span></span></span>" +
      (row.equivocated ? badge(t("pkg.two_contents_one_version"), "danger") : "") +
      (row.trusted ? badge(t("pkg.trusted_key"), "ok") : "") +
      "</button>";
  },

  hitsHTML(rows, emptyHint){
    if(!rows.length)
      return emptyHTML(t("pkg.nothing_under_that_name"),
                       emptyHint || t("pkg.try_fewer_letters"));
    return '<div class="pkg-hits">' +
      rows.map((row) => this.hitHTML(row)).join("") + "</div>";
  },

  // -- the card ------------------------------------------------------------

  cardHTML(row, options){
    const opts = options || {};
    const badges = [badge(this.kindLabel(row))];
    if(row.trusted) badges.push(badge(t("pkg.trusted_key"), "ok"));
    if(row.mine) badges.push(badge(t("pkg.this_machine")));
    if(row.equivocated) badges.push(badge(t("pkg.two_contents_one_version"), "danger"));
    const facts = [
      [t("pkg.how_it_is_here"), esc(this.roleLabel(row))],
      [t("pkg.signed_by"), row.signer_id
        ? '<code class="inline">' + esc(shortId(row.signer_id)) + "</code>"
        : '<span class="muted">' + esc(t("pkg.not_stated_here")) + "</span>"],
      [t("pkg.held_by"), '<code class="inline">' + esc(shortId(row.node_id)) + "</code>"],
      [t("pkg.announced"), esc(Number.isFinite(row.ts) ? fmtAgo(Date.now() / 1000 - row.ts) : "—")],
      // Every publisher of this same code, forks under another name excluded.
      // Not the quorum's number: that one counts only the keys this operator
      // chose, it lives beside the box that spends it, and calling both of them
      // "agreeing" is how this card came to read 2 above a row reading 0 of 1.
      [t("pkg.publishers_of_this_code"), esc(row.attesters)],
    ];
    return '<div class="pkg-card" data-pkg-id="' + esc(row.id) + '">' +
      '<div class="pkg-head">' +
        '<span class="pkg-mark" aria-hidden="true">' +
          icon(row.kind === "core" ? "server" : "window") + "</span>" +
        '<span class="grow"><div class="pkg-title">' + esc(row.name) +
          ' <span class="muted">' + esc(row.version) + "</span></div>" +
        '<div class="pkg-sub">' + badges.join("") + "</div></span>" +
      "</div>" +
      '<div><p class="eyebrow">' + esc(t("pkg.what_it_says_about_itself")) + "</p>" +
        '<pre class="pkg-notes' + (row.notes ? "" : " empty") + '">' +
          esc(row.notes || t("pkg.no_description")) + "</pre></div>" +
      '<div class="pkg-facts only-expert">' + facts.map(([k, v]) =>
        '<div class="pkg-fact"><div class="k">' + esc(k) + '</div>' +
        '<div class="v">' + v + "</div></div>").join("") + "</div>" +
      this.explainHTML(row) +
      this.actionsHTML(row, opts) +
      this.watchHTML(row, opts) +
      '<p id="pkg-status" class="msg"></p>' +
      "</div>";
  },

  // Why the buttons are what they are. A refusal that does not say what would
  // change it is a refusal somebody works around rather than understands.
  explainHTML(row){
    const said = [];
    if(row.equivocated) said.push('<p class="msg error">' + esc(t("pkg.conflict_explained")) + "</p>");
    const why = !row.published ? "pkg.passed_on_explained"
      : row.trusted ? ""
      : row.kind === "core" ? "pkg.program_needs_the_key" : "pkg.app_needs_no_key";
    if(why) said.push('<p class="muted small">' + esc(t(why)) + "</p>");
    return said.join("");
  },

  // Which of the two acts is the primary one is the whole design here. Nothing
  // signed by an unpinned key may replace this node's program, so for node
  // software the pin *is* the button and Install comes after it. An app needs
  // no pin to be installed by hand — a person pressed it — so Install stays
  // primary and the pin sits beside it, for the operator who wants a version
  // of it to land without being asked.
  actionsHTML(row, opts){
    const buttons = [];
    // Downloading works off any copy: the bytes are content-addressed and the
    // hash was signed, so who hands them over is not a question worth asking.
    // *Which* copy, though, is very much a question — and it used to be an
    // `<a href download>`, a browser navigation, which cannot carry the header
    // saying which node this page is driving. So it always fetched from the
    // machine serving the page, whichever machine the operator was looking at.
    // It is a button on the channel now, like everything else here.
    buttons.push('<button data-pkg-act="download">' + icon("arrowDown") +
      esc(t("pkg.download")) + "</button>");
    const core = row.kind === "core";
    if(core && !row.trusted)
      buttons.push('<button class="primary" data-pkg-act="trust"' +
        (row.published ? "" : " disabled") + ">" + esc(t("pkg.trust_its_key")) + "</button>");
    else
      buttons.push('<button class="primary" data-pkg-act="install">' +
        esc(t("pkg.install")) + "</button>");
    if(!core && row.published && !row.trusted)
      buttons.push('<button data-pkg-act="trust">' + esc(t("pkg.trust_its_key")) + "</button>");
    if(!opts.hideOpen)
      buttons.push('<button data-pkg-act="page">' + esc(t("pkg.open_on_its_own")) + "</button>");
    return '<div class="pkg-actions">' + buttons.join("") + "</div>";
  },

  // The toggle, the two settings it governs, and how far this code already
  // agrees with itself. The state is the node's: `row.subscription` is what it
  // holds for this *package*, so the box is ticked on whichever copy of it an
  // operator opens.
  watchHTML(row, opts){
    if(opts.hideWatch) return "";
    const sub = row.subscription || null;
    const quorum = sub ? sub.quorum : 1;
    const enough = row.agreeing >= row.needed;
    // How far the code is from the number asked for. Shown to everybody while it
    // holds an automatic install back, which is the moment it explains something.
    const waits = !!(sub && sub.auto) && !enough;
    return '<div class="pkg-watch">' +
      '<label class="check"><input type="checkbox" data-pkg-act="watch"' +
        (sub ? " checked" : "") + "><span>" + esc(t("pkg.follow_new_versions")) + "</span></label>" +
      '<label class="check"><input type="checkbox" data-pkg-act="auto"' +
        (sub && sub.auto ? " checked" : "") + (sub ? "" : " disabled") +
        "><span>" + esc(t("pkg.install_them_without_asking")) + "</span></label>" +
      '<label class="pkg-quorum only-expert"><span>' + esc(t("pkg.signing_keys_that_must_agree")) +
        '</span><input type="number" min="1" max="8" data-pkg-act="quorum" value="' +
        esc(quorum) + '"' + (sub ? "" : " disabled") + "></label>" +
      (sub ? '<p class="small' + (waits ? "" : " muted only-expert") + '">' +
        esc(t(waits ? "pkg.keys_agreeing_waits" : "pkg.keys_agreeing",
              {have: row.agreeing, needed: row.needed})) + "</p>" : "") +
      '<p class="muted small only-expert">' + esc(t("pkg.agreement_explained")) + "</p></div>";
  },

  // -- acting on a card ----------------------------------------------------

  async mount(container, id, options){
    const element = typeof container === "string" ? $(container) : container;
    if(!element) return;
    // Kept, because every repaint after this one has to draw the same card:
    // `repaint` took its own options and no caller had any to give, so one
    // press on /package grew the button that opens /package.
    this.opts = options || {};
    setHTML(element, skeletonHTML(3));
    const {row, error} = await this.read(id);
    if(!row){
      setHTML(element, errorHTML(t("pkg.not_found"), error || t("pkg.no_longer_here")));
      return;
    }
    this.current = row;
    setHTML(element, this.cardHTML(row, this.opts));
    // Once per element, like the node view: this runs again on every
    // hashchange, and a second pair of listeners is one press acting twice.
    if(!element.dataset.pkgWired){
      element.dataset.pkgWired = "1";
      element.addEventListener("click", (event) => this.onClick(event, element));
      element.addEventListener("change", (event) => this.onChange(event, element));
    }
  },

  // A press the node refused: the boxes say what it holds, not what was ticked.
  // Written rather than compared — a ticked box is not in the markup, so
  // `setHTML` would find nothing to change.
  takeBack(element){
    element.innerHTML = this.cardHTML(this.current, this.opts);
  },

  async repaint(element){
    if(!this.current) return;
    const {row} = await this.read(this.current.id);
    if(!row) return;
    this.current = row;
    setHTML(element, this.cardHTML(row, this.opts));
  },

  async onClick(event, element){
    const button = event.target.closest("[data-pkg-act]");
    if(!button || button.tagName === "INPUT") return;
    const row = this.current;
    if(!row) return;
    if(button.dataset.pkgAct === "page"){
      openLinked("/package#" + row.id, "nmesh-package");
      return;
    }
    if(button.dataset.pkgAct === "trust"){ await this.trust(row, element); return; }
    if(button.dataset.pkgAct === "download"){ await this.download(row, button); return; }
    if(button.dataset.pkgAct === "install"){ await this.install(row, element); }
  },

  // The bytes off the node this page is driving, a chunk per frame, and then
  // handed to the browser to save. A package is megabytes and a mesh hop is
  // not instant, so the button says how far along it is rather than going
  // quiet — the one thing a long download must never do.
  async download(row, button){
    await withBusy(button, async () => {
      setMessage("pkg-status", t("pkg.fetching_the_package"));
      try{
        const got = await CHANNEL.download("package", row.id, (have, all) => {
          setMessage("pkg-status", all
            ? t("pkg.fetching_percent", {percent: Math.round(have * 100 / all)})
            : t("pkg.fetching_the_package"));
        });
        const file = (got.files || [])[0];
        if(!file){ setMessage("pkg-status", t("pkg.that_package_is_empty"), true); return; }
        saveBytes(got.meta.name || file.path, file.bytes);
        setMessage("pkg-status", t("pkg.downloaded", {path: file.path}));
      }catch(error){
        if(isStale(error)) return;
        setMessage("pkg-status",
                   isRefused(error) ? error.message : t("pkg.download_failed"), true);
      }
    });
  },

  async onChange(event, element){
    const input = event.target.closest("[data-pkg-act]");
    if(!input || input.tagName !== "INPUT") return;
    const row = this.current;
    if(!row) return;
    const what = input.dataset.pkgAct;
    if(what === "watch" && !input.checked){
      // The subscription's own id when the node gave us one: it names the
      // package, and the record this card sits on may not be the copy the row
      // was filed from. The node takes either name.
      const sub = row.subscription || null;
      const {ok, error} = await this.op("packages.subscribe",
                                        {record:sub ? sub.id : row.id, on:false});
      if(!ok){
        this.takeBack(element);
        setMessage("pkg-status", error || t("pkg.could_not_save"), true);
        return;
      }
      toast(t("pkg.no_longer_watching", {name: row.name}));
      await this.repaint(element);
      return;
    }
    // Read defensively: a mount that hides the watch block has neither of
    // these, and reading `.checked` off nothing throws inside a handler.
    const card = element.querySelector(".pkg-card");
    const box = card && card.querySelector('[data-pkg-act="auto"]');
    const field = card && card.querySelector('[data-pkg-act="quorum"]');
    const auto = !!(box && box.checked);
    const quorum = parseInt((field && field.value) || "1", 10) || 1;
    const {ok, error} = await this.op("packages.subscribe",
                                      {record:row.id, on:true, auto, quorum});
    if(!ok){
      this.takeBack(element);
      setMessage("pkg-status", error || t("pkg.could_not_save"), true);
      return;
    }
    toast(t("pkg.watching", {name: row.name}));
    await this.repaint(element);
  },

  // What a pin *means* follows the record it is made from, and the node decides
  // that — the page only has to say it. Pinning from an app is a party to that
  // app; pinning from node software is somebody who may replace this program.
  // One dialog that said the second sentence over both would have been asking
  // for the machine on an app's page.
  async trust(row, element){
    const core = row.kind === "core";
    const agreed = await confirmAction({
      title:t("pkg.trust_the_key_that_signed", {name: row.name}),
      confirmLabel:t("pkg.trust_this_key"),
      danger:core,
      body:'<p class="muted small">' +
        esc(t(core ? "pkg.trust_program_explained" : "pkg.trust_app_explained")) + "</p>" +
        '<div class="kv"><div>' + esc(t("pkg.signing_key")) + '</div><div><code class="inline">' +
        esc(row.signer_id || "") + "</code></div></div>" +
        // Ticked: trusting a key for this node's code is deciding to run what
        // it signs, and a node is meant to keep itself current once that is
        // decided — every release still has to be newer, verify byte for
        // byte, import before the restart, and stay up after it or be put
        // back. Unticking keeps installs a press each.
        (core ? '<label class="check"><input id="pkg-pin-auto" type="checkbox" checked>' +
          "<span>" + esc(t("pkg.install_its_versions_by_itself")) + "</span></label>" +
          '<p class="muted small">' + esc(t("pkg.put_back_if_it_fails")) + "</p>"
          : ""),
    });
    if(!agreed) return;
    const auto = !!($("pkg-pin-auto") || {}).checked;
    const {ok, error} = await this.op("packages.trust",
                                      {record:row.id, confirm:true, auto});
    if(!ok){ setMessage("pkg-status", error || t("pkg.could_not_save"), true); return; }
    toast(t("pkg.pinned", {signer_id: shortId(row.signer_id)}), "ok");
    await this.repaint(element);
  },

  async install(row, element){
    const core = row.kind === "core";
    const others = Number(row.attesters) || 0;
    const agreed = await confirmAction({
      title:t("pkg.install_name", {name: row.name, version: row.version}),
      danger:core,
      confirmLabel:t("pkg.install"),
      body:(row.equivocated ? '<p class="msg error">' + esc(t("pkg.conflict_explained")) + "</p>" : "") +
        '<p class="muted small">' +
        esc(t(core ? "pkg.install_program_explained" : "pkg.install_app_explained")) + "</p>" +
        '<p class="muted small">' + esc(others > 1
          ? t("pkg.signed_by_several", {count: others}) : t("pkg.signed_by_one")) + "</p>",
    });
    if(!agreed) return;
    setMessage("pkg-status", t("pkg.fetching_and_verifying"));
    const {ok, error, data} = await this.op("packages.install",
                                            {record:row.id, confirm:true});
    if(!ok){
      setMessage("pkg-status", error || t("pkg.install_failed"), true);
      return;
    }
    toast(t("pkg.installed", {name: row.name, version: row.version}), "ok");
    // Said last: a repaint draws the card with an empty status line.
    await this.repaint(element);
    setMessage("pkg-status", t(data.restarting
      ? "pkg.installed_restarting" : "pkg.installed", {name: row.name, version: row.version}));
  },
};

// A field that searches the directory. Typing answers from what this node
// already holds — instant and free; the button is what spends a round of
// queries on the network, which is the same bargain the name search makes.
function mountPackageSearch(options){
  const opts = options || {};
  const field = $(opts.input);
  const results = $(opts.results);
  if(!field || !results) return;
  let latest = "";
  const draw = async (wide) => {
    const query = (field.value || "").trim();
    latest = query;
    if(!query){ setHTML(results, ""); return; }
    if(wide) setHTML(results, skeletonHTML(2));
    const rows = await PACKAGES.search(query, wide);
    if(latest !== query) return;                 // a later keystroke won
    setHTML(results, PACKAGES.hitsHTML(rows));
  };
  field.addEventListener("input", debounce(() => draw(false), 200));
  const wideButton = $(opts.wide);
  if(wideButton)
    wideButton.addEventListener("click", () => withBusy(wideButton, () => draw(true)));
  results.addEventListener("click", (event) => {
    const hit = event.target.closest("[data-pkg-open]");
    if(!hit) return;
    if(opts.onOpen) opts.onOpen(hit.dataset.pkgOpen);
    else openLinked("/package#" + hit.dataset.pkgOpen, "nmesh-package");
  });
}
"""


# ---------------------------------------------------------------------------
# The standalone page
# ---------------------------------------------------------------------------
# Bare, like /node and for the same reason: it is opened *about* something,
# from somewhere else.

PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#f6f8fa" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#0a0e13" media="(prefers-color-scheme: dark)">
<title data-i18n="pkg.nmesh_package">NMesh package</title>
<script src="/theme.js"></script>
<script src="/i18n.js"></script>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/package.css">
</head>
<body data-app-name="NMesh package">

<div id="login" class="gate hidden">
  <form id="login-form">
    <div class="mark" aria-hidden="true" data-i18n="console.nm">NM</div>
    <div><p class="eyebrow" data-i18n="pkg.package">Package</p><h1 data-i18n="fleet.sign_in">Sign in</h1></div>
    <p class="muted small" data-i18n="node.this_page_reads_the_console_of_this">This page reads the console of this node, so it needs
      the console password.</p>
    <label class="field"><span data-i18n="console.console_password">Console password</span>
      <input id="password" type="password" autocomplete="current-password" autofocus></label>
    <button type="submit" class="primary wide" data-i18n="fleet.enter">Enter</button>
    <p id="login-error" class="msg error" role="alert"></p>
  </form>
</div>

<main id="main" class="pkg-page hidden">"""  + ui.ctx_bar(leave=False) + """
  <header class="pkg-page-head">
    <a class="brand" href="/"><span class="mark" aria-hidden="true" data-i18n="console.nm">NM</span>
      <span><b>NMesh</b><span data-i18n="pkg.package">Package</span></span></a>
    <span class="grow"></span>
    <label class="check small"><input type="checkbox" role="switch" data-expert-toggle>
      <span data-i18n="console.expert_mode">Expert mode</span></label>
    <button id="theme-toggle" class="icon" aria-label="Switch theme" data-i18n-attr="aria-label:console.switch_theme"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 14.8A8.6 8.6 0 0 1 9.2 3.5a8.6 8.6 0 1 0 11.3 11.3Z"/></svg></button>
  </header>
  <div id="view"></div>
</main>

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

<div id="toasts" class="toasts" role="status" aria-live="polite"></div>
<script src="/package.js"></script>
</body>
</html>
"""


PAGE_JS = r"""
// ── /package ────────────────────────────────────────────────────────────────
// One record, described. The id is in the fragment, like /node — a fragment is
// not sent to the server, and this page is opened by pasting a link as often as
// by clicking one.

function packageId(){
  const raw = (location.hash || "").replace(/^#/, "").trim().toLowerCase();
  return /^[0-9a-f]{40}$/.test(raw) ? raw : "";
}

async function draw(){
  const id = packageId();
  if(!id){
    setHTML("view", errorHTML(t("pkg.no_package_named"), t("pkg.address_needs_an_id")));
    return;
  }
  await PACKAGES.mount("view", id, {hideOpen:true});
}

function enter(){
  $("login").classList.add("hidden");
  $("main").classList.remove("hidden");
  // Drawn once, after the claim in the address has been settled: a card is a
  // description of a machine, and drawing the wrong machine's first and
  // correcting it is how somebody reads a number that was never true.
  CONTEXT.confirm().then(draw, draw);
}

async function boot(){
  THEME.paint();
  const toggle = $("theme-toggle");
  if(toggle) toggle.addEventListener("click", () => THEME.toggle());
  EXPERT.paint();
  const expert = document.querySelector("[data-expert-toggle]");
  if(expert) expert.addEventListener("change", () => EXPERT.set(expert.checked));
  const close = $("confirm-cancel");
  if(close) close.addEventListener("click", () => $("confirm-dialog").close());
  $$("dialog").forEach((element) => element.addEventListener("click", (event) => {
    if(event.target === element) element.close();
  }));
  if(window.self !== window.top) document.body.classList.add("framed");
  window.addEventListener("hashchange", draw);
  // Opened beside a console driving another machine, this page describes that
  // machine — the id travels in the address, because `noopener` leaves this
  // window with no sessionStorage to inherit it from. It is a claim until the
  // console holding the remote session agrees; `confirm` drops it if it does
  // not, and the strip above says which node is on screen either way.
  CONTEXT.restore();
  CONTEXT.paint();

  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const {token, error} = await signIn($("password").value);
    if(!token){ setMessage("login-error", error, true); return; }
    SESSION.set(token);
    enter();
  });

  SESSION.load();
  try{
    // `local`, deliberately: this asks whether *this* console knows us, and
    // the context restored a moment ago would otherwise send the question to
    // the node being managed — whose answer says nothing about our session
    // here, and whose silence would drop us at a login screen we do not need.
    const {ok} = await CHANNEL.ask("node.state", null, {local:true});
    if(ok){ enter(); return; }
  }catch(_){}
  SESSION.clear();
  $("login").classList.remove("hidden");
}

boot();
"""


PAGE_CSS = """
.pkg-page{max-width:760px;margin:0 auto;padding:var(--s-4) var(--s-4) var(--s-8);
  display:flex;flex-direction:column;gap:var(--s-4)}
.pkg-page-head{display:flex;align-items:center;gap:var(--s-3)}
.framed .pkg-page-head{display:none}
.framed .pkg-page{padding-top:var(--s-3)}
"""
