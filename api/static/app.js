/* Posdater web UI.
 *
 * Post data comes from third-party feeds, so the list is built with
 * textContent and createElement throughout -- never innerHTML with post data.
 * The one exception is the reader body, which the server sanitises against an
 * allow-list and the page's CSP backs up (no inline or foreign script).
 */
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  q: "", scope: "today", source: "", posts: [], polling: null,
  selected: -1, reader: null, sources: [], lastUnread: null, stats: null, plan: null,
  topic: null, // null = every topic, "" = sources without one
};
const SCOPES = ["today", "unread", "all", "starred", "hidden"];
const planView = () => state.scope === "today" && !state.q.trim() && !state.source && state.topic === null;

/* ---------- theme ---------- */
const THEMES = ["auto", "light", "dark"];
function applyTheme(theme) {
  if (theme === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
  const btn = $("themeBtn");
  if (btn) btn.title = `Theme: ${theme} (click to change)`;
}
function storedTheme() {
  try { return localStorage.getItem("posdater-theme") || "auto"; } catch { return "auto"; }
}
applyTheme(storedTheme());

/* ---------- helpers ---------- */
function toast(text, isError, action) {
  const el = $("toast");
  el.replaceChildren(document.createTextNode(text));
  if (action) {
    const b = document.createElement("button");
    b.textContent = action.label;
    b.addEventListener("click", () => { el.className = ""; action.run(); }, { once: true });
    el.append(b);
  }
  el.className = "show" + (isError ? " err" : "");
  clearTimeout(el._t);
  el._t = setTimeout(() => (el.className = ""), action ? 6500 : 3200);
}

async function api(url, options = {}) {
  let res;
  try {
    res = await fetch(url, { headers: { "Content-Type": "application/json" }, ...options });
  } catch {
    setServerReachable(false);
    throw new Error("Cannot reach the Posdater server.");
  }
  // A stale copy from the service worker, or a reverse proxy answering for a
  // server that is down, both mean "not talking to Posdater right now".
  setServerReachable(!res.headers.get("X-Posdater-Offline") && ![502, 503, 504].includes(res.status));
  let body = {};
  try { body = await res.json(); } catch { /* no body */ }
  if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
  return body;
}
const post = (url, data) => api(url, { method: "POST", body: JSON.stringify(data || {}) });

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k in node && typeof v !== "string") node[k] = v;
    else node.setAttribute(k, v);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

/* Highlight matches without ever building HTML from post data. */
function highlight(text, query) {
  const frag = document.createDocumentFragment();
  const terms = query.trim().split(/\s+/).filter(Boolean).map((t) => t.toLowerCase());
  if (!terms.length || !text) { frag.append(text || ""); return frag; }
  let rest = text;
  while (rest) {
    let best = null;
    const lower = rest.toLowerCase();
    for (const t of terms) {
      const i = lower.indexOf(t);
      if (i !== -1 && (!best || i < best.i)) best = { i, len: t.length };
    }
    if (!best) break;
    if (best.i) frag.append(rest.slice(0, best.i));
    frag.append(el("mark", { text: rest.slice(best.i, best.i + best.len) }));
    rest = rest.slice(best.i + best.len);
  }
  if (rest) frag.append(rest);
  return frag;
}

const rtf = typeof Intl.RelativeTimeFormat === "function"
  ? new Intl.RelativeTimeFormat(undefined, { numeric: "auto" }) : null;
function relTime(iso) {
  if (!iso) return "";
  const then = new Date(iso);
  if (isNaN(then)) return iso.slice(0, 10);
  const secs = (then - Date.now()) / 1000;
  const abs = Math.abs(secs);
  if (!rtf || abs > 60 * 86400) return then.toLocaleDateString();
  if (abs < 3600) return rtf.format(Math.round(secs / 60), "minute");
  if (abs < 86400) return rtf.format(Math.round(secs / 3600), "hour");
  return rtf.format(Math.round(secs / 86400), "day");
}

/* A feed URL is a poor name: "https://github.com/x/y/releases.atom" -> "github.com/x/y". */
function prettySource(kind, value) {
  if (kind !== "rss" || !value) return value || "";
  return value.replace(/^https?:\/\/(www\.)?/i, "")
              .replace(/\/(feed|rss|atom)(\.xml)?\/?$|\/(releases|tags|commits)\.atom$|\/(index|feed|rss|atom)\.xml$|\/$/i, "");
}
function sourceName(p) { return prettySource(p.source_kind, p.source_value); }

