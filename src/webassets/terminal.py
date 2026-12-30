"""
The terminal: one emulator, one session driver, and the page that gives them
the whole screen.

Split out of the fleet page because there are now two places a shell is drawn —
the panel on ``/fleet`` and the full-screen ``/term`` — and two copies of a
terminal is two copies of every bug in one. What lives here:

* :data:`CSS` / :data:`JS` — the emulator, the key mapping and the session
  driver, mounted by both pages. The emulator is written rather than depended
  on: a shell you can type ``sudo`` into needs a terminal, not a log pane, and
  an emulator library would cost a name in a supply chain this project keeps
  deliberately short.
* :data:`PAGE_HTML` / :data:`PAGE_CSS` / :data:`PAGE_JS` — ``/term``: the
  terminal with nothing around it, a key row for the keys a phone does not
  have, and the files of the machine it is talking to.

What the emulator implements, and why that much
-----------------------------------------------
A log pane shows what a shell *printed*. A terminal shows what a program
*drew*, and the two only coincide for programs that draw nothing. ``btop``,
``htop``, ``vim`` and ``less`` all do the same four things a line-oriented
emulator cannot: they take the **alternate screen** so the scrollback is not
destroyed, they set a **scroll region** and move lines inside it instead of
repainting, they paint **backgrounds** (256-colour and 24-bit), and they ask
the terminal to **report the mouse**. Any one of those missing makes the screen
garbage, so all four are here.

Two of them are also why a terminal has to be told its size. A pty carries
``TIOCSWINSZ``; a full-screen program reads it once and lays its whole screen
out on the answer. Resize the pane without telling the pty and every box is
drawn to the old width — which is the same picture as a broken emulator, and
was for a long time the same bug. So the pane is measured, the size is pushed
to the pty, the emulator's own grid is resized with the content kept, and the
program is signalled.

Why the output is streamed rather than polled
---------------------------------------------
Output used to be fetched on a timer. A timer is a floor on latency — half the
interval on average, all of it at worst — and it is paid on every keystroke,
because what a person sees after typing is the echo coming back. The read is
now a **held request**: the console answers as soon as there are bytes, and the
page asks again straight away. Idle costs one parked request instead of a
question every fraction of a second, and a keystroke costs one round trip.
"""

CSS = """
/* The terminal is the one place with its own colour world: it renders bytes a
   remote shell chose, so it keeps a fixed dark ground in both themes rather
   than recolouring somebody else's output.

   The screen itself is a canvas. A grid of text in the DOM depends on every
   glyph in the font having the same advance, and the moment one does not — a
   box-drawing character the font lacks, a braille cell, an emoji — the browser
   falls back per glyph and the whole line drifts sideways. That is what a
   broken `btop` looks like. Drawing each cell at a computed x removes the
   question. */
.term{--page-term-bg:#0a0f16;--page-term-fg:#cfe0f7;
  margin:0;position:relative;min-height:440px;height:62vh;overflow:hidden;
  padding:6px 8px;
  background:var(--page-term-bg);color:var(--page-term-fg);
  border-bottom:1px solid var(--border);
  font:13px/1.25 var(--term-font)}
.term canvas{display:block;width:100%;height:100%}
.term:focus-visible{outline:2px solid var(--ring);outline-offset:-2px}
/* While a program is reporting the mouse, dragging must not look like a text
   selection — the drag *is* the message being sent. */
.term.t-mouse{cursor:default}
/* A screen reader has nothing to read off a canvas, so the same text is kept
   beside it, off screen and updated far more slowly than the picture. */
.term .t-a11y{position:absolute;left:-9999px;top:0;width:1px;height:1px;
  overflow:hidden;white-space:pre}
.t-back{position:absolute;right:14px;top:6px;z-index:2;
  padding:2px 8px;border-radius:var(--r-full);
  background:var(--surface);border:1px solid var(--border);
  font:var(--fs-2xs)/1.6 var(--mono);color:var(--text-muted)}
/* The pane has the keyboard when its input does; the ring says so. */
.term.t-focus{outline:2px solid var(--ring);outline-offset:-2px}
/* The editable element everything typed goes through. On the cursor, one
   pixel and transparent: an input method opens its window there, and nobody
   else ever sees it. Not `display:none` — that cannot take the focus, and the
   focus is the only thing that raises a phone's keyboard. */
.term .t-input{position:absolute;left:0;top:0;width:1px;height:1em;
  padding:0;margin:0;border:0;outline:0;resize:none;overflow:hidden;
  opacity:0;background:transparent;color:transparent;caret-color:transparent;
  font:inherit;white-space:nowrap;z-index:-1}
/* Where the view is in the scrollback: a thumb, not a scroller — the wheel and
   Shift-PageUp move the view, and the thumb follows. */
.term .t-bar{position:absolute;right:2px;width:4px;border-radius:2px;
  background:rgba(207,224,247,.35);pointer-events:none;z-index:1}
/* What the session is doing — opening, gone, waiting to be reopened — over the
   screen, never painted into it, where the next byte would overwrite it. */
.term .t-status{position:absolute;left:50%;bottom:var(--s-3);z-index:3;
  transform:translateX(-50%);display:flex;align-items:center;gap:var(--s-3);
  max-width:calc(100% - 2 * var(--s-3));padding:var(--s-2) var(--s-3);
  border-radius:var(--r-md);background:var(--surface);color:var(--text);
  border:1px solid var(--border);box-shadow:var(--shadow-2);
  font:var(--fs-sm)/1.4 var(--font)}
.t-paste{max-height:40vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;
  font:var(--fs-xs)/1.5 var(--mono)}
.term .t-status[hidden],.term .t-status button[hidden]{display:none}
"""


