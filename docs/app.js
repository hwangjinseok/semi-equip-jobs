(function () {
  "use strict";

  var DAY = 86400000;
  var WEEK = ["일", "월", "화", "수", "목", "금", "토"];

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function getJSON(name) {
    return fetch("data/" + name + "?t=" + Date.now()).then(function (r) {
      if (!r.ok) throw new Error(name);
      return r.json();
    });
  }
  function opt(name, empty) {
    return getJSON(name).catch(function () { return empty; });
  }
  function cleanName(n) {
    return n.replace(/\(구[ ,].*$/, "").replace(/\(주\)|㈜|주식회사|\(유\)|유한회사/g, "").trim();
  }
  function normName(n) {
    return cleanName(n).replace(/[\s.·\-]/g, "").toLowerCase();
  }
  function domainOf(u) {
    return u.replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/[\/?#].*$/, "");
  }
  function shortAddr(a) {
    return a ? a.split(" ").slice(0, 2).join(" ") : "";
  }
  // 직접 넣은 회사, 공고에서 찾은 회사, GMP 적합업소를 합친다. 같은 이름은 앞의 것 하나로 모으고 회사 정보를 붙인다
  var idmap = {};
  // 다른 곳에도 같이 올라와 한 건으로 합친 공고는 뺀다. 같은 곳에 다시 올린 앞 공고는 지난 공고로 남긴다
  function getPostings() {
    return getJSON("postings.json").then(function (all) {
      return all.filter(function (p) { return !p.dup || p.dup.split("-")[0] === p.id.split("-")[0]; });
    });
  }

  function getCompanies() {
    return Promise.all([getJSON("companies.json"), opt("companies_auto.json", []), opt("company_info.json", {})]).then(function (r) {
      var seen = {}, out = [];
      r[0].forEach(function (c) {
        c.hand = true;
        [c.name].concat(c.aliases || []).forEach(function (n) { seen[normName(n)] = c; });
        out.push(c);
      });
      r[1].forEach(function (c) {
        if (c.agency || c.not_cosmetic) return;
        var k = normName(c.name);
        if (seen[k]) { idmap[c.id] = seen[k].id; if (!seen[k].saramin_url) seen[k].saramin_url = c.saramin_url; return; }
        c.name = cleanName(c.name); seen[k] = c; out.push(c);
      });
      out.forEach(function (c) {
        var i = c.info = r[2][c.id] || {};
        if (!c.group) c.group = i.group || "기타";
        if (!c.hand && i.business) c.business = i.business;
        c.kind = c.type || "";
        c.where = c.site || shortAddr(i.address);
        c.saramin_url = i.saramin_url || c.saramin_url || "";
        c.homepage = c.homepage || i.homepage || "";
        c.sido = sidoOf(i.address) || sidoOf(c.site);
      });
      return out;
    });
  }
  function ownerOf(p) {
    if (p.company_id && idmap[p.company_id]) p.company_id = idmap[p.company_id];
    return p;
  }
  var known = {};

  // 즐겨찾기는 이 브라우저에만 저장한다
  function store(key) {
    try { return JSON.parse(localStorage.getItem(key)) || {}; } catch (e) { return {}; }
  }
  function keep(key, v) {
    try { localStorage.setItem(key, JSON.stringify(v)); } catch (e) {}
  }
  var FAV = "sej.fav", FAVCO = "sej.favco";
  var favs = store(FAV), favCos = store(FAVCO), shown = {};
  var STAR = '<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path d="M12 3.4l2.7 5.4 6 .9-4.3 4.2 1 5.9-5.4-2.8-5.4 2.8 1-5.9-4.3-4.2 6-.9z"/></svg>';
  function favBtn(kind, id, label) {
    var on = !!(kind === "post" ? favs : favCos)[id];
    return '<button type="button" class="fav' + (label ? " wide" : "") + (on ? " on" : "") + '" data-fav="' + kind + '" data-id="' + esc(id) + '" aria-pressed="' + on + '"' +
      (label ? "" : ' aria-label="즐겨찾기" title="즐겨찾기"') + ">" + STAR + (label ? "<span>" + label + "</span>" : "") + "</button>";
  }
  function favCount() {
    var el = document.getElementById("fav-n"), n = Object.keys(favs).length + Object.keys(favCos).length;
    if (el) el.textContent = n || "";
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest("[data-fav]");
    if (!b) return;
    e.preventDefault();
    var isPost = b.dataset.fav === "post", id = b.dataset.id, key = isPost ? FAV : FAVCO;
    var bag = store(key);   // 다른 창에서 바꾼 것까지 받아 온다
    if (bag[id]) delete bag[id];
    else {
      bag[id] = { at: new Date().toISOString() };
      var p = isPost && shown[id];
      if (p) bag[id].snap = { id: p.id, company: p.company, company_id: p.company_id, title: p.title, url: p.url, job: p.job, source: p.source, deadline: p.deadline || "", first_seen: p.first_seen, status: p.status };
    }
    keep(key, bag);
    if (isPost) favs = bag; else favCos = bag;
    document.querySelectorAll('[data-fav="' + b.dataset.fav + '"]').forEach(function (x) {
      if (x.dataset.id !== id) return;
      x.classList.toggle("on", !!bag[id]);
      x.setAttribute("aria-pressed", !!bag[id]);
    });
    favCount();
    document.dispatchEvent(new CustomEvent("favchange"));
  });
  // 고른 필터를 이 브라우저에 기억해 두었다가 다음에 그대로 편다
  function memory(page, state, skip) {
    var base = JSON.parse(JSON.stringify(state)), saved = store("sej.f." + page);
    Object.keys(state).forEach(function (k) { if (skip.indexOf(k) < 0 && typeof saved[k] === typeof state[k]) state[k] = saved[k]; });
    var btn = document.querySelector("[data-reset]");
    return {
      save: function () {
        var o = {}, dirty = false;
        Object.keys(state).forEach(function (k) { if (skip.indexOf(k) < 0) { o[k] = state[k]; if (state[k] !== base[k]) dirty = true; } });
        keep("sej.f." + page, o);
        if (btn) btn.hidden = !dirty;
      },
      reset: function () { Object.keys(base).forEach(function (k) { if (skip.indexOf(k) < 0) state[k] = base[k]; }); }
    };
  }
  // 단추와 고르기 칸을 state 에 맞춘다
  function paint(state, selects) {
    document.querySelectorAll("[data-job]").forEach(function (x) { var on = x.dataset.job === state.job; x.classList.toggle("on", on); x.setAttribute("aria-pressed", on); });
    document.querySelectorAll("[data-sec]").forEach(function (x) { var on = x.dataset.sec === state.sec; x.classList.toggle("on", on); x.setAttribute("aria-pressed", on); });
    document.querySelectorAll("[data-toggle]").forEach(function (x) { var on = !!state[x.dataset.toggle]; x.classList.toggle("on", on); x.setAttribute("aria-pressed", on); });
    (selects || []).forEach(function (m) {
      var el = document.getElementById(m[0]);
      el.value = state[m[1]];
      if (el.value !== state[m[1]]) { state[m[1]] = ""; el.value = ""; }   // 없어진 선택지는 전체로
      el.classList.toggle("set", !!state[m[1]] && m[1] !== "sort");
    });
  }
  var SIDO = [["서울", "서울"], ["경기", "경기"], ["인천", "인천"], ["부산", "부산"], ["대구", "대구"], ["대전", "대전"], ["광주", "광주"], ["울산", "울산"], ["세종", "세종"],
    ["강원", "강원"], ["충북", "충북"], ["충청북", "충북"], ["충남", "충남"], ["충청남", "충남"], ["전북", "전북"], ["전라북", "전북"], ["전남", "전남"], ["전라남", "전남"],
    ["경북", "경북"], ["경상북", "경북"], ["경남", "경남"], ["경상남", "경남"], ["제주", "제주"]];
  function sidoOf(addr) {
    addr = (addr || "").trim();
    for (var k = 0; k < SIDO.length; k++) if (addr.indexOf(SIDO[k][0]) === 0) return SIDO[k][1];
    return "";
  }
  function payText(i) {
    return i.pay ? i.pay.avg + "만원" + (i.pay.min && i.pay.max ? " (최저 " + i.pay.min + " ~ 최고 " + i.pay.max + ")" : "") : "";
  }
  function payOf(p) {
    return p.salary && /\d/.test(p.salary) ? p.salary.replace(/\s*\((면접|협의)[^)]*\)\s*$/, "") : "";
  }
  // 한국 시간 기준 오늘 날짜(자정)
  function todayKST() {
    var k = new Date(Date.now() + 9 * 3600000);
    return Date.UTC(k.getUTCFullYear(), k.getUTCMonth(), k.getUTCDate());
  }
  function dayOf(iso) {
    var p = iso.slice(0, 10).split("-");
    return Date.UTC(+p[0], +p[1] - 1, +p[2]);
  }
  function fmtDay(iso) {
    var d = new Date(dayOf(iso));
    return (d.getUTCMonth() + 1) + "." + d.getUTCDate() + "(" + WEEK[d.getUTCDay()] + ")";
  }
  function fmtStamp(iso) {
    return iso.slice(0, 10).replace(/-/g, ".") + " " + iso.slice(11, 16);
  }
  function side(p) {
    if (p.status === "closed") return '<span class="post-dd">마감</span>';
    if (!p.deadline) return '<span class="post-dd">채용 시 마감</span>';
    var left = Math.round((dayOf(p.deadline) - todayKST()) / DAY);
    if (left < 0) return '<span class="post-dd">마감</span>';
    var clock = p.deadline_time && p.deadline_time_for === p.deadline ? " " + p.deadline_time : "";
    return '<span class="post-dd' + (left === 0 ? " today" : left <= 3 ? " soon" : "") + '">' +
      (left === 0 ? "오늘 마감" : "D-" + left) + '</span><span class="post-dl">' + esc(fmtDay(p.deadline) + clock) + "</span>";
  }
  function flag(p) {
    var t = todayKST();
    if (p.status !== "open") return "";
    if (t - dayOf(p.first_seen) <= 2 * DAY) return '<span class="post-new">새 공고</span>';
    if (p.changed_at && t - dayOf(p.changed_at) <= 2 * DAY) return '<span class="post-new chg">내용 변경</span>';
    return "";
  }
  var CARD_COND = ["기숙사", "통근버스", "정규직 전환", "교대근무"], fresh = {};
  var DOT = '<span class="dot" title="지난 방문 뒤 올라온 공고"></span>';
  function post(p, withCompany, extra) {
    var co = "";
    shown[p.id] = p;
    if (withCompany) {
      co = p.company_id && known[p.company_id]
        ? '<a href="company.html?id=' + encodeURIComponent(p.company_id) + '">' + esc(p.company) + "</a>"
        : esc(p.company);
    }
    var head = (fresh[p.id] ? DOT : "") + co + flag(p);
    // QA 와 QC 를 따로 표시한다. 둘 다 뽑는 공고는 표지를 두 개 붙인다
    var meta = [(p.job || "기타").split("/").map(function (j) { return '<span class="tag">' + esc(j) + "</span>"; }).join("")];
    [p.career, p.region, p.employment, p.education].forEach(function (v) { if (v) meta.push("<span>" + esc(v) + "</span>"); });
    if (payOf(p)) meta.push('<span class="pay">' + esc(payOf(p)) + "</span>");
    // 카드에는 공고를 가르는 조건만 싣는다. 수습은 3개월이 아닐 때만
    (p.cond || []).forEach(function (v) {
      if (CARD_COND.indexOf(v) < 0 && !(/^수습 \d+개월$/.test(v) && v !== "수습 3개월")) return;
      meta.push('<span class="cond' + (v === "교대근무" ? " warn" : "") + '">' + esc(v) + "</span>");
    });
    meta.push('<span class="src">' + esc(p.source) + "</span>");
    return '<li class="post' + (p.status === "closed" ? " closed" : "") + '"><div class="post-main">' +
      (head ? '<p class="post-co">' + head + "</p>" : "") +
      '<a class="post-title" href="' + esc(p.url) + '" target="_blank" rel="noopener">' + esc(p.title) + "</a>" +
      '<p class="post-meta">' + meta.join("") + "</p>" + (extra ? extra(p) : "") + "</div>" +
      '<div class="post-side">' + side(p) + "</div>" + favBtn("post", p.id) + "</li>";
  }
  function postList(items, withCompany, extra) {
    return '<ul class="posts">' + items.map(function (p) { return post(p, withCompany, extra); }).join("") + "</ul>";
  }
  function companyCard(c, open) {
    var i = c.info, rows = "", marks = [], meta = [];
    if (c.foreign) marks.push('<span class="mark">외국계</span>');
    if (c.where) meta.push(c.where);
    if (i.founded) meta.push(i.founded.slice(0, 5) + " 설립");
    if (i.employees) meta.push("사원 " + i.employees);
    if (c.hiring) rows += "<dt>채용</dt><dd>" + esc(c.hiring) + "</dd>";
    var foot = (open[c.id] ? '<span class="open">접수 중 ' + open[c.id] + "건</span>" : "") +
      (c.homepage ? '<a class="home" href="' + esc(c.homepage) + '" target="_blank" rel="noopener" title="회사 홈페이지">' + esc(domainOf(c.homepage)) + "</a>" : "");
    return '<div class="card">' + favBtn("co", c.id) + '<p class="grp">' + esc(c.group) + (marks.length ? '<span class="marks">' + marks.join("") + "</span>" : "") + '</p><h3><a class="card-link" href="company.html?id=' + encodeURIComponent(c.id) + '">' + esc(c.name) + "</a></h3>" +
      '<p class="biz">' + esc(c.business) + "</p>" + (meta.length ? '<p class="meta">' + esc(meta.join(" · ")) + "</p>" : "") + (rows ? "<dl>" + rows + "</dl>" : "") +
      (foot ? '<p class="foot">' + foot + "</p>" : "") + "</div>";
  }
  function byDeadline(a, b) {
    if (a.status !== b.status) return a.status === "open" ? -1 : 1;
    var x = a.deadline || "9999", y = b.deadline || "9999";
    if (a.status === "closed") return x < y ? 1 : x > y ? -1 : 0;
    return x < y ? -1 : x > y ? 1 : 0;
  }
  function byNewest(a, b) {
    var x = a.posted || a.first_seen.slice(0, 10), y = b.posted || b.first_seen.slice(0, 10);
    return x < y ? 1 : x > y ? -1 : 0;
  }
  function expire(p) {
    if (p.status === "open" && p.deadline && dayOf(p.deadline) < todayKST()) p.status = "closed";
    // 오늘 마감인 공고는 마감 시각이 지나면 마감으로 본다
    if (p.status === "open" && p.deadline && p.deadline_time && p.deadline_time_for === p.deadline && dayOf(p.deadline) === todayKST()) {
      var k = new Date(Date.now() + 9 * 3600000), t = p.deadline_time.split(":");
      if (k.getUTCHours() * 60 + k.getUTCMinutes() > +t[0] * 60 + +t[1]) p.status = "closed";
    }
    return p;
  }
  // 지난 방문 시각. 3시간 넘게 지나서 다시 오면 새 방문으로 친다
  function lastVisit() {
    var v = store("sej.visit"), now = Date.now();
    if (!v.last) v = { prev: 0, last: now };
    else if (now - v.last > 3 * 3600000) v = { prev: v.last, last: now };
    keep("sej.visit", v);
    return v.prev;
  }
  function showChecked() {
    getJSON("status.json").then(function (s) {
      var el = document.getElementById("checked");
      if (el) el.textContent = "마지막 확인 " + fmtStamp(s.last_run);
    }).catch(function () {});
  }

  // 공고 목록
  function initPostings() {
    Promise.all([getPostings(), getCompanies()]).then(function (res) {
      var posts = res[0].map(expire).map(ownerOf), types = {}, groups = {}, foreign = {};
      res[1].forEach(function (c) { types[c.id] = c.kind; groups[c.id] = c.group; known[c.id] = 1; if (c.foreign) foreign[c.id] = 1; });
      var state = { job: "", entry: false, exp: false, foreign: false, closed: false, pay: false, dorm: false, bus: false, meal: false, noshift: false, type: "", group: "", sido: "", emp: "", sort: "deadline", q: "", fresh: false };
      var mem = memory("postings", state, ["q", "fresh"]), SELECTS = [["f-job", "job"], ["f-type", "type"], ["f-group", "group"], ["f-sido", "sido"], ["f-emp", "emp"], ["f-sort", "sort"]];
      var CONDS = [["dorm", "기숙사"], ["bus", "통근버스"], ["meal", "식사·식대"]];
      function has(p, v) { return (p.cond || []).indexOf(v) >= 0; }
      var box = document.getElementById("list"), count = document.getElementById("count");
      var more = document.getElementById("f-more"), panel = document.getElementById("fpanel");
      var PANEL = ["foreign", "closed", "pay", "dorm", "bus", "meal", "noshift", "type", "group", "sido", "emp"];
      var shift = document.querySelector('[data-toggle="noshift"]');
      shift.hidden = !posts.some(function (p) { return p.status === "open" && has(p, "교대근무"); });
      if (shift.hidden) state.noshift = false;
      var prev = lastVisit(), nFresh = 0;
      if (prev) posts.forEach(function (p) { if (p.status === "open" && Date.parse(p.first_seen) > prev) { fresh[p.id] = 1; nFresh++; } });

      var sidos = {};
      posts.forEach(function (p) { if (p.sido) sidos[p.sido] = 1; });
      var sel = document.getElementById("f-sido");
      Object.keys(sidos).sort().forEach(function (s) {
        var o = document.createElement("option"); o.value = s; o.textContent = s; sel.appendChild(o);
      });

      var live = posts.filter(function (p) { return p.status === "open"; }), t0 = todayKST();
      function num(f) { return live.filter(f).length; }
      document.getElementById("stats").innerHTML = [
        ["hot", "오늘 마감", num(function (p) { return p.deadline && dayOf(p.deadline) === t0; })],
        ["", "3일 안 마감", num(function (p) { return p.deadline && dayOf(p.deadline) - t0 <= 3 * DAY; })],
        prev ? ["new" + (nFresh ? " pick" : ""), DOT + "지난 방문 뒤", nFresh]
          : ["new", "새 공고", num(function (p) { return t0 - dayOf(p.first_seen) <= 2 * DAY; })],
        ["", "신입 가능", num(function (p) { return p.entry; })]
      ].map(function (r) {
        return '<div class="' + r[0] + '"' + (/pick/.test(r[0]) ? ' role="button" tabindex="0" aria-pressed="false"' : "") + "><dt>" + r[1] + "</dt><dd>" + r[2] + "<small>건</small></dd></div>";
      }).join("");
      var pick = document.querySelector("#stats .pick");

      function render() {
        var q = state.q.trim().toLowerCase();
        var items = posts.filter(function (p) {
          if (!state.closed && p.status !== "open") return false;
          if (state.job && (p.job || "기타").split("/").indexOf(state.job) < 0) return false;
          if (state.entry && !p.entry) return false;
          if (state.exp && p.career && !/경력/.test(p.career)) return false;
          if (state.foreign && !foreign[p.company_id]) return false;
          if (state.pay && !payOf(p)) return false;
          if (state.type && types[p.company_id] !== state.type) return false;
          if (state.group && groups[p.company_id] !== state.group) return false;
          if (state.sido && p.sido !== state.sido) return false;
          if (state.emp && (p.employment || "").indexOf(state.emp) < 0) return false;
          for (var k = 0; k < CONDS.length; k++) if (state[CONDS[k][0]] && !has(p, CONDS[k][1])) return false;
          if (state.noshift && has(p, "교대근무")) return false;
          if (state.fresh && !fresh[p.id]) return false;
          if (q && (p.company + " " + p.title + " " + p.region + " " + p.job).toLowerCase().indexOf(q) < 0) return false;
          return true;
        });
        items.sort(state.sort === "deadline" ? byDeadline : byNewest);
        mem.save();
        var n = PANEL.filter(function (k) { return state[k]; }).length;
        document.getElementById("f-n").textContent = n || "";
        more.classList.toggle("set", n > 0);
        if (pick) { pick.classList.toggle("on", state.fresh); pick.setAttribute("aria-pressed", state.fresh); }
        count.textContent = items.length + "건";
        box.innerHTML = items.length ? postList(items, true) : '<p class="empty">조건에 맞는 공고가 없습니다.</p>';
      }

      function redraw() { paint(state, SELECTS); render(); }
      document.querySelectorAll("[data-job]").forEach(function (b) {
        b.addEventListener("click", function () { state.job = b.dataset.job; redraw(); });
      });
      document.querySelectorAll("[data-toggle]").forEach(function (b) {
        b.addEventListener("click", function () {
          var k = b.dataset.toggle;
          state[k] = !state[k];
          // 신입과 경력은 둘 중 하나만 고른다
          if (state[k] && (k === "entry" || k === "exp")) state[k === "entry" ? "exp" : "entry"] = false;
          redraw();
        });
      });
      SELECTS.forEach(function (m) {
        document.getElementById(m[0]).addEventListener("change", function (e) { state[m[1]] = e.target.value; redraw(); });
      });
      document.querySelector("[data-reset]").addEventListener("click", function () { mem.reset(); state.fresh = false; redraw(); });
      more.addEventListener("click", function () {
        var open = panel.hidden;
        panel.hidden = !open;
        more.setAttribute("aria-expanded", open);
        if (open) panel.scrollIntoView({ block: "nearest" });
      });
      if (pick) {
        pick.addEventListener("click", function () { state.fresh = !state.fresh; render(); });
        pick.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick.click(); } });
      }
      paint(state, SELECTS);
      document.getElementById("f-q").addEventListener("input", function (e) { state.q = e.target.value; render(); });
      render();
    }).catch(function () {
      document.getElementById("list").innerHTML = '<p class="empty">공고를 불러오지 못했습니다.</p>';
    });
  }

  // 회사 목록
  function initCompanies() {
    Promise.all([getCompanies(), getPostings()]).then(function (res) {
      var all = res[0], open = {};
      res[1].map(expire).map(ownerOf).forEach(function (p) { if (p.status === "open" && p.company_id) open[p.company_id] = (open[p.company_id] || 0) + 1; });
      var state = { group: "", kind: "", sido: "", foreign: false, open: false, q: "" };
      var mem = memory("companies", state, ["q"]), SELECTS = [["f-kind", "kind"], ["f-sido", "sido"]];
      var box = document.getElementById("companies"), count = document.getElementById("count"), tabs = document.getElementById("f-group");
      var sidos = {}, sel = document.getElementById("f-sido");
      all.forEach(function (c) { if (c.sido) sidos[c.sido] = (sidos[c.sido] || 0) + 1; });
      Object.keys(sidos).sort(function (a, b) { return sidos[b] - sidos[a]; }).forEach(function (x) {
        var o = document.createElement("option"); o.value = x; o.textContent = x + " " + sidos[x]; sel.appendChild(o);
      });

      var order = ["대기업", "중견기업", "중소기업", "기타"], n = {};
      all.forEach(function (c) { n[c.group] = (n[c.group] || 0) + 1; });
      tabs.innerHTML = '<button type="button" class="chip on" data-group="" aria-pressed="true">전체 ' + all.length + "</button>" +
        order.filter(function (g) { return n[g]; }).map(function (g) {
          return '<button type="button" class="chip" data-group="' + g + '" aria-pressed="false">' + g + " " + n[g] + "</button>";
        }).join("");

      function card(c) { return companyCard(c, open); }
      function render() {
        var q = state.q.trim().toLowerCase();
        var items = all.filter(function (c) {
          if (state.group && c.group !== state.group) return false;
          if (state.kind && c.kind !== state.kind) return false;
          if (state.sido && c.sido !== state.sido) return false;
          if (state.foreign && !c.foreign) return false;
          if (state.open && !open[c.id]) return false;
          if (q && (c.name + " " + c.business + " " + c.kind + " " + c.site + " " + (c.info.address || "") + " " + (c.info.industry || "")).toLowerCase().indexOf(q) < 0) return false;
          return true;
        });
        items.sort(function (a, b) {
          var ra = a.hand ? 0 : 1, rb = b.hand ? 0 : 1;
          if (ra !== rb) return ra - rb;
          var d = (open[b.id] || 0) - (open[a.id] || 0);
          return d || a.name.localeCompare(b.name, "ko");
        });
        mem.save();
        count.textContent = items.length + "곳";
        box.innerHTML = items.length ? '<div class="cards">' + items.map(card).join("") + "</div>" : '<p class="empty">조건에 맞는 회사가 없습니다.</p>';
      }
      function redraw() {
        paint(state, SELECTS);
        tabs.querySelectorAll("[data-group]").forEach(function (x) { var on = x.dataset.group === state.group; x.classList.toggle("on", on); x.setAttribute("aria-pressed", on); });
        render();
      }
      tabs.addEventListener("click", function (e) {
        var b = e.target.closest("[data-group]");
        if (!b) return;
        state.group = b.dataset.group;
        redraw();
      });
      document.querySelectorAll("[data-toggle]").forEach(function (b) {
        b.addEventListener("click", function () { state[b.dataset.toggle] = !state[b.dataset.toggle]; redraw(); });
      });
      SELECTS.forEach(function (m) {
        document.getElementById(m[0]).addEventListener("change", function (e) { state[m[1]] = e.target.value; redraw(); });
      });
      document.querySelector("[data-reset]").addEventListener("click", function () { mem.reset(); redraw(); });
      paint(state, SELECTS);
      tabs.querySelectorAll("[data-group]").forEach(function (x) { var on = x.dataset.group === state.group; x.classList.toggle("on", on); x.setAttribute("aria-pressed", on); });
      document.getElementById("f-q").addEventListener("input", function (e) { state.q = e.target.value; render(); });
      render();
    });
  }

  // 기업조사 본문을 절 단위 카드로 나눈다
  function researchCards(html) {
    var tmp = document.createElement("div");
    tmp.innerHTML = html;
    tmp.querySelectorAll("div.blk").forEach(function (d) {
      while (d.firstChild) d.parentNode.insertBefore(d.firstChild, d);
      d.remove();
    });
    tmp.querySelectorAll("table").forEach(function (t) {
      var w = document.createElement("div"); w.className = "tbl";
      t.parentNode.insertBefore(w, t); w.appendChild(t);
    });
    var out = document.createElement("div"), card = null;
    Array.prototype.slice.call(tmp.childNodes).forEach(function (n) {
      if (n.nodeType === 3 && !n.textContent.trim()) return;
      if (!card || n.nodeName === "H2") {
        card = document.createElement("section"); card.className = "rcard"; out.appendChild(card);
      }
      if (n.nodeName === "H2") n.textContent = n.textContent.replace(/^\d+\.\s*/, "");
      card.appendChild(n);
    });
    return out.innerHTML;
  }

  // 회사 상세
  function initCompany() {
    var id = new URLSearchParams(location.search).get("id");
    Promise.all([getCompanies(), getPostings(), null, null]).then(function (res) {
      id = idmap[id] || id;
      var c = res[0].filter(function (x) { return x.id === id; })[0];
      var box = document.getElementById("company");
      if (!c) { box.innerHTML = '<section class="section"><div class="wrap"><p class="empty">회사를 찾지 못했습니다.</p></div></section>'; return; }
      document.title = c.name + " | 반도체 장비 채용";
      var mine = res[1].map(expire).map(ownerOf).filter(function (p) { return p.company_id === id; });
      var i = c.info;
      var open = mine.filter(function (p) { return p.status === "open"; }).sort(byDeadline);
      var closed = mine.filter(function (p) { return p.status !== "open"; }).sort(byDeadline);

      var facts = [["위치", c.where], ["채용", c.hiring], ["전형", c.process]]
        .filter(function (r) { return r[1]; })
        .map(function (r) { return "<div><dt>" + r[0] + "</dt><dd>" + esc(r[1]) + "</dd></div>"; }).join("");
      var cta = (c.career_url ? '<a class="btn" href="' + esc(c.career_url) + '" target="_blank" rel="noopener">채용 사이트</a>' : "") +
        (c.homepage ? '<a class="btn' + (c.career_url ? " ghost" : "") + '" href="' + esc(c.homepage) + '" target="_blank" rel="noopener">홈페이지</a>' : "") +
        (c.saramin_url ? '<a class="btn ghost" href="' + esc(c.saramin_url) + '" target="_blank" rel="noopener">사람인 기업정보</a>' : "") +
        (c.research ? '<a class="btn ghost" href="#research">기업조사 보기</a>' : "") + favBtn("co", c.id, "즐겨찾기");

      // 채용 시기: 수집한 품질 공고가 올라온 달과 접수 기간, 합격 자기소개서에 남은 신입·인턴 채용 연도와 반기
      var months = [], since = "9999", spans = [], last = "", untilHired = 0;
      for (var k = 0; k < 12; k++) months.push(0);
      res[1].forEach(function (p) { var d = p.first_seen.slice(0, 7); if (d < since) since = d; });
      mine.forEach(function (p) {
        var d = p.posted || p.first_seen.slice(0, 10);
        months[+d.slice(5, 7) - 1]++;
        if (d > last) last = d;
        if (p.deadline && p.posted && p.deadline >= p.posted) spans.push(Math.round((dayOf(p.deadline) - dayOf(p.posted)) / DAY));
        if (!p.deadline) untilHired++;
      });
      var monthHtml = months.map(function (n, m) {
        return '<div class="' + (n ? "has" : "") + '"><b>' + (n || "") + "</b>" + (m + 1) + "월</div>";
      }).join("");
      var seasonRows = [["수집한 공고", mine.length + "건"], ["최근 등록일", last.replace(/-/g, ".")],
        ["접수 기간", spans.length ? "평균 " + Math.round(spans.reduce(function (a, b) { return a + b; }, 0) / spans.length) + "일 (" + spans.length + "건 기준)" : ""],
        ["채용 시 마감", untilHired ? untilHired + "건" : ""]]
        .filter(function (r) { return r[1]; })
        .map(function (r) { return "<tr><th>" + r[0] + "</th><td>" + esc(r[1]) + "</td></tr>"; }).join("");
      var seasonHtml = mine.length ? '<h2 class="next">공고가 올라온 달</h2><p class="caption">' + esc(since.replace("-", ".")) + ' 이후 수집한 공고</p><div class="months">' + monthHtml + "</div>" +
        '<table class="plain kv season-kv">' + seasonRows + "</table>" : "";
      if (res[3]) {
        var byHalf = {}, years = [];
        Object.keys(res[3].companies).forEach(function (k) {
          if ((idmap[k] || k) !== c.id) return;
          res[3].companies[k].items.forEach(function (x) {
            if (!x.year || !x.half) return;
            var key = x.year + x.half, b = byHalf[key] = byHalf[key] || { kinds: {}, qa: {} };
            b.kinds[x.kind || "채용"] = (b.kinds[x.kind || "채용"] || 0) + 1;
            if (/품질|QA|QC|Quality/i.test(x.job || "")) b.qa[x.job.trim()] = 1;
            if (years.indexOf(x.year) < 0) years.push(x.year);
          });
        });
        years.sort(function (a, b) { return b - a; });
        if (years.length) {
          var rowsY = "";
          for (var y = years[0]; y > years[0] - 6 && y >= years[years.length - 1]; y--) {
            rowsY += '<div><span class="yr">' + y + "</span>" + ["상반기", "하반기"].map(function (h) {
              var b = byHalf[y + h];
              if (!b) return '<div class="hf"><b>' + h + "</b></div>";
              return '<div class="hf has"><b>' + h + "</b><span>" + esc(["신입", "인턴", "채용"].filter(function (k) { return b.kinds[k]; }).join(" · ")) + "</span>" +
                Object.keys(b.qa).map(function (j) { return '<span class="qa">' + esc(j) + "</span>"; }).join("") + "</div>";
            }).join("") + "</div>";
          }
          seasonHtml += '<h2 class="next">신입·인턴 채용 시기</h2><p class="caption">잡코리아, 링커리어 합격 자기소개서 기준</p><div class="seasons">' + rowsY + "</div>";
        }
      }

      var rows = [["설립", i.founded], ["기업형태", i.form], ["사원수", i.employees], ["매출액", i.revenue], [i.pay ? i.pay.year + "년 평균연봉(사람인 추정)" : "", payText(i)], ["업종", i.industry],
        ["사업내용", i.business], ["대표자", i.ceo], ["주소", i.address], ["홈페이지에 표기된 인증", (i.certs || []).join(", ")],
        ["대한화장품협회", c.kcia || ""]]
        .filter(function (r) { return r[1]; })
        .map(function (r) { return "<tr><th>" + r[0] + "</th><td>" + esc(r[1]) + "</td></tr>"; }).join("");
      var infoHtml = rows ? "<h2>회사 정보</h2>" + (i.csn ? '<p class="caption">사람인 기업정보, ' + esc(i.checked.replace(/-/g, ".")) + " 확인</p>" : "") +
        '<table class="plain kv">' + rows + "</table>" : "";
      if (c.cgmp) {
        infoHtml += '<h2' + (rows ? ' class="next"' : "") + '>CGMP 적합업소</h2><p class="caption">식약처 화장품 GMP 적합업소 현황, ' + esc(c.cgmp_base.replace(/-/g, ".")) + " 기준</p>" +
          '<div class="tbl"><table class="plain cg"><thead><tr><th>제조소</th><th>적합 판정일</th><th>범위</th></tr></thead><tbody>' +
          c.cgmp.map(function (g) { return "<tr><td>" + esc(g.address) + "</td><td>" + esc(g.date.replace(/-/g, ".")) + "</td><td>" + esc(g.scope) + "</td></tr>"; }).join("") + "</tbody></table></div>";
      }

      if (res[3]) {
        var en = 0, ek = "";
        Object.keys(res[3].companies).forEach(function (k) {
          if ((idmap[k] || k) !== c.id) return;
          var m = res[3].companies[k].items.filter(function (x) { return x.qs && x.qs.length; }).length;
          if (m > en) { en = m; ek = k; }
        });
        if (en) infoHtml += '<p class="more"><a href="essay.html?c=' + encodeURIComponent(ek) + '">자기소개서 문항 ' + en + "건</a></p>";
      }

      var recallHtml = "";
      if (res[2]) {
        var names = {};
        [c.name].concat(c.aliases || []).forEach(function (n) { names[normName(n)] = 1; });
        var hit = res[2].items.filter(function (x) { return names[normName(x.company)] || (x.maker && names[normName(x.maker)]); });
        recallHtml = '<section class="section info"><div class="wrap"><h2>회수·판매중지 공표</h2><p class="caption">소비자24 리콜-화장품, ' + esc(res[2].checked.replace(/-/g, ".")) + " 확인</p>" +
          (hit.length ? recallRows(hit, false) : '<p class="empty">공표된 회수가 없습니다.</p>') +
          '<p class="more"><a href="https://nedrug.mfds.go.kr/pbp/CCBAO01/getList?searchTypeCode=C" target="_blank" rel="noopener">식약처 화장품 행정처분 조회</a></p></div></section>';
      }

      box.innerHTML =
        '<header class="tile parchment"><div class="wrap"><p class="eyebrow">' + esc(c.group) + (c.type ? ", " + esc(c.type) : "") + (c.foreign ? ", 외국계" : "") + "</p><h1>" + esc(c.name) + "</h1>" +
        '<p class="lead">' + esc(c.business) + "</p>" + (i.desc ? '<p class="desc">' + esc(i.desc) + "</p>" : "") + '<div class="cta">' + cta + "</div></div>" +
        (facts ? '<dl class="facts">' + facts + "</dl>" : "") + "</header>" +
        '<section class="section"><div class="wrap"><h2>접수 중인 공고</h2>' +
        (open.length ? postList(open, false) : '<p class="empty">접수 중인 공고가 없습니다.</p>') +
        (closed.length ? '<h2 class="next">지난 공고</h2>' + postList(closed, false) : "") +
        seasonHtml +
        "</div></section>" +
        (infoHtml ? '<section class="section info"><div class="wrap">' + infoHtml + "</div></section>" : "") + recallHtml +
        (c.research ? '<section class="section parchment" id="research"><div class="wrap"><h2>기업조사</h2><p class="caption" id="research-note"></p><div class="research" id="research-body"></div></div></section>' : "");

      if (!c.research) return;
      fetch("data/company/" + encodeURIComponent(id) + ".html?t=" + Date.now()).then(function (r) {
        if (!r.ok) throw new Error("none");
        return r.text();
      }).then(function (html) {
        document.getElementById("research-note").textContent = "2026년 12월 5일 조사";
        document.getElementById("research-body").innerHTML = researchCards(html);
      }).catch(function () {
        document.getElementById("research").remove();
        var g = box.querySelector('.btn.ghost[href="#research"]'); if (g) g.remove();
      });
    });
  }

  // 수집 현황
  function initStatus() {
    getJSON("status.json").then(function (s) {
      var rows = s.sources.map(function (x) {
        return "<tr><td>" + esc(x.name) + "</td><td>" + (x.at ? fmtStamp(x.at) : "") + "</td><td>" + (x.ok ? '<span class="ok">정상</span>' : '<span class="bad">실패</span>') + "</td><td>" + x.found + "건</td><td>" + esc(x.error || "") + "</td></tr>";
      }).join("");
      function tile(cls, label, n, unit) { return '<div class="' + cls + '"><dt>' + label + "</dt><dd>" + n + "<small>" + unit + "</small></dd></div>"; }
      document.getElementById("status").innerHTML =
        '<dl class="stats five"><div><dt>마지막 확인</dt><dd class="txt">' + fmtStamp(s.last_run) + "</dd></div>" +
        tile("", "접수 중", s.open, "건") + tile("", "마감", s.closed, "건") + tile("new", "이번에 새로 찾은 공고", s.new, "건") +
        tile(s.failures ? "hot" : "", "수집 실패", s.failures, "곳") + "</dl>" +
        '<h2 class="next">출처별 결과</h2><div class="tbl"><table class="plain"><thead><tr><th>확인한 곳</th><th>확인 시각</th><th>결과</th><th>공고</th><th>오류</th></tr></thead><tbody>' + rows + "</tbody></table></div>";
    });
  }

  // 즐겨찾기
  var STATES = ["지원 전", "지원함", "서류 합격", "면접", "최종 합격", "불합격"];
  function initSaved() {
    Promise.all([getPostings(), getCompanies()]).then(function (res) {
      var byId = {}, cos = {}, open = {};
      res[1].forEach(function (c) { cos[c.id] = c; known[c.id] = 1; });
      res[0].map(expire).map(ownerOf).forEach(function (p) {
        byId[p.id] = p;
        if (p.status === "open" && p.company_id) open[p.company_id] = (open[p.company_id] || 0) + 1;
      });
      var state = { view: "" }, box = document.getElementById("saved"), count = document.getElementById("count");
      function st(p) { return (favs[p.id] || {}).state || STATES[0]; }
      function note(p) {
        var f = favs[p.id] || {}, cur = st(p);
        return '<div class="post-note"><select class="chip state' + (cur !== STATES[0] ? " set" : "") + '" data-state="' + esc(p.id) + '" aria-label="지원 현황">' +
          STATES.map(function (x) { return "<option" + (x === cur ? " selected" : "") + ">" + x + "</option>"; }).join("") + "</select>" +
          '<label class="when' + (f.when ? " set" : "") + '"><span>일정</span><input type="date" data-when="' + esc(p.id) + '" value="' + esc(f.when || "") + '"></label>' +
          '<input class="memo" type="text" data-memo="' + esc(p.id) + '" value="' + esc(f.memo || "") + '" placeholder="메모" aria-label="메모" maxlength="200"></div>';
      }
      function compare(list) {
        function row(label, f) { return "<tr><th>" + label + "</th>" + list.map(function (c) { return "<td>" + (f(c) || "") + "</td>"; }).join("") + "</tr>"; }
        return '<div class="tbl"><table class="plain cmp"><thead><tr><th></th>' + list.map(function (c) {
          return '<th><a href="company.html?id=' + encodeURIComponent(c.id) + '">' + esc(c.name) + "</a></th>";
        }).join("") + "</tr></thead><tbody>" +
          row("규모", function (c) { return esc(c.group); }) +
          row("유형", function (c) { return esc(c.kind || ""); }) +
          row("사업", function (c) { return esc(c.business || ""); }) +
          row("위치", function (c) { return esc(c.where || c.site || ""); }) +
          row("설립", function (c) { return esc(c.info.founded || ""); }) +
          row("사원수", function (c) { return esc(c.info.employees || ""); }) +
          row("매출액", function (c) { return esc(c.info.revenue || ""); }) +
          row("평균연봉(사람인 추정)", function (c) { return esc(payText(c.info)); }) +
          row("분야", function (c) { return esc(c.kind || ""); }) +
          row("접수 중 공고", function (c) { return open[c.id] ? open[c.id] + "건" : ""; }) +
          row("홈페이지", function (c) { return c.homepage ? '<a href="' + esc(c.homepage) + '" target="_blank" rel="noopener">' + esc(domainOf(c.homepage)) + "</a>" : ""; }) +
          "</tbody></table></div>";
      }
      function stats(posts, companies) {
        var t0 = todayKST(), live = posts.filter(function (p) { return p.status === "open"; });
        var dates = posts.map(function (p) { return (favs[p.id] || {}).when; }).filter(function (d) { return d && dayOf(d) >= t0; }).sort();
        var left = dates.length ? Math.round((dayOf(dates[0]) - t0) / DAY) : -1;
        count.textContent = (posts.length + companies.length) + "개";
        document.getElementById("stats").innerHTML = [
          ["", "공고", posts.length, "건"],
          ["hot", "3일 안 마감", live.filter(function (p) { return st(p) === STATES[0] && p.deadline && dayOf(p.deadline) - t0 <= 3 * DAY; }).length, "건"],
          ["new", "지원한 공고", posts.filter(function (p) { return st(p) !== STATES[0]; }).length, "건"],
          ["", "다음 일정", left < 0 ? "-" : left === 0 ? "오늘" : "D-" + left, left < 0 ? "" : fmtDay(dates[0])]
        ].map(function (r) { return '<div class="' + r[0] + '"><dt>' + r[1] + "</dt><dd>" + r[2] + "<small>" + r[3] + "</small></dd></div>"; }).join("");
      }
      function gather() {
        var posts = Object.keys(favs).map(function (id) {
          var p = byId[id] || favs[id].snap;
          if (p && !byId[id]) { p = expire(p); if (p.status === "open") p.status = "closed"; }   // 목록에서 사라진 공고는 마감으로 본다
          return p;
        }).filter(Boolean).sort(byDeadline);
        var companies = Object.keys(favCos).map(function (id) { return cos[idmap[id] || id]; }).filter(Boolean)
          .sort(function (a, b) { return (open[b.id] || 0) - (open[a.id] || 0) || a.name.localeCompare(b.name, "ko"); });
        return [posts, companies];
      }
      function render() {
        var g = gather(), posts = g[0], companies = g[1];
        stats(posts, companies);
        var list = posts.filter(function (p) {
          if (state.view === "todo") return p.status === "open" && st(p) === STATES[0];
          if (state.view === "done") return st(p) !== STATES[0];
          if (state.view === "closed") return p.status !== "open";
          return true;
        });
        var none = '<p class="empty">즐겨찾기한 회사가 없습니다.</p>';
        if (state.view === "cmp") { box.innerHTML = "<h2>회사 비교</h2>" + (companies.length ? compare(companies) : none); return; }
        box.innerHTML = (state.view === "co" ? "" : "<h2>공고</h2>" + (list.length ? postList(list, true, note) : '<p class="empty">즐겨찾기한 공고가 없습니다.</p>')) +
          (state.view && state.view !== "co" ? "" : '<h2' + (state.view === "co" ? "" : ' class="next"') + ">회사</h2>" +
            (companies.length ? '<div class="cards">' + companies.map(function (c) { return companyCard(c, open); }).join("") + "</div>" : none));
      }
      var views = document.querySelectorAll("[data-view]");
      views.forEach(function (b) {
        b.addEventListener("click", function () {
          state.view = b.dataset.view;
          views.forEach(function (x) { x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", x === b); });
          render();
        });
      });
      function put(id, key, value) {
        var bag = store(FAV);
        if (!bag[id]) return;
        bag[id][key] = value;
        keep(FAV, bag); favs = bag;
      }
      box.addEventListener("change", function (e) {
        var d = e.target.dataset;
        if (d.state) { put(d.state, "state", e.target.value === STATES[0] ? "" : e.target.value); render(); }
        if (d.when) { put(d.when, "when", e.target.value); render(); }
      });
      box.addEventListener("input", function (e) {
        if (!e.target.dataset.memo) return;
        put(e.target.dataset.memo, "memo", e.target.value);   // 글자를 치는 동안에는 다시 그리지 않는다
      });
      document.addEventListener("favchange", render);
      render();
    });
  }

  // 공고 본문에 나오는 조건
  function initKeywords() {
    getPostings().then(function (all) {
      var posts = all.map(expire).filter(function (p) { return p.tags; });
      var state = { job: "", sec: "", entry: false, closed: false, tag: "" }, KSEL = [["f-job", "job"]];
      var mem = memory("keywords", state, ["tag"]);
      function tagsOf(p) { return state.sec ? p["tags_" + state.sec] : p.tags; }
      var box = document.getElementById("keywords"), count = document.getElementById("count"), listBox = document.getElementById("list");
      function render() {
        var items = posts.filter(function (p) {
          if (!state.closed && p.status !== "open") return false;
          if (state.job && (p.job || "기타").split("/").indexOf(state.job) < 0) return false;
          if (state.entry && !p.entry) return false;
          return !!tagsOf(p);
        });
        var n = {};
        mem.save();
        items.forEach(function (p) { tagsOf(p).forEach(function (t) { n[t] = (n[t] || 0) + 1; }); });
        var rows = Object.keys(n).sort(function (a, b) { return n[b] - n[a] || a.localeCompare(b, "ko"); });
        if (state.tag && !n[state.tag]) state.tag = "";
        count.textContent = items.length + "건";
        box.innerHTML = rows.length ? '<ul class="bars">' + rows.map(function (t) {
          var pct = Math.round(n[t] / items.length * 100);
          return '<li><button type="button" class="bar' + (t === state.tag ? " on" : "") + '" data-tag="' + esc(t) + '" aria-pressed="' + (t === state.tag) + '"><span class="bar-name">' + esc(t) +
            '</span><span class="bar-track"><span class="bar-fill" style="width:' + Math.max(pct, 1) + '%"></span></span><span class="bar-n"><b>' + pct + "%</b>" + n[t] + "건</span></button></li>";
        }).join("") + "</ul>" : '<p class="empty">' + (items.length ? "해당하는 조건이 없습니다." : "조건에 맞는 공고가 없습니다.") + "</p>";
        var paid = items.filter(payOf).sort(byDeadline);
        var picked = state.tag ? items.filter(function (p) { return tagsOf(p).indexOf(state.tag) >= 0; }).sort(byDeadline) : [];
        listBox.innerHTML = (state.tag ? '<h2 class="next" id="picked">' + esc(state.tag) + " " + picked.length + "건</h2>" + postList(picked, true) : "") +
          (paid.length ? '<h2 class="next">급여가 적힌 공고 ' + paid.length + "건</h2>" + postList(paid, true) : "");
      }
      function redraw() { paint(state, KSEL); render(); }
      document.querySelectorAll("[data-job]").forEach(function (b) {
        b.addEventListener("click", function () { state.job = b.dataset.job; redraw(); });
      });
      document.querySelectorAll("[data-sec]").forEach(function (b) {
        b.addEventListener("click", function () { state.sec = b.dataset.sec; redraw(); });
      });
      document.querySelectorAll("[data-toggle]").forEach(function (b) {
        b.addEventListener("click", function () { state[b.dataset.toggle] = !state[b.dataset.toggle]; redraw(); });
      });
      document.querySelector("[data-reset]").addEventListener("click", function () { mem.reset(); redraw(); });
      document.getElementById("f-job").addEventListener("change", function (e) { state.job = e.target.value; redraw(); });
      paint(state, KSEL);
      box.addEventListener("click", function (e) {
        var b = e.target.closest("[data-tag]");
        if (!b) return;
        state.tag = state.tag === b.dataset.tag ? "" : b.dataset.tag;
        render();
        var h = document.getElementById("picked");
        if (h) h.scrollIntoView({ block: "start" });
      });
      render();
    });
  }

  // 시험 일정
  function initExams() {
    getJSON("exams.json").then(function (data) {
      var t0 = todayKST(), state = { past: false };
      function left(iso) { return Math.round((dayOf(iso) - t0) / DAY); }
      function dd(iso) { var n = left(iso); return n < 0 ? "" : n === 0 ? "오늘" : "D-" + n; }
      function day(iso) { return iso.slice(2, 10).replace(/-/g, ".") + "(" + WEEK[new Date(dayOf(iso)).getUTCDay()] + ")"; }
      function short(iso) { return day(iso).slice(3); }
      function lastDay(x, r) {
        var m = "";
        x.columns.forEach(function (c) {
          [r[c.key], r[c.key + "_end"], r[c.key + "_start"], r[c.key + "2"]].forEach(function (v) { if (v && v > m) m = v; });
        });
        return m;
      }
      function render() {
        var tiles = [];
        var html = data.exams.map(function (x) {
          var near = null;
          function note(at, what) { if (!near || at < near.at) near = { at: at, what: what }; }
          var rows = x.rounds.map(function (r) {
            var over = dayOf(lastDay(x, r)) < t0, taking = false;
            var tds = x.columns.map(function (c) {
              var a = r[c.key + "_start"], z = r[c.key + "_end"], v = r[c.key], txt = "", badge = "", hot = false;
              if (a) {
                txt = day(a) + (z && z !== a ? " ~ " + short(z) : "");
                if (c.event && left(a) <= 0 && left(z || a) >= 0) {
                  if (c.apply) { taking = true; badge = "마감 " + dd(z || a); hot = left(z || a) <= 3; note(z || a, r.round + " " + c.event + " 마감"); }
                  else { badge = "진행 중"; hot = true; }
                } else if (c.event && left(a) > 0) { badge = dd(a); note(a, r.round + " " + c.event + (c.apply ? " 시작" : "")); }
              } else if (v) {
                txt = day(v) + (r[c.key + "2"] ? " · " + short(r[c.key + "2"]) : "");
                if (c.event && left(v) >= 0) { badge = dd(v); hot = left(v) <= 3; note(v, r.round + " " + c.event); }
              }
              return "<td>" + esc(txt) + (badge && !over ? '<span class="dday' + (hot ? " hot" : "") + '">' + badge + "</span>" : "") + "</td>";
            }).join("");
            if (over && !state.past) return "";
            return "<tr" + (over ? ' class="past"' : "") + "><td>" + esc(r.round) + (taking ? '<span class="badge">접수 중</span>' : "") + "</td>" + tds + "</tr>";
          }).join("");
          if (near) tiles.push('<div><dt>' + esc(x.short + " " + near.what) + "</dt><dd>" + dd(near.at) + "<small>" + short(near.at) + "</small></dd></div>");
          return '<section class="exam"><div class="exam-head"><h2>' + esc(x.name) + "</h2>" + '<a class="home" href="' + esc(x.url) + '" target="_blank" rel="noopener">' + esc(x.site) + "</a></div>" +
            (x.note ? '<p class="caption">' + esc(x.note) + "</p>" : "") +
            (x.info ? '<dl class="xinfo">' + x.info.map(function (r) { return "<div><dt>" + esc(r[0]) + "</dt><dd>" + esc(r[1]) + "</dd></div>"; }).join("") + "</dl>" : "") +
            (rows ? '<div class="tbl"><table class="plain ex"><thead><tr><th>회차</th>' + x.columns.map(function (c) { return "<th>" + esc(c.label) + "</th>"; }).join("") + "</tr></thead><tbody>" + rows + "</tbody></table></div>"
              : '<p class="empty">남은 일정이 없습니다.</p>') + "</section>";
        }).join("");
        var st = document.getElementById("stats");
        st.className = "stats n" + tiles.length;
        st.innerHTML = tiles.join("");
        document.getElementById("exams").innerHTML = html;
        document.getElementById("count").textContent = data.checked.replace(/-/g, ".") + " 확인";
      }
      document.querySelectorAll("[data-toggle]").forEach(function (b) {
        b.addEventListener("click", function () {
          state.past = !state.past;
          b.classList.toggle("on", state.past);
          b.setAttribute("aria-pressed", state.past);
          render();
        });
      });
      render();
    });
  }

  // 회수·판매중지 공표 한 건
  var RECALL_URL = "https://www.consumer.go.kr/user/ftc/consumer/recallInfo/627/selectRecallInfoInternalDetail.do?searchCondition1=0206&recallSn=";
  function recallRows(items, withCompany) {
    return '<div class="tbl"><table class="plain rc"><thead><tr>' + (withCompany ? "<th>업체</th>" : "") + "<th>공표일</th><th>제품</th><th>사유</th><th>구분</th></tr></thead><tbody>" +
      items.map(function (x) {
        return "<tr data-find>" + (withCompany ? "<td>" + esc(cleanName(x.company)) + (x.maker && normName(x.maker) !== normName(x.company) ? '<small>제조 ' + esc(cleanName(x.maker)) + "</small>" : "") + "</td>" : "") +
          "<td>" + esc(x.start.replace(/-/g, ".")) + '</td><td><a href="' + RECALL_URL + encodeURIComponent(x.sn) + '" target="_blank" rel="noopener">' + esc(x.product) + "</a></td><td>" + esc(x.reason) + "</td><td>" + esc(x.kind) + "</td></tr>";
      }).join("") + "</tbody></table></div>";
  }

  // 용어·면접: 검색어가 들어간 항목만 남긴다
  function initGuide() {
    var q = document.getElementById("f-q"), tabs = document.querySelectorAll("[data-part]"), part = "", PARTS = { term: ["term", "field"] };
    function apply() {
      var v = q.value.trim().toLowerCase();
      document.querySelectorAll("[data-find]").forEach(function (el) { el.hidden = !!v && el.textContent.toLowerCase().indexOf(v) < 0; });
      document.querySelectorAll("[data-group]").forEach(function (g) {
        g.hidden = !g.querySelector("[data-find]:not([hidden])") || (!!part && (PARTS[part] || [part]).indexOf(g.dataset.group) < 0);
      });
    }
    q.addEventListener("input", function () {
      if (part === "drill" && q.value.trim()) tabs[0].click();
      else apply();
    });
    tabs.forEach(function (b) {
      b.addEventListener("click", function () {
        part = b.dataset.part;
        tabs.forEach(function (x) { x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", x === b); });
        apply();
        drill.show(part === "drill");
      });
    });
    var drill = initDrill();
    if (location.hash === "#drill") document.querySelector('[data-part="drill"]').click();
    Promise.resolve(null).then(function (d) {
      if (!d || !d.items.length) return;
      document.getElementById("recall-note").textContent = "소비자24 리콜-화장품, " + d.checked.replace(/-/g, ".") + " 확인";
      var kinds = [["미생물", /미생물|변패|세균|진균/], ["사용할 수 없는 원료", /사용할 수 없는|금지|색소|기준\s*초과|검출/], ["표시·기재", /표시|기재|라벨|사용기한|위변조|변조/],
        ["기능성 주원료 함량", /함량|기능성/], ["그 밖", /./]], n = {}, used = {};
      d.items.forEach(function (x) { for (var k = 0; k < kinds.length; k++) if (kinds[k][1].test(x.reason)) { n[kinds[k][0]] = (n[kinds[k][0]] || 0) + 1; break; } });
      document.getElementById("recall-stat").innerHTML = '<ul class="bars static">' + kinds.filter(function (k) { return n[k[0]]; }).map(function (k) {
        var pct = Math.round(n[k[0]] / d.items.length * 100);
        return '<li><div class="bar"><span class="bar-name">' + k[0] + '</span><span class="bar-track"><span class="bar-fill" style="width:' + pct + '%"></span></span><span class="bar-n"><b>' + pct + "%</b>" + n[k[0]] + "건</span></div></li>";
      }).join("") + "</ul>";
      document.getElementById("recalls").innerHTML = recallRows(d.items, true);
      if (d.overseas && d.overseas.length) {
        document.getElementById("overseas-note").textContent = "한국소비자원 소비자위해감시시스템 위해정보 처리속보, " + d.overseas.length + "건";
        document.getElementById("overseas").innerHTML = '<div class="tbl"><table class="plain rc"><thead><tr><th>게시일</th><th>내용</th></tr></thead><tbody>' + d.overseas.map(function (x) {
          return "<tr data-find><td>" + esc(x.date.replace(/-/g, ".")) + '</td><td><a href="https://www.ciss.go.kr/www/selectBbsNttPrductView.do?key=738&bKnd=brknews&nttNo=' + encodeURIComponent(x.no) + '" target="_blank" rel="noopener">' + esc(x.title) + "</a></td></tr>";
        }).join("") + "</tbody></table></div>";
      }
      apply();
    });
  }

  // 면접 질문과 용어 연습. 화면에 있는 질문과 용어를 그대로 카드로 쓰고, 표시와 답변은 이 브라우저에만 저장한다
  function initDrill() {
    var KEY = "sej.drill", marks = store(KEY), opt0 = store("sej.drillopt");
    var ds = { deck: opt0.deck === "term" ? "term" : "ask", scope: "", weak: !!opt0.weak, flip: !!opt0.flip };
    var sec = document.getElementById("drill"), card = document.getElementById("d-card"), prog = document.getElementById("d-prog"), scope = document.getElementById("d-scope");
    var decks = { ask: [], term: [] }, queue = [], pos = 0, timer = 0, open = false;
    document.querySelectorAll('[data-group="ask"]').forEach(function (g) {
      var h = g.querySelector("h2").textContent.trim();
      if (/물어볼 질문/.test(h)) return;
      g.querySelectorAll("details[data-find]").forEach(function (d) {
        var s = d.querySelector("summary"), body = d.cloneNode(true);
        body.removeChild(body.querySelector("summary"));
        decks.ask.push({ key: "q:" + s.textContent.trim(), grp: h, front: esc(s.textContent.trim()), back: body.innerHTML, el: d });
      });
    });
    document.querySelectorAll('[data-group="term"], [data-group="field"]').forEach(function (g) {
      var h = g.querySelector("h2").textContent.trim();
      g.querySelectorAll(".terms > div[data-find]").forEach(function (d) {
        var t = d.querySelector("dt").textContent.trim();
        decks.term.push({ key: "t:" + t, grp: h, front: esc(t), back: esc(d.querySelector("dd").textContent.trim()), el: d });
      });
    });
    function stateOf(it) { return (marks[it.key] || {}).s || 0; }
    // 목록에도 준비됨, 미흡 표시와 적어 둔 답변을 보여 준다
    function decorate() {
      decks.ask.concat(decks.term).forEach(function (it) {
        var m = marks[it.key] || {}, old = it.el.querySelector(".mine");
        if (m.s) it.el.dataset.mark = m.s === 2 ? "ok" : "weak"; else delete it.el.dataset.mark;
        if (old) old.remove();
        if (m.a && it.el.tagName === "DETAILS") {
          var p = document.createElement("p");
          p.className = "mine"; p.textContent = m.a;
          it.el.appendChild(p);
        }
      });
    }
    function pool() {
      return decks[ds.deck].filter(function (it) { return !ds.scope || it.grp === ds.scope; });
    }
    function shuffle(a) {
      for (var i = a.length - 1; i > 0; i--) { var j = Math.floor(Math.random() * (i + 1)), t = a[i]; a[i] = a[j]; a[j] = t; }
      return a;
    }
    // 아직 안 본 것, 미흡, 준비됨 순서로 섞어서 낸다
    function build() {
      var all = pool(), tier = [[], [], []];
      all.forEach(function (it) { if (!ds.weak || stateOf(it) === 1) tier[stateOf(it)].push(it); });
      queue = shuffle(tier[0]).concat(shuffle(tier[1]), shuffle(tier[2]));
      pos = 0;
    }
    function fillScope() {
      var seen = {}, html = '<option value="">범위 전체</option>';
      decks[ds.deck].forEach(function (it) { if (!seen[it.grp]) { seen[it.grp] = 1; html += "<option>" + esc(it.grp) + "</option>"; } });
      scope.innerHTML = html;
      if (!seen[ds.scope]) ds.scope = "";
      scope.value = ds.scope;
      scope.classList.toggle("set", !!ds.scope);
    }
    function paintTop() {
      sec.querySelectorAll("[data-drill]").forEach(function (b) { var on = b.dataset.drill === ds.deck; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
      sec.querySelectorAll("[data-dopt]").forEach(function (b) { var on = !!ds[b.dataset.dopt]; b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); });
      sec.querySelector('[data-dopt="flip"]').hidden = ds.deck !== "term";
      keep("sej.drillopt", { deck: ds.deck, weak: ds.weak, flip: ds.flip });
    }
    function progress() {
      var all = pool(), ok = 0, weak = 0;
      all.forEach(function (it) { var s = stateOf(it); if (s === 2) ok++; else if (s === 1) weak++; });
      var n = all.length || 1;
      prog.innerHTML = '<span class="drill-track"><span class="ok" style="width:' + (ok / n * 100) + '%"></span><span class="weak" style="width:' + (weak / n * 100) + '%"></span></span>' +
        '<span class="drill-n"><b class="ok">준비됨 ' + ok + '</b><b class="weak">미흡 ' + weak + "</b><b>남음 " + (all.length - ok - weak) + "</b></span>" +
        (ok + weak ? '<button type="button" class="chip reset" data-act="clear">기록 지우기</button>' : "");
    }
    function draw() {
      clearInterval(timer);
      progress();
      if (!queue.length) { card.innerHTML = '<p class="empty">' + (ds.weak ? "미흡으로 표시한 항목이 없습니다." : "항목이 없습니다.") + "</p>"; return; }
      var it = queue[pos], m = marks[it.key] || {}, ask = ds.deck === "ask", flip = !ask && ds.flip, s = stateOf(it);
      card.innerHTML = '<p class="drill-meta"><span>' + esc(it.grp) + "</span>" + (s ? '<span class="d-mark ' + (s === 2 ? "ok" : "weak") + '">' + (s === 2 ? "준비됨" : "미흡") + "</span>" : "") +
        '<span class="d-pos">' + (pos + 1) + " / " + queue.length + "</span></p>" +
        '<div class="drill-q' + (flip ? " small" : "") + '">' + (flip ? it.back : it.front) + "</div>" +
        (ask ? '<textarea id="d-ans" rows="5" maxlength="2000" placeholder="내 답변" aria-label="내 답변">' + esc(m.a || "") + '</textarea><p class="drill-time" id="d-time">0:00</p>' : "") +
        '<div class="drill-back' + (flip ? " big" : "") + '" id="d-back" hidden>' + (flip ? it.front : it.back) + "</div>" +
        '<div class="drill-btns"><button type="button" class="btn ghost" data-act="show">' + (ask ? "답변 포인트" : flip ? "용어 보기" : "뜻 보기") + "</button>" +
        '<button type="button" class="btn weak" data-act="weak">미흡</button><button type="button" class="btn" data-act="ok">준비됨</button>' +
        '<button type="button" class="btn ghost" data-act="skip">건너뛰기</button></div>';
      if (ask) {
        var t0 = Date.now(), tm = document.getElementById("d-time");
        timer = setInterval(function () {
          var sec2 = Math.floor((Date.now() - t0) / 1000);
          tm.textContent = Math.floor(sec2 / 60) + ":" + ("0" + sec2 % 60).slice(-2);
        }, 1000);
      }
    }
    function next() {
      pos++;
      if (pos >= queue.length) build();
      draw();
    }
    function restart() { paintTop(); fillScope(); build(); draw(); }
    function mark(s) {
      var it = queue[pos], m = marks = store(KEY);
      m[it.key] = m[it.key] || {};
      m[it.key].s = s; m[it.key].t = new Date().toISOString().slice(0, 10);
      keep(KEY, m);
      decorate();
      if (ds.weak && s === 2) { queue.splice(pos, 1); pos--; }
      next();
    }
    sec.addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.drill) { ds.deck = b.dataset.drill; ds.scope = ""; restart(); }
      else if (b.dataset.dopt) { ds[b.dataset.dopt] = !ds[b.dataset.dopt]; restart(); }
      else if (b.dataset.act === "show") { var back = document.getElementById("d-back"); back.hidden = !back.hidden; }
      else if (b.dataset.act === "weak") mark(1);
      else if (b.dataset.act === "ok") mark(2);
      else if (b.dataset.act === "skip") next();
      else if (b.dataset.act === "clear") {
        var m = store(KEY);
        pool().forEach(function (it) { delete m[it.key]; });
        keep(KEY, m); marks = m;
        decorate(); build(); draw();
      }
    });
    scope.addEventListener("change", function () { ds.scope = scope.value; restart(); });
    card.addEventListener("input", function (e) {
      if (e.target.id !== "d-ans") return;
      var it = queue[pos], m = store(KEY);
      m[it.key] = m[it.key] || {};
      m[it.key].a = e.target.value;
      if (!m[it.key].a && !m[it.key].s) delete m[it.key];
      keep(KEY, m); marks = m;
    });
    document.addEventListener("keydown", function (e) {
      if (!open || /^(TEXTAREA|INPUT|SELECT)$/.test(e.target.tagName) || e.ctrlKey || e.metaKey || e.altKey || !queue.length) return;
      var act = { " ": "show", "1": "weak", "2": "ok", "ArrowRight": "skip" }[e.key];
      if (!act) return;
      e.preventDefault();
      card.querySelector('[data-act="' + act + '"]').click();
    });
    decorate();
    return {
      show: function (on) {
        open = on;
        sec.hidden = !on;
        if (on) { restart(); sec.scrollIntoView({ block: "start" }); } else { clearInterval(timer); decorate(); }
      }
    };
  }

  // 식약처 소식
  function initNews() {
    getJSON("news.json").then(function (d) {
      var state = { kind: "", q: "" }, box = document.getElementById("news"), count = document.getElementById("count"), t0 = todayKST();
      document.getElementById("checked-on").textContent = d.checked.replace(/-/g, ".") + " 확인";
      function render() {
        var q = state.q.trim().toLowerCase();
        var items = d.items.filter(function (x) { return (!state.kind || x.kind === state.kind) && (!q || (x.title + " " + x.dept).toLowerCase().indexOf(q) >= 0); });
        count.textContent = items.length + "건";
        box.innerHTML = items.length ? '<ul class="posts">' + items.map(function (x) {
          return '<li class="post"><div class="post-main"><a class="post-title" href="' + esc(x.url) + '" target="_blank" rel="noopener">' + esc(x.title) + "</a>" +
            '<p class="post-meta"><span class="tag' + (x.kind === "고시 제·개정" ? " qa" : x.kind === "입법·행정예고" ? " qc" : "") + '">' + esc(x.kind) + "</span>" + (x.dept ? "<span>" + esc(x.dept) + "</span>" : "") + "</p></div>" +
            '<div class="post-side">' + (t0 - dayOf(x.date) <= 7 * DAY ? '<span class="post-dd soon">새 글</span>' : "") + '<span class="post-dl">' + esc(x.date.replace(/-/g, ".")) + "</span></div></li>";
        }).join("") + "</ul>" : '<p class="empty">해당하는 글이 없습니다.</p>';
      }
      var kinds = document.querySelectorAll("[data-kind]");
      kinds.forEach(function (b) {
        b.addEventListener("click", function () {
          state.kind = b.dataset.kind;
          kinds.forEach(function (x) { x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", x === b); });
          render();
        });
      });
      document.getElementById("f-q").addEventListener("input", function (e) { state.q = e.target.value; render(); });
      render();
    });
  }

  // 자기소개서: 문항 유형과 유형별 작성 팁
  var ESSAY_TYPES = [
    { key: "motive", label: "지원 동기", re: /지원\s*(동기|이유|계기)|지원한\s*(동기|이유)|지원하게 된|왜\s.*(지원|선택)|선택하는 기준|입사.{0,6}(동기|이유)/,
      tips: ["첫 문장에 회사를 고른 이유와 QA를 고른 이유를 함께", "회사 근거는 채용 공고, 사업보고서, CGMP·ISO 22716 인증, 수출 국가, 최근 식약처 소식에서", "브랜드사는 책임판매업자의 품질 책임, ODM은 고객사 실사와 다품종 생산을 근거로", "제품을 좋아한다는 말보다 그 회사 품질 업무에서 맡고 싶은 일"] },
    { key: "job", label: "직무 역량", re: /직무|역량|전문성|강점|경쟁력|준비|차별/,
      tips: ["공고의 담당업무, 자격요건에 나온 단어를 그대로 가져와 경험과 짝짓기", "실험 수업, 졸업 연구, 인턴에서 기록·검증·기준 준수가 드러난 장면 하나를 깊게", "자격증과 교육은 나열보다 배운 내용 한 가지를 업무와 연결", "숫자로: 시료 수, 반복 횟수, 오차, 기간"] },
    { key: "vision", label: "입사 후 포부", re: /포부|입사\s*후|비전|커리어|\d+\s*년\s*(후|뒤)|이루고\s*싶|목표.{0,12}(직무|회사|입사)|계획/,
      tips: ["1 ~ 2년, 3 ~ 5년으로 나눠 맡을 업무 이름으로", "회사가 실제로 하는 일(신공장, 해외 인증, 수출국 확대)과 연결", "전문가가 되겠다는 말 대신 문서, 일탈, 실사 대응처럼 구체적인 업무"] },
    { key: "team", label: "협업·갈등", re: /갈등|협업|협력|팀|공동|소통|설득|의견|조직|구성원|타인|함께/,
      tips: ["상황, 내 역할, 행동, 결과 순서", "일정과 기준이 부딪힌 장면이면 QA 업무와 바로 이어짐", "상대를 탓하지 않고 데이터와 규정으로 합의한 과정", "결과는 숫자 또는 이후 달라진 방식"] },
    { key: "goal", label: "도전·목표 달성", re: /도전|목표|성취|끝까지|완수|열정|몰입|최선|주도/,
      tips: ["목표가 어려웠던 이유 한 줄, 행동을 가장 길게", "계획을 세우고 점검한 방법(체크리스트, 기록)", "결과와 배운 점을 직무와 연결"] },
    { key: "solve", label: "문제 해결·실패", re: /문제|실패|어려움|위기|극복|역경|실수|한계|좌절/,
      tips: ["원인 분석, 조치, 재발 방지 순서. CAPA 흐름과 같음", "실패는 내 판단에서 나온 것, 업무에 치명적이지 않은 것", "같은 실수를 막으려고 만든 장치(기록 양식, 이중 확인)"] },
    { key: "growth", label: "성장 과정·가치관", re: /성장\s*과정|가치관|인생|영향|신념|좌우명|살아오|중요하게\s*생각/,
      tips: ["연대기 대신 지금의 일하는 방식이 만들어진 사건 하나", "원칙 준수, 기록 습관, 책임감처럼 품질 직무와 닿는 가치"] },
    { key: "self", label: "성격 장단점", re: /장점|단점|장단점|성격|보완|약점/,
      tips: ["장점은 사례와 함께, 단점은 고치는 방법과 지금의 상태", "꼼꼼함이 속도 문제로 이어질 때 우선순위를 정하는 방법"] },
    { key: "idea", label: "창의·개선", re: /창의|새로운|혁신|개선|변화|아이디어|차별화|효율/,
      tips: ["기존 방식의 불편, 바꾼 방법, 효과 순서", "작은 개선도 소재: 양식 정리, 실험 순서 변경, 엑셀 자동화"] },
    { key: "industry", label: "회사·산업 이해", re: /당사|브랜드|제품|산업|트렌드|시장|화장품|뷰티|소명|인재상|핵심\s*가치|이슈|고객/,
      tips: ["품질 관점의 이슈: 수출국 규제(MoCRA, CPNP, NMPA), 회수 사례, 기능성·자외선 차단 규정", "소식 탭의 최근 고시, 보도자료를 근거로", "제품 분석은 전성분, 표시사항, 사용기한 표기처럼 품질의 눈으로"] },
    { key: "rule", label: "원칙·윤리", re: /원칙|윤리|정직|규정|규칙|양심|신뢰|책임감/,
      tips: ["손해를 보더라도 기준을 지킨 사례", "출하 일정 압박 속 부적합 판정과 같은 구조로"] },
    { key: "free", label: "자기소개·자유", re: /자기\s*소개|자유|본인을.{0,12}(소개|표현)|키워드|한\s*문장/,
      tips: ["키워드 하나, 근거 경험 둘", "다른 문항과 겹치지 않는 소재"] }
  ];
  function essayTypes(q) {
    var out = ESSAY_TYPES.filter(function (t) { return t.re.test(q); });
    return out.length > 3 ? out.slice(0, 3) : out;
  }

  // 자기소개서: 회사를 골라 연도별 문항을 본다
  function initEssay() {
    Promise.all([opt("essays.json", null), getCompanies()]).then(function (res) {
      var d = res[0], list = [], state = { co: "", qa: false, type: "", q: "", more: 30 };
      var box = document.getElementById("essays"), count = document.getElementById("count"), sel = document.getElementById("f-co");
      document.getElementById("tips").innerHTML = '<div class="asks cv">' + ESSAY_TYPES.map(function (t) {
        return "<details><summary>" + esc(t.label) + "</summary><ul>" + t.tips.map(function (x) { return "<li>" + esc(x) + "</li>"; }).join("") + "</ul></details>";
      }).join("") + "</div>";
      if (!d) { box.innerHTML = '<p class="empty">아직 받은 문항이 없습니다.</p>'; return; }
      document.getElementById("checked-on").textContent = (d.checked || "").replace(/-/g, ".") + " 확인";
      Object.keys(d.companies).forEach(function (cid) {
        var c = d.companies[cid];
        c.items.forEach(function (x) {
          if (!x.qs || !x.qs.length) return;
          list.push({ cid: cid, home: idmap[cid] || cid, name: c.name, x: x, qa: /품질|QA|QC|Quality/i.test(x.job),
            types: x.qs.map(function (q) { return essayTypes(q[0]); }), text: (c.name + " " + x.job + " " + x.qs.map(function (q) { return q[0]; }).join(" ")).toLowerCase() });
        });
      });
      list.sort(function (a, b) { return b.x.year - a.x.year || (b.x.half > a.x.half ? 1 : b.x.half < a.x.half ? -1 : 0) || a.name.localeCompare(b.name, "ko"); });
      var per = {};
      list.forEach(function (e) { per[e.cid] = (per[e.cid] || 0) + 1; });
      sel.innerHTML = '<option value="">회사 전체</option>' + Object.keys(per).sort(function (a, b) { return d.companies[a].name.localeCompare(d.companies[b].name, "ko"); })
        .map(function (cid) { return '<option value="' + esc(cid) + '">' + esc(d.companies[cid].name) + " " + per[cid] + "</option>"; }).join("");
      var want = new URLSearchParams(location.search).get("c");
      if (want) Object.keys(per).forEach(function (cid) { if (cid === want || idmap[cid] === want) state.co = cid; });
      sel.value = state.co;

      function render() {
        var q = state.q.trim().toLowerCase();
        var base = list.filter(function (e) { return (!state.co || e.cid === state.co) && (!state.qa || e.qa) && (!q || e.text.indexOf(q) >= 0); });
        var n = {}, total = 0;
        base.forEach(function (e) { e.types.forEach(function (ts) { total++; ts.forEach(function (t) { n[t.key] = (n[t.key] || 0) + 1; }); }); });
        var items = base.filter(function (e) { return !state.type || e.types.some(function (ts) { return ts.some(function (t) { return t.key === state.type; }); }); });
        count.textContent = base.length + "건 · 문항 " + total + "개";
        sel.classList.toggle("set", !!state.co);
        var bars = ESSAY_TYPES.filter(function (t) { return n[t.key]; }).sort(function (a, b) { return n[b.key] - n[a.key]; });
        document.getElementById("types").innerHTML = bars.length ? '<ul class="bars">' + bars.map(function (t) {
          var pct = Math.round(n[t.key] / total * 100);
          return '<li><button type="button" class="bar' + (t.key === state.type ? " on" : "") + '" data-type="' + t.key + '" aria-pressed="' + (t.key === state.type) + '"><span class="bar-name">' + esc(t.label) +
            '</span><span class="bar-track"><span class="bar-fill" style="width:' + Math.max(pct, 1) + '%"></span></span><span class="bar-n"><b>' + pct + "%</b>" + n[t.key] + "개</span></button></li>";
        }).join("") + "</ul>" : "";
        box.innerHTML = items.length ? items.slice(0, state.more).map(function (e) {
          var x = e.x;
          return '<section class="essay" data-find><div class="essay-head"><h3><a href="company.html?id=' + encodeURIComponent(e.home) + '">' + esc(e.name) + "</a></h3>" +
            '<p class="post-meta">' + (x.year ? "<span>" + x.year + "년 " + esc(x.half) + "</span>" : "") + (x.kind ? "<span>" + esc(x.kind) + "</span>" : "") +
            (x.job ? '<span class="tag' + (e.qa ? " qa" : "") + '">' + esc(x.job) + "</span>" : "") + '<a class="src" href="' + esc(x.url) + '" target="_blank" rel="noopener">' + esc(x.src) + "</a></p></div>" +
            '<ol class="qs">' + x.qs.map(function (qq, i) {
              var ts = e.types[i];
              return "<li" + (state.type && !ts.some(function (t) { return t.key === state.type; }) ? ' class="dim"' : "") + "><p>" + esc(qq[0]) + "</p>" +
                '<p class="post-meta">' + (qq[1] ? '<span class="tag">' + qq[1].toLocaleString() + "자</span>" : "") + ts.map(function (t) { return '<span class="tag qc">' + esc(t.label) + "</span>"; }).join("") + "</p>" +
                (ts.length ? '<details class="tip"><summary>작성 팁</summary><ul>' + ts.map(function (t) { return t.tips.map(function (s) { return "<li>" + esc(s) + "</li>"; }).join(""); }).join("") + "</ul></details>" : "") + "</li>";
            }).join("") + "</ol></section>";
          }).join("") + (items.length > state.more ? '<button type="button" class="chip more-btn" id="more">더 보기 ' + (items.length - state.more) + "건</button>" : "")
          : '<p class="empty">해당하는 문항이 없습니다.</p>';
      }
      sel.addEventListener("change", function () { state.co = sel.value; state.more = 30; state.type = ""; render(); });
      document.getElementById("f-q").addEventListener("input", function (e) { state.q = e.target.value; state.more = 30; render(); });
      var qa = document.querySelector("[data-qa]");
      qa.addEventListener("click", function () { state.qa = !state.qa; qa.classList.toggle("on", state.qa); qa.setAttribute("aria-pressed", state.qa); state.more = 30; render(); });
      document.addEventListener("click", function (ev) {
        var b = ev.target.closest("[data-type]");
        if (b) { state.type = state.type === b.dataset.type ? "" : b.dataset.type; render(); return; }
        if (ev.target.id === "more") { state.more += 30; render(); }
      });
      render();
    });
  }

  var page = document.body.dataset.page;
  favCount();
  showChecked();
  if (page === "postings") initPostings();
  if (page === "companies") initCompanies();
  if (page === "company") initCompany();
  if (page === "status") initStatus();
  if (page === "saved") initSaved();
  if (page === "keywords") initKeywords();
  if (page === "exams") initExams();
  if (page === "guide") initGuide();
  if (page === "news") initNews();
  if (page === "essay") initEssay();
})();