/* Medium's CDN serves any width; a 112px thumbnail does not need the 2600px original. */
function thumbUrl(src) {
  try {
    const u = new URL(src);
    if (/(^|\.)(medium\.com)$/.test(u.hostname) && /\/max\/\d+\//.test(u.pathname)) {
      u.pathname = u.pathname.replace(/\/max\/\d+\//, "/max/320/");
      return u.toString();
    }
  } catch { /* leave it */ }
  return src;
}

/* ---------- rendering ---------- */
function postNode(p, fresh) {
  const card = el("article", {
    class: "post" + (fresh ? " fresh" : "") + (p.read ? " done" : ""),
  });
  card.dataset.guid = p.guid;
  card.dataset.id = p.id;
  if (planView()) {
    const n = state.posts.indexOf(p) + 1;
    card.append(el("span", { class: "num", text: p.read ? "✓" : String(n || "") }));
  }

  const title = el("a", { class: "title", href: p.url, target: "_blank",
                          rel: "noopener noreferrer", dir: "auto" });
  title.append(highlight(p.title, state.q));
  const body = el("div", { class: "body" }, title);

  if (p.summary) {
    const s = el("p", { class: "summary", dir: "auto" });
    s.append(highlight(p.summary, state.q));
    body.append(s);
  }
  const meta = el("div", { class: "meta" });
  if (p.author) { const a = el("span", { dir: "auto" }); a.append(highlight(p.author, state.q)); meta.append(a); }
  if (p.published) meta.append(el("span", { text: relTime(p.published), title: p.published.slice(0, 16).replace("T", " ") }));
  if (sourceName(p)) { const c = el("span", { class: "chip", title: sourceName(p) }); c.append(highlight(sourceName(p), state.q)); meta.append(c); }
  body.append(meta);
  card.append(body);

  if (p.image) {
    const img = el("img", { class: "thumb", src: thumbUrl(p.image), alt: "", loading: "lazy",
                            referrerpolicy: "no-referrer", decoding: "async" });
    img.addEventListener("error", () => img.remove(), { once: true });
    card.append(img);
  }

  const acts = el("div", { class: "post-acts" });
  if (state.scope === "hidden") {
    acts.append(el("button", { class: "ghost js-unhide", text: "↩ Restore", title: "Put this post back in your list" }));
  } else {
    if (planView() && !p.read) {
      acts.append(el("button", { class: "ghost js-swap", text: "⇄",
                                 title: "Swap for another post", "aria-label": "Swap for another post" }));
    }
    acts.append(
      el("button", { class: "ghost js-star" + (p.starred ? " on" : ""), text: p.starred ? "★" : "☆",
                     title: p.starred ? "Unsave (s)" : "Save for later (s)", "aria-label": "Save for later" }),
      el("button", { class: "ghost js-read", text: p.read ? "●" : "✓",
                     title: p.read ? "Mark unread (m)" : "Mark read (m)", "aria-label": "Toggle read" }),
      el("button", { class: "ghost js-hide", text: "✕",
                     title: "Remove this post (x). It will not come back on refresh.", "aria-label": "Remove post" }),
    );
  }
  card.append(acts);
  return card;
}

function renderList(posts, freshGuids = new Set()) {
  const list = $("list");
  list.replaceChildren();
  if (!posts.length) {
    const box = el("div", { class: "empty" });
    if (state.q) box.append("No posts match ", el("strong", { text: state.q }), ".");
    else if (planView()) box.append("Nothing unread to plan from. Hit ", el("strong", { text: "Check feeds" }), " and the plan fills itself.");
    else if (state.scope === "starred") box.append("Nothing saved. Press ", el("strong", { text: "☆" }), " on a post to keep it here.");
    else if (state.scope === "hidden") box.append("Nothing removed.");
    else box.append("All caught up. Hit ", el("strong", { text: "Check feeds" }), " to look for new posts.");
    list.append(box);
    state.selected = -1;
    return;
  }
  const frag = document.createDocumentFragment();
  posts.forEach((p) => frag.append(postNode(p, freshGuids.has(p.guid))));
  list.append(frag);
  if (state.selected >= posts.length) state.selected = posts.length - 1;
  paintSelection(false);
}

function showSkeletons(n = 4) {
  const list = $("list");
  list.replaceChildren();
  for (let i = 0; i < n; i++) list.append(el("div", { class: "skeleton" }, el("div"), el("div")));
}

function cardFor(guid) {
  return [...$("list").querySelectorAll(".post")].find((c) => c.dataset.guid === guid) || null;
}
function replaceCard(p) {
  const old = cardFor(p.guid);
  if (!old) return;
  const fresh = postNode(p, false);
  if (old.classList.contains("selected")) fresh.classList.add("selected");
  old.replaceWith(fresh);
}

/* ---------- data ---------- */
let loadToken = 0;
async function load({ skeleton = false, freshGuids = new Set(), keepSelection = false } = {}) {
  const token = ++loadToken;
  if (skeleton) showSkeletons();
  if (planView()) return loadPlan(token, { keepSelection, freshGuids });
  $("planHead").hidden = true;
  $("notesBox").hidden = true;
  // Searching or filtering by source from Today looks through everything unread.
  const scope = state.scope === "today" ? "unread" : state.scope;
  const params = new URLSearchParams({ q: state.q, scope, limit: "300" });
  if (state.source) params.set("source_id", state.source);
  if (state.topic !== null) params.set("topic", state.topic);
  try {
    const { posts } = await api(`/api/posts?${params}`);
    if (token !== loadToken) return;
    state.posts = posts;
    if (!keepSelection) state.selected = -1;
    renderList(posts, freshGuids);
    $("newPill").hidden = true;
  } catch (err) {
    if (token === loadToken) toast(err.message, true);
  }
}

/* ---------- daily plan ---------- */
async function loadPlan(token, { keepSelection = false, freshGuids = new Set() } = {}) {
  try {
    const [plan, { notes }] = await Promise.all([api("/api/plan"), api("/api/notes?days=7")]);
    if (token !== loadToken) return;
    state.plan = plan;
    state.posts = plan.items;
    if (!keepSelection) state.selected = -1;
    renderPlanHead(plan);
    renderList(plan.items, freshGuids);
    renderNotes(notes);
    $("newPill").hidden = true;
  } catch (err) {
    if (token === loadToken) toast(err.message, true);
  }
}

async function refreshPlanHead() {
  if (!planView()) return;
  try {
    const before = state.plan;
    const plan = await api("/api/plan");
    state.plan = plan;
    renderPlanHead(plan);
    if (plan.complete && before && !before.complete) toast("🎉 Done for today. Anything more is a bonus.");
  } catch { /* cosmetic */ }
}

function renderPlanHead(plan) {
  const head = $("planHead");
  head.hidden = false;
  head.classList.toggle("complete", plan.complete);
  head.replaceChildren();
  const title = el("h2", {}, `${plan.weekday}`);
  if (plan.topic) title.append(" · ", el("span", { class: "topic", text: plan.topic }));
  const acts = el("div", { class: "acts" });
  const again = el("button", { text: "↻ Pick again", title: "Choose different posts (ones you read today stay)" });
  again.addEventListener("click", async () => {
    again.disabled = true;
    try { await post("/api/plan/rebuild"); await load({ skeleton: true }); toast("New picks for today"); }
    catch (err) { toast(err.message, true); again.disabled = false; }
  });
  const settings = el("button", { text: "⚙ Plan", title: "Topics, schedule, posts per day" });
  settings.addEventListener("click", () => openManage("plan"));
  acts.append(again, settings);
  const row = el("div", { class: "row" }, title);
  if (plan.streak) row.append(el("span", { class: "streak", text: `🔥 ${plan.streak} day${plan.streak === 1 ? "" : "s"}`,
                                           title: "Days in a row you finished your plan" }));
  row.append(acts);
  head.append(row);

  if (!plan.total) {
    head.append(el("p", { class: "sub", text: "No plan today — there is nothing unread to pick from." }));
    return;
  }
  const sub = plan.complete
    ? "🎉 Done for today. Anything more is a bonus."
    : `${plan.done} of ${plan.total} read · about ${plan.minutes_left} min left`;
  const bar = el("i");
  bar.style.width = `${Math.round((plan.done / plan.total) * 100)}%`;
  head.append(el("p", { class: "sub", text: sub }), el("div", { class: "bar" }, bar));
  if (!plan.topic && !(state.sources || []).some((s) => s.topic)) {
    const tip = el("p", { class: "tip" }, "Tip: give your sources topics and a weekday schedule to read one subject a day. ");
    const link = el("button", { text: "Set it up →" });
    link.addEventListener("click", () => openManage("plan"));
    tip.append(link);
    head.append(tip);
  }
}

function renderNotes(notes) {
  const box = $("notesBox");
  const list = $("notesList");
  list.replaceChildren();
  box.hidden = !notes.length;
  for (const n of notes) {
    const link = el("a", { href: `#post-${n.id}`, text: n.title, dir: "auto" });
    list.append(el("div", { class: "note-item" }, link, el("p", { text: n.note, dir: "auto" })));
  }
}

async function swapPost(p) {
  try {
    const plan = await post("/api/plan/replace", { guid: p.guid });
    state.plan = plan;
    const fresh = plan.items.find((i) => !state.posts.some((x) => x.guid === i.guid));
    state.posts = plan.items;
    renderList(plan.items, new Set(fresh ? [fresh.guid] : []));
    renderPlanHead(plan);
  } catch (err) { toast(err.message, true); }
}

function updateCounts(stats) {
  state.stats = stats;
  $("unreadBadge").textContent = `${stats.unread} unread`;
  $("allCount").textContent = stats.unread;
  $("starredCount").textContent = stats.starred || "";
  $("hiddenCount").textContent = stats.hidden || "";
  document.title = stats.unread ? `(${stats.unread}) Posdater` : "Posdater";
  if ("setAppBadge" in navigator) {
    (stats.unread ? navigator.setAppBadge(stats.unread) : navigator.clearAppBadge()).catch(() => {});
  }
}

function renderTopicChips(sources) {
  const topics = [...new Set(sources.map((s) => s.topic).filter(Boolean))].sort();
  const box = $("topicChips");
  box.hidden = !topics.length;
  box.replaceChildren();
  if (!topics.length) return;
  const chip = (label, value) => {
    const b = el("button", { text: label, class: state.topic === value ? "active" : "" });
    b.addEventListener("click", () => {
      state.topic = state.topic === value ? null : value;
      renderTopicChips(state.sources);
      load({ skeleton: true });
    });
    return b;
  };
  box.append(chip("All topics", null), ...topics.map((t) => chip("#" + t, t)));
  if (sources.some((s) => !s.topic)) box.append(chip("No topic", ""));
}

function renderSources(sources) {
  state.sources = sources;
  renderTopicChips(sources);
  const list = $("filters");
  const keep = list.firstElementChild;
  list.replaceChildren(keep);
  for (const s of sources) {
    const pick = el("button", { title: `${s.kind}: ${s.value}` + (s.last_error ? `\nLast error: ${s.last_error}` : "") },
                    el("span", { class: "src-name", text: prettySource(s.kind, s.value) }), el("span", { class: "n", text: s.unread }));
    pick.dataset.source = s.id;
    if (String(state.source) === String(s.id)) pick.classList.add("active");
    const one = el("button", { class: "one", text: "↻", title: `Check only ${s.value}`,
                               "aria-label": `Check only ${s.value}` });
    one.dataset.refresh = s.id;
    const li = el("li", { class: s.failures >= 3 ? "failing" : "" }, pick, one);
    list.append(li);
  }
  keep.querySelector("button").classList.toggle("active", !state.source);
  fillRuleSources();
}

function renderActivity(days) {
  const box = $("activity");
  box.replaceChildren();
  const max = Math.max(1, ...days.map((d) => d.read));
  let week = 0;
  days.forEach((d, i) => {
    if (i >= days.length - 7) week += d.read;
    const bar = el("i", { class: d.read ? "" : "zero",
                          title: `${new Date(d.day + "T12:00:00Z").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" })}: ${d.read} read` });
    bar.style.height = `${Math.max(4, Math.round((d.read / max) * 100))}%`;
    box.append(bar);
  });
  $("activityTotal").textContent = `· ${week} this week`;
}

async function refreshSidebar() {
  try {
    const [{ sources }, stats, { days }] = await Promise.all([
      api("/api/sources"), api("/api/stats"), api("/api/activity?days=14")]);
    renderSources(sources);
    updateCounts(stats);
    renderActivity(days);
    state.lastUnread = stats.unread;
  } catch { /* sidebar is cosmetic */ }
}

/* ---------- selection & keyboard ---------- */
function paintSelection(scroll = true) {
  const cards = $("list").querySelectorAll(".post");
  cards.forEach((c, i) => c.classList.toggle("selected", i === state.selected));
  const card = cards[state.selected];
  if (card && scroll) card.scrollIntoView({ block: "nearest", behavior: "smooth" });
}
function select(index, scroll = true) {
  if (!state.posts.length) return;
  state.selected = Math.max(0, Math.min(state.posts.length - 1, index));
  paintSelection(scroll);
}
const current = () => state.posts[state.selected] || null;
const findPost = (guid) => state.posts.find((p) => p.guid === guid);

/* ---------- post actions ---------- */
async function setRead(p, read) {
  if (!p || !!p.read === read) return;
  try {
    await post(read ? "/api/read" : "/api/unread", { guids: [p.guid] });
    p.read = read ? 1 : 0;
    replaceCard(p);
    if (state.reader && state.reader.guid === p.guid) paintReaderButtons(p);
    refreshSidebar();
    refreshPlanHead();
  } catch (err) { toast(err.message, true); }
}

async function toggleStar(p) {
  if (!p) return;
  const on = !p.starred;
  try {
    await post(on ? "/api/star" : "/api/unstar", { guids: [p.guid] });
    p.starred = on ? 1 : 0;
    if (state.scope === "starred" && !on) removeFromList(p.guid);
    else replaceCard(p);
    if (state.reader && state.reader.guid === p.guid) { state.reader.starred = p.starred; paintReaderButtons(state.reader); }
    toast(on ? "Saved for later" : "Removed from saved");
    refreshSidebar();
  } catch (err) { toast(err.message, true); }
}

function removeFromList(guid) {
  const index = state.posts.findIndex((p) => p.guid === guid);
  if (index === -1) return;
  state.posts.splice(index, 1);
  const card = cardFor(guid);
  if (card) {
    card.classList.add("leaving");
    setTimeout(() => {
      card.remove();
      if (!state.posts.length) renderList([]);
      else paintSelection(false);
    }, 220);
  }
  if (state.selected >= state.posts.length) state.selected = state.posts.length - 1;
}

async function hidePost(p) {
  if (!p) return;
  try {
    await post("/api/hide", { guids: [p.guid] });
    removeFromList(p.guid);
    if (state.reader && state.reader.guid === p.guid) closeReader();
    toast("Post removed", false, {
      label: "Undo",
      run: async () => {
        try {
          await post("/api/unhide", { guids: [p.guid] });
          await Promise.all([load({ keepSelection: true }), refreshSidebar()]);
          toast("Restored");
        } catch (err) { toast(err.message, true); }
      },
    });
    refreshSidebar();
  } catch (err) { toast(err.message, true); }
}

async function restorePost(p) {
  try {
    await post("/api/unhide", { guids: [p.guid] });
    removeFromList(p.guid);
    toast("Restored to your unread list");
    refreshSidebar();
  } catch (err) { toast(err.message, true); }
}

function openOriginal(p) {
  if (!p) return;
  window.open(p.url, "_blank", "noopener,noreferrer");
  setRead(p, true);
}

/* ---------- reader ---------- */
function paintReaderButtons(p) {
  const star = $("readerStar");
  star.textContent = p.starred ? "★" : "☆";
  star.classList.toggle("on", !!p.starred);
  star.title = p.starred ? "Unsave (s)" : "Save for later (s)";
  const unread = $("readerUnread");
  unread.classList.toggle("on", !p.read);
  unread.title = p.read ? "Mark unread (m)" : "Unread — will be marked read when you move on (m)";
}

let readerToken = 0;
async function openReader(id, { fromList = true } = {}) {
  const token = ++readerToken;
  const listPost = state.posts.find((p) => String(p.id) === String(id));
  if (listPost && fromList) select(state.posts.indexOf(listPost));
  $("reader").hidden = false;
  $("readerBackdrop").classList.add("on");
  document.body.style.overflow = "hidden";
  $("readerTitle").textContent = listPost ? listPost.title : "Loading…";
  $("readerContent").replaceChildren(el("div", { class: "skeleton" }, el("div"), el("div")));
  $("readerMeta").replaceChildren();
  $("readerHero").hidden = true;
  $("readerEnd").replaceChildren();
  $("readerScroll").scrollTop = 0;
  $("readerNote").value = "";
  $("noteState").textContent = "";

  let p;
  try { p = await api(`/api/posts/${encodeURIComponent(id)}`); }
  catch (err) { if (token === readerToken) { toast(err.message, true); closeReader(); } return; }
  if (token !== readerToken) return;
  state.reader = p;
  history.replaceState(null, "", `#post-${p.id}`);
  $("readerNote").value = p.note || "";

  $("readerTitle").textContent = p.title;
  $("readerOpen").href = p.url;
  const meta = $("readerMeta");
  if (p.source_value) meta.append(el("span", { class: "chip", text: p.source_value }));
  if (p.author) meta.append(el("span", { text: p.author, dir: "auto" }));
  if (p.published) meta.append(el("span", { text: relTime(p.published) }));
  if (p.minutes) meta.append(el("span", { text: `${p.minutes} min read` }));

  const content = $("readerContent");
  content.replaceChildren();
  if (p.content) {
    // Server-sanitised against an allow-list; see posdater/htmlclean.py.
    const tpl = document.createElement("template");
    tpl.innerHTML = p.content;
    content.append(tpl.content);
    content.querySelectorAll("img").forEach((img) => img.addEventListener("error", () => img.remove(), { once: true }));
    if (p.image && !content.querySelector("img")) showHero(p.image);
  } else {
    if (p.image) showHero(p.image);
    if (p.summary) content.append(el("p", { text: p.summary, dir: "auto" }));
    content.append(el("div", { class: "reader-note" },
      "This feed only carries ", p.summary ? "a summary" : "the title", ". ",
      el("a", { href: p.url, target: "_blank", rel: "noopener noreferrer", text: "Read the full post ↗" })));
  }
  const end = $("readerEnd");
  const next = nextPost(1);
  end.append(el("a", { class: "btn", href: p.url, target: "_blank", rel: "noopener noreferrer", text: "Open original ↗" }));
  if (next) {
    const b = el("button", { class: "primary", text: "Next post ↓" });
    b.addEventListener("click", () => stepReader(1));
    end.append(b, el("span", { class: "muted", text: next.title, dir: "auto" }));
  }

  // Opening it is reading it. Saved and removed views leave read state alone.
  if (!p.read && state.scope !== "hidden") {
    const lp = listPost || findPost(p.guid);
    await setRead(lp || p, true);
    p.read = 1;
  }
  paintReaderButtons(p);
}

function showHero(src) {
  const hero = $("readerHero");
  hero.src = src;
  hero.hidden = false;
  hero.onerror = () => { hero.hidden = true; };
}

function nextPost(step) {
  if (!state.reader) return null;
  const i = state.posts.findIndex((x) => x.guid === state.reader.guid);
  if (i === -1) return state.posts[step > 0 ? 0 : state.posts.length - 1] || null;
  return state.posts[i + step] || null;
}
function stepReader(step) {
  saveNote();
  const n = nextPost(step);
  if (n) openReader(n.id);
  else toast(step > 0 ? "That was the last one" : "That was the first one");
}

async function saveNote() {
  const p = state.reader;
  if (!p) return;
  const text = $("readerNote").value.trim();
  if (text === (p.note || "")) return;
  try {
    await api(`/api/posts/${p.id}/note`, { method: "PUT", body: JSON.stringify({ note: text }) });
    p.note = text;
    $("noteState").textContent = text ? "Saved ✓" : "Removed";
    if (planView()) api("/api/notes?days=7").then(({ notes }) => renderNotes(notes)).catch(() => {});
  } catch (err) { toast(`Note not saved: ${err.message}`, true); }
}
$("readerNote").addEventListener("blur", saveNote);
$("readerNote").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); saveNote(); $("readerNote").blur(); }
});