JS = r"""
// ---- a small terminal ------------------------------------------------------
// Written rather than depended on: a shell you can type `sudo` into needs a
// terminal, not a log pane, and pulling in an emulator library for it would
// cost a name in the supply chain this project keeps deliberately short.
//
// What it implements is what a full-screen program actually uses: the printable
// text and the control bytes, cursor movement, the erase and edit commands, a
// scroll region, the alternate screen, insert/delete of lines and characters,
// SGR from the eight colours up to 24-bit, the DEC private modes a TUI sets on
// the way in, mouse reporting, and the few reports a program asks for and then
// waits on. Anything else is consumed and ignored rather than printed — an
// unknown escape must never end up on screen as garbage.
//
// Two things about the *shape* of it are load-bearing, and both were bugs:
//
//   * The parser never slices. It used to take `data.slice(i)` at every escape
//     to run a regex against, which on a screen `btop` draws — thousands of
//     escapes in one chunk — copies the remaining buffer thousands of times.
//     That is quadratic in the size of a frame, and it is what made a redraw
//     stutter. Sticky regexes match in place instead.
//   * The screen is drawn on a **canvas**, not in the DOM. A grid of text in
//     the DOM depends on every glyph having the same advance; the moment one
//     does not — a box-drawing character the font lacks, a braille cell — the
//     browser falls back per glyph and the line drifts. Drawing each cell at a
//     computed x removes the question, and a repaint stops being thousands of
//     DOM nodes.

// Attribute bits. Kept as a mask rather than booleans because every cell on the
// screen carries one, and a screen is a few thousand cells repainted many times
// a second.
const T_BOLD = 1, T_DIM = 2, T_ITALIC = 4, T_UNDER = 8;
const T_INVERSE = 16, T_HIDDEN = 32, T_STRIKE = 64;

// The sixteen palette colours, as the canvas needs them: a colour, not a class.
const T_PALETTE = [
  "#5b6b80", "#ff8079", "#5fd39a", "#f2c261", "#79b0ff", "#d79bff", "#5fd9d0", "#e8eef5",
  "#7d8ea6", "#ff9d97", "#86e3b6", "#ffd684", "#9cc6ff", "#e4b8ff", "#8fe9e2", "#ffffff",
];
const T_DEF_BG = "#0a0f16", T_DEF_FG = "#cfe0f7";
const T_SELECT = "rgba(124,168,255,.35)";

function t_hex(value){
  return "#" + value.map((part) => part.toString(16).padStart(2, "0")).join("");
}
// The 256-colour cube, for the indices past the palette.
function t256(index){
  if(index < 16) return T_PALETTE[index];
  if(index < 232){
    const n = index - 16;
    const step = (value) => (value ? 55 + value * 40 : 0);
    return t_hex([step(Math.floor(n / 36) % 6), step(Math.floor(n / 6) % 6), step(n % 6)]);
  }
  const grey = 8 + (index - 232) * 10;
  return t_hex([grey, grey, grey]);
}
// `#rrggbb` as an X11 colour report: `rgb:rrrr/gggg/bbbb`.
function t_rgb(hex){
  const part = (at) => hex.slice(at, at + 2).repeat(2);
  return "rgb:" + part(1) + "/" + part(3) + "/" + part(5);
}
function t_colour(value){
  if(value === null) return null;
  if(typeof value === "number") return t256(value & 255);
  return Array.isArray(value) ? t_hex(value.map((part) => part & 255)) : value;
}
function t_key(value){
  return value === null ? "-" : (typeof value === "number" ? String(value)
                                                           : String(value));
}

// Styles are interned: a screen has thousands of cells and a handful of
// distinct looks, so cells share one object and a repaint compares references
// instead of colours.
const T_STYLES = new Map();
const T_MAX_STYLES = 4096;

function termStyle(fg, bg, flags){
  const key = t_key(fg) + "|" + t_key(bg) + "|" + flags;
  let style = T_STYLES.get(key);
  if(style) return style;
  // Inverse is resolved here rather than at paint time: it is a swap, and doing
  // it once per distinct look beats doing it once per cell per frame.
  let front = fg, back = bg;
  if(flags & T_INVERSE){
    front = bg === null ? T_DEF_BG : bg;
    back = fg === null ? T_DEF_FG : fg;
  }
  style = {
    key: key, fg: fg, bg: bg, flags: flags,
    front: t_colour(front) || T_DEF_FG,
    back: t_colour(back),
    bold: !!(flags & T_BOLD), dim: !!(flags & T_DIM),
    italic: !!(flags & T_ITALIC), under: !!(flags & T_UNDER),
    strike: !!(flags & T_STRIKE), hidden: !!(flags & T_HIDDEN),
    plain: fg === null && bg === null && flags === 0,
  };
  if(T_STYLES.size < T_MAX_STYLES) T_STYLES.set(key, style);
  return style;
}
const T_PLAIN = termStyle(null, null, 0);

// How many columns one code point takes. Full-width forms take two, combining
// marks take none and are hung on the cell before them; everything else is one.
// A width that is wrong here is a line that drifts sideways, which is what a
// box-drawing program looks like when it breaks.
function termWidth(code){
  if(code < 0x0300) return 1;
  if((code >= 0x0300 && code <= 0x036f) || (code >= 0x1ab0 && code <= 0x1aff) ||
     (code >= 0x1dc0 && code <= 0x1dff) || (code >= 0x20d0 && code <= 0x20f0) ||
     (code >= 0xfe00 && code <= 0xfe0f) || (code >= 0xfe20 && code <= 0xfe2f) ||
     code === 0x200b || code === 0x200d) return 0;
  if((code >= 0x1100 && code <= 0x115f) ||
     (code >= 0x2e80 && code <= 0x303e) || (code >= 0x3041 && code <= 0x33ff) ||
     (code >= 0x3400 && code <= 0x4dbf) || (code >= 0x4e00 && code <= 0xa4cf) ||
     (code >= 0xa960 && code <= 0xa97f) || (code >= 0xac00 && code <= 0xd7a3) ||
     (code >= 0xf900 && code <= 0xfaff) || (code >= 0xfe10 && code <= 0xfe19) ||
     (code >= 0xfe30 && code <= 0xfe6f) || (code >= 0xff00 && code <= 0xff60) ||
     (code >= 0xffe0 && code <= 0xffe6) ||
     (code >= 0x1f300 && code <= 0x1f64f) || (code >= 0x1f680 && code <= 0x1f6ff) ||
     (code >= 0x1f900 && code <= 0x1f9ff) || (code >= 0x1fa70 && code <= 0x1faff) ||
     (code >= 0x20000 && code <= 0x3fffd)) return 2;
  return 1;
}

// The DEC special graphics set (`ESC ( 0`): the line-drawing characters older
// programs still use instead of the Unicode ones.
const T_DEC_GRAPHICS = {
  "j":"┘", "k":"┐", "l":"┌", "m":"└", "n":"┼",
  "q":"─", "t":"├", "u":"┤", "v":"┴", "w":"┬",
  "x":"│", "a":"▒", "`":"◆", "f":"°", "g":"±",
  "o":"⎺", "p":"⎻", "r":"⎼", "s":"⎽", "0":"█",
  "~":"·", "y":"≤", "z":"≥", "{":"π", "|":"≠",
  "}":"£", ".":"▼", ",":"◀", "+":"▶", "-":"▲",
  "h":"▒", "i":"▒",
};

const T_SCROLLBACK = 2000;      // lines kept above the screen
const T_PENDING_MAX = 4096;     // an unterminated escape is dropped, never grown
const T_CELL_MAX = 32;          // combining marks kept on one cell

function Term(cols, rows){
  this.cols = Math.max(2, cols | 0); this.rows = Math.max(1, rows | 0);
  this.scrollback = [];         // cell rows, trailing blanks trimmed
  this.onReply = null;          // where a program's requested report is sent
  this.onBell = null;
  this.reset();
}
Term.prototype.reset = function(){
  this.grid = this.blankGrid(this.rows);
  this.altGrid = null;
  this.x = 0; this.y = 0; this.wrapNext = false;
  this.fg = null; this.bg = null; this.flags = 0; this.style = T_PLAIN;
  this.top = 0; this.bot = this.rows - 1;
  this.saved = null; this.savedAlt = null;
  this.autowrap = true; this.insert = false; this.origin = false;
  this.cursorVisible = true; this.appCursor = false; this.appKeypad = false;
  this.bracketed = false; this.mouse = 0; this.mouseSgr = false;
  this.graphics = false; this.title = "";
  this.cursorShape = "block"; this.lastGlyph = ""; this.lastWidth = 1;
  this.pending = "";
  // Which rows a repaint has to touch. A frame that changed one line should
  // cost one line, and `all` is the honest answer when the screen moved.
  this.dirty = new Set(); this.allDirty = true; this.sbAdded = 0;
  this.tabs = {};
};
Term.prototype.touch = function(y){
  if(y >= 0 && y < this.rows) this.dirty.add(y);
};
Term.prototype.touchAll = function(){ this.allDirty = true; };
Term.prototype.blankRow = function(){
  return new Array(this.cols).fill({c:" ", s:T_PLAIN, w:1});
};
// The cells of a blank row are one object: a cell is replaced, never written into,
// and a program can ask for a blank screen in three bytes.
//
// Erasing paints the *current* background, which is how a full-screen program
// fills a panel: it sets a background and erases. Without this every painted
// area comes back the colour of the page.
Term.prototype.eraseCell = function(){
  const style = (this.bg === null && !(this.flags & T_INVERSE))
    ? T_PLAIN : termStyle(null, this.bg, this.flags & T_INVERSE);
  return {c:" ", s:style, w:1};
};
Term.prototype.eraseRow = function(){
  return new Array(this.cols).fill(this.eraseCell());
};
Term.prototype.blankGrid = function(rows){
  const grid = [];
  for(let i = 0; i < rows; i++) grid.push(this.blankRow());
  return grid;
};
Term.prototype.alt = function(){ return this.altGrid !== null; };
Term.prototype.screen = function(){ return this.alt() ? this.altGrid : this.grid; };

// Resizing keeps the content. A pty is told its new size and a full-screen
// program redraws from scratch, but a shell at a prompt is not told anything
// and never repaints — so what is already on the screen has to survive.
Term.prototype.resize = function(cols, rows){
  cols = Math.max(2, cols | 0); rows = Math.max(1, rows | 0);
  if(cols === this.cols && rows === this.rows) return false;
  const oldCols = this.cols;
  this.cols = cols;
  const blankRow = (row) => row.every((cell) => cell.c === " " && cell.s.plain);
  const fit = (grid, keep) => {
    for(const row of grid){
      if(cols < oldCols) row.length = cols;
      else for(let i = oldCols; i < cols; i++) row[i] = {c:" ", s:T_PLAIN, w:1};
    }
    while(grid.length > rows){
      // Empty rows below the cursor go first, and only then does the top
      // scroll away: dropping from the top while the screen is mostly blank
      // would take the prompt off with it.
      if(grid.length - 1 > this.y && blankRow(grid[grid.length - 1])){
        grid.pop();
        continue;
      }
      const gone = grid.shift();
      if(keep) this.pushScrollback(gone);
      this.y = Math.max(0, this.y - 1);
    }
    while(grid.length < rows) grid.push(this.blankRow());
  };
  fit(this.grid, !this.alt());
  if(this.altGrid) fit(this.altGrid, false);
  this.rows = rows;
  this.top = 0; this.bot = rows - 1;
  this.x = Math.min(this.x, cols - 1);
  this.y = Math.min(this.y, rows - 1);
  this.wrapNext = false;
  this.touchAll();
  return true;
};
Term.prototype.pushScrollback = function(row){
  // Trimmed before it is kept: a scrollback line is usually a prompt and a
  // short command, and storing every one of them padded to the full width is
  // most of a megabyte for nothing.
  let end = row.length;
  while(end > 0 && row[end - 1].c === " " && row[end - 1].s.plain) end--;
  this.scrollback.push(row.slice(0, end));
  this.sbAdded++;
  if(this.scrollback.length > T_SCROLLBACK) this.scrollback.shift();
};
// Scrolling happens inside the region, never over the whole screen: that is the
// difference between a pane a program can animate and one that jumps.
//
// Every count below is the program's to choose, and one with fifteen digits is
// still nine bytes on the wire. What is done is bounded by the screen it is done
// to: past the height of the region, one more line changes nothing.
Term.prototype.moveRows = function(top, bot, count, up){
  const grid = this.screen(), some = Math.min(count, bot - top + 1), fresh = [];
  for(let n = 0; n < some; n++) fresh.push(this.eraseRow());
  const gone = grid.splice(up ? top : bot - some + 1, some);
  grid.splice(up ? bot - some + 1 : top, 0, ...fresh);
  this.touchAll();
  return gone;
};
Term.prototype.scrollUp = function(count){
  const gone = this.moveRows(this.top, this.bot, count, true);
  if(!this.alt() && this.top === 0) gone.forEach((row) => this.pushScrollback(row));
};
Term.prototype.scrollDown = function(count){
  this.moveRows(this.top, this.bot, count, false);
};
Term.prototype.newline = function(){
  if(this.y === this.bot) this.scrollUp(1);
  else if(this.y < this.rows - 1){ this.touch(this.y); this.y++; this.touch(this.y); }
};
Term.prototype.reverseNewline = function(){
  if(this.y === this.top) this.scrollDown(1);
  else if(this.y > 0){ this.touch(this.y); this.y--; this.touch(this.y); }
};
Term.prototype.put = function(ch, width){
  if(width === 0){                       // a combining mark joins the cell before
    const row = this.screen()[this.y];
    const at = this.x > 0 ? this.x - 1 : 0;
    if(row[at] && row[at].c && row[at].c.length < T_CELL_MAX) row[at] = {c:row[at].c + ch, s:row[at].s, w:row[at].w};
    this.touch(this.y);
    return;
  }
  if(this.wrapNext || this.x + width > this.cols){
    if(this.autowrap){ this.x = 0; this.newline(); }
    else this.x = this.cols - width;
    this.wrapNext = false;
  }
  const line = this.screen()[this.y];
  if(this.insert){
    for(let n = 0; n < width; n++){
      line.splice(this.cols - 1, 1); line.splice(this.x, 0, this.eraseCell());
    }
  }
  line[this.x] = {c:ch, s:this.style, w:width};
  this.lastGlyph = ch; this.lastWidth = width;
  for(let n = 1; n < width; n++){
    if(this.x + n < this.cols) line[this.x + n] = {c:"", s:this.style, w:0};
  }
  this.touch(this.y);
  this.x += width;
  if(this.x >= this.cols){ this.x = this.cols - 1; this.wrapNext = true; }
};
Term.prototype.eraseLine = function(mode){
  const row = this.screen()[this.y];
  const from = mode === 0 ? this.x : 0;
  const to = mode === 1 ? this.x + 1 : this.cols;
  row.fill(this.eraseCell(), from, Math.min(to, this.cols));
  this.touch(this.y);
};
Term.prototype.eraseDisplay = function(mode){
  const grid = this.screen();
  // 3 is "the saved lines", and only them: `clear` sends it after a 2, but a
  // program that sends it alone has not asked for its screen to go.
  if(mode === 3){ this.scrollback.length = 0; this.sbAdded++; this.touchAll(); return; }
  if(mode === 2){
    for(let y = 0; y < this.rows; y++) grid[y] = this.eraseRow();
    this.touchAll();
    return;
  }
  this.eraseLine(mode === 1 ? 1 : 0);
  if(mode === 0) for(let y = this.y + 1; y < this.rows; y++) grid[y] = this.eraseRow();
  else for(let y = 0; y < this.y; y++) grid[y] = this.eraseRow();
  this.touchAll();
};
Term.prototype.eraseChars = function(count){
  const row = this.screen()[this.y];
  row.fill(this.eraseCell(), this.x, Math.min(this.cols, this.x + count));
  this.touch(this.y);
};
Term.prototype.deleteChars = function(count){
  const row = this.screen()[this.y];
  row.copyWithin(this.x, this.x + count);
  row.fill(this.eraseCell(), Math.max(this.x, this.cols - count));
  this.touch(this.y);
};
Term.prototype.insertChars = function(count){
  const row = this.screen()[this.y];
  row.copyWithin(this.x + count, this.x);
  row.fill(this.eraseCell(), this.x, Math.min(this.cols, this.x + count));
  this.touch(this.y);
};
Term.prototype.insertLines = function(count){
  if(this.y < this.top || this.y > this.bot) return;
  this.moveRows(this.y, this.bot, count, false);
};
Term.prototype.deleteLines = function(count){
  if(this.y < this.top || this.y > this.bot) return;
  this.moveRows(this.y, this.bot, count, true);
};
Term.prototype.setAttrs = function(params){
  // Only the attributes a program can actually be seen to use. Anything else is
  // consumed: an unhandled SGR must change nothing, never print.
  for(let i = 0; i < params.length; i++){
    // `38:2::r:g:b` and `4:3` carry their arguments *inside* one parameter,
    // separated by colons. Read as `;`-separated, a colour swallowed the next
    // attribute and an undercurl came out as whatever followed it.
    if(params[i].indexOf(":") >= 0){ this.setAttrSub(params[i].split(":")); continue; }
    const n = params[i] === "" ? 0 : parseInt(params[i], 10);
    if(!isFinite(n)) continue;
    if(n === 0){ this.fg = null; this.bg = null; this.flags = 0; }
    else if(n === 1) this.flags |= T_BOLD;
    else if(n === 2) this.flags |= T_DIM;
    else if(n === 3) this.flags |= T_ITALIC;
    else if(n === 4 || n === 21) this.flags |= T_UNDER;
    else if(n === 7) this.flags |= T_INVERSE;
    else if(n === 8) this.flags |= T_HIDDEN;
    else if(n === 9) this.flags |= T_STRIKE;
    else if(n === 22) this.flags &= ~(T_BOLD | T_DIM);
    else if(n === 23) this.flags &= ~T_ITALIC;
    else if(n === 24) this.flags &= ~T_UNDER;
    else if(n === 27) this.flags &= ~T_INVERSE;
    else if(n === 28) this.flags &= ~T_HIDDEN;
    else if(n === 29) this.flags &= ~T_STRIKE;
    else if(n >= 30 && n <= 37) this.fg = n - 30;
    else if(n === 38 || n === 48 || n === 58){
      const mode = parseInt(params[i + 1] || "", 10);
      let colour = null;
      if(mode === 5){ colour = parseInt(params[i + 2] || "", 10) & 255; i += 2; }
      else if(mode === 2){
        colour = [parseInt(params[i + 2] || "0", 10) & 255,
                  parseInt(params[i + 3] || "0", 10) & 255,
                  parseInt(params[i + 4] || "0", 10) & 255];
        i += 4;
      }else{ i += 1; }
      if(n === 38) this.fg = colour; else if(n === 48) this.bg = colour;
    }
    else if(n === 39) this.fg = null;
    else if(n >= 40 && n <= 47) this.bg = n - 40;
    else if(n === 49) this.bg = null;
    else if(n >= 90 && n <= 97) this.fg = n - 90 + 8;
    else if(n >= 100 && n <= 107) this.bg = n - 100 + 8;
  }
  this.style = termStyle(this.fg, this.bg, this.flags);
};
Term.prototype.setAttrSub = function(parts){
  const n = parseInt(parts[0], 10);
  if(n === 4){
    // `4:0` is "no underline"; every other style is drawn as the one we have.
    if((parseInt(parts[1] || "1", 10) || 0) === 0) this.flags &= ~T_UNDER;
    else this.flags |= T_UNDER;
    return;
  }
  if(n !== 38 && n !== 48) return;                    // 58: underline colour, not kept
  const mode = parseInt(parts[1] || "", 10);
  let colour = null;
  if(mode === 5) colour = (parseInt(parts[2] || "0", 10) || 0) & 255;
  else if(mode === 2){
    // `2:r:g:b`, or `2:<colour space>:r:g:b` — the space is optional and empty.
    const rgb = parts.length >= 6 ? parts.slice(3, 6) : parts.slice(2, 5);
    colour = rgb.map((part) => (parseInt(part || "0", 10) || 0) & 255);
    while(colour.length < 3) colour.push(0);
  }else return;
  if(n === 38) this.fg = colour; else this.bg = colour;
};
// `quiet` is set while a session's history is replayed into a fresh screen. The
// questions in that history were asked of a terminal that is gone, and answered
// then; answering them again types the answers into whatever runs *now*.
Term.prototype.reply = function(text){
  if(this.quiet) return;
  if(this.onReply) try{ this.onReply(text); }catch(_){}
};
Term.prototype.setMode = function(params, on, priv){
  for(const raw of params){
    const n = parseInt(raw, 10);
    if(!isFinite(n)) continue;
    if(!priv){
      if(n === 4) this.insert = on;
      continue;
    }
    switch(n){
      case 1: this.appCursor = on; break;
      case 6: this.origin = on;
              this.x = 0; this.y = on ? this.top : 0; this.wrapNext = false; break;
      case 7: this.autowrap = on; break;
      case 25: this.cursorVisible = on; break;
      case 9: this.mouse = on ? 9 : 0; break;
      case 1000: this.mouse = on ? 1000 : 0; break;
      case 1001: case 1002: this.mouse = on ? 1002 : 0; break;
      case 1003: this.mouse = on ? 1003 : 0; break;
      case 1005: break;                       // UTF-8 mouse: SGR is preferred
      case 1006: case 1015: this.mouseSgr = on; break;
      case 2004: this.bracketed = on; break;
      case 47: case 1047: case 1049:
        this.useAlt(on, n === 1049);
        break;
      default: break;                         // consumed, never printed
    }
  }
  this.touchAll();
};
// The alternate screen is what keeps `btop` from eating the scrollback: the
// program gets a blank grid of its own and the shell's screen comes back
// untouched when it exits.
Term.prototype.useAlt = function(on, withCursor){
  if(on){
    if(this.alt()) return;
    if(withCursor) this.savedAlt = this.cursorState();
    this.altGrid = this.blankGrid(this.rows);
    this.x = 0; this.y = 0; this.wrapNext = false;
    this.top = 0; this.bot = this.rows - 1;
  }else{
    if(!this.alt()) return;
    this.altGrid = null;
    this.top = 0; this.bot = this.rows - 1;
    if(withCursor && this.savedAlt) this.restoreCursor(this.savedAlt);
    this.savedAlt = null;
  }
  this.touchAll();
};
Term.prototype.cursorState = function(){
  return {x:this.x, y:this.y, fg:this.fg, bg:this.bg, flags:this.flags,
          graphics:this.graphics, origin:this.origin};
};
Term.prototype.restoreCursor = function(state){
  if(!state) return;
  this.touch(this.y);
  this.x = Math.min(state.x, this.cols - 1);
  this.y = Math.min(state.y, this.rows - 1);
  this.fg = state.fg; this.bg = state.bg; this.flags = state.flags;
  this.graphics = state.graphics; this.origin = state.origin;
  this.style = termStyle(this.fg, this.bg, this.flags);
  this.wrapNext = false;
  this.touch(this.y);
};
Term.prototype.goto = function(row, col){
  const base = this.origin ? this.top : 0;
  const limit = this.origin ? this.bot : this.rows - 1;
  this.touch(this.y);
  this.y = Math.max(0, Math.min(limit, base + row));
  this.x = Math.max(0, Math.min(this.cols - 1, col));
  this.wrapNext = false;
  this.touch(this.y);
};
Term.prototype.nextTab = function(count){
  for(let n = 0; n < Math.min(count, this.cols); n++){
    let at = this.x + 1;
    while(at < this.cols - 1 && !(this.tabs[at] || at % 8 === 0)) at++;
    this.x = Math.min(this.cols - 1, at);
  }
  this.wrapNext = false;
  this.touch(this.y);
};
Term.prototype.prevTab = function(count){
  for(let n = 0; n < Math.min(count, this.cols); n++){
    let at = this.x - 1;
    while(at > 0 && !(this.tabs[at] || at % 8 === 0)) at--;
    this.x = Math.max(0, at);
  }
  this.touch(this.y);
};

// Sticky, every one of them: they are matched **in place** at the escape's own
// offset. The version that sliced the buffer first was quadratic in the size of
// a frame, which is exactly the thing a full-screen program sends.
const T_CSI = /\x1b\[([\x30-\x3f]*)([\x20-\x2f]*)([\x40-\x7e])/y;
const T_OSC = /\x1b\](\d*);?([^\x07\x1b]*)(\x07|\x1b\\)/y;
const T_STR_END = /\x1b\\|\x07/g;
const T_ESC2 = /\x1b([()*+%#])([0-9A-Za-z@])/y;
// A CSI that has not finished yet: parameter and intermediate bytes and then
// the end of what arrived. Told apart from a malformed one, which is dropped
// rather than waited on for ever.
const T_CSI_PART = /\x1b\[[\x30-\x3f]*[\x20-\x2f]*$/y;

Term.prototype.write = function(text){
  const data = this.pending + text;
  this.pending = "";
  this.endless = false;
  const length = data.length;
  let i = 0;
  while(i < length){
    const ch = data[i];
    if(ch === "\x1b"){
      const at = this.escape(data, i, length);
      if(at < 0) return;                     // incomplete: kept in `pending`
      i = at;
      continue;
    }
    i++;
    if(ch === "\n" || ch === "\x0b" || ch === "\x0c"){ this.newline(); this.wrapNext = false; continue; }
    if(ch === "\r"){ this.x = 0; this.wrapNext = false; this.touch(this.y); continue; }
    if(ch === "\b"){ if(this.x > 0) this.x--; this.wrapNext = false; this.touch(this.y); continue; }
    if(ch === "\t"){ this.nextTab(1); continue; }
    if(ch === "\x07"){ if(this.onBell) try{ this.onBell(); }catch(_){} continue; }
    if(ch === "\x0e"){ this.graphics = true; continue; }
    if(ch === "\x0f"){ this.graphics = false; continue; }
    if(ch < " " || ch === "\x7f") continue;  // other control bytes
    let glyph = ch, code = ch.charCodeAt(0);
    if(code >= 0xd800 && code <= 0xdbff && i < length){
      glyph = ch + data[i]; code = glyph.codePointAt(0); i++;
    }
    if(this.graphics && T_DEC_GRAPHICS[glyph]) glyph = T_DEC_GRAPHICS[glyph];
    this.put(glyph, termWidth(code));
  }
};
// One escape sequence at `start`. Returns the offset just past it, or -1 when
// it is incomplete (and has been kept for the next chunk).
Term.prototype.escape = function(data, start, length){
  T_CSI.lastIndex = start;
  let match = T_CSI.exec(data);
  if(match){ this.csi(match[1], match[2], match[3]); return T_CSI.lastIndex; }
  T_OSC.lastIndex = start;
  match = T_OSC.exec(data);
  if(match){
    if(match[1] === "0" || match[1] === "2") this.title = match[2].slice(0, 200);
    // "What colour is your text, your background?" — asked by an editor
    // choosing between its light and dark scheme, which waits for the answer.
    // Never OSC 52: a remote program writing to this machine's clipboard is
    // not a feature a shell needs.
    else if((match[1] === "10" || match[1] === "11") && match[2] === "?"){
      this.reply("\x1b]" + match[1] + ";" + t_rgb(match[1] === "10" ? T_DEF_FG : T_DEF_BG) +
                 match[3]);
    }
    return T_OSC.lastIndex;
  }
  // A string sequence, whatever it says. Its end is looked for once: with none
  // left in this read, none of the openings that follow has one either, and
  // asking again at each of them is a scan of the whole read for every two bytes.
  if("P^_X".includes(data[start + 1] || " ") && !this.endless){
    T_STR_END.lastIndex = start + 2;
    if(T_STR_END.test(data)) return T_STR_END.lastIndex;
    this.endless = true;
  }
  T_ESC2.lastIndex = start;
  match = T_ESC2.exec(data);
  if(match){
    if(match[1] === "(") this.graphics = match[2] === "0";
    return T_ESC2.lastIndex;
  }
  // Nothing matched: either the sequence is split across two reads — kept and
  // retried when the rest comes — or it is malformed, and dropped.
  T_CSI_PART.lastIndex = start;
  if(T_CSI_PART.test(data)){
    if(length - start < T_PENDING_MAX) this.pending = data.slice(start);
    return -1;
  }
  if(start + 1 >= length){ this.pending = data.slice(start); return -1; }
  const next = data[start + 1];
  switch(next){
    case "7": this.saved = this.cursorState(); return start + 2;
    case "8": this.restoreCursor(this.saved); return start + 2;
    case "D": this.newline(); return start + 2;
    case "E": this.x = 0; this.newline(); return start + 2;
    case "M": this.reverseNewline(); return start + 2;
    case "H": this.tabs[this.x] = true; return start + 2;
    case "c": this.reset(); return start + 2;
    case "=": case ">": this.appKeypad = next === "="; return start + 2;
    case "\\": return start + 2;
    case "]": case "P": case "^": case "_": case "X":
      // A string sequence whose terminator has not arrived yet.
      if(length - start < T_PENDING_MAX){ this.pending = data.slice(start); return -1; }
      return start + 2;
    default: return start + 2;               // unknown two-byte escape: dropped
  }
};
Term.prototype.csi = function(paramText, intermediate, final){
  // The first parameter byte can be a *prefix* rather than a digit, and the
  // prefix changes what the final byte means: `CSI 4 m` underlines, `CSI > 4 m`
  // is vim negotiating its keyboard, and `CSI ? 1 c` is a cursor shape on the
  // Linux console — not a question. Reading them as one sequence is how a vim
  // session ended up dimmed and `top` fed its own answers back as keystrokes.
  const lead = paramText.charCodeAt(0);
  const prefix = (lead >= 0x3c && lead <= 0x3f) ? paramText[0] : "";
  const params = (prefix ? paramText.slice(1) : paramText).split(";");
  if(intermediate){ this.csiIntermediate(params, intermediate, final); return; }
  if(prefix === "?"){ this.csiPrivate(params, final); return; }
  if(prefix === ">"){
    // Secondary device attributes: "a VT220-class terminal". Answered only to
    // the question itself, never to the other `>` sequences that end in a
    // letter a primary sequence also uses.
    if(final === "c" && (parseInt(params[0] || "0", 10) || 0) === 0) this.reply("\x1b[>0;10;1c");
    return;
  }
  if(prefix) return;                                  // `<` and `=`: nothing we keep
  const first = Math.max(1, parseInt(params[0] || "1", 10) || 1);
  const raw0 = parseInt(params[0] || "0", 10) || 0;
  switch(final){
    case "A": this.touch(this.y); this.y = Math.max(this.origin ? this.top : 0, this.y - first); this.wrapNext = false; this.touch(this.y); break;
    case "B": this.touch(this.y); this.y = Math.min(this.origin ? this.bot : this.rows - 1, this.y + first); this.wrapNext = false; this.touch(this.y); break;
    case "C": this.x = Math.min(this.cols - 1, this.x + first); this.wrapNext = false; this.touch(this.y); break;
    case "D": this.x = Math.max(0, this.x - first); this.wrapNext = false; this.touch(this.y); break;
    case "E": this.touch(this.y); this.x = 0; this.y = Math.min(this.rows - 1, this.y + first); this.touch(this.y); break;
    case "F": this.touch(this.y); this.x = 0; this.y = Math.max(0, this.y - first); this.touch(this.y); break;
    case "G": case "`": this.x = Math.min(this.cols - 1, Math.max(0, first - 1)); this.wrapNext = false; this.touch(this.y); break;
    case "d": this.goto(first - 1, this.x); break;
    case "H": case "f": {
      const row = Math.max(1, parseInt(params[0] || "1", 10) || 1);
      const col = Math.max(1, parseInt(params[1] || "1", 10) || 1);
      this.goto(row - 1, col - 1);
      break;
    }
    case "I": this.nextTab(first); break;
    case "Z": this.prevTab(first); break;
    case "J": this.eraseDisplay(raw0); break;
    case "K": this.eraseLine(raw0); break;
    case "L": this.insertLines(first); break;
    case "M": this.deleteLines(first); break;
    case "P": this.deleteChars(first); break;
    case "@": this.insertChars(first); break;
    case "X": this.eraseChars(first); break;
    case "S": this.scrollUp(first); break;
    case "T": this.scrollDown(first); break;
    case "b": if(this.lastGlyph) for(let n = 0; n < Math.min(first, this.cols); n++) this.put(this.lastGlyph, this.lastWidth); break;
    case "h": this.setMode(params, true, false); break;
    case "l": this.setMode(params, false, false); break;
    case "m": this.setAttrs(params); break;
    case "r": {
      const top = Math.max(1, parseInt(params[0] || "1", 10) || 1);
      const bot = Math.max(top, parseInt(params[1] || String(this.rows), 10) || this.rows);
      this.top = Math.min(this.rows - 1, top - 1);
      this.bot = Math.min(this.rows - 1, bot - 1);
      this.goto(0, 0);
      break;
    }
    case "s": this.saved = this.cursorState(); break;
    case "u": this.restoreCursor(this.saved); break;
    case "n":
      // A program that asks where the cursor is *waits* for the answer. Silence
      // here is a hang, not a missing feature.
      if(raw0 === 6) this.reply("\x1b[" + (this.y + 1) + ";" + (this.x + 1) + "R");
      else if(raw0 === 5) this.reply("\x1b[0n");
      break;
    // Primary device attributes, and only the question: `CSI c` or `CSI 0 c`.
    case "c": if(raw0 === 0) this.reply("\x1b[?1;2c"); break;    // "a VT100 with options"
    case "t": if(raw0 === 18) this.reply("\x1b[8;" + this.rows + ";" + this.cols + "t"); break;
    case "g": if(raw0 === 3) this.tabs = {}; else delete this.tabs[this.x]; break;
    default: break;                                     // consumed, never printed
  }
};
// `CSI ? …`: the DEC private sequences. The modes are most of them; the rest
// are either reports a program asks for or saves we have no reason to keep.
Term.prototype.csiPrivate = function(params, final){
  const raw0 = parseInt(params[0] || "0", 10) || 0;
  switch(final){
    case "h": this.setMode(params, true, true); break;
    case "l": this.setMode(params, false, true); break;
    case "J": this.eraseDisplay(raw0); break;           // selective erase: no protected cells here
    case "K": this.eraseLine(raw0); break;
    case "n": if(raw0 === 6) this.reply("\x1b[?" + (this.y + 1) + ";" + (this.x + 1) + "R"); break;
    default: break;      // `?c`, `?u`, `?s`, `?r`… — none of them is ours to answer
  }
};
// Sequences with an intermediate byte. Two are worth keeping: the cursor's
// shape, which every editor changes between modes, and a soft reset. Anything
// else is consumed whole — its final byte means something else without it.
Term.prototype.csiIntermediate = function(params, intermediate, final){
  const raw0 = parseInt(params[0] || "0", 10) || 0;
  if(intermediate === " " && final === "q"){
    this.cursorShape = raw0 === 3 || raw0 === 4 ? "under"
                     : (raw0 === 5 || raw0 === 6 ? "bar" : "block");
    this.touch(this.y);
    return;
  }
  if(intermediate === "!" && final === "p") this.softReset();
};
// What `CSI ! p` resets: the modes and the pen, not the screen.
Term.prototype.softReset = function(){
  this.insert = false; this.origin = false; this.autowrap = true;
  this.appCursor = false; this.appKeypad = false; this.cursorVisible = true;
  this.top = 0; this.bot = this.rows - 1;
  this.fg = null; this.bg = null; this.flags = 0; this.style = T_PLAIN;
  this.saved = null; this.graphics = false; this.cursorShape = "block";
  this.wrapNext = false;
  this.touchAll();
};

// ---- reading the screen back ------------------------------------------------
// Not a rendering path: nothing here draws. It is what a copy takes, what a
// screen reader is given, and what a test asserts on.

function t_rowText(row){
  let end = row.length;
  while(end > 0 && row[end - 1].c === " " && row[end - 1].s.plain) end--;
  let out = "";
  for(let i = 0; i < end; i++) if(row[i].w !== 0) out += row[i].c || " ";
  return out;
}
Term.prototype.line = function(y){
  const grid = this.screen();
  return y >= 0 && y < grid.length ? t_rowText(grid[y]) : "";
};
Term.prototype.cell = function(y, x){
  const grid = this.screen();
  return (grid[y] && grid[y][x]) || null;
};
// Every line the pane holds: the scrollback above the screen, then the screen.
// The alternate screen has no scrollback — that is the whole point of it.
Term.prototype.lines = function(){
  const out = this.alt() ? [] : this.scrollback.map(t_rowText);
  const grid = this.screen();
  for(let y = 0; y < grid.length; y++) out.push(t_rowText(grid[y]));
  return out;
};
Term.prototype.text = function(){ return this.lines().join("\n"); };
// The text between two points, as a copy takes it.
Term.prototype.range = function(from, to){
  const all = this.lines();
  const above = this.alt() ? 0 : this.scrollback.length;
  let start = from, end = to;
  if(start.row > end.row || (start.row === end.row && start.col > end.col)){
    start = to; end = from;
  }
  const out = [];
  for(let row = Math.max(0, start.row); row <= Math.min(end.row, all.length - 1); row++){
    const line = all[row];
    const left = row === start.row ? start.col : 0;
    const right = row === end.row ? end.col : line.length;
    out.push(line.slice(left, Math.max(left, right)));
  }
  return {text: out.join("\n"), above: above};
};

// What a mouse event looks like on the wire, for a program that asked to see
// it. SGR (`?1006`) is used wherever it was enabled: the older encoding cannot
// express a column past 223, which is a real width on a wide screen.
Term.prototype.mouseReport = function(button, col, row, release){
  if(!this.mouse) return null;
  const x = Math.min(this.cols, Math.max(1, col)), y = Math.min(this.rows, Math.max(1, row));
  if(this.mouseSgr){
    return "\x1b[<" + button + ";" + x + ";" + y + (release ? "m" : "M");
  }
  if(x > 223 || y > 223) return null;
  const code = release ? 3 : button;
  return "\x1b[M" + String.fromCharCode(32 + code, 32 + x, 32 + y);
};

// What a key sends. Nothing is echoed locally: the remote pty decides what
// comes back, which is exactly why a password prompt stays invisible — the pty
// turns echo off and there is nothing on this side to show it anyway.
//
// The cursor keys have two forms and the program chooses: `ESC [ A` normally,
// `ESC O A` once it has set DECCKM. Sending the wrong one is why an arrow key
// prints a letter inside a full-screen program.
const T_FKEYS = {
  F1:"\x1bOP", F2:"\x1bOQ", F3:"\x1bOR", F4:"\x1bOS",
  F5:"\x1b[15~", F6:"\x1b[17~", F7:"\x1b[18~", F8:"\x1b[19~",
  F9:"\x1b[20~", F10:"\x1b[21~", F11:"\x1b[23~", F12:"\x1b[24~",
};
// The keys whose sequence takes a modifier: `CSI 1 ; m X` for a letter-final
// one, `CSI n ; m ~` for a numbered one. Ctrl-Left is how readline jumps a
// word, and without the modifier it is a plain Left.
const T_CURSOR_KEYS = {ArrowUp:"A", ArrowDown:"B", ArrowRight:"C", ArrowLeft:"D",
                       Home:"H", End:"F"};
const T_TILDE_KEYS = {Insert:2, Delete:3, PageUp:5, PageDown:6};
// On a Mac, Option is how a character is typed — `|` and `~` on a French
// layout, `@` on a German one — not a Meta key. Reading it as Meta sends ESC
// and a letter where the person typed a pipe.
const T_MAC = typeof navigator !== "undefined" &&
              /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "");

function t_modifier(event){
  return 1 + (event.shiftKey ? 1 : 0) + (event.altKey ? 2 : 0) + (event.ctrlKey ? 4 : 0);
}
// Is this key a *character*, to be left for the text path to deliver? AltGr
// arrives as Ctrl and Alt together on Windows, and the key it names is the
// character it composed — `|`, `#`, `{` on an AZERTY keyboard. Treated as a
// control chord it was dropped, and half the punctuation a shell needs could
// not be typed at all.
function keyIsText(event){
  if(!event.key || [...event.key].length !== 1) return false;
  if(event.metaKey) return false;
  const altGr = (event.getModifierState && event.getModifierState("AltGraph")) ||
                (event.ctrlKey && event.altKey);
  if(altGr) return true;
  if(event.ctrlKey) return false;
  if(event.altKey) return T_MAC;
  return true;
}
function keyBytes(event, term){
  const key = event.key || "";
  if(keyIsText(event)) return key;
  if(event.ctrlKey && !event.altKey && !event.metaKey && key.length === 1){
    const code = key.toUpperCase().charCodeAt(0);
    if(code >= 64 && code <= 95) return String.fromCharCode(code - 64);   // ^A..^_
    if(key === "?" || key === "8") return "\x7f";
    if(key === " " || key === "2") return "\x00";
    if(key >= "3" && key <= "7") return String.fromCharCode(key.charCodeAt(0) - 24);
    if(key === "/") return "\x1f";
    return null;
  }
  const mod = t_modifier(event);
  const app = term && term.appCursor;
  if(T_CURSOR_KEYS[key]){
    const final = T_CURSOR_KEYS[key];
    if(mod > 1) return "\x1b[1;" + mod + final;
    return (app ? "\x1bO" : "\x1b[") + final;
  }
  if(T_TILDE_KEYS[key]){
    return "\x1b[" + T_TILDE_KEYS[key] + (mod > 1 ? ";" + mod : "") + "~";
  }
  switch(key){
    case "Enter": return event.altKey ? "\x1b\r" : "\r";
    case "Backspace":
      if(event.ctrlKey) return "\x08";
      return event.altKey ? "\x1b\x7f" : "\x7f";
    case "Tab": return event.shiftKey ? "\x1b[Z" : "\t";
    case "Escape": return "\x1b";
    default: break;
  }
  if(T_FKEYS[key]){
    const plain = T_FKEYS[key];
    if(mod === 1) return plain;
    // F1-F4 are `SS3 P`…; with a modifier they become `CSI 1 ; m P`.
    return plain.startsWith("\x1bO") ? "\x1b[1;" + mod + plain[2]
                                     : plain.slice(0, -1) + ";" + mod + "~";
  }
  if(key.length === 1 && event.altKey && !event.ctrlKey && !event.metaKey){
    return "\x1b" + key;                     // Alt as Meta, off a Mac
  }
  return null;
}

// ---- the screen -------------------------------------------------------------
// A canvas, and the reasons are the two complaints it answers.
//
// **Alignment.** A grid of text in the DOM depends on every glyph having the
// same advance. `btop` draws with box-drawing and braille characters, which
// many monospace fonts do not carry; the browser then falls back per glyph, the
// advance changes mid-line, and every column after it drifts. Drawing each cell
// at `col * cw` removes the question — and `fillText`'s own `maxWidth` condenses
// a glyph that came from a wider fallback into the cell it belongs to.
//
// **Cost.** The DOM version rebuilt a few thousand nodes for a frame in which a
// program moved one line. Here a repaint touches the rows that changed, and a
// row is a handful of canvas calls.
//
// Beside the canvas, three small things the canvas cannot be: the **input** (a
// real editable element, which is the only thing a keyboard — a phone's, an
// IME's, a dead key's — will type into), a **status** strip that says what the
// session is doing, and a **scroll bar** that says where in the scrollback the
// view is. Each one is a node of its own, written with `textContent` and the
// CSSOM, never markup.

const T_A11Y_TICK = 700;        // how often the off-screen text mirror catches up
// Two clicks within this many milliseconds, on the same cell, are one gesture:
// a double click picks a word, a triple click a line.
const T_CLICK_GAP = 450;
// What a word is, for a double click: what a path, an address or an identifier
// is made of, so a click on a file name takes the whole name.
const T_WORD = /[\w\-.\/~:@%+=,#]/;

function TermScreen(host){
  this.host = host;
  host.textContent = "";
  this.canvas = document.createElement("canvas");
  this.canvas.setAttribute("aria-hidden", "true");
  host.appendChild(this.canvas);
  // A screen reader has nothing to read off a canvas, so the same text is kept
  // beside it — off screen, and updated far more slowly than the picture.
  this.mirror = document.createElement("pre");
  this.mirror.className = "t-a11y";
  host.appendChild(this.mirror);
  // The editable element everything typed goes through. Inside the pane, so
  // the pane's own focus ring follows it, and moved to the cursor on every
  // paint, so an input method's candidate window opens where the text goes.
  this.input = document.createElement("textarea");
  this.input.className = "t-input";
  for(const [name, value] of [["autocapitalize", "off"], ["autocorrect", "off"],
                              ["autocomplete", "off"], ["spellcheck", "false"],
                              ["aria-label", t("term.input")], ["tabindex", "-1"]]){
    this.input.setAttribute(name, value);
  }
  host.appendChild(this.input);
  this.bar = document.createElement("div");
  this.bar.className = "t-bar";
  this.bar.hidden = true;
  host.appendChild(this.bar);
  this.back = document.createElement("button");
  this.back.className = "t-back";
  this.back.type = "button";
  this.back.textContent = t("term.back_to_the_bottom");
  this.back.hidden = true;
  host.appendChild(this.back);
  this.back.addEventListener("click", () => { this.toBottom(); this.draw(true); });
  this.status = document.createElement("div");
  this.status.className = "t-status";
  this.status.setAttribute("role", "status");
  this.statusText = document.createElement("span");
  this.statusAction = document.createElement("button");
  this.statusAction.type = "button";
  this.statusAction.className = "primary sm";
  this.statusAction.hidden = true;
  this.status.append(this.statusText, this.statusAction);
  this.status.hidden = true;
  host.appendChild(this.status);

  this.ctx = this.canvas.getContext("2d", {alpha:false});
  this.term = null;
  this.cw = 8; this.lh = 16; this.dpr = 1;
  this.cols = 80; this.rows = 24;
  this.viewTop = 0; this.following = true;
  this.painted = -1; this.lastCursor = null; this.lastSb = 0;
  this.select = null; this.focused = false;
  this.mirrorAt = 0;
  this.clicks = {at:0, count:0, row:-1, col:-1};
  this.measure();
}
TermScreen.prototype.font = function(style){
  const weight = style && style.bold ? "700 " : "";
  const slant = style && style.italic ? "italic " : "";
  return slant + weight + this.size + "px " + this.family;
};
// Measured from the element, once per resize: the cell is whatever the font
// actually advances, and every column is placed on that.
TermScreen.prototype.measure = function(){
  const shown = getComputedStyle(this.host);
  this.family = shown.fontFamily || "monospace";
  this.size = parseFloat(shown.fontSize) || 13;
  this.lh = Math.max(2, Math.round(parseFloat(shown.lineHeight) || this.size * 1.25));
  this.dpr = Math.min(3, window.devicePixelRatio || 1);
  const ctx = this.ctx;
  ctx.font = this.font(null);
  // A run rather than one character: a single glyph's advance is rounded, and
  // the rounding is what makes a long line drift by a pixel a column.
  this.cw = ctx.measureText("0".repeat(32)).width / 32 || 8;
  const padX = (parseFloat(shown.paddingLeft) || 0) + (parseFloat(shown.paddingRight) || 0);
  const padY = (parseFloat(shown.paddingTop) || 0) + (parseFloat(shown.paddingBottom) || 0);
  const width = Math.max(40, this.host.clientWidth - padX);
  const height = Math.max(20, this.host.clientHeight - padY);
  this.cols = Math.max(20, Math.min(400, Math.floor(width / this.cw)));
  this.rows = Math.max(6, Math.min(200, Math.floor(height / this.lh)));
  // Kept in CSS pixels as well: the context is scaled by the device ratio, so
  // everything drawn through it is in those, and reaching for `canvas.width`
  // (which is not) is how a fill ends up three times too wide.
  this.width = width; this.height = height;
  this.canvas.width = Math.round(width * this.dpr);
  this.canvas.height = Math.round(height * this.dpr);
  this.canvas.style.width = width + "px";
  this.canvas.style.height = height + "px";
  ctx.setTransform(this.dpr, 0, 0, this.dpr, 0, 0);
  ctx.textBaseline = "alphabetic";
  // The rows the grid does not fill are still the terminal's: painted once
  // here, or a strip of whatever the canvas held last shows under the screen.
  ctx.fillStyle = T_DEF_BG;
  ctx.fillRect(0, 0, width, height);
  this.painted = -1;
  return {cols:this.cols, rows:this.rows};
};
TermScreen.prototype.attach = function(term){
  this.term = term;
  this.viewTop = 0; this.following = true;
  this.painted = -1; this.lastCursor = null; this.lastSb = term.sbAdded;
  this.select = null;
};
TermScreen.prototype.total = function(){
  const term = this.term;
  return (term.alt() ? 0 : term.scrollback.length) + term.rows;
};
TermScreen.prototype.toBottom = function(){
  this.following = true;
  this.viewTop = Math.max(0, this.total() - this.rows);
};
TermScreen.prototype.scrollBy = function(lines){
  const top = Math.max(0, Math.min(this.total() - this.rows,
                                   this.viewTop + lines));
  if(top === this.viewTop) return false;
  this.viewTop = top;
  this.following = top >= this.total() - this.rows;
  return true;
};
// The line at a screen row: the scrollback above, then the grid.
TermScreen.prototype.rowAt = function(index){
  const term = this.term;
  const above = term.alt() ? 0 : term.scrollback.length;
  if(index < above) return term.scrollback[index];
  const grid = term.screen();
  return grid[index - above] || null;
};
// What the session is doing, said over the screen rather than on it: a message
// painted *into* the canvas was overwritten by the next byte the shell sent,
// and the one painted when a session ended sat on top of its last line.
TermScreen.prototype.say = function(text, action, onAction){
  this.statusText.textContent = text || "";
  this.status.hidden = !text;
  this.statusAction.hidden = !action;
  this.statusAction.textContent = action || "";
  this.statusAction.onclick = action && onAction ? () => onAction() : null;
};

TermScreen.prototype.draw = function(showCursor){
  const term = this.term;
  if(!term) return;
  if(this.following) this.toBottom();
  const cursorOn = showCursor !== false && term.cursorVisible;
  const cursor = cursorOn ? {x:term.x, y:term.y} : null;
  // A full repaint when the view moved under us, and only the rows a program
  // touched otherwise.
  const moved = this.painted !== this.viewTop || term.allDirty ||
                term.sbAdded !== this.lastSb || this.select;
  const wanted = new Set();
  if(moved){
    for(let k = 0; k < this.rows; k++) wanted.add(k);
  }else{
    const above = term.alt() ? 0 : term.scrollback.length;
    for(const y of term.dirty){
      const k = y + above - this.viewTop;
      if(k >= 0 && k < this.rows) wanted.add(k);
    }
    for(const point of [this.lastCursor, cursor]){
      if(!point) continue;
      const k = point.y + above - this.viewTop;
      if(k >= 0 && k < this.rows) wanted.add(k);
    }
  }
  term.dirty.clear(); term.allDirty = false;
  this.lastSb = term.sbAdded; this.painted = this.viewTop;
  this.lastCursor = cursor;
  const above = term.alt() ? 0 : term.scrollback.length;
  for(const k of wanted){
    const row = this.rowAt(this.viewTop + k);
    const onCursor = cursor && (cursor.y + above - this.viewTop) === k ? cursor.x : -1;
    this.drawRow(k, row, onCursor);
  }
  this.back.hidden = this.following;
  this.placeInput(above);
  this.placeBar();
  const now = Date.now();
  if(now - this.mirrorAt > T_A11Y_TICK){
    this.mirrorAt = now;
    // textContent, never markup: this is bytes a remote machine chose.
    this.mirror.textContent = term.lines().slice(-this.rows).join("\n");
  }
};
// The input sits on the cursor. Nobody sees it; an input method does, and
// opens its candidate window there rather than in a corner of the page.
TermScreen.prototype.placeInput = function(above){
  const term = this.term;
  const k = Math.max(0, Math.min(this.rows - 1, term.y + above - this.viewTop));
  this.input.style.left = Math.round(this.canvas.offsetLeft + term.x * this.cw) + "px";
  this.input.style.top = Math.round(this.canvas.offsetTop + k * this.lh) + "px";
};
// Where the view is in the scrollback. Drawn only when there is somewhere to
// scroll to: a full-screen program has no scrollback, and a bar over it would
// be a claim that it does.
TermScreen.prototype.placeBar = function(){
  const total = this.total();
  if(total <= this.rows){ this.bar.hidden = true; return; }
  const span = this.height;
  const size = Math.max(16, Math.round(span * this.rows / total));
  const at = Math.round((span - size) * this.viewTop / Math.max(1, total - this.rows));
  this.bar.style.height = size + "px";
  this.bar.style.top = at + "px";
  this.bar.hidden = false;
};
TermScreen.prototype.drawRow = function(k, row, cursorX){
  const ctx = this.ctx, cw = this.cw, lh = this.lh;
  const top = k * lh;
  ctx.fillStyle = T_DEF_BG;
  ctx.fillRect(0, top, this.width, lh);
  if(!row) return;
  const width = Math.min(row.length, this.cols);
  // Backgrounds first, as runs: a panel is one rectangle, not two hundred.
  let start = 0;
  while(start < width){
    const style = row[start].s;
    let end = start + 1;
    while(end < width && row[end].s === style) end++;
    if(style.back){
      ctx.fillStyle = style.back;
      ctx.fillRect(start * cw, top, (end - start) * cw, lh);
    }
    start = end;
  }
  if(this.select) this.drawSelection(k, top);
  const baseline = top + Math.round(lh * 0.78);
  let run = "", runAt = 0, runStyle = null;
  const flush = () => {
    if(run.trim()){
      ctx.fillStyle = runStyle.front;
      ctx.globalAlpha = runStyle.dim ? 0.62 : 1;
      ctx.font = this.font(runStyle);
      // maxWidth: a glyph that came from a wider fallback font is condensed
      // into the cells it belongs to rather than pushing its neighbours along.
      ctx.fillText(run, runAt * cw, baseline, run.length * cw);
      ctx.globalAlpha = 1;
    }
    run = "";
  };
  for(let column = 0; column < width; column++){
    const cell = row[column];
    if(cell.w === 0) continue;
    const style = cell.s;
    const glyph = style.hidden ? " " : (cell.c || " ");
    // A run is only ever plain ASCII of width one: those are the characters the
    // measured advance was taken from, so drawing them together lands each one
    // exactly where drawing them apart would. Everything else — a box, a
    // braille cell, a wide form — is placed on its own column, which is the
    // whole reason this is a canvas.
    const simple = cell.w === 1 && glyph.length === 1 &&
                   glyph >= " " && glyph < "\x7f";
    if(simple && style === runStyle && runAt + run.length === column){
      run += glyph;
      continue;
    }
    flush();
    if(simple){ runStyle = style; runAt = column; run = glyph; continue; }
    runStyle = null;
    if(glyph === " ") continue;
    ctx.fillStyle = style.front;
    ctx.globalAlpha = style.dim ? 0.62 : 1;
    ctx.font = this.font(style);
    ctx.fillText(glyph, column * cw, baseline, cw * Math.max(1, cell.w));
    ctx.globalAlpha = 1;
  }
  flush();
  // Underlines and strikes once the text is down, so a decoration is never
  // painted over by the glyph beside it. A blank cell carries them too — an
  // underlined space is underlined.
  for(let column = 0; column < width; column++){
    const cell = row[column];
    if(cell.w !== 0 && (cell.s.under || cell.s.strike)){
      this.decorate(ctx, column, top, cell.w, cell.s);
    }
  }
  if(cursorX >= 0 && cursorX < this.cols) this.drawCursor(cursorX, top, row[cursorX]);
};
TermScreen.prototype.decorate = function(ctx, column, top, width, style){
  ctx.fillStyle = style.front;
  const span = Math.max(1, width) * this.cw;
  if(style.under) ctx.fillRect(column * this.cw, top + this.lh - 2, span, 1);
  if(style.strike) ctx.fillRect(column * this.cw, top + Math.round(this.lh * 0.55), span, 1);
};
// The cursor takes the shape the program asked for — an editor shows a bar
// while inserting and a block otherwise — and an outline while the pane does
// not have the keyboard, so a glance says where typing would go.
TermScreen.prototype.drawCursor = function(column, top, cell){
  const ctx = this.ctx, cw = this.cw, lh = this.lh;
  const style = (cell && cell.s) || T_PLAIN;
  const colour = style.front || T_DEF_FG;
  const wide = cell && cell.w === 2 ? 2 : 1;
  if(!this.focused){
    ctx.strokeStyle = colour;
    ctx.lineWidth = 1;
    ctx.strokeRect(column * cw + 0.5, top + 0.5, cw * wide - 1, lh - 1);
    return;
  }
  const shape = this.term ? this.term.cursorShape : "block";
  ctx.fillStyle = colour;
  if(shape === "bar"){ ctx.fillRect(column * cw, top, 2, lh); return; }
  if(shape === "under"){ ctx.fillRect(column * cw, top + lh - 2, cw * wide, 2); return; }
  ctx.fillRect(column * cw, top, cw * wide, lh);
  const glyph = cell && cell.c && cell.c !== " " ? cell.c : "";
  if(glyph){
    ctx.fillStyle = style.back || T_DEF_BG;
    ctx.font = this.font(style);
    ctx.fillText(glyph, column * cw, top + Math.round(lh * 0.78), cw * wide);
  }
};
TermScreen.prototype.drawSelection = function(k, top){
  const span = this.selectionOn(this.viewTop + k);
  if(!span) return;
  this.ctx.fillStyle = T_SELECT;
  this.ctx.fillRect(span[0] * this.cw, top, (span[1] - span[0]) * this.cw, this.lh);
};
TermScreen.prototype.ordered = function(){
  let from = this.select.from, to = this.select.to;
  if(from.row > to.row || (from.row === to.row && from.col > to.col)){
    from = this.select.to; to = this.select.from;
  }
  return [from, to];
};
TermScreen.prototype.selectionOn = function(line){
  if(!this.select) return null;
  const [from, to] = this.ordered();
  if(line < from.row || line > to.row) return null;
  const left = line === from.row ? from.col : 0;
  const right = line === to.row ? to.col : this.cols;
  return right > left ? [left, right] : null;
};

// ---- where the pointer is, in cells -----------------------------------------

// Two answers, because two questions are asked. A selection's edge falls
// *between* cells, so it rounds to the nearest boundary; a click a program
// reported is *on* a cell, so it is the cell the pointer is over. Rounding the
// second sent every click on the right half of a cell to its neighbour.
TermScreen.prototype.pointAt = function(event){
  const rect = this.canvas.getBoundingClientRect();
  const x = (event.clientX - rect.left) / this.cw;
  const col = Math.max(0, Math.min(this.cols, Math.round(x)));
  const cell = Math.max(0, Math.min(this.cols - 1, Math.floor(x)));
  const k = Math.max(0, Math.min(this.rows - 1,
    Math.floor((event.clientY - rect.top) / this.lh)));
  return {row: this.viewTop + k, col: col, cell: cell, screenRow: k};
};
// One click starts a selection, two pick the word under the pointer, three the
// whole line — what every terminal does, and what a person reaches for when
// they want a path out of a listing.
TermScreen.prototype.beginSelect = function(event){
  const at = this.pointAt(event);
  const now = Date.now(), last = this.clicks;
  const again = now - last.at < T_CLICK_GAP && last.row === at.row &&
                Math.abs(last.col - at.cell) <= 1;
  this.clicks = {at: now, count: again ? Math.min(3, last.count + 1) : 1,
                 row: at.row, col: at.cell};
  const count = this.clicks.count;
  if(count === 1){
    this.select = {from:at, to:at, mode:1};
    return;
  }
  const line = this.term ? t_rowText(this.rowAt(at.row) || []) : "";
  if(count === 3){
    this.select = {from:{row:at.row, col:0}, to:{row:at.row, col:line.length}, mode:3};
    return;
  }
  let left = at.cell, right = at.cell;
  if(T_WORD.test(line[at.cell] || " ")){
    while(left > 0 && T_WORD.test(line[left - 1])) left--;
    while(right < line.length && T_WORD.test(line[right])) right++;
  }else right = at.cell + 1;
  this.select = {from:{row:at.row, col:left}, to:{row:at.row, col:right}, mode:2};
};
TermScreen.prototype.extendSelect = function(event){
  if(!this.select || this.select.mode !== 1) return false;
  this.select.to = this.pointAt(event);
  return true;
};
// A press and a release on the same spot is a click, not a selection. Keeping
// it as an empty one hid the cursor until something else was selected.
TermScreen.prototype.endSelect = function(){
  if(!this.select) return false;
  const from = this.select.from, to = this.select.to;
  if(from.row === to.row && from.col === to.col) return this.clearSelect();
  return true;
};
TermScreen.prototype.clearSelect = function(){
  if(!this.select) return false;
  this.select = null;
  this.painted = -1;                       // the highlight has to come off
  return true;
};
TermScreen.prototype.selected = function(){
  if(!this.select || !this.term) return "";
  const [from, to] = this.ordered();
  if(from.row === to.row && from.col === to.col) return "";
  return this.term.range({row:from.row, col:from.col},
                         {row:to.row, col:to.col}).text;
};

// ---- one shell session -----------------------------------------------------
// Both pages drive a session through this. It owns the terminal, the screen it
// is drawn on, the keyboard, the reading loop and the sid; the page owns the
// chrome around it and says what to do when it opens or closes.
//
// The read is a *held* request: the console answers the moment the pty produces
// bytes, and the loop asks again straight away. So an idle shell costs one
// parked request rather than a question several times a second, and what a
// person sees after a keystroke costs one round trip instead of one round trip
// plus half a polling interval.
//
// The keyboard is the session's too, and that is a fix rather than a tidy-up.
// Each page used to read keys off its own element, two different ways: the
// panel on /fleet lost every character typed with AltGr — `|`, `~`, `#`, `{`
// on an AZERTY keyboard — and neither took a dead key or an input method. Text
// now arrives the way it arrives in any editable field, through `input`, and
// only what is not text (Enter, the arrows, a control chord) is read off the
// key itself.
const SHELL_RETRY = 700;        // after a failed read, before trying again
const SHELL_MISSES = 20;        // …and how many in a row before giving up
const SHELL_SHAKY = 3;          // misses before the screen says the link is shaky
// What one request types, in UTF-16 units: a machine takes 8192 bytes at a time
// and drops a longer one whole, and a unit is at most three bytes.
const SHELL_CHUNK = 2700;
const SHELL_PASTE_MAX = 1 << 20;      // a longer text goes as a file
const SHELL_REPLIES_MAX = 1 << 16;    // answers owed to a program that asks without reading
// What is drawn in one go, and for how long, before the page gets its turn: the
// bytes are a program's, and a screenful of the dearest ones must not hold a tab.
const SHELL_SLICE = 2048, SHELL_SLICE_MS = 12;

// Text from a clipboard, as typing: line ends as Enter sends them, and no other
// control character. A page can put one in what it lets somebody copy; an escape
// would drive the terminal, and the mark that ends a bracketed paste would let
// the rest run as though it had been typed.
function pasteText(text){
  return String(text || "").replace(/\r?\n/g, "\r")
    .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/g, "");
}

function t_ctrlChar(text){
  const code = text.toUpperCase().charCodeAt(0);
  if(code >= 64 && code <= 95) return String.fromCharCode(code - 64);   // ^A..^_
  if(text === "?") return "\x7f";
  if(text === " ") return "\x00";
  return text;
}

function ShellSession(box, handlers){
  this.box = box;
  this.on = handlers || {};
  this.node = null; this.sid = null; this.rid = null; this.off = 0; this.term = null;
  this.size = {cols:80, rows:24};
  this.screen = new TermScreen(box);
  // Every session has a turn of its own: an answer that comes back in another
  // turn belongs to a shell — often a machine — no longer on this screen.
  this.turn = 0; this.reading = 0; this.stopped = true; this.retry = null;
  this.pending = ""; this.owed = ""; this.sending = null; this.frame = null; this.refused = false;
  this.decoder = null; this.lastCell = null; this.misses = 0;
  this.dragging = false; this.composing = false; this.replaying = false;
  // Ctrl and Alt held for the next key by a page's key row — a touch screen
  // does not press two keys at once.
  this.sticky = {ctrl:false, alt:false};
  // The node a session just ended on: Enter, or the button, opens a new one
  // there, the way a terminal window offers to reconnect rather than going dead.
  this.ended = null;
  this.bind();
}
const t_notOpened = (reason) => reason
  ? t("term.could_not_open_because", {reason: String(reason)}) : t("term.could_not_open");
ShellSession.prototype.say = function(text, action, onAction){
  this.screen.say(text, action, onAction);
};
// A new turn, at every start and every end: whatever was asked for before is no
// longer awaited, and what was typed but not sent goes nowhere — least of all to
// the next machine.
ShellSession.prototype.begin = function(){
  this.turn += 1;
  this.pending = ""; this.sending = null; this.owed = "";
  return this.turn;
};
// "live", "opening", "ended" or "idle": what a page says about this session is
// derived from here, never remembered beside it.
ShellSession.prototype.state = function(){
  return this.sid ? "live" : this.node ? "opening" : this.ended ? "ended" : "idle";
};
ShellSession.prototype.told = function(){ if(this.on.state) this.on.state(this); };
ShellSession.prototype.newTerm = function(){
  const fit = this.screen.measure();
  this.size = {cols:fit.cols, rows:fit.rows};
  this.term = new Term(fit.cols, fit.rows);
  // A program that asks the terminal a question waits for the answer, so the
  // reply goes back up the same pipe the keystrokes do.
  this.term.onReply = (text) => {
    if(this.pending.length < SHELL_REPLIES_MAX) this.send(text);
  };
  this.decoder = new TextDecoder();
  this.screen.attach(this.term);
  this.screen.say("");
  this.paint(true);
};
ShellSession.prototype.open = async function(node){
  const closed = this.stop();
  const turn = this.begin();
  await closed;
  if(turn !== this.turn) return false;
  this.node = node; this.sid = null; this.rid = null; this.off = 0;
  this.stopped = false; this.misses = 0; this.ended = null; this.replaying = false;
  this.newTerm();
  this.say(t("term.opening"));
  this.told();
  let answer;
  try{
    answer = await apiJson("/api/fleet/shell", "POST",
                           {node, cols:this.size.cols, rows:this.size.rows});
  }catch(_){ answer = {ok:false, data:{}}; }
  if(turn !== this.turn){
    if(answer.ok && answer.data) this.discard(node, "", answer.data.rid);
    return false;
  }
  if(!answer.ok){
    this.node = null; this.stopped = true; this.ended = node;
    this.told();
    this.say(t_notOpened(answer.data && answer.data.error),
             t("common.retry"), () => this.reopen());
    return false;
  }
  // The open answers over the mesh, later. Reading by *this request's* id is
  // what makes the session the one just asked for: reading by node picked up
  // whichever shell on that machine was newest — a forgotten one from another
  // tab as readily as this one.
  this.rid = (answer.data && answer.data.rid) || null;
  this.loop();
  return true;
};
// A shell nobody is looking at any more, closed on its machine. Left while it
// was opening it has no `sid` yet, so it is found by the request that asked.
ShellSession.prototype.discard = async function(node, sid, rid){
  try{
    if(!sid && rid){
      const answer = await apiJson("/api/fleet/shell?rid=" + encodeURIComponent(rid) +
                                   "&offset=0&wait=1");
      sid = answer.ok && answer.data ? answer.data.sid : "";
    }
    if(sid) await api("/api/fleet/close", "POST", {node, sid});
  }catch(_){}
};
// Attaching rather than opening: a shell this console already holds — one this
// tab did not start — is picked back up instead of a second one being spawned.
ShellSession.prototype.attach = function(node){
  this.begin();
  this.node = node; this.sid = null; this.rid = null; this.off = 0;
  this.stopped = false; this.misses = 0; this.ended = null;
  this.newTerm();
  this.replaying = true;
  this.told();
  this.loop();
};
// A session that ended, opened again on the same machine — or picked back up,
// if it never actually ended and only the link to it went.
ShellSession.prototype.reopen = async function(){
  const node = this.ended || this.node, turn = this.turn;
  if(!node) return false;
  let answer = null;
  try{
    answer = await apiJson("/api/fleet/shell?node=" + encodeURIComponent(node) + "&offset=0");
  }catch(_){ answer = null; }
  if(turn !== this.turn) return false;
  if(answer && answer.ok && answer.data && answer.data.open){
    this.attach(node);
    return true;
  }
  return this.open(node);
};
ShellSession.prototype.loop = function(){
  const turn = this.turn;
  if(this.reading === turn || this.stopped) return;
  this.reading = turn;
  this.read(turn).finally(() => {
    if(this.reading === turn) this.reading = 0;
    if(turn !== this.turn || this.stopped || !this.node) return;
    this.loop();
  });
};
ShellSession.prototype.read = async function(turn){
  if(!this.node) return;
  const where = this.sid ? "sid=" + encodeURIComponent(this.sid)
              : (this.rid ? "rid=" + encodeURIComponent(this.rid)
                          : "node=" + encodeURIComponent(this.node));
  let answer;
  try{
    answer = await apiJson("/api/fleet/shell?" + where + "&offset=" + this.off + "&wait=1");
  }catch(_){ return turn === this.turn ? this.miss() : undefined; }
  // Held for as long as the shell was quiet: another may have been opened since.
  if(turn !== this.turn) return;
  if(!answer.ok && answer.data && answer.data.failed){
    // The far node refused, or could not start one: a reason, not a delay.
    return this.end(t_notOpened(answer.data.error));
  }
  if(!answer.ok || !answer.data) return this.miss();   // not open yet, or gone
  if(this.misses >= SHELL_SHAKY) this.say("");
  this.misses = 0;
  const data = answer.data;
  if(!this.sid){
    this.sid = data.sid; this.off = 0; this.rid = null;
    this.say("");                              // whatever it said, it is live now
    this.told();
  }
  if(data.data){
    if(!this.term) this.newTerm();
    // Streaming: a multi-byte character split across two reads has to survive
    // the join, or a box-drawing screen fills with replacement glyphs.
    let text;
    try{ text = this.decoder.decode(t_bytes(data.data), {stream:true}); }
    catch(_){ text = ""; }
    await this.feed(turn, text);
    if(turn !== this.turn) return;
  }
  this.replaying = false;
  this.off = data.seq;
  if(!data.open){
    this.end(data.status ? t("term.session_ended_with", {status: String(data.status)})
                         : t("term.session_ended"));
  }
};
// What came in, drawn a slice at a time. The next read waits for the last slice,
// so a program that draws faster than it can be shown is slowed, not queued.
ShellSession.prototype.feed = async function(turn, text){
  const term = this.term, quiet = this.replaying;
  let at = 0;
  while(at < text.length && turn === this.turn){
    const until = performance.now() + SHELL_SLICE_MS;
    do{
      let end = at + SHELL_SLICE;
      if(/[\ud800-\udbff]/.test(text[end - 1] || "")) end++;        // one character, not two halves
      term.quiet = quiet;
      term.write(text.slice(at, end));
      term.quiet = false;
      at = end;
    }while(at < text.length && performance.now() < until);
    this.paint();
    if(at < text.length) await new Promise((resolve) => setTimeout(resolve));
  }
};
ShellSession.prototype.end = function(message){
  this.paint(true);
  this.begin();
  this.ended = this.node;
  this.node = null; this.sid = null; this.rid = null; this.stopped = true;
  this.say(message, t("term.open_a_new_one"), () => this.reopen());
  this.told();
};
// A read that answered nothing. Retried, but not for ever: a session the
// console has forgotten answers 404 as readily as one that is merely slow to
// open, and a loop that cannot tell them apart is a tab asking a question
// nobody will ever answer.
ShellSession.prototype.miss = function(){
  this.misses += 1;
  if(this.misses < SHELL_MISSES){
    if(this.misses === SHELL_SHAKY && this.sid) this.say(t("term.connection_lost"));
    return new Promise((resolve) => { this.retry = setTimeout(resolve, SHELL_RETRY); });
  }
  this.end(this.sid ? t("term.disconnected") : t("term.could_not_open"));
  return Promise.resolve();
};
// Repaints are coalesced to one a frame, by the browser's own clock: a program
// redrawing a whole screen sends it in several chunks, and painting each one is
// the same picture three times — out of step with the display on top of it.
ShellSession.prototype.paint = function(now){
  if(now){
    if(this.frame){ cancelAnimationFrame(this.frame); this.frame = null; }
    this.draw();
    return;
  }
  if(this.frame) return;
  this.frame = requestAnimationFrame(() => { this.frame = null; this.draw(); });
};
ShellSession.prototype.draw = function(){
  if(!this.term) return;
  this.screen.draw(!!this.sid);
  this.box.classList.toggle("t-mouse", !!this.term.mouse);
};
// Keystrokes are queued, never fired in parallel. One request per key looks
// fine and is not: two POSTs in flight reach a threaded server in whichever
// order they finish, so typing quickly delivers `panle` instead of `panel`.
// Draining a buffer keeps the order and coalesces a burst into one request; a
// long one goes in pieces, each no longer than a machine takes.
ShellSession.prototype.send = function(text){
  if(!this.sid || !text) return Promise.resolve();
  this.pending += this.owed + text;
  this.owed = "";
  if(!this.sending){
    // One turn of the event loop before the first send: two keys pressed in the
    // same tick — a paste, a key repeat — then cost one request rather than
    // two, and nothing waits on a timer for it.
    const turn = this.turn;
    this.sending = Promise.resolve().then(() => this.drain(turn));
  }
  return this.sending;
};
ShellSession.prototype.drain = async function(turn){
  try{
    while(turn === this.turn && this.pending && this.sid){
      let size = Math.min(this.pending.length, SHELL_CHUNK);
      if(size < this.pending.length && /[\ud800-\udbff]/.test(this.pending[size - 1])) size--;
      const text = this.pending.slice(0, size);
      this.pending = this.pending.slice(size);
      let answer = null;
      try{
        answer = await apiJson("/api/fleet/input", "POST",
                               {node:this.node, sid:this.sid, data:t_b64(text)});
      }catch(_){}
      if(turn !== this.turn) return;
      if(answer && answer.ok && answer.data.ok !== false){ this.refused = false; continue; }
      this.notTaken(text, answer && answer.data.error);
    }
  }finally{ if(turn === this.turn) this.sending = null; }
};
// A piece the machine did not take. What follows it is dropped with it — half a
// command is another command — and it is said, once until something gets through.
// A program left waiting for the end of a paste is given it before the next key.
ShellSession.prototype.notTaken = function(text, reason){
  if((text + this.pending).includes(T_PASTE_END)) this.owed = T_PASTE_END;
  this.pending = "";
  if(!this.refused) toast(t("term.not_delivered"), "danger",
                          reason ? String(reason) : t("term.that_node_could_not_be_reached"));
  this.refused = true;
};
// Something a person typed, from whichever path it came by. The sticky
// modifiers of a page's key row apply here, once; typing takes the view back
// to the bottom and drops a selection, as it does in every terminal.
ShellSession.prototype.typed = function(text, chord){
  if(!text) return Promise.resolve();
  if(!chord && (this.sticky.ctrl || this.sticky.alt)){
    if(this.sticky.ctrl && [...text].length === 1) text = t_ctrlChar(text);
    if(this.sticky.alt) text = "\x1b" + text;
    this.sticky.ctrl = this.sticky.alt = false;
    if(this.on.sticky) this.on.sticky(this.sticky);
  }
  let moved = this.screen.clearSelect();
  if(!this.screen.following){ this.screen.toBottom(); moved = true; }
  if(moved) this.paint(true);
  return this.send(text);
};
ShellSession.prototype.toggleSticky = function(name){
  this.sticky[name] = !this.sticky[name];
  if(this.on.sticky) this.on.sticky(this.sticky);
};
// The pty is told the size it actually has, and the emulator's own grid follows
// it. Telling one and not the other is the bug that makes every full-screen
// program look broken: the program lays out to one width and the screen holds
// another.
ShellSession.prototype.fit = async function(){
  if(!this.term) return;
  const fit = this.screen.measure();
  if(fit.cols === this.size.cols && fit.rows === this.size.rows){
    this.paint(true);
    return;
  }
  this.size = {cols:fit.cols, rows:fit.rows};
  this.term.resize(fit.cols, fit.rows);
  this.screen.toBottom();
  this.paint(true);
  if(!this.sid) return;
  try{
    await api("/api/fleet/resize", "POST",
              {node:this.node, sid:this.sid, cols:fit.cols, rows:fit.rows});
  }catch(_){}
};
// A program that turned mouse reporting on is *waiting* for these: without them
// a pointer does nothing in `btop`, `htop` or `less`, and a click that does
// nothing reads as a broken terminal rather than a missing feature.
ShellSession.prototype.mouse = function(event, kind){
  const term = this.term;
  if(!term || !term.mouse || !this.sid) return false;
  const at = this.screen.pointAt(event);
  const row = at.screenRow + 1, col = at.cell + 1;
  if(row < 1 || row > term.rows) return false;
  let button;
  if(kind === "wheel") button = event.deltaY < 0 ? 64 : 65;
  else button = event.button === 1 ? 1 : (event.button === 2 ? 2 : 0);
  if(kind === "move"){
    if(term.mouse < 1002) return false;
    if(term.mouse === 1002 && event.buttons === 0) return false;
    const key = col + ":" + row;
    if(this.lastCell === key) return true;      // one report per cell, not per pixel
    this.lastCell = key;
    button = (event.buttons === 0 ? 3 : button) + 32;
  }
  if(event.shiftKey) button += 4;
  if(event.altKey) button += 8;
  if(event.ctrlKey) button += 16;
  const report = term.mouseReport(button, col, row,
                                  kind === "up" && term.mouseSgr);
  if(report === null) return false;
  if(kind === "up" && !term.mouseSgr){
    this.send(term.mouseReport(3, col, row, false));
    return true;
  }
  this.send(report);
  return true;
};
ShellSession.prototype.focus = function(){
  const input = this.screen.input;
  try{ input.focus({preventScroll:true}); }catch(_){ input.focus(); }
};
ShellSession.prototype.blur = function(){ this.screen.input.blur(); };
// A key that is not text. Text is left alone here and arrives through `input`,
// which is the one path that every keyboard — an AZERTY one with AltGr, a dead
// key, an input method, a phone's — actually types through.
ShellSession.prototype.onKey = function(event){
  if(event.isComposing || event.keyCode === 229) return;      // an IME has it
  const key = event.key || "";
  const chord = event.ctrlKey || event.metaKey;
  const letter = key.toLowerCase();
  // Copy and paste stay the browser's: Ctrl-C copies while something is
  // selected and is ^C otherwise, Ctrl-V and Shift-Insert paste, and the shifted
  // pair do both without ever reaching the pty.
  if(chord && event.shiftKey && letter === "c"){ event.preventDefault(); this.copy(); return; }
  if(chord && letter === "v") return;
  if(event.shiftKey && key === "Insert") return;
  if(chord && letter === "c" && this.screen.selected()) return;
  // Shift with a page key scrolls the scrollback rather than reaching the pty —
  // the convention every terminal uses, and the only way back up now that the
  // screen is drawn rather than laid out.
  if(event.shiftKey && (key === "PageUp" || key === "PageDown")){
    if(this.screen.scrollBy((key === "PageUp" ? -1 : 1) * (this.screen.rows - 1))){
      this.paint(true);
    }
    event.preventDefault();
    return;
  }
  if(!this.sid){
    if(key === "Enter" && this.ended){ event.preventDefault(); this.reopen(); }
    return;
  }
  if(keyIsText(event)) return;                 // `input` delivers it
  const bytes = keyBytes(event, this.term);
  if(bytes === null) return;
  event.preventDefault();
  // A modifier held on a real keyboard is already in `bytes`; the sticky ones
  // are for a key row, and must not be applied twice.
  this.typed(bytes, event.ctrlKey || event.altKey || event.metaKey);
};
ShellSession.prototype.onText = function(kind){
  if(this.composing) return;
  const input = this.screen.input;
  const text = input.value;
  input.value = "";
  if(!text) return;
  if(!this.sid){
    if(this.ended && /[\r\n]/.test(text)) this.reopen();
    return;
  }
  // Dropped on the pane, or offered by a phone's keyboard: a paste all the same,
  // and one with a line inside it runs that line.
  if(/^insertFrom/.test(kind || "") || /[\r\n]+[^\r\n]/.test(text)) return this.paste(text);
  // Enter arrives as a line break from a soft keyboard; a pty wants a return.
  this.typed(text.replace(/\r?\n/g, "\r"));
};
ShellSession.prototype.copy = function(){
  const text = this.screen.selected();
  if(text) copyText(text);
};
// Bracketed paste: a program that asked for it wants to know the text arrived
// as a paste rather than as typing — which is what stops an editor
// auto-indenting every line of it, and a shell running each one. `pasteText` has
// already taken out whatever could end the bracket early. Without a bracket a
// line end *is* Enter, so a text that holds one is shown and asked about first.
const T_PASTE_START = "\x1b[200~", T_PASTE_END = "\x1b[201~";
ShellSession.prototype.paste = async function(raw){
  const text = pasteText(raw), turn = this.turn;
  if(!text || !this.sid) return;
  if(text.length > SHELL_PASTE_MAX){
    toast(t("term.too_long_to_paste", {size: fmtBytes(text.length)}), "warn");
    return;
  }
  const bracketed = () => !!(this.term && this.term.bracketed);
  if(!bracketed() && text.includes("\r")){
    const shown = text.replace(/\r/g, "\n");
    const agreed = await confirmAction({title:t("term.paste_and_run"),
      body:'<p class="small">' + esc(t("term.each_line_runs")) + '</p><pre class="t-paste">' +
        esc(shown.slice(0, 4000) + (shown.length > 4000 ? "…" : "")) + "</pre>",
      confirmLabel:t("term.paste"), danger:true});
    if(turn !== this.turn || !this.sid) return;
    this.focus();
    if(!agreed) return;
  }
  return this.typed(bracketed() ? T_PASTE_START + text + T_PASTE_END : text, true);
};
// Selection and scrollback, for when no program asked for the pointer. Both are
// the screen's, not the browser's — there is no text in the DOM to select.
ShellSession.prototype.bind = function(){
  const box = this.box, screen = this.screen, input = screen.input;
  const ours = (event) => !event.target.closest(".t-status, .t-back");
  box.addEventListener("mousedown", (event) => {
    if(!ours(event)) return;
    // Shift bypasses mouse reporting, the way every terminal does it: without
    // it there is no way to select text out of a program that took the pointer.
    if(!event.shiftKey && this.mouse(event, "down")){
      event.preventDefault();
      this.focus();
      return;
    }
    if(event.button !== 0) return;
    this.dragging = true;
    screen.beginSelect(event);
    screen.painted = -1;
    this.paint(true);
    // Kept from moving the focus to the pane: the keyboard belongs to the input.
    event.preventDefault();
  });
  box.addEventListener("mousemove", (event) => {
    if(this.dragging){
      if(screen.extendSelect(event)){ screen.painted = -1; this.paint(); }
      return;
    }
    this.mouse(event, "move");
  });
  window.addEventListener("mouseup", (event) => {
    if(this.dragging){
      this.dragging = false;
      screen.extendSelect(event);
      screen.endSelect();
      this.paint(true);
      this.focus();
      return;
    }
    this.mouse(event, "up");
  });
  box.addEventListener("wheel", (event) => {
    if(!event.shiftKey && this.mouse(event, "wheel")){ event.preventDefault(); return; }
    if(!this.term) return;
    const lines = event.deltaMode === 1 ? event.deltaY : event.deltaY / screen.lh;
    if(screen.scrollBy(Math.round(lines) || (event.deltaY > 0 ? 1 : -1))){
      this.paint(true);
      event.preventDefault();
    }
  }, {passive:false});
  // The pane can take the focus from the keyboard (it is in the tab order); it
  // hands it straight to the input, which is where typing has to land.
  box.addEventListener("focus", (event) => { if(event.target === box) this.focus(); });
  input.addEventListener("focus", () => {
    // A dialog that closes gives the focus back without a caret, and Chromium
    // then types nowhere: every key pressed, none delivered.
    input.setSelectionRange(input.value.length, input.value.length);
    screen.focused = true; box.classList.add("t-focus"); this.paint(true);
  });
  input.addEventListener("blur", () => {
    screen.focused = false; box.classList.remove("t-focus"); this.paint(true);
  });
  input.addEventListener("keydown", (event) => this.onKey(event));
  input.addEventListener("compositionstart", () => { this.composing = true; });
  input.addEventListener("compositionend", () => {
    this.composing = false;
    this.onText();
  });
  input.addEventListener("input", (event) => this.onText(event.inputType));
  input.addEventListener("beforeinput", (event) => {
    // Backspace on an empty field produces no `input` event at all, so on a
    // phone — whose keyboard names no key — it has to be caught here.
    if(event.inputType === "deleteContentBackward" && !input.value){
      event.preventDefault();
      if(this.sid) this.typed("\x7f");
    }
  });
  const paste = (event) => {
    event.preventDefault();
    if(!this.sid) return;
    this.paste((event.clipboardData || window.clipboardData).getData("text"));
  };
  input.addEventListener("paste", paste);
  const copy = (event) => {
    const picked = screen.selected();
    if(!picked) return;
    event.preventDefault();
    event.clipboardData.setData("text/plain", picked);
  };
  input.addEventListener("copy", copy);
  box.addEventListener("copy", copy);
  box.addEventListener("contextmenu", (event) => {
    if(this.term && this.term.mouse) event.preventDefault();
  });
};
ShellSession.prototype.halt = function(){
  this.stopped = true;
  if(this.retry){ clearTimeout(this.retry); this.retry = null; }
  if(this.frame){ cancelAnimationFrame(this.frame); this.frame = null; }
};
// The same session, read again from where it was: signing in a second time gives
// back the page, not another terminal on the same pane.
ShellSession.prototype.resume = function(){
  if(!this.node) return;
  this.begin();
  this.stopped = false; this.misses = 0;
  this.loop();
};
ShellSession.prototype.stop = async function(){
  this.halt();
  this.begin();
  const node = this.node, sid = this.sid, rid = this.rid;
  this.node = null; this.sid = null; this.rid = null; this.ended = null;
  this.told();
  if(!sid){ if(rid) this.discard(node, "", rid); return; }
  this.say(t("term.press_open"));
  await this.discard(node, sid);
};
// The session that ended, no longer offered again: the machine being pointed at
// is another one by now, and Enter must not open a shell on the old one.
ShellSession.prototype.forget = function(){
  if(!this.ended) return;
  this.ended = null;
  this.say(t("term.press_open"));
  this.told();
};
ShellSession.prototype.live = function(){ return !!this.sid; };
ShellSession.prototype.copyText = function(){
  const picked = this.screen.selected();
  return picked || (this.term ? this.term.text() : "");
};

// ---- the machine shown is the machine connected ------------------------------
// A picker beside a terminal is read as the terminal's title: whoever sees
// `beta` there types for `beta`. So while a session is held on a machine the
// picker names that machine, and leaving it is a question — asked before
// anything changes, and answered by closing the shell rather than by hiding it.

function optionName(select, id){
  const option = Array.from(select.options).find((entry) => entry.value === id);
  return option ? option.textContent : shortId(id);
}
// True once `select` may name `wanted`, and does.
async function switchShell(session, select, wanted){
  const held = session ? session.node : null;
  if(held && held !== wanted){
    const name = optionName(select, held), other = optionName(select, wanted);
    select.value = held;
    const agreed = await confirmAction({title:t("term.close_the_shell_on", {name}),
      body:'<p class="small">' + esc(t("term.close_the_shell_to_switch", {name, other})) +
        '</p><p class="mono tiny muted">' + esc(held) + "</p>",
      confirmLabel:t("term.close_and_switch"), danger:true});
    if(!agreed) return false;
    await session.stop();
  }
  select.value = wanted;
  if(session && session.ended !== wanted) session.forget();
  return true;
}
// Which machine the terminal is on, in words, on the chip beside it.
function paintShellState(session, select, chip){
  const state = session.state();
  const name = session.node ? optionName(select, session.node) : "";
  chip.textContent = state === "live" ? t("term.connected_to", {name})
    : state === "opening" ? t("term.opening_on", {name})
    : state === "ended" ? t("term.closed") : t("term.idle");
  chip.title = session.node || "";
  chip.className = "badge" + (state === "live" ? " ok" : "");
}

// base64 both ways, without a callback per byte. `atob` and `btoa` are the only
// pair in the platform that does this, and a screen `btop` draws is tens of
// kilobytes several times a second — a per-character closure there is real time.
function t_bytes(encoded){
  const raw = atob(encoded);
  const out = new Uint8Array(raw.length);
  for(let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}
function t_b64(text){
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for(let i = 0; i < bytes.length; i += 8192){
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
  }
  return btoa(binary);
}
"""


PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0a0f16">
<title data-i18n="term.nmesh_terminal">NMesh Terminal</title>
<script src="/theme.js"></script>
<script src="/i18n.js"></script>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/term.css">
</head>
<body data-app-name="NMesh Terminal">

<div id="login" class="gate hidden">
  <form id="login-form">
    <div class="mark" aria-hidden="true" data-i18n="console.nm">NM</div>
    <div><p class="eyebrow" data-i18n="term.terminal">Terminal</p><h1 data-i18n="fleet.sign_in">Sign in</h1></div>
    <p class="muted small" data-i18n="term.the_terminal_uses_the_console">The terminal uses the console password of this machine.</p>
    <label class="field"><span data-i18n="console.console_password">Console password</span>
      <input id="password" type="password" autocomplete="current-password" autofocus></label>
    <button type="submit" class="primary wide" data-i18n="fleet.sign_in">Sign in</button>
    <p id="err" class="msg error" role="alert"></p>
  </form>
</div>

<div id="page" class="page hidden">
  <header class="tbar">
    <a class="btn ghost sm" href="/fleet" title="Back to Fleet" data-i18n="fleet.fleet" data-i18n-attr="title:term.back_to_the_fleet">Fleet</a>
    <label class="sr-only" for="node" data-i18n="node.node">Machine</label>
    <select id="node" class="sm"></select>
    <span id="state" class="badge" data-i18n="term.idle">idle</span>
    <span class="grow"></span>
    <button id="open" class="primary sm" data-i18n="term.open">Open</button>
    <button id="files-open" class="ghost sm" data-i18n="term.files">Files</button>
    <button id="copy" class="ghost sm" data-i18n="common.copy">Copy</button>
    <button id="paste" class="ghost sm" data-i18n="term.paste">Paste</button>
    <button id="kbd" class="ghost sm" aria-pressed="false" data-i18n="term.keyboard">Keyboard</button>
    <button id="stop" class="danger sm" data-i18n="common.close">Close</button>
  </header>

  <div id="term" class="term full" tabindex="0" role="application"
       aria-label="Remote terminal" data-i18n-attr="aria-label:term.remote_shell"></div>

  <div id="keys" class="keys" role="toolbar" aria-label="Terminal keys" data-i18n-attr="aria-label:term.terminal_keys"></div>