function closeReader() {
  saveNote();
  readerToken++;
  state.reader = null;
  $("reader").hidden = true;
  $("readerBackdrop").classList.remove("on");
  document.body.style.overflow = "";
  if (location.hash.startsWith("#post-")) history.replaceState(null, "", location.pathname + location.search);
  paintSelection(true);
}

async function surprise() {
  try {
    const params = state.source ? `?source_id=${encodeURIComponent(state.source)}` : "";
    const { id } = await api(`/api/random${params}`);
    openReader(id, { fromList: false });
  } catch (err) {
    toast(err.message === "Nothing unread." ? "Nothing unread — you are all caught up" : err.message, !err.message.startsWith("Nothing"));
  }
}

/* ---------- refresh with live progress ---------- */
function setProgress({ running, done, total, current, elapsed }) {
  $("progress").classList.toggle("on", !!running);
  const fill = $("fill");
  if (total > 0) {
    fill.classList.remove("indet");
    fill.style.width = `${Math.round((done / total) * 100)}%`;
    $("progressCount").textContent = `${done}/${total} · ${elapsed}s`;
  } else {
    fill.classList.add("indet");
    $("progressCount").textContent = `${elapsed}s`;
  }
  $("progressWho").textContent = current || "Starting…";
}

async function startRefresh() {
  const btn = $("refresh");
  if (btn.disabled) return;
  btn.disabled = true;
  $("refreshLabel").textContent = "Checking…";
  $("refreshIcon").textContent = "⟳";
  try {
    const first = await post("/api/refresh");
    if (!first.started) toast("A refresh is already running — watching it.");
    setProgress({ ...first, running: true });
    poll();
  } catch (err) {
    toast(err.message, true);
    endRefresh();
  }
}