</div>

<dialog id="files-dialog">
  <div class="sheet">
    <div class="sheet-head">
      <h2 id="files-title" data-i18n="term.files">Files</h2>
      <button id="files-up" class="ghost sm" data-i18n="term.up">Up</button>
      <button id="files-new" class="ghost sm" data-i18n="term.new_folder">New folder</button>
      <button id="files-send" class="ghost sm" data-i18n="term.upload">Upload</button>
      <button id="files-close" class="icon sm" aria-label="Close" data-i18n-attr="aria-label:common.close"><svg class="ic" viewBox="0 0 24 24" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
    </div>
    <div class="sheet-body">
      <p id="files-path" class="mono tiny muted"></p>
      <form id="mkdir-form" class="toolbar" hidden>
        <label class="field grow"><span class="sr-only" data-i18n="term.folder_name">Folder name</span>
          <input id="mkdir-name" placeholder="folder name" autocomplete="off" data-i18n-attr="placeholder:term.folder_name_2"></label>
        <button type="submit" class="primary sm" data-i18n="fleet.create">Create</button>
      </form>
      <input id="files-file" type="file" multiple class="hidden">
      <div id="files-list" class="files"></div>
      <p id="files-msg" class="msg"></p>
    </div>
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

<dialog id="paste-dialog">
  <form id="paste-form" method="dialog">
    <h2 data-i18n="term.paste_into_the_terminal">Paste into the terminal</h2>
    <p class="muted small" data-i18n="term.this_browser_did_not_hand_over_the">This browser did not hand over the clipboard, so paste
      here and send it. Nothing is stored.</p>
    <label class="field"><span class="sr-only" data-i18n="term.text_to_send">Text to send</span>
      <textarea id="paste-text" rows="4" class="mono" autocomplete="off"></textarea></label>
    <div class="btn-row"><button id="paste-send" class="primary" data-i18n="common.send">Send</button>
      <button value="cancel" data-i18n="common.cancel">Cancel</button></div>
  </form>
</dialog>

<div id="toasts" class="toasts" role="status" aria-live="polite"></div>
<script src="/term.js"></script>
</body>
</html>
"""


PAGE_CSS = """
/* The page is the terminal. Everything else is a strip above it and a strip
   below, and the middle takes whatever is left — `--vh` rather than a viewport
   unit because on Android the soft keyboard shrinks the *visual* viewport and
   `100dvh` keeps describing the screen behind it. */
body{height:100vh;overflow:hidden}
.page{display:flex;flex-direction:column;height:var(--page-vh,100dvh);
  background:var(--canvas)}
.tbar{display:flex;align-items:center;gap:var(--s-2);flex-wrap:wrap;
  padding:var(--s-2) var(--s-3);border-bottom:1px solid var(--border);
  background:var(--surface);padding-top:calc(var(--s-2) + env(safe-area-inset-top))}
.tbar select{min-width:0;max-width:40vw}
.term.full{flex:1 1 auto;min-height:0;max-height:none;border-bottom:0;
  padding:var(--s-3);font-size:13px}
.keys{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;
  padding:6px var(--s-2) calc(6px + env(safe-area-inset-bottom));
  border-top:1px solid var(--border);background:var(--surface)}
.keys::-webkit-scrollbar{display:none}
.keys button{min-height:34px;padding:0 10px;font:600 var(--fs-xs)/1 var(--mono);
  flex:0 0 auto;color:var(--text-muted)}