function matchesCurrentView(p) {
  if (state.scope === "starred" || state.scope === "hidden" || planView()) return false;
  if (state.source && String(p.source_id) !== String(state.source)) return false;
  if (!state.q.trim()) return true;
  const haystack = `${p.title} ${p.author || ""} ${p.summary || ""}`.toLowerCase();
  return state.q.toLowerCase().split(/\s+/).filter(Boolean).every((t) => haystack.includes(t));
}

function poll() {
  clearInterval(state.polling);
  const shown = new Set(state.posts.map((p) => p.guid));
  state.polling = setInterval(async () => {
    let s;
    try { s = await api("/api/refresh/status"); } catch { return; }
    setProgress(s);
    const incoming = (s.new_posts || []).filter((p) => !shown.has(p.guid));
    if (incoming.length) {
      incoming.forEach((p) => shown.add(p.guid));
      const arriving = incoming.filter(matchesCurrentView);
      if (arriving.length && !state.reader) {
        state.posts = [...arriving, ...state.posts];
        if (state.selected >= 0) state.selected += arriving.length;
        renderList(state.posts, new Set(arriving.map((p) => p.guid)));
      }
      $("unreadBadge").textContent = `${s.new} new · checking…`;
    }
    if (!s.running) {
      clearInterval(state.polling);
      await Promise.all([state.reader ? null : load({ keepSelection: true }), refreshSidebar()]);
      const errs = s.errors.length ? ` · ${s.errors.length} feed error(s)` : "";
      toast(s.new ? `${s.new} new post(s)${errs}` : `Nothing new${errs}`, false);
      if (s.new) notify(`${s.new} new post${s.new === 1 ? "" : "s"}`, (s.new_posts || []).slice(0, 3).map((p) => p.title).join("\n"));
      endRefresh();
    }
  }, 450);
}

function endRefresh() {
  $("refresh").disabled = false;
  $("refreshLabel").textContent = "Check feeds";
  $("refreshIcon").textContent = "↻";
  setTimeout(() => $("progress").classList.remove("on"), 700);
}

async function refreshOneSource(id, button) {
  if (button.disabled) return;
  button.disabled = true;
  button.classList.remove("failed");
  button.classList.add("spinning");
  try {
    const r = await post(`/api/sources/${encodeURIComponent(id)}/refresh`);
    if (r.error) {
      button.classList.add("failed");
      button.title = r.error;
      toast(`${r.display}: ${r.error}`, true);
    } else {
      toast(r.new ? `${r.new} new from ${r.display}` : `Nothing new from ${r.display}`);
    }
    const before = new Set(state.posts.map((p) => p.guid));
    await Promise.all([load({ keepSelection: true }), refreshSidebar()]);
    if (r.new) {
      const fresh = new Set(state.posts.filter((p) => !before.has(p.guid)).map((p) => p.guid));
      if (fresh.size) renderList(state.posts, fresh);
    }
  } catch (err) {
    button.classList.add("failed");
    toast(err.message, true);
  } finally {
    button.classList.remove("spinning");
    button.disabled = false;
  }
}

/* ---------- background: pick up posts fetched by the timer ---------- */
async function backgroundCheck() {
  if (document.hidden || $("refresh").disabled) return;
  try {
    const stats = await api("/api/stats");
    const grew = state.lastUnread !== null && stats.unread > state.lastUnread;
    updateCounts(stats);
    if (grew) {
      const n = stats.unread - state.lastUnread;
      refreshSidebar();
      if (state.scope === "unread" && !state.q && !state.reader) {
        const pill = $("newPill");
        pill.textContent = `${n} new post${n === 1 ? "" : "s"} — show`;
        pill.hidden = false;
      }
    }
    state.lastUnread = stats.unread;
  } catch { /* offline */ }
}

/* ---------- notifications ---------- */
async function notify(title, body) {
  if (!("Notification" in window) || Notification.permission !== "granted" || !document.hidden) return;
  try {
    const reg = await navigator.serviceWorker?.getRegistration();
    const opts = { body, icon: "/static/icons/icon-192.png", badge: "/static/icons/icon-192.png", tag: "posdater-new" };
    if (reg) reg.showNotification(title, opts);
    else new Notification(title, opts);
  } catch { /* best effort */ }
}

/* ---------- events: list ---------- */
let searchTimer;
$("q").addEventListener("input", (e) => {
  state.q = e.target.value;
  $("qClear").style.display = state.q ? "block" : "none";
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => load(), 180);
});
$("qClear").addEventListener("click", () => {
  state.q = ""; $("q").value = ""; $("qClear").style.display = "none"; $("q").focus(); load();
});

function setScope(scope) {
  if (!SCOPES.includes(scope)) return;
  state.scope = scope;
  document.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("active", x.dataset.scope === scope));
  load({ skeleton: true });
}
document.querySelectorAll(".seg button").forEach((b) => b.addEventListener("click", () => setScope(b.dataset.scope)));

$("filters").addEventListener("click", (e) => {
  const one = e.target.closest("button[data-refresh]");
  if (one) { e.stopPropagation(); refreshOneSource(one.dataset.refresh, one); return; }
  const b = e.target.closest("button[data-source]");
  if (!b) return;
  document.querySelectorAll("#filters button[data-source]").forEach((x) => x.classList.remove("active"));
  b.classList.add("active");
  state.source = b.dataset.source;
  $("sidebar").classList.remove("open");
  load({ skeleton: true });
});

$("list").addEventListener("click", (e) => {
  const card = e.target.closest(".post");
  if (!card) return;
  const p = findPost(card.dataset.guid);
  if (!p) return;
  state.selected = state.posts.indexOf(p);
  if (e.target.closest(".js-swap")) return swapPost(p);
  if (e.target.closest(".js-star")) return toggleStar(p);
  if (e.target.closest(".js-read")) return setRead(p, !p.read);
  if (e.target.closest(".js-hide")) return hidePost(p);
  if (e.target.closest(".js-unhide")) return restorePost(p);
  const link = e.target.closest("a.title");
  // Modified clicks keep their browser meaning (new tab, etc.) and count as reading.
  if (link && (e.ctrlKey || e.metaKey || e.shiftKey || e.button === 1)) { setRead(p, true); return; }
  e.preventDefault();
  if (p.has_content || p.summary) openReader(p.id);
  else openOriginal(p);
});
$("list").addEventListener("auxclick", (e) => {
  const link = e.target.closest("a.title");
  if (link && e.button === 1) { const p = findPost(link.closest(".post").dataset.guid); if (p) setRead(p, true); }
});

$("refresh").addEventListener("click", startRefresh);
$("randomBtn").addEventListener("click", surprise);
$("newPill").addEventListener("click", () => { load(); refreshSidebar(); });
$("themeBtn").addEventListener("click", () => {
  const next = THEMES[(THEMES.indexOf(storedTheme()) + 1) % THEMES.length];
  try { localStorage.setItem("posdater-theme", next); } catch { /* private mode */ }
  applyTheme(next);
  toast(`Theme: ${next}`);
});
$("menuBtn").addEventListener("click", (e) => { e.stopPropagation(); $("sidebar").classList.toggle("open"); });
document.addEventListener("click", (e) => {
  const side = $("sidebar");
  if (side.classList.contains("open") && !side.contains(e.target)) side.classList.remove("open");
});