.keys button[aria-pressed="true"]{background:var(--accent-soft);
  border-color:var(--accent);color:var(--accent)}
.files{display:flex;flex-direction:column;border:1px solid var(--border);
  border-radius:var(--r-md);overflow:hidden}
.files .row{display:flex;align-items:center;gap:var(--s-3);width:100%;
  padding:var(--s-2) var(--s-3);border:0;border-bottom:1px solid var(--border);
  background:transparent;text-align:left;font-size:var(--fs-sm);min-height:40px}
.files .row:last-child{border-bottom:0}
.files .row:hover{background:var(--surface-2)}
.files .row .n{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap}
.files .row .s{color:var(--text-faint);font-size:var(--fs-2xs);
  font-variant-numeric:tabular-nums}
.files .row.dir .n{font-weight:620}
@media (max-width:640px){
  .tbar{gap:6px}
  .tbar .btn,.tbar button{font-size:var(--fs-2xs)}
  .term.full{font-size:12px;padding:var(--s-2)}
}
"""


PAGE_JS = r"""
// ---- /term: the terminal with the whole screen ------------------------------
// One session at a time, on the node named in the picker. What this page adds
// over the panel on /fleet is everything a phone needs: a real editable element
// behind the screen so Android raises its keyboard, the keys that keyboard does
// not have, a clipboard that works both ways, and the machine's files.