$("readAll").addEventListener("click", async () => {
  try {
    const { marked } = await post("/api/read-all");
    toast(`${marked} post(s) marked read`);
    await Promise.all([load(), refreshSidebar()]);
  } catch (err) { toast(err.message, true); }
});

/* ---------- events: reader ---------- */
$("readerClose").addEventListener("click", closeReader);
$("readerBackdrop").addEventListener("click", closeReader);
$("readerPrev").addEventListener("click", () => stepReader(-1));
$("readerNext").addEventListener("click", () => stepReader(1));
$("readerStar").addEventListener("click", () => {
  if (!state.reader) return;
  toggleStar(findPost(state.reader.guid) || state.reader);
});
$("readerUnread").addEventListener("click", () => {
  if (!state.reader) return;
  const p = findPost(state.reader.guid) || state.reader;
  setRead(p, !p.read).then(() => { state.reader.read = p.read; paintReaderButtons(state.reader); });
});

/* ---------- keyboard ---------- */
function typing(e) {
  const t = e.target;
  return t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
}
function modalOpen() { return document.querySelector(".backdrop.on"); }

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if ($("help").classList.contains("on")) return closeDialog("help");
    if ($("manage").classList.contains("on")) return closeManage();
    if (state.reader) return closeReader();
    if (document.activeElement === $("q")) return $("qClear").click();
    if ($("sidebar").classList.contains("open")) return $("sidebar").classList.remove("open");
    return;
  }
  if (typing(e) || e.metaKey || e.ctrlKey || e.altKey || modalOpen()) return;
  const inReader = !!state.reader;
  const p = inReader ? (findPost(state.reader.guid) || state.reader) : current();
  switch (e.key) {
    case "/": e.preventDefault(); $("q").focus(); break;
    case "?": openDialog("help"); break;
    case "j": case "ArrowDown":
      if (e.key === "ArrowDown" && !inReader) return;
      e.preventDefault();
      if (inReader) stepReader(1); else select(state.selected + 1);
      break;
    case "k": case "ArrowUp":
      if (e.key === "ArrowUp" && !inReader) return;
      e.preventDefault();
      if (inReader) stepReader(-1); else select(state.selected - 1);
      break;
    case "o": case "Enter":
      if (!inReader && current()) { e.preventDefault(); openReader(current().id); }
      break;
    case "v": openOriginal(p); break;
    case "m": if (p) setRead(p, !p.read).then(() => inReader && paintReaderButtons(Object.assign(state.reader, { read: p.read }))); break;
    case "s": toggleStar(p); break;
    case "x": if (state.scope !== "hidden") hidePost(p); break;
    case "d": surprise(); break;
    case "r": startRefresh(); break;
    case "1": case "2": case "3": case "4": case "5":
      if (!inReader) setScope(SCOPES[Number(e.key) - 1]);
      break;
    default: return;
  }
});

/* ---------- follow ---------- */
$("addForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const value = $("value").value.trim();
  if (!value) return;
  const btn = e.target.querySelector("button");
  btn.disabled = true; btn.textContent = "Reading feed…";
  try {
    const r = await post("/api/sources", { kind: $("kind").value, value, backfill: $("backfill").checked });
    toast(r.pending ? `Following ${r.display} — ${r.pending} post(s) unread`
                    : `Following ${r.display} — ${r.seeded} marked as seen`);
    $("value").value = "";
    await Promise.all([load({ keepSelection: true }), refreshSidebar()]);
  } catch (err) {
    toast(err.message, true);
  } finally {
    btn.disabled = false; btn.textContent = "Follow";
  }
});