let TERM_SESSION = null;
let NODES = [];
// `asked` numbers the listings asked for: only the last one asked is drawn.
const FILES = {node:"", path:"", parent:"", busy:false, asked:0};

// ---- the node this terminal is talking to ----------------------------------

async function loadNodes(){
  let data;
  // A high `since` because this page wants the node list, not the activity log:
  // asking for everything and dropping most of it is the ledger's whole weight
  // over the wire on every open. Through `FEED`, so an answer that is not one
  // leaves the picker alone instead of emptying it.
  try{ data = await FEED.read("/api/fleet/state", {since: 2000000000}); }
  catch(_){ data = null; }
  if(!data) return;
  NODES = (data.managed || []).filter((entry) => (entry.allows || []).includes("shell"));
  const select = $("node");
  // A terminal that is open stays named, whatever the list says now.
  const held = TERM_SESSION && TERM_SESSION.node, name = held ? optionName(select, held) : "";
  const wanted = held || new URLSearchParams(location.search).get("node") || select.value;
  if(held && !NODES.some((entry) => entry.id === held)) NODES.push({id:held, label:name});
  select.innerHTML = NODES.map((entry) =>
    '<option value="' + esc(entry.id) + '">' +
    esc(entry.label || entry.pseudo || shortId(entry.id)) + "</option>").join("");
  if(!NODES.length){
    select.innerHTML = '<option value="" data-i18n="term.no_node_has_granted_a_shell">No machine lets you open a terminal</option>';
    $("state").textContent = t("term.nothing_to_open");
    return;
  }
  if(wanted && NODES.some((entry) => entry.id === wanted)) select.value = wanted;
}

function currentNode(){ return $("node").value || ""; }

// ---- keys the phone does not have ------------------------------------------
// The row Termux settled on, and for the same reason: without Esc, Tab, Ctrl and
// the arrows, a soft keyboard cannot drive a shell at all. Ctrl and Alt are
// sticky for one keystroke — pressing two keys at once is not something a touch
// screen does well — and they are the session's, so a key typed on the phone's
// own keyboard takes them too.