/* Guess the kind from what was typed or shared, like `main.py add` does. */
function guessKind(value) {
  const v = value.trim();
  if (/^https?:\/\/(www\.|m\.)?youtube\.com\/(@|c\/|user\/|channel\/)/i.test(v) || /^UC[\w-]{22}$/.test(v)) return "youtube";
  if (/^https?:\/\/medium\.com\/@/i.test(v) || /^@/.test(v)) return "medium_user";
  if (/^https?:\/\/medium\.com\/tag\//i.test(v)) return "medium_tag";
  if (/^https?:\/\//i.test(v)) return "rss";
  return null;
}
function normaliseShared(value) {
  const m = value.match(/^https?:\/\/medium\.com\/(@[\w.-]+)/i);
  if (m) return m[1];
  const t = value.match(/^https?:\/\/medium\.com\/tag\/([\w-]+)/i);
  if (t) return t[1];
  return value;
}
$("value").addEventListener("change", () => {
  const kind = guessKind($("value").value);
  if (kind) $("kind").value = kind;
});

/* ---------- dialogs ---------- */
function openDialog(id) { $(id).classList.add("on"); }
function closeDialog(id) { $(id).classList.remove("on"); }
$("helpBtn").addEventListener("click", () => openDialog("help"));
$("helpClose").addEventListener("click", () => closeDialog("help"));
$("help").addEventListener("click", (e) => { if (e.target === $("help")) closeDialog("help"); });

const KIND_TITLES = {
  medium_user: "Medium accounts", medium_tag: "Medium tags",
  medium_publication: "Medium publications", youtube: "YouTube channels", rss: "Feeds",
};

function sourceRow(src) {
  const row = el("div", { class: "srow" });
  const name = el("span", { class: "name", title: src.value, text: prettySource(src.kind, src.value) });
  if (src.failures >= 3) name.append(el("small", { text: `failing ×${src.failures}: ${src.last_error || ""}`, title: src.last_error || "" }));
  const nums = el("span", { class: "nums", text: `${src.unread}/${src.total}`,
    title: `${src.unread} unread of ${src.total} stored` +
           (src.last_checked ? ` · last checked ${src.last_checked.slice(0, 16).replace("T", " ")}` : "") });
  const acts = el("div", { class: "acts" });

  const check = el("button", { text: "↻ Check", title: "Fetch just this source now" });
  check.addEventListener("click", async () => {
    check.disabled = true; check.textContent = "Checking…";
    try {
      const r = await post(`/api/sources/${src.id}/refresh`);
      toast(r.error ? `${r.display}: ${r.error}` : (r.new ? `${r.new} new from ${r.display}` : `Nothing new from ${r.display}`), !!r.error);
      if (r.new) nums.textContent = `${src.unread + r.new}/${src.total + r.new}`;
      await Promise.all([load({ keepSelection: true }), refreshSidebar()]);
    } catch (err) { toast(err.message, true); }
    finally { check.disabled = false; check.textContent = "↻ Check"; }
  });

  const reread = el("button", { text: "↺ Re-read", title: "Mark this source's posts unread again" });
  reread.addEventListener("click", async () => {
    reread.disabled = true;
    try {
      const { restored } = await post(`/api/sources/${src.id}/backfill`);
      toast(`${restored} post(s) from ${src.value} are unread again`);
      nums.textContent = `${restored}/${src.total}`;
      await Promise.all([load(), refreshSidebar()]);
    } catch (err) { toast(err.message, true); }
    finally { reread.disabled = false; }
  });

  /* Two-step, so a stray click cannot unfollow something. */
  const remove = el("button", { text: "Unfollow" });
  let armed = false;
  remove.addEventListener("click", async () => {
    if (!armed) {
      armed = true;
      row.classList.add("confirming"); remove.classList.add("danger"); remove.textContent = "Really?";
      setTimeout(() => {
        if (!armed) return;
        armed = false;
        row.classList.remove("confirming"); remove.classList.remove("danger"); remove.textContent = "Unfollow";
      }, 4000);
      return;
    }
    armed = false;
    remove.disabled = true;
    try {
      await api(`/api/sources/${src.id}`, { method: "DELETE" });
      row.classList.add("gone");
      acts.replaceChildren();
      nums.textContent = "unfollowed";
      toast(`Unfollowed ${src.value}`);
      if (String(state.source) === String(src.id)) state.source = "";
      await Promise.all([load(), refreshSidebar()]);
    } catch (err) { toast(err.message, true); remove.disabled = false; }
  });

  acts.append(check, reread, remove);
  row.append(name, nums, acts);
  return row;
}

async function renderManageSources() {
  const box = $("manageList");
  box.replaceChildren();
  let sources;
  try { ({ sources } = await api("/api/sources")); } catch (err) { toast(err.message, true); return; }
  if (!sources.length) { box.append(el("div", { class: "empty", text: "You are not following anything yet." })); return; }
  const groups = new Map();
  sources.forEach((s) => { if (!groups.has(s.kind)) groups.set(s.kind, []); groups.get(s.kind).push(s); });
  for (const [kind, items] of groups) {
    box.append(el("div", { class: "grp", text: `${KIND_TITLES[kind] || kind} · ${items.length}` }));
    items.sort((a, b) => a.value.localeCompare(b.value)).forEach((s) => box.append(sourceRow(s)));
  }
}

function fillRuleSources() {
  const sel = $("ruleSource");
  const keep = sel.value;
  sel.replaceChildren(el("option", { value: "", text: "Everywhere" }));
  for (const s of [...state.sources].sort((a, b) => a.value.localeCompare(b.value))) {
    sel.append(el("option", { value: String(s.id), text: `${s.value} (${KIND_TITLES[s.kind] || s.kind})` }));
  }
  sel.value = keep;
}

async function renderRules() {
  const box = $("ruleList");
  box.replaceChildren();
  let rules;
  try { ({ rules } = await api("/api/rules")); } catch (err) { toast(err.message, true); return; }
  if (!rules.length) { box.append(el("div", { class: "empty", text: "No filters yet." })); return; }
  for (const r of rules) {
    const row = el("div", { class: "srow" },
      el("span", { class: `rule-tag ${r.action}`, text: r.action === "mute" ? "mute" : "only" }),
      el("span", { class: "name", text: `“${r.pattern}”`, dir: "auto" }),
      el("span", { class: "nums", text: r.source_value ? `in ${r.source_value}` : "everywhere" }));
    const del = el("button", { text: "Remove" });
    del.addEventListener("click", async () => {
      try { await api(`/api/rules/${r.id}`, { method: "DELETE" }); row.remove(); toast("Filter removed. Posts it already filtered stay read."); }
      catch (err) { toast(err.message, true); }
    });
    row.append(el("div", { class: "acts" }, del));
    box.append(row);
  }
}

$("ruleAction").addEventListener("change", () => {
  const needsSource = $("ruleAction").value === "require";
  $("ruleSource").querySelector('option[value=""]').disabled = needsSource;
  if (needsSource && !$("ruleSource").value && state.sources[0]) $("ruleSource").selectedIndex = 1;
});
$("ruleForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const source = $("ruleSource").value;
  try {
    const r = await post("/api/rules", {
      action: $("ruleAction").value, pattern: $("rulePattern").value,
      source_id: source ? Number(source) : null,
    });
    $("rulePattern").value = "";
    toast(r.filtered ? `Filter added — ${r.filtered} unread post(s) cleared` : "Filter added");
    renderRules();
    load({ keepSelection: true }); refreshSidebar();
  } catch (err) { toast(err.message, true); }
});

$("opmlFile").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const out = $("opmlResult");
  out.textContent = "Importing…";
  try {
    const text = await file.text();
    const r = await post("/api/opml", { opml: text, backfill: $("opmlBackfill").checked });
    out.textContent = `${r.added.length} added, ${r.existing} already followed` +
                      (r.invalid.length ? `, ${r.invalid.length} skipped` : "") +
                      (r.added.length ? ". They will be fetched on the next check." : ".");
    if (r.invalid.length) out.title = r.invalid.join("\n");
    refreshSidebar();
  } catch (err) { out.textContent = ""; toast(err.message, true); }
  finally { e.target.value = ""; }
});

/* ---------- plan settings ---------- */
// Week laid out from Saturday, Iran's first workday; values are Python's
// weekday numbers (0 = Monday).
const WEEK_ORDER = [5, 6, 0, 1, 2, 3, 4];

async function renderPlanSettings() {
  let settings, sources;
  try {
    [settings, { sources }] = await Promise.all([api("/api/plan/settings"), api("/api/sources")]);
  } catch (err) { toast(err.message, true); return; }
  $("planSize").value = settings.size;
  $("planMax").value = settings.max_minutes;
  $("planExpire").value = settings.expire_days;
  fillTopicList(settings.topics);

  const week = $("planWeek");
  week.replaceChildren();
  const todayIdx = (new Date().getDay() + 6) % 7;  // JS Sunday=0 -> Python Monday=0
  for (const d of WEEK_ORDER) {
    const select = el("select", { "aria-label": `${settings.weekdays[d]} topic` });
    select.dataset.day = d;
    select.append(el("option", { value: "", text: "Anything" }));
    for (const t of settings.topics) select.append(el("option", { value: t, text: t }));
    const current = settings.schedule[String(d)];
    if (current && !settings.topics.includes(current)) select.append(el("option", { value: current, text: `${current} (no sources)` }));
    select.value = current || "";
    week.append(el("label", { class: d === todayIdx ? "today" : "" }, settings.weekdays[d] + (d === todayIdx ? " · today" : ""), select));
  }

  const box = $("topicSources");
  box.replaceChildren();
  for (const s of [...sources].sort((a, b) => (a.topic || "~").localeCompare(b.topic || "~") || a.value.localeCompare(b.value))) {
    const input = el("input", { class: "topic", type: "text", list: "topicList", maxlength: "40",
                                placeholder: "topic", value: s.topic || "", "aria-label": `Topic for ${s.value}` });
    input.addEventListener("change", async () => {
      try {
        const { topics } = await api(`/api/sources/${s.id}/topic`, { method: "PUT", body: JSON.stringify({ topic: input.value }) });
        s.topic = input.value.trim().toLowerCase() || null;
        input.value = s.topic || "";
        fillTopicList(topics);
        refreshWeekOptions(topics);
        toast(s.topic ? `${prettySource(s.kind, s.value)} → ${s.topic}` : `Topic cleared for ${prettySource(s.kind, s.value)}`);
      } catch (err) { toast(err.message, true); }
    });
    box.append(el("div", { class: "srow" },
      el("span", { class: "name", text: prettySource(s.kind, s.value), title: s.value }),
      el("span", { class: "nums", text: KIND_TITLES[s.kind] || s.kind }), input));
  }
}

function fillTopicList(topics) {
  $("topicList").replaceChildren(...topics.map((t) => el("option", { value: t })));
}
function refreshWeekOptions(topics) {
  document.querySelectorAll("#planWeek select").forEach((sel) => {
    const keep = sel.value;
    sel.replaceChildren(el("option", { value: "", text: "Anything" }), ...topics.map((t) => el("option", { value: t, text: t })));
    sel.value = topics.includes(keep) ? keep : "";
  });
}

$("planForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const schedule = {};
  document.querySelectorAll("#planWeek select").forEach((s) => { schedule[s.dataset.day] = s.value || null; });
  try {
    const r = await api("/api/plan/settings", { method: "PUT", body: JSON.stringify({
      size: Number($("planSize").value), max_minutes: Number($("planMax").value),
      expire_days: Number($("planExpire").value), schedule,
    }) });
    toast("Plan saved. Use ↻ Pick again to apply it to today." + (r.expired ? ` ${r.expired} old unread post(s) let go.` : ""));
    refreshSidebar();
    if (planView()) load({ keepSelection: true });
  } catch (err) { toast(err.message, true); }
});

function paintPairing(p) {
  $("pairCode").textContent = p.code;
  $("pairAddr").replaceChildren(...(p.addresses.length ? p.addresses : ["(not on a network)"])
    .map((a) => el("div", {}, el("code", { text: a }))));
  $("pairLast").textContent = p.last_sync ? relTime(p.last_sync) : "never";
}
async function renderPairing() {
  try { paintPairing(await api("/api/pairing")); } catch (err) { toast(err.message, true); }
}
$("pairRegen").addEventListener("click", async () => {
  try { paintPairing(await post("/api/pairing/regenerate")); toast("New code. Enter it on the phone again."); }
  catch (err) { toast(err.message, true); }
});

function showTab(name) {
  document.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => (t.hidden = t.dataset.pane !== name));
  if (name === "sources") renderManageSources();
  if (name === "rules") { fillRuleSources(); renderRules(); }
  if (name === "plan") renderPlanSettings();
  if (name === "phone") renderPairing();
}
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
function openManage(tab = "sources") { openDialog("manage"); showTab(tab); }
function closeManage() { closeDialog("manage"); }
$("manageBtn").addEventListener("click", () => openManage());
$("manageClose").addEventListener("click", closeManage);
$("manage").addEventListener("click", (e) => { if (e.target === $("manage")) closeManage(); });

/* ---------- PWA ---------- */
if ("serviceWorker" in navigator && (location.protocol === "https:" || ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname))) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}
let installPrompt = null;
window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  installPrompt = e;
  try { if (localStorage.getItem("posdater-install-dismissed")) return; } catch { /* ignore */ }
  $("installBtn").hidden = false;
});
$("installBtn").addEventListener("click", async () => {
  $("installBtn").hidden = true;
  if (!installPrompt) return;
  installPrompt.prompt();
  const { outcome } = await installPrompt.userChoice;
  if (outcome !== "accepted") { try { localStorage.setItem("posdater-install-dismissed", "1"); } catch { /* ignore */ } }
  installPrompt = null;
});
window.addEventListener("appinstalled", () => { $("installBtn").hidden = true; toast("Installed. Find Posdater with your other apps."); });

let serverReachable = true;
function setServerReachable(ok) {
  if (ok === serverReachable) return;
  serverReachable = ok;
  paintOnline();
}
function paintOnline() {
  const banner = $("offline");
  if (!navigator.onLine) banner.textContent = "You are offline. Showing what was cached; changes will not be saved.";
  else if (!serverReachable) banner.textContent = "Cannot reach the Posdater server. Showing what was cached; changes will not be saved.";
  banner.hidden = navigator.onLine && serverReachable;
}
window.addEventListener("online", () => { paintOnline(); load({ keepSelection: true }); refreshSidebar(); });
window.addEventListener("offline", paintOnline);

if ("Notification" in window && Notification.permission === "default") {
  $("notifyBtn").hidden = false;
  $("notifyBtn").addEventListener("click", async () => {
    const result = await Notification.requestPermission();
    $("notifyBtn").hidden = true;
    toast(result === "granted" ? "You will be notified when a check finds new posts while Posdater is in the background"
                               : "Notifications stay off");
  });
}

/* ---------- start ---------- */
(async () => {
  paintOnline();
  const params = new URLSearchParams(location.search);
  if (SCOPES.includes(params.get("scope"))) {
    state.scope = params.get("scope");
    document.querySelectorAll(".seg button").forEach((x) => x.classList.toggle("active", x.dataset.scope === state.scope));
  }
  const follow = params.get("follow");
  if (follow) {
    const value = normaliseShared(follow);
    $("value").value = value;
    const kind = guessKind(follow);
    if (kind) $("kind").value = kind;
    $("sidebar").classList.add("open");
    $("addForm").parentElement.classList.add("flash");
    toast("Shared link ready to follow — check the kind and press Follow");
  }
  if (params.has("follow") || params.has("scope") || params.has("source") || params.has("random")) {
    history.replaceState(null, "", "/" + location.hash);
  }

  await Promise.all([load(), refreshSidebar()]);
  const deep = location.hash.match(/^#post-(\d+)$/);
  if (deep) openReader(deep[1], { fromList: false });
  else if (params.has("random")) surprise();

  try {
    const s = await api("/api/refresh/status");
    if (s.running) {
      $("refresh").disabled = true; $("refreshLabel").textContent = "Checking…";
      setProgress(s); poll();
    }
  } catch { /* ignore */ }

  // A #post-N link followed while the app is already open is a hash change, not a load.
  window.addEventListener("hashchange", () => {
    const m = location.hash.match(/^#post-(\d+)$/);
    if (m && (!state.reader || String(state.reader.id) !== m[1])) openReader(m[1], { fromList: false });
  });

  setInterval(backgroundCheck, 60_000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) backgroundCheck(); });
})();