const KEYROW = [
  ["esc", "\x1b"], ["tab", "\t"], ["ctrl", "#ctrl"], ["alt", "#alt"],
  ["arrowLeft", "\x1b[D"], ["arrowUp", "\x1b[A"], ["arrowDown", "\x1b[B"],
  ["arrowRight", "\x1b[C"],
  ["home", "\x1b[H"], ["end", "\x1b[F"], ["pgup", "\x1b[5~"], ["pgdn", "\x1b[6~"],
  ["^c", "\x03"], ["^d", "\x04"], ["^z", "\x1a"],
  ["-", "-"], ["/", "/"], ["|", "|"], ["~", "~"],
  ["paste", "#paste"],
];
const ARROWS = {arrowLeft:t("term.left"), arrowUp:t("term.up_arrow"),
                arrowDown:t("term.down"), arrowRight:t("term.right")};

function paintKeys(){
  const held = TERM_SESSION ? TERM_SESSION.sticky : {ctrl:false, alt:false};
  $("keys").innerHTML = KEYROW.map(([label, payload]) => {
    const sticky = payload === "#ctrl" || payload === "#alt";
    const pressed = sticky ? held[payload.slice(1)] : false;
    const body = ARROWS[label] ? icon(label, ARROWS[label]) : esc(label);
    return '<button type="button" data-key="' + esc(payload) + '"' +
      (sticky ? ' aria-pressed="' + (pressed ? "true" : "false") + '"' : "") +
      ' title="' + esc(ARROWS[label] || label) + '">' + body + "</button>";
  }).join("");
}

// The key row. `pointerdown` is where the default is stopped: without it the
// button takes focus, the phone's keyboard folds away, and every second key
// press is spent bringing it back.
$("keys").addEventListener("pointerdown", (event) => {
  if(event.target.closest("button")) event.preventDefault();
});
$("keys").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-key]");
  if(!button || !TERM_SESSION) return;
  const payload = button.dataset.key;
  if(payload === "#ctrl" || payload === "#alt"){
    TERM_SESSION.toggleSticky(payload.slice(1));
    TERM_SESSION.focus();
    return;
  }
  if(payload === "#paste"){ await pasteIn(); return; }
  await TERM_SESSION.typed(payload);
  TERM_SESSION.focus();
});

$("kbd").addEventListener("click", () => {
  const wanted = $("kbd").getAttribute("aria-pressed") !== "true";
  $("kbd").setAttribute("aria-pressed", wanted ? "true" : "false");
  if(!TERM_SESSION) return;
  if(wanted) TERM_SESSION.focus(); else TERM_SESSION.blur();
});

// ---- clipboard --------------------------------------------------------------

$("copy").addEventListener("click", async () => {
  const text = TERM_SESSION ? TERM_SESSION.copyText() : "";
  if(!text.trim()){ toast(t("term.nothing_to_copy"), "warn"); return; }
  await copyText(text);
});

async function pasteIn(){
  let text = "";
  try{ text = await navigator.clipboard.readText(); }
  catch(_){ text = ""; }
  if(text){ await TERM_SESSION.paste(text); TERM_SESSION.focus(); return; }
  // Firefox and most of Android refuse a silent clipboard read. A field the
  // person pastes into themselves is the one path that always works.
  $("paste-text").value = "";
  $("paste-dialog").showModal();
  $("paste-text").focus();
}
$("paste").addEventListener("click", () => pasteIn());
$("paste-send").addEventListener("click", async (event) => {
  event.preventDefault();
  const text = $("paste-text").value;
  $("paste-text").value = "";
  $("paste-dialog").close();
  await TERM_SESSION.paste(text);
  TERM_SESSION.focus();
});

// ---- opening and closing ----------------------------------------------------

$("open").addEventListener("click", (event) => withBusy(event.target, async () => {
  const node = currentNode();
  if(node && await TERM_SESSION.open(node)) TERM_SESSION.focus();
}));

$("stop").addEventListener("click", async () => {
  await TERM_SESSION.stop();
});

$("node").addEventListener("change", async () => {
  if(!TERM_SESSION || !await switchShell(TERM_SESSION, $("node"), currentNode())) return;
  TERM_SESSION.say(t("term.press_open"));
  filesFollow();
});
$("confirm-cancel").addEventListener("click", () => $("confirm-dialog").close());

// The soft keyboard shrinks the *visual* viewport rather than scrolling the
// page, so the layout follows it — otherwise the key row ends up under the
// keyboard, which is exactly where it is least useful.
function fitViewport(){
  const view = window.visualViewport;
  document.body.style.setProperty("--page-vh",
    (view ? view.height : window.innerHeight) + "px");
  if(TERM_SESSION) TERM_SESSION.fit();
}
if(window.visualViewport){
  window.visualViewport.addEventListener("resize", debounce(fitViewport, 120));
}
window.addEventListener("resize", debounce(fitViewport, 200));
window.addEventListener("orientationchange", () => setTimeout(fitViewport, 300));
// The window is not the only thing that resizes the pane: a key row appearing,
// a font loading or a panel opening all change it while the window stands
// still. Watching the element catches every one of them.
if(window.ResizeObserver){
  const watch = new ResizeObserver(debounce(() => {
    if(TERM_SESSION) TERM_SESSION.fit();
  }, 120));
  watch.observe($("term"));
}

// ---- files ------------------------------------------------------------------
// The same right as the shell, so it is the same node and needs no second grant.
// What it is *for* is the case a terminal is bad at: getting a file off the
// machine, or onto it, from a phone.

function fileRow(entry){
  const kind = entry.kind === "dir" ? "dir" : "file";
  return '<button type="button" class="row ' + kind + '" data-name="' +
    esc(entry.name) + '" data-kind="' + kind + '">' +
    icon(kind === "dir" ? "folder" : "file") +
    '<span class="n">' + esc(entry.name) + "</span>" +
    (entry.link ? '<span class="s" data-i18n="term.link">link</span>' : "") +
    '<span class="s">' + (kind === "dir" ? "" : fmtBytes(entry.size)) + "</span></button>";
}

// The files are those of the machine the page names, which is the one the shell
// is on. A path belongs to its machine, so nothing of the last one is kept.
function filesFollow(){
  const node = currentNode();
  if(FILES.node === node) return;
  Object.assign(FILES, {node, path:"", parent:"", asked:FILES.asked + 1});
  $("files-title").textContent = node
    ? t("term.files_on", {name: optionName($("node"), node)}) : t("term.files");
  $("files-title").title = node;
  $("files-path").textContent = "";
  $("files-up").disabled = true;
  $("files-list").innerHTML = "";
  setMessage("files-msg", "");
}
function readFolder(node, path){
  return apiJson("/api/fleet/files?node=" + encodeURIComponent(node) +
                 "&path=" + encodeURIComponent(path || ""));
}
async function loadFiles(path){
  const node = FILES.node, asked = ++FILES.asked;
  if(!node){ setMessage("files-msg", t("term.pick_a_node_first"), true); return; }
  setMessage("files-msg", t("term.reading"));
  let answer;
  try{ answer = await readFolder(node, path); }
  catch(_){ answer = null; }
  if(asked !== FILES.asked) return;         // another folder, or another machine
  if(!answer){ setMessage("files-msg", t("term.that_node_could_not_be_reached"), true); return; }
  if(!answer.ok){
    setMessage("files-msg", answer.data.error || t("term.that_folder_could_not_be_read"), true);
    return;
  }
  const data = answer.data;
  FILES.path = data.path;
  FILES.parent = data.parent || "";
  $("files-path").textContent = data.path;
  $("files-up").disabled = !data.parent;
  $("files-list").innerHTML = (data.entries || []).map(fileRow).join("")
    || emptyHTML(t("term.this_folder_is_empty"));
  setMessage("files-msg", data.truncated
    ? t("term.list_cut_short", {shown: (data.entries || []).length, hidden: data.truncated})
    : (data.writable ? "" : t("term.read_only")));
}

$("files-open").addEventListener("click", async () => {
  filesFollow();
  $("files-dialog").showModal();
  await loadFiles(FILES.path);
});
$("files-close").addEventListener("click", () => $("files-dialog").close());
$("files-up").addEventListener("click", () => loadFiles(FILES.parent));
$("files-list").addEventListener("click", async (event) => {
  const row = event.target.closest("[data-name]");
  if(!row || FILES.busy) return;
  const path = FILES.path.replace(/\/$/, "") + "/" + row.dataset.name;
  if(row.dataset.kind === "dir"){ await loadFiles(path); return; }
  await download(path, row.dataset.name);
});

async function download(path, name){
  FILES.busy = true;
  setMessage("files-msg", t("term.fetching", {name}));
  try{
    const response = await api("/api/fleet/file?node=" + encodeURIComponent(FILES.node) +
                               "&path=" + encodeURIComponent(path));
    if(!response.ok){
      const data = await response.json().catch(() => ({}));
      setMessage("files-msg", data.error || t("term.that_file_could_not_be_fetched"), true);
      return;
    }
    const blob = await response.blob();
    // Handed to the browser as a download rather than opened: bytes from
    // somebody else's machine are not something this page should render.
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = name;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    setMessage("files-msg", t("term.saved", {name, size: fmtBytes(blob.size)}));
  }catch(_){
    setMessage("files-msg", t("term.that_file_could_not_be_fetched"), true);
  }finally{ FILES.busy = false; }
}

$("files-new").addEventListener("click", () => {
  const form = $("mkdir-form");
  form.hidden = !form.hidden;
  if(!form.hidden) $("mkdir-name").focus();
});
$("mkdir-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = $("mkdir-name").value.trim();
  if(!name) return;
  const answer = await apiJson("/api/fleet/mkdir", "POST",
    {node:FILES.node, path:FILES.path, name});
  if(!answer.ok){
    setMessage("files-msg", answer.data.error || t("term.that_folder_was_refused"), true);
    return;
  }
  $("mkdir-name").value = "";
  $("mkdir-form").hidden = true;
  await loadFiles(FILES.path);
});

$("files-send").addEventListener("click", () => $("files-file").click());
$("files-file").addEventListener("change", async (event) => {
  const files = Array.from(event.target.files || []);
  event.target.value = "";
  // Where they go is settled now: the page may have moved on before they arrive.
  const {node, path} = FILES;
  if(!files.length || !node) return;
  const agreed = await mayReplace(node, path, files);
  if(!agreed) return;
  let sent = 0;
  for(const file of files){
    const send = async (overwrite) => {
      setMessage("files-msg", t("term.sending", {name: file.name}));
      try{
        return await apiJson("/api/fleet/upload", "POST",
          {node, path, name:file.name, data:await base64Of(file), overwrite});
      }catch(_){ return {ok:false, data:{error:t("term.that_upload_could_not_be_sent")}}; }
    };
    let answer = await send(agreed.has(file.name));
    // Put there since the folder was read: one more question, and only for it.
    if(!answer.ok && (answer.data || {}).code === "file_exists"){
      if(!await agreeToReplace(node, path, [file], false)) continue;
      answer = await send(true);
    }
    if(!answer.ok){
      setMessage("files-msg", (answer.data || {}).error || t("term.that_upload_was_refused"), true);
      return;
    }
    sent++;
  }
  if(FILES.node === node) await loadFiles(FILES.path);
  if(sent) toast(t("term.files_sent", {count: sent}), "ok");
});
// An upload replaces a file of the same name, and nothing brings the old one
// back. So the folder is read again first — not the listing on screen, which may
// be old — and what would be replaced is named, with the machine it is on. A
// listing cut short cannot say a name is free, so it asks as well. The answer is
// the names that may be replaced: any other is refused by the machine itself.
async function mayReplace(node, path, files){
  let answer;
  try{ answer = await readFolder(node, path); }
  catch(_){ answer = null; }
  if(!answer || !answer.ok){
    setMessage("files-msg", (answer && answer.data.error) ||
               t("term.that_node_could_not_be_reached"), true);
    return null;
  }
  const there = new Set((answer.data.entries || []).map((entry) => entry.name));
  const cut = !!answer.data.truncated;
  const taken = cut ? files : files.filter((file) => there.has(file.name));
  if(taken.length && !await agreeToReplace(node, path, taken, cut)) return null;
  return new Set(taken.map((file) => file.name));
}
async function agreeToReplace(node, path, files, maybe){
  const machine = optionName($("node"), node);
  const agreed = await confirmAction({title:t("term.replace_what_is_there"),
    body:'<p class="small">' + esc(t(maybe ? "term.these_may_be_replaced"
      : "term.these_will_be_replaced", {machine, path})) + "</p><ul>" +
      files.map((file) => '<li class="mono tiny">' + esc(file.name) + "</li>").join("") + "</ul>",
    confirmLabel:t("term.replace"), danger:true});
  if(!agreed) setMessage("files-msg", t("term.nothing_was_sent"));
  return agreed;
}

// Base64 in slices: `String.fromCharCode(...bytes)` on a whole file blows the
// argument limit somewhere around a megabyte, which is exactly the size a file
// worth sending starts at.
async function base64Of(file){
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  for(let index = 0; index < bytes.length; index += 8192){
    binary += String.fromCharCode.apply(null, bytes.subarray(index, index + 8192));
  }
  return btoa(binary);
}

// ---- auth and boot ----------------------------------------------------------

async function enter(token){
  const headers = {};
  if(token) headers.Authorization = "Bearer " + token;
  const response = await fetch("/api/fleet/state?since=2000000000", {headers});
  if(!response.ok) return false;
  if(token) SESSION.set(token);
  $("login").classList.add("hidden");
  $("page").classList.remove("hidden");
  THEME.paint();
  paintKeys();
  fitViewport();
  // Opened from a fleet page following another node: the shells are that
  // node's. A claim until this console confirms it holds a session there.
  try{
    const ctx = new URLSearchParams(location.search).get("ctx") || "";
    if(/^[0-9a-f]{40}$/.test(ctx)){
      CONTEXT.node = ctx;
      await CONTEXT.confirm();
    }
  }catch(_){}
  await loadNodes();
  if(TERM_SESSION){ TERM_SESSION.resume(); return true; }
  TERM_SESSION = new ShellSession($("term"), {
    state: (session) => paintShellState(session, $("node"), $("state")),
    sticky: () => paintKeys(),
  });
  paintKeys();
  // A session this console already holds is picked up rather than replaced: the
  // tab that opened this one may have started it, and two shells where the
  // operator asked for one is a machine with a stray login on it.
  const node = currentNode();
  if(node){
    const answer = await apiJson("/api/fleet/shell?node=" + encodeURIComponent(node) +
                                 "&offset=0").catch(() => ({ok:false}));
    if(answer.ok && answer.data && answer.data.open){
      TERM_SESSION.attach(node);
      TERM_SESSION.focus();
    }else TERM_SESSION.say(t("term.press_open"));
  }
  return true;
}

SESSION.onLost = () => {
  if(TERM_SESSION) TERM_SESSION.halt();
  $("page").classList.add("hidden");
  $("login").classList.remove("hidden");
};
SESSION.load();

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

$$("dialog").forEach((element) => element.addEventListener("click", (event) => {
  if(event.target === element) element.close();
}));

(function boot(){
  let token = null;
  try{ token = sessionStorage.getItem("nmesh_token"); }catch(_){}
  enter(token).then((ok) => { if(!ok) $("login").classList.remove("hidden"); });
})();
"""
