/**
 * maimai DX B50 Hub V2.1 — Frontend Application
 * Recommender V2 + Random Roulette + Dan Simulator + SEGA DX NET Fetcher
 */

// CSP-safe fallback for failed cover image loads (avoids inline onerror attributes)
document.addEventListener(
  "error",
  (ev) => {
    const target = ev.target;
    if (target && target.tagName === "IMG" && target.dataset.fallbackOpacity) {
      target.style.opacity = target.dataset.fallbackOpacity;
    }
  },
  true
);

const TRAINER_STORAGE_KEY = "maimai_trainer_done_v1";

function loadTrainerDoneSet() {
  try {
    const raw = localStorage.getItem(TRAINER_STORAGE_KEY);
    return new Set(raw ? JSON.parse(raw) : []);
  } catch {
    return new Set();
  }
}

function saveTrainerDoneSet(setObj) {
  try {
    localStorage.setItem(TRAINER_STORAGE_KEY, JSON.stringify(Array.from(setObj)));
  } catch {}
}

const state = {
  meta: null,
  activeView: "recommender", // recommender | roulette | tournament | trainer
  rouletteSubView: "random", // random | dan
  rawB50: null,
  playedHistory: null,
  segaProfile: null,
  segaSessionId: null,
  segaCacheKey: null,
  segaServer: "intl",
  segaModalTarget: "main", // main | tournamentA | tournamentB
  cachedProfiles: [],
  lastResponse: null,
  b50DrawerTab: "b15",
  filters: {
    server: "auto",
    pool: "all",
    mode: "balanced",
    difficulties: new Set(["expert", "master", "remaster"]),
    levelMin: "",
    levelMax: "",
    includeTags: new Set(),
    excludeTags: new Set(),
    search: "",
    onlyPositiveDelta: false,
    topK: 60,
  },
  roulette: {
    count: 4,
    server: "intl",
    pool: "all",
    difficulties: new Set(["expert", "master", "remaster"]),
    chartType: "all",
    levelMin: 13.0,
    levelMax: 13.9,
    version: "",
    category: "",
    playStatus: "all",
    noDuplicateSong: true,
    weightedBySkillset: false,
    includeTags: new Set(),
    excludeTags: new Set(),
    tracks: [],
    lockedIds: new Set(),
    poolSize: 0,
  },
  dan: {
    presetId: "dan_7",
    theme: "any",
    playStatus: "all",
    server: "intl",
    currentCourse: null,
    judges: [],
  },
  tournament: {
    poolSize: 8,
    matchFormat: "credit4", // credit4 | bo3 | bo5 | bo7
    firstPlayer: "A",
    difficulties: new Set(["expert", "master", "remaster"]),
    scoreRule: "sets", // sets | total_ach
    playerA: {
      name: "Player A",
      b50: null,
      history: null,
      sessionId: null,
      cacheKey: null,
      server: "intl",
      label: "Chưa nạp dữ liệu",
    },
    playerB: {
      name: "Player B",
      b50: null,
      history: null,
      sessionId: null,
      cacheKey: null,
      server: "intl",
      label: "Chưa nạp dữ liệu",
    },
    poolData: null,
    poolGeneratedAtTs: null,
    poolGeneratedAtJst: "",
    draftActions: [], // [{turn, player, action, sheetId}]
    matchScores: {}, // sheetId -> {a: number|null, b: number|null, aMeta: {}, bMeta: {}}
  },
  trainer: {
    selectedSkill: "",
    planData: null,
    doneDrills: loadTrainerDoneSet(),
  },
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function diffLabel(diff) {
  if (diff === "remaster") return "Re:MASTER";
  return (diff || "").toUpperCase();
}

function showLoading(show, text = "Đang phân tích B50 và chạy mô hình Hybrid V2...") {
  $("loadingText").textContent = text;
  $("loadingBar").classList.toggle("hidden", !show);
}

function showError(msg) {
  const el = $("uploadError");
  if (!msg) {
    el.classList.add("hidden");
    el.textContent = "";
    return;
  }
  el.textContent = msg;
  el.classList.remove("hidden");
}

function copyTextFeedback(btn, text) {
  navigator.clipboard?.writeText(text).then(() => {
    const prev = btn.textContent;
    btn.textContent = "✓ Đã copy!";
    setTimeout(() => {
      btn.textContent = prev;
    }, 1600);
  });
}

// ── View Switching ─────────────────────────────────────────────────────────
function switchMainView(view) {
  state.activeView = view;
  document.querySelectorAll("#mainNav .nav-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === view);
  });
  $("recommenderView").classList.toggle("hidden", view !== "recommender");
  $("rouletteView").classList.toggle("hidden", view !== "roulette");
  $("tournamentView").classList.toggle("hidden", view !== "tournament");
  $("trainerView").classList.toggle("hidden", view !== "trainer");

  updateRouletteHistoryPill();
  if (
    view === "roulette" &&
    state.rouletteSubView === "random" &&
    state.roulette.tracks.length === 0
  ) {
    spinRoulette(false);
  }
  if (view === "trainer") {
    loadTrainerPlan(state.trainer.selectedSkill);
  }
  if (view === "tournament") {
    renderTournamentPlayerCards();
  }
}

function switchRouletteSubView(sub) {
  state.rouletteSubView = sub;
  document.querySelectorAll("#rouletteSubTabs .subview-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.subview === sub);
  });
  $("rouletteRandomPanel").classList.toggle("hidden", sub !== "random");
  $("rouletteDanPanel").classList.toggle("hidden", sub !== "dan");
  if (sub === "dan" && !state.dan.currentCourse) {
    generateDanCourse();
  }
}

function updateRouletteHistoryPill() {
  const pill = $("rouletteHistoryPill");
  const txt = $("rouletteHistoryText");
  if (!pill || !txt) return;

  if (state.playedHistory && state.playedHistory.length > 0) {
    pill.classList.add("synced");
    const nameStr = state.segaProfile?.playerName ? ` (${state.segaProfile.playerName})` : "";
    txt.textContent = `Đã đồng bộ SEGA${nameStr}: ${state.playedHistory.length.toLocaleString()} bài đã chơi`;
  } else if (state.rawB50 && state.rawB50.length > 0) {
    pill.classList.add("synced");
    txt.textContent = `Đang có ${state.rawB50.length} chart từ B50 (Fetch SEGA để có đủ toàn bộ lịch sử chơi)`;
  } else {
    pill.classList.remove("synced");
    txt.textContent = "Chưa nạp B50 / lịch sử chơi — bộ lọc Đã chơi/Chưa chơi cần dữ liệu";
  }
}

// ── Meta & Initial Setup ───────────────────────────────────────────────────
async function fetchMeta() {
  try {
    const res = await fetch("/maimai/api/meta");
    if (!res.ok) return;
    state.meta = await res.json();
    state.cachedProfiles = state.meta.cachedSegaProfiles || [];
    const rep = state.meta.modelReport || {};
    $("modelStatusText").textContent =
      `V2 Ready · ${(rep.catalogCharts || 0).toLocaleString()} charts`;

    populateRouletteMeta();
    renderTagFilterChips();
    renderRouletteTagChips();
    renderDanPresets();
    renderSegaCacheList();
    initSegaBookmarkletScript();
  } catch (e) {
    console.error("Failed to fetch /api/meta", e);
  }
}

function populateRouletteMeta() {
  if (!state.meta) return;
  const verSel = $("rVersion");
  verSel.innerHTML =
    `<option value="">Mọi version</option>` +
    (state.meta.allVersions || [])
      .map((v) => `<option value="${escapeHtml(v)}">${escapeHtml(v)}</option>`)
      .join("");

  const catSel = $("rCategory");
  catSel.innerHTML =
    `<option value="">Mọi thể loại</option>` +
    (state.meta.categories || [])
      .map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`)
      .join("");

  const themeSel = $("danThemeSelect");
  themeSel.innerHTML = (state.meta.danThemes || [])
    .map((t) => `<option value="${escapeHtml(t.id)}">${escapeHtml(t.label)}</option>`)
    .join("");
}

// ── Recommender API Calls ──────────────────────────────────────────────────
async function runDemo() {
  showError("");
  showLoading(true, "Đang tải B50 mẫu (14.2k INTL) và phân tích bằng Hybrid V2...");
  try {
    const res = await fetch("/maimai/api/demo?topK=60");
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Không thể tải demo B50.");
    }
    const data = await res.json();
    state.rawB50 = data.rawB50;
    state.playedHistory = null;
    state.segaProfile = null;
    $("segaSyncBanner").classList.add("hidden");
    resetFiltersState();
    await runRecommend(true);
    updateRouletteHistoryPill();
  } catch (e) {
    showError(e.message);
  } finally {
    showLoading(false);
  }
}

async function runRecommend(resetLevelBounds = false) {
  if (!state.rawB50) return;
  showError("");
  showLoading(true, "Đang tính toán gợi ý Hybrid EASE + Skillset + Cold-Start...");
  try {
    const f = state.filters;
    const payload = {
      b50: state.rawB50,
      server: f.server,
      pool: f.pool,
      mode: f.mode,
      difficulties: f.difficulties.size > 0 ? Array.from(f.difficulties) : null,
      levelMin: !resetLevelBounds && f.levelMin !== "" ? parseFloat(f.levelMin) : null,
      levelMax: !resetLevelBounds && f.levelMax !== "" ? parseFloat(f.levelMax) : null,
      includeTags: f.includeTags.size > 0 ? Array.from(f.includeTags) : null,
      excludeTags: f.excludeTags.size > 0 ? Array.from(f.excludeTags) : null,
      search: f.search,
      onlyPositiveDelta: f.onlyPositiveDelta,
      topK: f.topK,
    };

    const res = await fetch("/maimai/api/recommend", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || "Lỗi khi chạy recommendation.");
    }
    const data = await res.json();
    state.lastResponse = data;
    onDataLoaded(data, resetLevelBounds);
  } catch (e) {
    showError(e.message);
  } finally {
    showLoading(false);
  }
}

function handleFileUpload(file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async (ev) => {
    try {
      const parsed = JSON.parse(ev.target.result);
      applyImportedJson(parsed);
      switchMainView("recommender");
    } catch (e) {
      showError("File không phải JSON hợp lệ: " + e.message);
    }
  };
  reader.readAsText(file, "utf-8");
}

async function applyImportedJson(parsed) {
  if (parsed && !Array.isArray(parsed) && parsed.b50) {
    state.rawB50 = parsed.b50;
    state.playedHistory = Array.isArray(parsed.allHistory) ? parsed.allHistory : null;
    state.segaProfile = parsed.profile || null;
  } else {
    state.rawB50 = parsed;
    state.playedHistory = null;
    state.segaProfile = null;
  }
  resetFiltersState();
  await runRecommend(true);
  updateRouletteHistoryPill();
  if (state.segaProfile || state.playedHistory) {
    renderSegaBanner(
      state.segaProfile,
      state.playedHistory?.length || 0,
      state.rawB50?.length || 0
    );
  } else {
    $("segaSyncBanner").classList.add("hidden");
  }
}

function renderSegaBanner(profile, allCount, b50Count) {
  const banner = $("segaSyncBanner");
  $("segaPlayerName").textContent = profile?.playerName || "maimai Player";
  $("segaHistorySummary").textContent =
    allCount > b50Count
      ? `· B50: ${b50Count} chart · Toàn bộ lịch sử: ${allCount.toLocaleString()} chart đã chơi`
      : `· Đã nạp ${b50Count} chart B50 từ SEGA DX NET`;
  banner.classList.remove("hidden");
}

function resetFiltersState() {
  state.filters.pool = "all";
  state.filters.mode = "balanced";
  state.filters.server = "auto";
  state.filters.difficulties = new Set(["expert", "master", "remaster"]);
  state.filters.levelMin = "";
  state.filters.levelMax = "";
  state.filters.includeTags.clear();
  state.filters.excludeTags.clear();
  state.filters.search = "";
  state.filters.onlyPositiveDelta = false;
  syncFilterControlsUI();
}

function syncFilterControlsUI() {
  const f = state.filters;
  document.querySelectorAll("#poolTabs .pool-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.pool === f.pool);
  });
  document.querySelectorAll("#modeSegmented .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === f.mode);
  });
  $("serverSelect").value = f.server;
  $("lvMin").value = f.levelMin;
  $("lvMax").value = f.levelMax;
  $("searchInput").value = f.search;
  $("chkPositiveOnly").checked = f.onlyPositiveDelta;
  document.querySelectorAll("#diffChips .dchip").forEach((btn) => {
    btn.classList.toggle("active", f.difficulties.has(btn.dataset.diff));
  });
  renderTagFilterChips();
}

// ── Render Recommender Dashboard ───────────────────────────────────────────
function onDataLoaded(data, isFreshUpload) {
  $("uploadHero").classList.add("hidden");
  $("dashboard").classList.remove("hidden");

  renderPlayerProfile(data);
  renderSkillCurve(data.player);
  renderB50Drawer(data.b50);
  renderRecommendations(data);

  if (isFreshUpload) {
    updateSummaryCounts(data.summary);
  }
}

function updateSummaryCounts(summary) {
  if (!summary) return;
  $("cntAll").textContent = summary.totalCandidates;
  $("cntB15").textContent = summary.b15GainableCount + " +RT";
  $("cntB35").textContent = summary.b35GainableCount + " +RT";
  $("cntNew").textContent = summary.newChartCandidates;
}

function renderPlayerProfile(data) {
  const p = data.player;
  const sum = data.summary;

  $("playerServerBadge").textContent = (p.server || "INTL").toUpperCase();
  $("playerB15VerBadge").textContent = (p.b15Versions || []).join(" / ") || "B15";

  $("totalRatingVal").textContent = (p.totalRating || 0).toLocaleString();
  const tierEl = $("ratingTierBadge");
  tierEl.textContent = p.tier?.name || "Gold";

  $("b35Total").textContent = (p.b35?.total || 0).toLocaleString();
  $("b35Range").textContent = `Floor ${p.b35.min} · Avg ${p.b35.avg} · Max ${p.b35.max}`;

  $("b15Total").textContent = (p.b15?.total || 0).toLocaleString();
  $("b15Range").textContent = `Floor ${p.b15.min} · Avg ${p.b15.avg} · Max ${p.b15.max}`;

  const totalParsed = Math.max(p.parsedCount, 1);
  const histPct = Math.round((p.historicalCount / totalParsed) * 100);
  const newPct = 100 - histPct;
  $("coverageSummary").textContent = `${p.parsedCount}/${p.parsedCount + p.unmatchedCount} active`;
  $("covBarHist").style.width = `${histPct}%`;
  $("covBarNew").style.width = `${newPct}%`;
  $("covHistLabel").textContent = `${p.historicalCount} chart trong dataset cũ`;
  $("covNewLabel").textContent = `${p.coldStartBridgedCount} chart mới được V2 Bridge xử lý`;

  $("statLevelRange").textContent =
    `${p.levelStats.min.toFixed(1)} – ${p.levelStats.max.toFixed(1)}`;
  $("statBpm").textContent = `${Math.round(p.bpmStats.median)} BPM`;
  if (state.filters.pool === "all") {
    $("statB15Gain").textContent = `+${sum.potentialTop5B15Gain}`;
    $("statB35Gain").textContent = `+${sum.potentialTop5B35Gain}`;
    updateSummaryCounts(sum);
  }
  $("latencyBadge").textContent = `${data.latencyMs || 0} ms`;

  const diffTags = p.topTags.filter((t) => t.group === "Difficulty");
  const playTags = p.topTags.filter((t) => t.group !== "Difficulty").slice(0, 6);

  const overTag = diffTags.find((t) => t.name === "Overrated");
  const underTag = diffTags.find((t) => t.name === "Underrated");
  if (overTag && overTag.count >= 10) {
    $("difficultyStyleBadge").textContent =
      `Overrated-friendly (${overTag.count}/${p.parsedCount})`;
  } else if (underTag && underTag.count >= 8) {
    $("difficultyStyleBadge").textContent =
      `Tech / Underrated (${underTag.count}/${p.parsedCount})`;
  } else {
    $("difficultyStyleBadge").textContent = "Balanced Pool";
  }

  const maxAff = Math.max(...playTags.map((t) => t.affinityScore), 0.01);
  $("skillTagBars").innerHTML = playTags.length
    ? playTags
        .map((t) => {
          const pct = Math.max(12, Math.round((t.affinityScore / maxAff) * 100));
          return `
            <div class="skill-bar-row">
              <div class="skill-name" title="${escapeHtml(t.name)} (${escapeHtml(t.nameJa)})">${escapeHtml(t.name)}</div>
              <div class="skill-track"><div class="skill-fill" style="width:${pct}%"></div></div>
              <div class="skill-meta">${t.count} bài · ${t.lift}x</div>
            </div>
          `;
        })
        .join("")
    : `<div class="subsection-label">Chưa đủ tag pattern trên các chart trong B50 này.</div>`;

  $("noteProfileBars").innerHTML = (p.noteProfile || [])
    .map((n) => {
      const cls = n.diffPct >= 0.4 ? "diff-pos" : n.diffPct <= -0.4 ? "diff-neg" : "";
      const sign = n.diffPct > 0 ? "+" : "";
      return `
        <div class="note-box">
          <div class="note-box-type">${escapeHtml(n.type)}</div>
          <div class="note-box-val">${n.playerPct.toFixed(1)}%</div>
          <div class="note-box-diff ${cls}">${sign}${n.diffPct.toFixed(1)}%</div>
        </div>
      `;
    })
    .join("");

  $("topDesigners").innerHTML = (p.topDesigners || [])
    .map((d) => `<span class="designer-chip">${escapeHtml(d.name)} (${d.count})</span>`)
    .join("");

  $("btnToggleB50").textContent = `Xem danh sách B50 của bạn (${p.parsedCount} chart) ▾`;
}

function renderSkillCurve(player) {
  const wrap = $("skillCurveContainer");
  const pts = player.b50Scatter || [];
  const curve = player.skillCurve || [];
  if (!pts.length) {
    wrap.innerHTML = `<div class="subsection-label">Không đủ dữ liệu để vẽ Skill Curve</div>`;
    return;
  }

  const W = 400,
    H = 205,
    padL = 42,
    padR = 14,
    padT = 14,
    padB = 26;
  const allLvs = [...pts.map((d) => d.level), ...curve.map((d) => d.level)];
  const minX = Math.floor(Math.min(...allLvs) * 2) / 2;
  const maxX = Math.ceil(Math.max(...allLvs) * 2) / 2;
  const allAchs = [...pts.map((d) => d.ach), ...curve.map((d) => d.predictedAch)];
  const minY = Math.max(85, Math.floor(Math.min(...allAchs) - 0.5));
  const maxY = 101.0;

  const sx = (lv) => padL + ((lv - minX) / Math.max(maxX - minX, 0.5)) * (W - padL - padR);
  const sy = (ach) => padT + ((maxY - ach) / Math.max(maxY - minY, 1.0)) * (H - padT - padB);

  const yTicks = [97, 98, 99, 100, 100.5].filter((v) => v >= minY && v <= maxY);
  if (!yTicks.length) yTicks.push(minY, maxY);

  const gridLines = yTicks
    .map((v) => {
      const y = sy(v);
      return `
        <line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="rgba(90,106,120,0.18)" stroke-dasharray="${v === 100.5 ? "3,3" : "none"}" />
        <text x="${padL - 6}" y="${y + 3}" text-anchor="end" fill="#6b7a89" font-size="9.5" font-family="JetBrains Mono">${v}%</text>
      `;
    })
    .join("");

  const xStep = maxX - minX > 3 ? 1.0 : 0.5;
  const xTicks = [];
  for (let x = minX; x <= maxX + 0.01; x += xStep) xTicks.push(Number(x.toFixed(1)));
  const xLabels = xTicks
    .map(
      (v) =>
        `<text x="${sx(v)}" y="${H - 6}" text-anchor="middle" fill="#6b7a89" font-size="9.5" font-family="JetBrains Mono">${v.toFixed(1)}</text>`
    )
    .join("");

  const pathD = curve
    .map(
      (c, i) => `${i === 0 ? "M" : "L"} ${sx(c.level).toFixed(1)} ${sy(c.predictedAch).toFixed(1)}`
    )
    .join(" ");
  const circles = pts
    .map((d, idx) => {
      const fill = d.pool === "b15" ? "#be7263" : "#4f7fa8";
      const stroke = d.inParquet ? "#fcfaf5" : "#9c722a";
      return `<circle class="curve-pt" data-ptidx="${idx}" cx="${sx(d.level).toFixed(1)}" cy="${sy(d.ach).toFixed(1)}" r="4.3" fill="${fill}" stroke="${stroke}" stroke-width="${d.inParquet ? 1.2 : 1.7}" style="cursor:pointer;" />`;
    })
    .join("");

  wrap.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">${gridLines}${xLabels}<path d="${pathD}" fill="none" stroke="#9c722a" stroke-width="2.2" stroke-linecap="round" opacity="0.92" />${circles}</svg>`;

  const tooltip = $("curveTooltip");
  wrap.querySelectorAll(".curve-pt").forEach((el) => {
    el.addEventListener("mouseenter", (e) => {
      const d = pts[Number(el.dataset.ptidx)];
      tooltip.innerHTML = `
        <strong>${escapeHtml(d.title)}</strong><br/>
        <span style="color:var(--text-dim)">${diffLabel(d.difficulty)} Lv ${d.level.toFixed(1)} · ${d.pool.toUpperCase()}</span><br/>
        <span style="color:var(--sage);font-family:JetBrains Mono">${d.ach.toFixed(2)}%</span> · Rating <strong style="color:var(--blue-hover)">${d.rating}</strong>
        ${!d.inParquet ? `<br/><span style="color:var(--ochre);font-size:11px">★ Chart mới (V2 Cold-Start)</span>` : ""}
      `;
      tooltip.classList.remove("hidden");
      positionTooltip(e, tooltip, wrap.parentElement);
    });
    el.addEventListener("mousemove", (e) => positionTooltip(e, tooltip, wrap.parentElement));
    el.addEventListener("mouseleave", () => tooltip.classList.add("hidden"));
  });
}

function positionTooltip(e, tooltip, container) {
  const rect = container.getBoundingClientRect();
  let x = e.clientX - rect.left + 12;
  let y = e.clientY - rect.top - 12;
  if (x + 210 > rect.width) x = e.clientX - rect.left - 215;
  if (y < 8) y = 8;
  tooltip.style.left = `${x}px`;
  tooltip.style.top = `${y}px`;
}

function renderB50Drawer(b50) {
  if (!b50) return;
  $("b50B15Count").textContent = b50.b15.length;
  $("b50B35Count").textContent = b50.b35.length;
  const list = state.b50DrawerTab === "b15" ? b50.b15 : b50.b35;
  $("b50Grid").innerHTML = list
    .map(
      (c, i) => `
      <div class="b50-mini-card" data-sheetid="${escapeHtml(c.sheetId)}" style="cursor:pointer;">
        <img class="b50-mini-cover" src="${escapeHtml(c.coverUrl)}" alt="" loading="lazy" data-fallback-opacity="0.2" />
        <div class="b50-mini-info">
          <div class="b50-mini-title">#${i + 1} ${escapeHtml(c.title)}</div>
          <div class="b50-mini-sub">
            <span class="diff-pill diff-${escapeHtml(c.difficulty)}">${diffLabel(c.difficulty)}</span>
            <span>${c.internalLevelValue.toFixed(1)}</span>
            <span>${c.achievementRate.toFixed(2)}%</span>
            ${!c.inParquet ? `<span style="color:var(--ochre)">NEW</span>` : ""}
          </div>
        </div>
        <div class="b50-mini-rt">${c.rating}</div>
      </div>
    `
    )
    .join("");

  $("b50Grid")
    .querySelectorAll(".b50-mini-card")
    .forEach((el) => {
      el.addEventListener("click", () => openChartModal(el.dataset.sheetid));
    });
}

function renderTagFilterChips() {
  const wrap = $("tagFilterChips");
  if (!state.meta || !wrap) return;
  const f = state.filters;
  $("activeTagCount").textContent = f.includeTags.size + f.excludeTags.size;

  wrap.innerHTML = state.meta.tags
    .map((t) => {
      let cls = "",
        prefix = "";
      if (f.includeTags.has(t.name)) {
        cls = "state-include";
        prefix = "+ ";
      } else if (f.excludeTags.has(t.name)) {
        cls = "state-exclude";
        prefix = "− ";
      }
      return `<button type="button" class="tf-chip ${cls}" data-tag="${escapeHtml(t.name)}" title="${escapeHtml(t.name_ja)}">${prefix}${escapeHtml(t.name)}</button>`;
    })
    .join("");

  wrap.querySelectorAll(".tf-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tag = btn.dataset.tag;
      if (f.includeTags.has(tag)) {
        f.includeTags.delete(tag);
        f.excludeTags.add(tag);
      } else if (f.excludeTags.has(tag)) {
        f.excludeTags.delete(tag);
      } else {
        f.includeTags.add(tag);
      }
      renderTagFilterChips();
      runRecommend(false);
    });
  });
}

function renderRecommendations(data) {
  const list = data.recommendations || [];
  const grid = $("recGrid");
  const empty = $("emptyState");
  $("resultsCountText").innerHTML =
    `Hiển thị <strong>${list.length}</strong> / ${data.summary.totalCandidates.toLocaleString()} chart phù hợp nhất`;

  if (!list.length) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  grid.innerHTML = list
    .map((r, idx) => {
      const deltaCls =
        r.ratingDelta > 0 ? "delta-pos" : r.ratingDelta === 0 ? "delta-zero" : "delta-neg";
      const deltaText = r.ratingDelta > 0 ? `+${r.ratingDelta}` : `${r.ratingDelta}`;
      const scCls =
        r.scoreabilityLabel === "Overrated"
          ? "sc-overrated"
          : r.scoreabilityLabel === "Technical"
            ? "sc-technical"
            : "sc-standard";
      const matchedSet = new Set(r.matchedSkills || []);
      const tagsHtml = (r.tags || [])
        .slice(0, 6)
        .map(
          (t) =>
            `<span class="tag-chip ${matchedSet.has(t) ? "tag-chip-match" : ""}">${escapeHtml(t)}</span>`
        )
        .join("");
      const simText = (r.similarB50 || [])
        .map((s) => `${escapeHtml(s.title)} (${s.ach}%)`)
        .join(" · ");

      return `
        <article class="chart-card" data-sheetid="${escapeHtml(r.sheetId)}">
          <div class="card-top">
            <div class="cover-wrap">
              <img src="${escapeHtml(r.coverUrl)}" alt="${escapeHtml(r.title)}" loading="lazy" data-fallback-opacity="0.15" />
              <span class="type-badge type-${escapeHtml(r.type)}">${escapeHtml(r.type)}</span>
              <span class="rank-corner">#${idx + 1}</span>
            </div>
            <div class="card-head-info">
              <div class="card-badges">
                <span class="diff-pill diff-${escapeHtml(r.difficulty)}">${diffLabel(r.difficulty)}</span>
                <span class="lv-pill">${r.internalLevelValue.toFixed(1)}</span>
                ${r.pool === "b15" ? `<span class="pool-pill-b15">B15 NEW</span>` : ""}
                ${r.isNewChart ? `<span class="new-pill">COLD-START</span>` : ""}
              </div>
              <div class="card-title" title="${escapeHtml(r.title)}">${escapeHtml(r.title)}</div>
              <div class="card-artist" title="${escapeHtml(r.artist)}">${escapeHtml(r.artist)}</div>
              <div class="card-meta-line">
                <span>${escapeHtml(r.version)}</span>
                <span>· ${Math.round(r.bpm || 0)} BPM</span>
                <span>· ${escapeHtml(r.noteDesigner)}</span>
              </div>
            </div>
          </div>

          <div class="pred-strip">
            <div>
              <div class="pred-cell-label">Dự đoán %</div>
              <div class="pred-cell-val">${r.predictedAch.toFixed(2)}% <span style="font-size:11px;color:var(--text-dim)">${escapeHtml(r.predictedRank)}</span></div>
            </div>
            <div>
              <div class="pred-cell-label">Pred Rating</div>
              <div class="pred-cell-val" style="color:var(--blue-hover)">${r.predictedRating}</div>
            </div>
            <div>
              <div class="pred-cell-label">Δ ${r.pool.toUpperCase()} Floor</div>
              <div class="pred-cell-val ${deltaCls}">${deltaText}</div>
            </div>
          </div>

          <div class="mini-scores">
            <div class="mscore-wrap">
              <div class="mscore-top"><span>Skillset</span><strong>${r.skillScore}%</strong></div>
              <div class="mscore-track"><div class="mscore-fill-sk" style="width:${Math.min(100, r.skillScore)}%"></div></div>
            </div>
            <div class="mscore-wrap">
              <div class="mscore-top"><span>${r.isNewChart ? "CF Bridge" : "CF Signal"}</span><strong>${r.cfScore}%</strong></div>
              <div class="mscore-track"><div class="mscore-fill-cf" style="width:${Math.min(100, r.cfScore)}%"></div></div>
            </div>
            <span class="scoreability-tag ${scCls}">${escapeHtml(r.scoreabilityLabel)}</span>
          </div>

          ${tagsHtml ? `<div class="card-tags">${tagsHtml}</div>` : ""}
          ${simText ? `<div class="card-similar" title="${simText}">Tương tự B50: <strong>${simText}</strong></div>` : ""}
        </article>
      `;
    })
    .join("");

  grid.querySelectorAll(".chart-card").forEach((card) => {
    card.addEventListener("click", () => openChartModal(card.dataset.sheetid));
  });
}

// ============================================================================
// RANDOM ROULETTE ENGINE
// ============================================================================
function renderRouletteTagChips() {
  const wrap = $("rTagChips");
  if (!state.meta || !wrap) return;
  const r = state.roulette;
  $("rActiveTagCount").textContent = r.includeTags.size + r.excludeTags.size;

  wrap.innerHTML = state.meta.tags
    .map((t) => {
      let cls = "",
        prefix = "";
      if (r.includeTags.has(t.name)) {
        cls = "state-include";
        prefix = "+ ";
      } else if (r.excludeTags.has(t.name)) {
        cls = "state-exclude";
        prefix = "− ";
      }
      return `<button type="button" class="tf-chip ${cls}" data-rtag="${escapeHtml(t.name)}">${prefix}${escapeHtml(t.name)}</button>`;
    })
    .join("");

  wrap.querySelectorAll(".tf-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tag = btn.dataset.rtag;
      if (r.includeTags.has(tag)) {
        r.includeTags.delete(tag);
        r.excludeTags.add(tag);
      } else if (r.excludeTags.has(tag)) {
        r.excludeTags.delete(tag);
      } else {
        r.includeTags.add(tag);
      }
      renderRouletteTagChips();
    });
  });
}

async function spinRoulette(keepLocked = false) {
  const r = state.roulette;
  r.count = Math.max(1, Math.min(12, parseInt($("rCountInput").value, 10) || 4));
  r.levelMin = parseFloat($("rLvMin").value) || 1.0;
  r.levelMax = parseFloat($("rLvMax").value) || 15.0;
  r.playStatus = $("rPlayStatus").value;
  r.server = $("rServer").value;
  r.pool = $("rPool").value;
  r.version = $("rVersion").value;
  r.category = $("rCategory").value;
  r.noDuplicateSong = $("rNoDupSong").checked;
  r.weightedBySkillset = $("rWeightedSkill").checked;

  if (!keepLocked) {
    r.lockedIds.clear();
  }

  const payload = {
    count: r.count,
    server: r.server,
    pool: r.pool,
    difficulties: r.difficulties.size > 0 ? Array.from(r.difficulties) : null,
    chartTypes: r.chartType === "all" ? null : [r.chartType],
    levelMin: Math.min(r.levelMin, r.levelMax),
    levelMax: Math.max(r.levelMin, r.levelMax),
    version: r.version || null,
    category: r.category || null,
    includeTags: r.includeTags.size > 0 ? Array.from(r.includeTags) : null,
    excludeTags: r.excludeTags.size > 0 ? Array.from(r.excludeTags) : null,
    playStatus: r.playStatus,
    noDuplicateSong: r.noDuplicateSong,
    weightedBySkillset: r.weightedBySkillset,
    lockedSheetIds: keepLocked ? Array.from(r.lockedIds) : [],
    b50: state.rawB50,
    playedHistory: state.playedHistory,
  };

  try {
    const res = await fetch("/maimai/api/roulette/spin", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error("Lỗi khi quay Roulette.");
    const data = await res.json();
    r.tracks = data.tracks || [];
    r.poolSize = data.poolSize || 0;
    renderRouletteTracks();
  } catch (e) {
    console.error(e);
  }
}

function renderRouletteTracks() {
  const r = state.roulette;
  const grid = $("rouletteGrid");
  const empty = $("rouletteEmpty");

  $("rPoolInfo").textContent =
    `Quay ${r.tracks.length} bài từ ${r.poolSize.toLocaleString()} chart khớp bộ lọc`;

  if (!r.tracks.length) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");

  grid.innerHTML = r.tracks
    .map((t, i) => {
      const isLocked = r.lockedIds.has(t.sheetId) || t.locked;
      if (isLocked) r.lockedIds.add(t.sheetId);
      const pi = t.playInfo;
      const playBadge = pi
        ? `<span class="play-status-badge ps-played">Đã chơi: ${pi.achievementRate.toFixed(2)}% ${pi.fc ? `· ${pi.fc}` : ""}</span>`
        : `<span class="play-status-badge ps-unplayed">${t.predictedAch ? `Chưa chơi · Dự đoán ${t.predictedAch}%` : "Chưa chơi"}</span>`;

      const tagsHtml = (t.tags || [])
        .slice(0, 5)
        .map((tg) => `<span class="tag-chip">${escapeHtml(tg)}</span>`)
        .join("");

      return `
        <article class="chart-card roulette-card ${isLocked ? "is-locked" : ""}" style="animation-delay:${i * 55}ms" data-rsheet="${escapeHtml(t.sheetId)}">
          <div class="card-top">
            <div class="cover-wrap">
              <img src="${escapeHtml(t.coverUrl)}" alt="${escapeHtml(t.title)}" data-fallback-opacity="0.15" />
              <span class="type-badge type-${escapeHtml(t.type)}">${escapeHtml(t.type)}</span>
              <span class="rank-corner">T${i + 1}</span>
            </div>
            <div class="card-head-info">
              <div class="card-badges">
                <span class="diff-pill diff-${escapeHtml(t.difficulty)}">${diffLabel(t.difficulty)}</span>
                <span class="lv-pill">${t.internalLevelValue.toFixed(1)}</span>
                ${t.pool === "b15" ? `<span class="pool-pill-b15">B15 NEW</span>` : ""}
              </div>
              <div class="card-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
              <div class="card-artist" title="${escapeHtml(t.artist)}">${escapeHtml(t.artist)}</div>
              <div class="card-meta-line">
                <span>${escapeHtml(t.version)}</span>
                <span>· ${Math.round(t.bpm || 0)} BPM</span>
                <span>· ${escapeHtml(t.noteDesigner)}</span>
              </div>
            </div>
          </div>

          ${tagsHtml ? `<div class="card-tags">${tagsHtml}</div>` : ""}

          <div class="roulette-card-footer">
            ${playBadge}
            <button type="button" class="btn-lock ${isLocked ? "locked" : ""}" data-locksheet="${escapeHtml(t.sheetId)}">
              ${isLocked ? "🔒 Đã khóa" : "🔓 Khóa"}
            </button>
          </div>
        </article>
      `;
    })
    .join("");

  grid.querySelectorAll(".roulette-card").forEach((card) => {
    card.addEventListener("click", (e) => {
      if (e.target.closest("[data-locksheet]")) return;
      openChartModal(card.dataset.rsheet);
    });
  });

  grid.querySelectorAll("[data-locksheet]").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const sid = btn.dataset.locksheet;
      if (r.lockedIds.has(sid)) r.lockedIds.delete(sid);
      else r.lockedIds.add(sid);
      renderRouletteTracks();
    });
  });
}

// ============================================================================
// DAN SIMULATOR (段位認定)
// ============================================================================
function renderDanPresets() {
  const wrap = $("danPresetGrid");
  if (!state.meta || !wrap) return;
  const presets = [
    ...(state.meta.danPresets || []),
    {
      id: "custom",
      name: "⚙ Custom Dan",
      color: "#38bdf8",
      trackLevels: [
        [12.5, 12.5],
        [0, 0],
        [0, 0],
        [13.5, 13.5],
      ],
      life: 50,
    },
  ];

  wrap.innerHTML = presets
    .map((p) => {
      const lvStr =
        p.id === "custom"
          ? "Tùy chỉnh Level & LIFE"
          : `Lv ${p.trackLevels[0][0].toFixed(1)} → ${p.trackLevels[3][1].toFixed(1)} · LIFE ${p.life}`;
      return `
        <button type="button" class="dan-preset-btn ${state.dan.presetId === p.id ? "active" : ""}"
                style="--dan-color:${escapeHtml(p.color)}" data-danid="${escapeHtml(p.id)}">
          <div class="dan-p-name">${escapeHtml(p.name)}</div>
          <div class="dan-p-meta">${lvStr}</div>
        </button>
      `;
    })
    .join("");

  wrap.querySelectorAll(".dan-preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.dan.presetId = btn.dataset.danid;
      $("customDanBox").classList.toggle("hidden", state.dan.presetId !== "custom");
      renderDanPresets();
    });
  });
}

async function generateDanCourse() {
  const payload = {
    presetId: state.dan.presetId,
    server: $("danServerSelect").value,
    theme: $("danThemeSelect").value,
    playStatus: $("danPlayStatus").value,
    customLvStart: parseFloat($("cDanLvStart").value) || 12.5,
    customLvEnd: parseFloat($("cDanLvEnd").value) || 13.5,
    customLife: parseInt($("cDanLife").value, 10) || 50,
    customRecovery: parseInt($("cDanRec").value, 10) || 10,
    customDamageMode: $("cDanDmg").value,
    b50: state.rawB50,
    playedHistory: state.playedHistory,
  };

  try {
    const res = await fetch("/maimai/api/dan/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error("Không thể tạo khóa Dan.");
    const data = await res.json();
    state.dan.currentCourse = data;
    // Start with clean 0/0/0 inputs (or AI sim if B50 loaded? Let's start with AI sim preview when B50 exists, else 0!)
    state.dan.judges = (data.tracks || []).map((t) =>
      data.aiSummary?.hasPlayerB50
        ? { great: t.aiSim.great, good: t.aiSim.good, miss: t.aiSim.miss }
        : { great: 0, good: 0, miss: 0 }
    );
    renderDanStage();
  } catch (e) {
    console.error(e);
  }
}

function recalcAndRenderDanLife() {
  const data = state.dan.currentCourse;
  if (!data) return;
  const course = data.course;
  const maxLife = course.life;
  const rec = course.recovery;
  const dmg = course.damage;

  let curLife = maxLife;
  let passed = true;

  data.tracks.forEach((t, i) => {
    const j = state.dan.judges[i] || { great: 0, good: 0, miss: 0 };
    const loss = j.great * dmg.great + j.good * dmg.good + j.miss * dmg.miss;
    const afterTrack = Math.max(0, curLife - loss);
    const failedHere = curLife <= 0 || afterTrack <= 0;
    if (failedHere) passed = false;

    const recovered =
      !failedHere && i < data.tracks.length - 1 ? Math.min(maxLife - afterTrack, rec) : 0;
    const afterRec = failedHere ? 0 : afterTrack + recovered;

    const card = document.querySelector(`.dan-track-card[data-dslot="${i}"]`);
    if (card) {
      card.classList.toggle("track-failed", failedHere);
      const lossEl = card.querySelector(".js-dan-loss");
      const remEl = card.querySelector(".js-dan-rem");
      if (lossEl) lossEl.textContent = `-${loss} LIFE${recovered > 0 ? ` (+${recovered})` : ""}`;
      if (remEl) {
        remEl.textContent = failedHere ? "FAILED (0)" : `HP ${afterRec}/${maxLife}`;
        remEl.style.color = failedHere
          ? "var(--coral)"
          : afterRec <= maxLife * 0.3
            ? "var(--ochre)"
            : "var(--sage)";
      }
    }
    curLife = afterRec;
  });

  $("danLifeRemain").textContent = curLife;
  $("danLifeMax").textContent = maxLife;
  const pct = Math.max(0, Math.min(100, Math.round((curLife / maxLife) * 100)));
  const fill = $("danLifeBarFill");
  fill.style.width = `${pct}%`;
  fill.classList.toggle("dead", !passed);
  fill.classList.toggle("low", passed && pct <= 35);

  const verdict = $("danVerdictBadge");
  verdict.textContent = passed ? "合格 PASS" : "不合格 FAIL";
  verdict.classList.toggle("verdict-pass", passed);
  verdict.classList.toggle("verdict-fail", !passed);
}

function renderDanStage() {
  const data = state.dan.currentCourse;
  if (!data) return;
  $("danStage").classList.remove("hidden");

  const c = data.course;
  $("danCourseName").textContent = c.name;
  $("danCourseName").style.color = "var(--text)";
  $("danCourseSub").textContent = `${c.subtitle} · Chủ đề: ${c.themeLabel}`;
  $("danRulesPills").innerHTML = `
    <span class="pill pill-cyan">LIFE ${c.life}</span>
    <span class="pill pill-gold">Hồi +${c.recovery}/Track</span>
    <span class="pill pill-magenta">GREAT -${c.damage.great} · GOOD -${c.damage.good} · MISS -${c.damage.miss}</span>
  `;

  const grid = $("danTracksGrid");
  grid.innerHTML = (data.tracks || [])
    .map((t, i) => {
      const j = state.dan.judges[i] || { great: 0, good: 0, miss: 0 };
      const tagsHtml = (t.tags || [])
        .slice(0, 4)
        .map((tg) => `<span class="tag-chip">${escapeHtml(tg)}</span>`)
        .join("");
      const pbHtml = t.playInfo
        ? `<span style="color:var(--sage)">PB ${t.playInfo.achievementRate.toFixed(2)}%</span>`
        : t.predictedAch
          ? `<span style="color:var(--ochre)">Dự đoán ${t.predictedAch}%</span>`
          : `<span style="color:var(--text-muted)">Chưa chơi</span>`;

      return `
        <div class="dan-track-card ${t.isBoss ? "is-boss" : ""}" data-dslot="${i}">
          <div class="dan-track-header">
            <span class="dan-track-label">${t.isBoss ? "TRACK 4 · BOSS" : `TRACK ${i + 1}`}</span>
            <span style="font-size:11.5px;font-family:'JetBrains Mono'">${pbHtml}</span>
          </div>

          <div class="card-top" data-dsheet="${escapeHtml(t.sheetId)}" style="cursor:pointer;">
            <div class="cover-wrap" style="width:70px;height:70px;">
              <img src="${escapeHtml(t.coverUrl)}" alt="${escapeHtml(t.title)}" data-fallback-opacity="0.15" />
              <span class="type-badge type-${escapeHtml(t.type)}">${escapeHtml(t.type)}</span>
            </div>
            <div class="card-head-info">
              <div class="card-badges">
                <span class="diff-pill diff-${escapeHtml(t.difficulty)}">${diffLabel(t.difficulty)}</span>
                <span class="lv-pill">${t.internalLevelValue.toFixed(1)}</span>
              </div>
              <div class="card-title" title="${escapeHtml(t.title)}">${escapeHtml(t.title)}</div>
              <div class="card-meta-line">
                <span>${Math.round(t.bpm || 0)} BPM</span>
                <span>· ${t.noteCounts?.total || 0} notes</span>
              </div>
            </div>
          </div>

          ${tagsHtml ? `<div class="card-tags">${tagsHtml}</div>` : ""}

          <div class="dan-judge-inputs">
            <div class="judge-field jf-great">
              <label>GREAT</label>
              <input type="number" min="0" max="999" value="${j.great}" data-didx="${i}" data-jtype="great" />
            </div>
            <div class="judge-field jf-good">
              <label>GOOD</label>
              <input type="number" min="0" max="999" value="${j.good}" data-didx="${i}" data-jtype="good" />
            </div>
            <div class="judge-field jf-miss">
              <label>MISS</label>
              <input type="number" min="0" max="999" value="${j.miss}" data-didx="${i}" data-jtype="miss" />
            </div>
          </div>

          <div class="dan-track-life-row">
            <span class="js-dan-loss" style="color:var(--coral)">-0 LIFE</span>
            <strong class="js-dan-rem" style="color:var(--sage)">HP ${c.life}/${c.life}</strong>
          </div>
        </div>
      `;
    })
    .join("");

  grid.querySelectorAll("[data-dsheet]").forEach((el) => {
    el.addEventListener("click", () => openChartModal(el.dataset.dsheet));
  });
  grid.querySelectorAll(".dan-judge-inputs input").forEach((inp) => {
    inp.addEventListener("input", () => {
      const idx = Number(inp.dataset.didx);
      const jtype = inp.dataset.jtype;
      state.dan.judges[idx][jtype] = Math.max(0, parseInt(inp.value, 10) || 0);
      recalcAndRenderDanLife();
    });
  });

  recalcAndRenderDanLife();
}

// ============================================================================
// SEGA MAIMAI DX NET FETCHER MODAL (WITH DISK CACHE & INCREMENTAL SYNC)
// ============================================================================
function initSegaBookmarkletScript() {
  const script = `(async()=>{const P=(h,fb)=>{const d=new DOMParser().parseFromString(h,"text/html"),o=[];d.querySelectorAll("div.w_450.m_15.p_r.f_0,div[class*='_score_back']").forEach(b=>{const n=b.querySelector(".music_name_block"),s=[...b.querySelectorAll(".music_score_block")].map(e=>e.textContent.match(/(\\d+\\.\\d+)%/)).find(Boolean);if(!n||!s)return;const im=[...b.querySelectorAll("img"),...(b.parentElement?.querySelectorAll("img")||[])].map(i=>i.src||""),tp=im.some(u=>u.includes("music_standard"))?"std":"dx",cls=(b.className+" "+im.join(" ")).toLowerCase(),df=fb||(cls.includes("remaster")?"remaster":cls.includes("master")?"master":cls.includes("expert")?"expert":cls.includes("advanced")?"advanced":"basic");o.push({title:n.textContent.trim(),type:tp,difficulty:df,achievementRate:parseFloat(s[1])});});return o;};console.log("Fetching maimai DX NET...");const b50=P(await(await fetch("/maimai-mobile/home/ratingTargetMusic/")).text());const all=[];for(const[i,df]of[[0,"basic"],[1,"advanced"],[2,"expert"],[3,"master"],[4,"remaster"]]){all.push(...P(await(await fetch("/maimai-mobile/record/musicGenre/search/?genre=99&diff="+i)).text(),df));}const out=JSON.stringify({b50,allHistory:all});copy(out);console.log("DONE! Copied",b50.length,"B50 +",all.length,"total scores to clipboard!");})();`;
  const box = $("segaScriptBox");
  if (box) box.value = script;
}

async function refreshSegaCacheList() {
  try {
    const res = await fetch("/maimai/api/sega/cache");
    if (!res.ok) return;
    const data = await res.json();
    state.cachedProfiles = data.profiles || [];
    state.sharedCacheDisabled = Boolean(data.sharedCacheDisabled);
    renderSegaCacheList();
  } catch {}
}

function renderSegaCacheList() {
  const wrap = $("segaCacheList");
  const cnt = $("segaCacheCount");
  if (!wrap || !cnt) return;
  const list = state.cachedProfiles || [];
  cnt.textContent = list.length;

  if (!list.length) {
    wrap.innerHTML = state.sharedCacheDisabled
      ? `<div class="sega-privacy-note" style="margin-top:0;">Danh sách cache server dùng chung đang tắt trên web public để bảo vệ quyền riêng tư giữa các người chơi. Hãy dùng tab <strong>SEGA ID trực tiếp</strong>, <strong>Session Cookie</strong> hoặc <strong>Console Script</strong> (an toàn nhất nếu không chạy HTTPS).</div>`
      : `<div class="sega-privacy-note" style="margin-top:0;">Chưa có tài khoản SEGA nào trong bộ nhớ đệm local. Hãy đăng nhập ở tab <strong>SEGA ID trực tiếp</strong> hoặc <strong>Session Cookie</strong> lần đầu — các lần sau sẽ nạp tức thì từ Cache hoặc chỉ gộp 50 bài mới nhất!</div>`;
    return;
  }

  wrap.innerHTML = list
    .map((p) => {
      const ts = p.cachedAt ? p.cachedAt.replace("T", " ").replace("Z", " UTC") : "";
      return `
        <div class="sega-cache-item">
          <div class="sega-cache-info">
            <div class="sega-cache-name">
              <span>${escapeHtml(p.playerName)}</span>
              <span class="pill pill-cyan">${escapeHtml((p.server || "intl").toUpperCase())}</span>
              ${p.displayedRating ? `<span class="pill pill-gold">${p.displayedRating.toLocaleString()}</span>` : ""}
            </div>
            <div class="sega-cache-meta">
              ${p.b50Count} B50 · ${p.allCount.toLocaleString()} bài đã lưu · Cập nhật: ${escapeHtml(ts)}
            </div>
          </div>
          <div class="sega-cache-actions">
            <button type="button" class="btn btn-primary btn-sm" data-loadcache="${escapeHtml(p.cacheKey)}" data-cserver="${escapeHtml(p.server)}">Nạp ngay (0s)</button>
            <button type="button" class="btn btn-ghost btn-sm" data-delcache="${escapeHtml(p.cacheKey)}">Xóa</button>
          </div>
        </div>
      `;
    })
    .join("");

  wrap.querySelectorAll("[data-loadcache]").forEach((btn) => {
    btn.addEventListener("click", () => {
      submitSegaFetch(
        {
          authMode: "cache",
          server: btn.dataset.cserver || "intl",
          cacheKey: btn.dataset.loadcache,
          syncMode: "cache_only",
          runRecommend: state.segaModalTarget === "main",
        },
        btn
      );
    });
  });

  wrap.querySelectorAll("[data-delcache]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await fetch(`/maimai/api/sega/cache/${encodeURIComponent(btn.dataset.delcache)}`, {
        method: "DELETE",
      });
      await refreshSegaCacheList();
    });
  });
}

function selectSegaTab(tab) {
  document
    .querySelectorAll("#segaAuthTabs .sega-tab")
    .forEach((b) => b.classList.toggle("active", b.dataset.segatab === tab));
  $("segaCachePane").classList.toggle("hidden", tab !== "cache");
  $("segaCredForm").classList.toggle("hidden", tab !== "credentials");
  $("segaCookieForm").classList.toggle("hidden", tab !== "cookie");
  $("segaBookmarkletPane").classList.toggle("hidden", tab !== "bookmarklet");
  showSegaModalMsg("", "");
}

function openSegaModal(target = "main") {
  state.segaModalTarget = target;
  const titleEl = $("segaModalTitle");
  if (target === "tournamentA")
    titleEl.textContent = "Kết nối SEGA NET cho Player A (Tournament 1v1)";
  else if (target === "tournamentB")
    titleEl.textContent = "Kết nối SEGA NET cho Player B (Tournament 1v1)";
  else titleEl.textContent = "Fetch dữ liệu từ SEGA maimai DX NET";

  $("segaModalError").classList.add("hidden");
  $("segaModalSuccess").classList.add("hidden");
  $("segaModal").classList.remove("hidden");
  refreshSegaCacheList().then(() => {
    selectSegaTab((state.cachedProfiles || []).length > 0 ? "cache" : "credentials");
  });
}

function showSegaModalMsg(type, msg) {
  $("segaModalError").classList.toggle("hidden", type !== "error");
  $("segaModalSuccess").classList.toggle("hidden", type !== "success");
  if (type === "error") $("segaModalError").textContent = msg;
  if (type === "success") $("segaModalSuccess").textContent = msg;
}

async function submitSegaFetch(payload, submitBtn) {
  const prevLabel = submitBtn.textContent;
  submitBtn.disabled = true;
  submitBtn.textContent =
    payload.authMode === "cache" ? "Đang nạp từ Cache..." : "Đang đồng bộ SEGA...";
  showSegaModalMsg("", "");

  try {
    const res = await fetch("/maimai/api/sega/fetch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, runRecommend: state.segaModalTarget === "main" }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || "Không thể kết nối SEGA maimai DX NET.");
    }

    const syncTag = data.fromCache
      ? "từ Cache (0s)"
      : data.syncPerformed === "up_to_date"
        ? "0 bài mới — dừng ngay tại mốc Cache cũ"
        : data.syncPerformed === "watermark_incremental"
          ? `Gộp ${data.newPlaysMerged || 0} bài mới đến mốc Cache cũ`
          : data.syncPerformed === "full_watermark_miss"
            ? "Quá 50 bài mới → Full Sync & cập nhật Cache"
            : data.syncPerformed === "incremental_partial"
              ? `Cập nhật ${data.newPlaysMerged || 0} bài gần nhất`
              : "Full Sync (đã lưu Cache)";

    if (state.segaModalTarget === "tournamentA" || state.segaModalTarget === "tournamentB") {
      const slot =
        state.segaModalTarget === "tournamentA"
          ? state.tournament.playerA
          : state.tournament.playerB;
      const pname = data.profile?.playerName || slot.name;
      slot.name = pname;
      slot.b50 = data.rawB50;
      slot.history = data.allHistory;
      slot.sessionId = data.sessionId || slot.sessionId;
      slot.cacheKey = data.cacheKey || slot.cacheKey;
      slot.server = data.server || "intl";
      slot.label = data.sessionId
        ? `SEGA Live Ready · ${data.matchedAllHistoryCount} bài`
        : `Cache Ready · ${data.matchedAllHistoryCount} bài`;
      if (state.segaModalTarget === "tournamentA") $("tNameA").value = pname;
      else $("tNameB").value = pname;
      renderTournamentPlayerCards();
    } else {
      state.rawB50 = data.rawB50;
      state.playedHistory = data.allHistory;
      state.segaProfile = data.profile;
      state.segaSessionId = data.sessionId || state.segaSessionId;
      state.segaCacheKey = data.cacheKey || state.segaCacheKey;
      state.segaServer = data.server || "intl";
      state.lastResponse = data.recommendation;

      resetFiltersState();
      onDataLoaded(data.recommendation, true);
      renderSegaBanner(data.profile, data.matchedAllHistoryCount, data.matchedB50Count);
      updateRouletteHistoryPill();
    }

    $("segaPassInput").value = "";
    await refreshSegaCacheList();

    showSegaModalMsg(
      "success",
      `Thành công (${syncTag}, ${data.latencyMs}ms): ${data.matchedB50Count} B50 · ${data.matchedAllHistoryCount.toLocaleString()} bài đã chơi.`
    );
    setTimeout(() => $("segaModal").classList.add("hidden"), 950);
  } catch (e) {
    showSegaModalMsg("error", e.message);
  } finally {
    submitBtn.disabled = false;
    submitBtn.textContent = prevLabel;
  }
}

// ============================================================================
// TOURNAMENT MODE 1v1 (INTERLEAVED POOL + TURN-BY-TURN BAN/PICK + SEGA CHECK)
// ============================================================================
function renderTournamentPlayerCards() {
  const pa = state.tournament.playerA;
  const pb = state.tournament.playerB;

  const stA = $("tStatusA");
  stA.textContent = pa.label;
  stA.classList.toggle("ready", Boolean(pa.b50));
  $("tSummaryA").textContent = pa.b50
    ? `Đã nạp ${pa.b50.length} B50${pa.history ? ` · ${pa.history.length} lịch sử` : ""}${pa.sessionId ? " · Sẵn sàng check SEGA Live" : ""}`
    : "Nạp SEGA NET hoặc B50 JSON để tạo pool đan xen chuẩn trình độ";

  const stB = $("tStatusB");
  stB.textContent = pb.label;
  stB.classList.toggle("ready", Boolean(pb.b50));
  $("tSummaryB").textContent = pb.b50
    ? `Đã nạp ${pb.b50.length} B50${pb.history ? ` · ${pb.history.length} lịch sử` : ""}${pb.sessionId ? " · Sẵn sàng check SEGA Live" : ""}`
    : "Nạp SEGA NET hoặc B50 JSON của đối thủ (hoặc dùng B50 mẫu để thử)";
}

function handleTourneyFile(side, file) {
  if (!file) return;
  const reader = new FileReader();
  reader.onload = (ev) => {
    try {
      const parsed = JSON.parse(ev.target.result);
      const slot = side === "A" ? state.tournament.playerA : state.tournament.playerB;
      if (parsed && !Array.isArray(parsed) && parsed.b50) {
        slot.b50 = parsed.b50;
        slot.history = parsed.allHistory || null;
      } else {
        slot.b50 = parsed;
        slot.history = null;
      }
      slot.label = `JSON · ${slot.b50.length} B50`;
      renderTournamentPlayerCards();
    } catch (e) {
      $("tError").textContent = "File JSON không hợp lệ: " + e.message;
      $("tError").classList.remove("hidden");
    }
  };
  reader.readAsText(file, "utf-8");
}

async function generateTournamentPool() {
  $("tError").classList.add("hidden");
  const t = state.tournament;
  t.playerA.name = $("tNameA").value.trim() || "Player A";
  t.playerB.name = $("tNameB").value.trim() || "Player B";
  t.firstPlayer = $("tFirstPlayer").value;

  const lvMinStr = $("tLvMin").value.trim();
  const lvMaxStr = $("tLvMax").value.trim();

  const payload = {
    poolSize: t.poolSize,
    matchFormat: t.matchFormat,
    firstPlayer: t.firstPlayer,
    server: $("tServer").value,
    difficulties: Array.from(t.difficulties),
    levelMin: lvMinStr !== "" ? parseFloat(lvMinStr) : null,
    levelMax: lvMaxStr !== "" ? parseFloat(lvMaxStr) : null,
    playerAName: t.playerA.name,
    playerBName: t.playerB.name,
    playerAB50: t.playerA.b50,
    playerBB50: t.playerB.b50,
    playerAHistory: t.playerA.history,
    playerBHistory: t.playerB.history,
  };

  try {
    const res = await fetch("/maimai/api/tournament/pool", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || "Không thể tạo Pool Tournament.");
    t.poolData = data;
    t.poolGeneratedAtTs = data.poolGeneratedAtTs || null;
    t.poolGeneratedAtJst = data.poolGeneratedAtJst || "";
    if ($("tPoolTimeJst")) $("tPoolTimeJst").value = t.poolGeneratedAtJst;
    t.draftActions = [];
    t.matchScores = {};
    $("tStage").classList.remove("hidden");
    $("tSegaCheckMsg").classList.add("hidden");
    $("tSegaCheckOk").classList.add("hidden");
    renderTournamentDraftAndMatch();
  } catch (e) {
    $("tError").textContent = e.message;
    $("tError").classList.remove("hidden");
  }
}

function getTournamentDraftState() {
  const t = state.tournament;
  const data = t.poolData;
  if (!data) return null;

  const seq = data.draftSequence || [];
  const actions = t.draftActions || [];
  const statusBySheet = {};
  const pickedOrdered = [];

  actions.forEach((act) => {
    statusBySheet[act.sheetId] = act;
    if (act.action === "pick") {
      pickedOrdered.push({ sheetId: act.sheetId, pickedBy: act.player, isTiebreaker: false });
    }
  });

  const isComplete = actions.length >= seq.length;
  const hasTb = data.hasTiebreaker !== false;
  if (isComplete) {
    const remaining = data.pool.find((c) => !statusBySheet[c.sheetId]);
    if (remaining) {
      if (hasTb) {
        statusBySheet[remaining.sheetId] = { action: "tiebreaker", player: "TB" };
        pickedOrdered.push({ sheetId: remaining.sheetId, pickedBy: "TB", isTiebreaker: true });
      } else {
        statusBySheet[remaining.sheetId] = { action: "unused", player: "-" };
      }
    }
  }

  return {
    seq,
    actions,
    currentStep: isComplete ? null : seq[actions.length],
    isComplete,
    hasTiebreaker: hasTb,
    statusBySheet,
    pickedOrdered,
  };
}

function renderTournamentDraftAndMatch() {
  const t = state.tournament;
  const data = t.poolData;
  const ds = getTournamentDraftState();
  if (!data || !ds) return;

  const nameA = t.playerA.name;
  const nameB = t.playerB.name;
  const blind = $("tBlindPool").checked;
  const fmtLabel =
    data.matchFormat === "credit4" ? "1 Credit (4 bài)" : `Bo${data.tracksToPlay || data.bestOf}`;
  const comp = data.composition || {};
  const compStr = comp.playerA
    ? ` · ${comp.playerA} quen A / ${comp.playerB} quen B / ${comp.overlap} giao thoa`
    : "";

  // Headline
  if (ds.isComplete) {
    $("tTurnHeadline").textContent =
      `Draft hoàn tất — ${ds.pickedOrdered.length} bài thi đấu chính thức (${fmtLabel}) đã sẵn sàng!`;
  } else {
    const pName = ds.currentStep.player === "A" ? nameA : nameB;
    const actTxt = ds.currentStep.action === "ban" ? "BAN (Loại 1 bài)" : "PICK (Chọn 1 bài đấu)";
    $("tTurnHeadline").textContent =
      `Lượt ${ds.currentStep.turn}/${ds.seq.length} · ${pName}: ${actTxt}`;
  }
  $("tTurnSub").textContent =
    `Pool ${data.poolSize} bài (Lv ${data.levelRangeUsed[0].toFixed(1)}–${data.levelRangeUsed[1].toFixed(1)})${compStr} · ${fmtLabel} · Mốc chống grind: ${t.poolGeneratedAtJst} JST`;

  // Timeline
  $("tDraftTimeline").innerHTML =
    ds.seq
      .map((s, idx) => {
        const done = idx < ds.actions.length;
        const curr = idx === ds.actions.length;
        const pCls = s.player === "A" ? "is-a" : "is-b";
        const pShort = s.player === "A" ? nameA.slice(0, 10) : nameB.slice(0, 10);
        return `<span class="t-step-pill ${done ? "done" : ""} ${curr ? `current ${pCls}` : ""}">${s.turn}. ${escapeHtml(pShort)} ${s.action.toUpperCase()}</span>`;
      })
      .join("") + (ds.hasTiebreaker ? `<span class="t-step-pill tiebreaker">TB</span>` : "");

  // Pool Grid
  const grid = $("tPoolGrid");
  grid.innerHTML = data.pool
    .map((c) => {
      const st = ds.statusBySheet[c.sheetId];
      let cardCls = "";
      let stampHtml = `<span class="t-draft-stamp stamp-open">Chưa chọn</span>`;
      if (st?.action === "ban") {
        cardCls = "state-banned";
        stampHtml = `<span class="t-draft-stamp stamp-ban">BAN · ${escapeHtml(st.player === "A" ? nameA : nameB)}</span>`;
      } else if (st?.action === "pick") {
        cardCls = st.player === "A" ? "state-picked-a" : "state-picked-b";
        stampHtml = `<span class="t-draft-stamp ${st.player === "A" ? "stamp-pa" : "stamp-pb"}">PICK · ${escapeHtml(st.player === "A" ? nameA : nameB)}</span>`;
      } else if (st?.action === "tiebreaker") {
        cardCls = "state-tiebreaker";
        stampHtml = `<span class="t-draft-stamp stamp-tb">TIEBREAKER</span>`;
      } else if (st?.action === "unused") {
        cardCls = "state-banned";
        stampHtml = `<span class="t-draft-stamp stamp-open">Không dùng</span>`;
      }

      const leanCls =
        c.lean === "player_a" ? "t-lean-a" : c.lean === "player_b" ? "t-lean-b" : "t-lean-n";
      const leanBadge = blind
        ? ""
        : `<span class="pill ${leanCls}">${escapeHtml(c.leanLabel)}</span>`;

      return `
        <article class="chart-card t-pool-card ${cardCls}" data-tsheet="${escapeHtml(c.sheetId)}">
          <div class="card-top">
            <div class="cover-wrap" style="width:74px;height:74px;">
              <img src="${escapeHtml(c.coverUrl)}" alt="${escapeHtml(c.title)}" data-fallback-opacity="0.15" />
              <span class="type-badge type-${escapeHtml(c.type)}">${escapeHtml(c.type)}</span>
              <span class="rank-corner">#${c.slot}</span>
            </div>
            <div class="card-head-info">
              <div class="card-badges">
                <span class="diff-pill diff-${escapeHtml(c.difficulty)}">${diffLabel(c.difficulty)}</span>
                <span class="lv-pill">${c.internalLevelValue.toFixed(1)}</span>
                ${leanBadge}
              </div>
              <div class="card-title" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</div>
              <div class="card-meta-line">
                <span>${escapeHtml(c.version)}</span>
                <span>· ${Math.round(c.bpm || 0)} BPM</span>
              </div>
            </div>
          </div>
          <div class="t-pool-footer">
            <div class="card-tags">${(c.tags || [])
              .slice(0, 3)
              .map((tg) => `<span class="tag-chip">${escapeHtml(tg)}</span>`)
              .join("")}</div>
            ${stampHtml}
          </div>
        </article>
      `;
    })
    .join("");

  grid.querySelectorAll(".t-pool-card").forEach((card) => {
    card.addEventListener("click", () => {
      const sid = card.dataset.tsheet;
      if (ds.isComplete) {
        openChartModal(sid);
        return;
      }
      if (ds.statusBySheet[sid]) return;
      t.draftActions.push({
        turn: ds.currentStep.turn,
        player: ds.currentStep.player,
        action: ds.currentStep.action,
        sheetId: sid,
      });
      renderTournamentDraftAndMatch();
    });
  });

  // Match Panel
  const matchPanel = $("tMatchPanel");
  matchPanel.classList.toggle("hidden", !ds.isComplete);
  if (ds.isComplete) {
    renderTournamentMatchBoard(ds.pickedOrdered);
  }
}

function renderTournamentMatchBoard(pickedOrdered) {
  const t = state.tournament;
  const poolById = Object.fromEntries((t.poolData?.pool || []).map((c) => [c.sheetId, c]));
  const nameA = t.playerA.name;
  const nameB = t.playerB.name;

  let winsA = 0,
    winsB = 0,
    sumA = 0,
    sumB = 0;

  const rowsHtml = pickedOrdered
    .map((item, idx) => {
      const c = poolById[item.sheetId];
      const sc = t.matchScores[item.sheetId] || { a: null, b: null, aMeta: {}, bMeta: {} };
      const valA = sc.a !== null && sc.a !== undefined && sc.a !== "" ? parseFloat(sc.a) : null;
      const valB = sc.b !== null && sc.b !== undefined && sc.b !== "" ? parseFloat(sc.b) : null;

      let winA = false,
        winB = false;
      if (valA !== null && valB !== null) {
        sumA += valA;
        sumB += valB;
        if (valA > valB) {
          winsA++;
          winA = true;
        } else if (valB > valA) {
          winsB++;
          winB = true;
        }
      }

      const pickLabel = item.isTiebreaker
        ? `<span class="t-draft-stamp stamp-tb">TIEBREAKER</span>`
        : `<span class="t-draft-stamp ${item.pickedBy === "A" ? "stamp-pa" : "stamp-pb"}">PICK · ${escapeHtml(item.pickedBy === "A" ? nameA : nameB)}</span>`;

      const formatMetaText = (meta) => {
        if (!meta || !meta.source) return "Nhập tay hoặc check SEGA";
        if (meta.source === "no_play_after_pool") {
          return `Chưa có lượt chơi sau ${t.poolGeneratedAtJst || "mốc tạo pool"} JST`;
        }
        const srcTag =
          meta.source === "first_after_pool"
            ? "Lượt ĐẦU sau pool"
            : meta.source === "recent_live"
              ? "SEGA Live"
              : "SEGA PB";
        const retakeStr =
          meta.ignoredRetakes > 0 ? ` · Bỏ qua ${meta.ignoredRetakes} lượt grind lại` : "";
        const dxStr = meta.dxScore ? ` · DX ${meta.dxScore}/${meta.dxScoreMax}` : "";
        const dtStr = meta.playDate ? ` · ${meta.playDate}` : "";
        return `${srcTag}${dtStr}${dxStr}${retakeStr}`;
      };

      const metaStrA = formatMetaText(sc.aMeta);
      const metaStrB = formatMetaText(sc.bMeta);

      const diffTxt =
        valA !== null && valB !== null
          ? `${valA > valB ? "A" : valB > valA ? "B" : "="} ${Math.abs(valA - valB).toFixed(2)}%`
          : "VS";

      return `
        <div class="t-match-row">
          <div class="card-top" style="align-items:center;cursor:pointer;" data-msheet="${escapeHtml(c.sheetId)}">
            <div class="cover-wrap" style="width:58px;height:58px;">
              <img src="${escapeHtml(c.coverUrl)}" alt="" />
              <span class="rank-corner">M${idx + 1}</span>
            </div>
            <div class="card-head-info">
              <div class="card-badges">
                ${pickLabel}
                <span class="diff-pill diff-${escapeHtml(c.difficulty)}">${diffLabel(c.difficulty)}</span>
                <span class="lv-pill">${c.internalLevelValue.toFixed(1)}</span>
              </div>
              <div class="card-title">${escapeHtml(c.title)}</div>
            </div>
          </div>

          <div class="t-mscore-box ${winA ? "winner" : ""}">
            <div class="t-mscore-head"><span>${escapeHtml(nameA)}</span>${winA ? `<span style="color:var(--sage)">WIN</span>` : ""}</div>
            <input type="number" step="0.0001" min="0" max="101" class="t-mscore-input" placeholder="100.xxxx %" value="${valA ?? ""}" data-score-sheet="${escapeHtml(c.sheetId)}" data-score-side="a" />
            <div class="t-mscore-meta">${escapeHtml(metaStrA)}</div>
          </div>

          <div class="t-vs-badge">${diffTxt}</div>

          <div class="t-mscore-box ${winB ? "winner" : ""}">
            <div class="t-mscore-head"><span>${escapeHtml(nameB)}</span>${winB ? `<span style="color:var(--sage)">WIN</span>` : ""}</div>
            <input type="number" step="0.0001" min="0" max="101" class="t-mscore-input" placeholder="100.xxxx %" value="${valB ?? ""}" data-score-sheet="${escapeHtml(c.sheetId)}" data-score-side="b" />
            <div class="t-mscore-meta">${escapeHtml(metaStrB)}</div>
          </div>
        </div>
      `;
    })
    .join("");

  $("tMatchTracks").innerHTML = rowsHtml;

  // Scoreboard summary (auto tie-break 2-2 in 1 Credit by total Achievement %)
  const useTotal = t.scoreRule === "total_ach";
  let leadA = useTotal ? sumA > sumB : winsA > winsB;
  let leadB = useTotal ? sumB > sumA : winsB > winsA;
  let tieBreakNote = "";
  if (!useTotal && winsA === winsB && (winsA > 0 || winsB > 0) && sumA !== sumB) {
    leadA = sumA > sumB;
    leadB = sumB > sumA;
    tieBreakNote = ` (Hòa ${winsA}-${winsB} · hơn tổng %)`;
  }
  const scoreDispA = useTotal ? `${sumA.toFixed(2)}%` : `${winsA}`;
  const scoreDispB = useTotal ? `${sumB.toFixed(2)}%` : `${winsB}`;
  const verdict = leadA
    ? `${nameA} dẫn/thắng${tieBreakNote}`
    : leadB
      ? `${nameB} dẫn/thắng${tieBreakNote}`
      : "Đang hòa";

  $("tMatchScoreSummary").innerHTML = `
    <span class="t-sb-score t-sb-a">${escapeHtml(nameA)}: ${scoreDispA}</span>
    <span style="color:var(--text-muted)">—</span>
    <span class="t-sb-score t-sb-b">${scoreDispB} :${escapeHtml(nameB)}</span>
    <span class="pill pill-gold" style="margin-left:6px;">${escapeHtml(verdict)}</span>
  `;

  $("tMatchTracks")
    .querySelectorAll("[data-msheet]")
    .forEach((el) => {
      el.addEventListener("click", () => openChartModal(el.dataset.msheet));
    });
  $("tMatchTracks")
    .querySelectorAll(".t-mscore-input")
    .forEach((inp) => {
      inp.addEventListener("change", () => {
        const sid = inp.dataset.scoreSheet;
        const side = inp.dataset.scoreSide;
        if (!t.matchScores[sid]) t.matchScores[sid] = { a: null, b: null, aMeta: {}, bMeta: {} };
        t.matchScores[sid][side] = inp.value === "" ? null : parseFloat(inp.value);
        const ds = getTournamentDraftState();
        if (ds?.isComplete) renderTournamentMatchBoard(ds.pickedOrdered);
      });
    });
}

async function checkTournamentScoresFromSega() {
  const ds = getTournamentDraftState();
  if (!ds?.isComplete) return;
  const t = state.tournament;
  const btn = $("btnTCheckSega");
  const prev = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Đang kiểm tra SEGA API...";
  $("tSegaCheckMsg").classList.add("hidden");
  $("tSegaCheckOk").classList.add("hidden");

  const sheetIds = ds.pickedOrdered.map((x) => x.sheetId);
  const authA =
    t.playerA.sessionId || t.playerA.cacheKey
      ? { sessionId: t.playerA.sessionId, cacheKey: t.playerA.cacheKey, server: t.playerA.server }
      : null;
  const authB =
    t.playerB.sessionId || t.playerB.cacheKey
      ? { sessionId: t.playerB.sessionId, cacheKey: t.playerB.cacheKey, server: t.playerB.server }
      : null;

  if (!authA && !authB) {
    $("tSegaCheckMsg").textContent =
      "Chưa có người chơi nào kết nối SEGA NET (bấm 'Kết nối SEGA' ở thẻ Player A / Player B trước, hoặc nhập điểm thủ công).";
    $("tSegaCheckMsg").classList.remove("hidden");
    btn.disabled = false;
    btn.textContent = prev;
    return;
  }

  try {
    const res = await fetch("/maimai/api/tournament/check-scores", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        sheetIds,
        playerAAuth: authA,
        playerBAuth: authB,
        sourceMode: $("tSegaSourceMode").value,
        poolGeneratedAtTs: t.poolGeneratedAtTs,
        poolGeneratedAtJst: ($("tPoolTimeJst")?.value || t.poolGeneratedAtJst || "").trim(),
      }),
    });
    const data = await res.json();
    if (data.metaA?.sessionId) t.playerA.sessionId = data.metaA.sessionId;
    if (data.metaB?.sessionId) t.playerB.sessionId = data.metaB.sessionId;

    let foundCnt = 0;
    sheetIds.forEach((sid) => {
      if (!t.matchScores[sid]) t.matchScores[sid] = { a: null, b: null, aMeta: {}, bMeta: {} };
      const ra = data.playerA?.[sid];
      const rb = data.playerB?.[sid];
      if (ra?.found) {
        t.matchScores[sid].a = ra.achievementRate;
        t.matchScores[sid].aMeta = ra;
        foundCnt++;
      }
      if (rb?.found) {
        t.matchScores[sid].b = rb.achievementRate;
        t.matchScores[sid].bMeta = rb;
        foundCnt++;
      }
    });

    renderTournamentMatchBoard(ds.pickedOrdered);

    const errMsgs = Object.entries(data.errors || {}).map(([k, v]) => `${k}: ${v}`);
    if (errMsgs.length) {
      $("tSegaCheckMsg").textContent = errMsgs.join(" | ");
      $("tSegaCheckMsg").classList.remove("hidden");
    }
    $("tSegaCheckOk").textContent =
      `Đã cập nhật ${foundCnt} lượt điểm từ SEGA (${data.metaA?.live || data.metaB?.live ? "Live /record/" : "Cache"}).`;
    $("tSegaCheckOk").classList.remove("hidden");
  } catch (e) {
    $("tSegaCheckMsg").textContent = "Lỗi kiểm tra SEGA: " + e.message;
    $("tSegaCheckMsg").classList.remove("hidden");
  } finally {
    btn.disabled = false;
    btn.textContent = prev;
  }
}

// ============================================================================
// SKILLSET TRAINER (DIAGNOSIS & 3-STAGE PROGRESSION LADDER)
// ============================================================================
async function loadTrainerPlan(skillName = "") {
  const lvVal = $("trTargetLv").value.trim();
  const payload = {
    skillName: skillName || "",
    server: $("trServer").value,
    targetLevel: lvVal !== "" ? parseFloat(lvVal) : null,
    preferUnplayed: $("trPreferUnplayed").checked,
    b50: state.rawB50,
    playedHistory: state.playedHistory,
  };

  try {
    const res = await fetch("/maimai/api/trainer/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok) return;
    const data = await res.json();
    state.trainer.planData = data;
    state.trainer.selectedSkill = data.selectedSkill.name;
    renderTrainerView();
  } catch (e) {
    console.error("Failed to load trainer plan", e);
  }
}

function renderTrainerView() {
  const data = state.trainer.planData;
  if (!data) return;
  const an = data.analysis;
  const sel = data.selectedSkill;

  $("trHeadlineSub").textContent = an.hasPlayerB50
    ? `Chẩn đoán trên B50 (Level nền ${data.baseLevel.toFixed(1)} · ${an.playedHistoryCount} bài đã ghi nhận). Bấm vào bất kỳ kỹ năng nào để mở giáo trình 3 chặng.`
    : `Chưa nạp B50 — đang hiển thị giáo trình chuẩn ở Level nền ${data.baseLevel.toFixed(1)}. Nạp B50 hoặc SEGA NET để tự động phát hiện điểm yếu của bạn!`;

  // Quick Focus Strip
  const focusHtml = [];
  if (an.weaknesses?.length) {
    focusHtml.push(`<span><strong>Ưu tiên khắc phục:</strong></span>`);
    an.weaknesses.forEach((w) => {
      focusHtml.push(
        `<button type="button" class="pill pill-magenta" style="cursor:pointer;" data-trfocus="${escapeHtml(w)}">${escapeHtml(w)}</button>`
      );
    });
  }
  if (an.strengths?.length) {
    focusHtml.push(`<span style="margin-left:8px;"><strong>Sở trường:</strong></span>`);
    an.strengths.forEach((s) => {
      focusHtml.push(
        `<button type="button" class="pill pill-cyan" style="cursor:pointer;" data-trfocus="${escapeHtml(s)}">${escapeHtml(s)}</button>`
      );
    });
  }
  $("trQuickFocus").innerHTML = focusHtml.join("");
  $("trQuickFocus")
    .querySelectorAll("[data-trfocus]")
    .forEach((btn) => {
      btn.addEventListener("click", () => loadTrainerPlan(btn.dataset.trfocus));
    });

  // 19-Skill Matrix
  $("trSkillMatrix").innerHTML = (an.skills || [])
    .map((s) => {
      const active = s.name === sel.name;
      const deltaStr =
        s.historyCount > 0
          ? `${s.perfDelta >= 0 ? "+" : ""}${s.perfDelta.toFixed(2)}%`
          : `${s.catalogInBand} bài`;
      return `
        <button type="button" class="tr-skill-tile ${active ? "active" : ""}" data-trskill="${escapeHtml(s.name)}">
          <div class="tr-tile-top">
            <span class="tr-tile-name">${escapeHtml(s.name)}</span>
            <span class="tr-tile-score">${s.score}</span>
          </div>
          <div class="tr-tile-bar"><div class="tr-tile-fill tr-fill-${escapeHtml(s.status)}" style="width:${s.score}%"></div></div>
          <div class="tr-tile-meta">
            <span>${escapeHtml(s.statusLabel)}</span>
            <span style="font-family:'JetBrains Mono'">${deltaStr}</span>
          </div>
        </button>
      `;
    })
    .join("");

  $("trSkillMatrix")
    .querySelectorAll("[data-trskill]")
    .forEach((btn) => {
      btn.addEventListener("click", () => loadTrainerPlan(btn.dataset.trskill));
    });

  // Active Skill Banner & 3-Stage Ladder
  $("trPlanSection").classList.remove("hidden");
  $("trSelectedName").textContent = sel.name;
  $("trSelectedJa").textContent = sel.nameJa || "";
  const stPill = $("trSelectedStatus");
  stPill.textContent = sel.stats?.statusLabel || "Giáo trình";
  stPill.className = `pill ${sel.stats?.status === "weak" ? "pill-magenta" : sel.stats?.status === "strong" ? "pill-cyan" : "pill-gold"}`;
  $("trSelectedTip").textContent = sel.tip || "";

  const allDrills = data.stages.flatMap((st) => st.charts);
  const doneCnt = allDrills.filter((c) => state.trainer.doneDrills.has(c.sheetId)).length;
  $("trProgText").textContent = `${doneCnt} / ${allDrills.length} bài hoàn thành`;
  $("trProgFill").style.width =
    `${allDrills.length ? Math.round((doneCnt / allDrills.length) * 100) : 0}%`;

  $("trStagesContainer").innerHTML = (data.stages || [])
    .map(
      (st) => `
      <div class="panel tr-stage-panel">
        <div class="tr-stage-head">
          <div>
            <div class="panel-title">${escapeHtml(st.title)}</div>
            <div class="t-turn-sub">${escapeHtml(st.subtitle)}</div>
          </div>
          <span class="lv-pill">Lv ${st.lvRange[0].toFixed(1)} – ${st.lvRange[1].toFixed(1)}</span>
        </div>

        <div class="tr-stage-grid">
          ${
            st.charts.length
              ? st.charts
                  .map((c) => {
                    const isDone = state.trainer.doneDrills.has(c.sheetId);
                    const pbStr = c.playInfo
                      ? `PB: ${c.playInfo.achievementRate.toFixed(2)}%`
                      : c.predictedAch
                        ? `Dự đoán: ${c.predictedAch}%`
                        : "Chưa chơi";
                    return `
                  <article class="chart-card tr-drill-card ${isDone ? "is-done" : ""}" data-drillsheet="${escapeHtml(c.sheetId)}">
                    <div class="card-top">
                      <div class="cover-wrap" style="width:70px;height:70px;">
                        <img src="${escapeHtml(c.coverUrl)}" alt="${escapeHtml(c.title)}" loading="lazy" data-fallback-opacity="0.15" />
                        <span class="type-badge type-${escapeHtml(c.type)}">${escapeHtml(c.type)}</span>
                      </div>
                      <div class="card-head-info">
                        <div class="card-badges">
                          <span class="diff-pill diff-${escapeHtml(c.difficulty)}">${diffLabel(c.difficulty)}</span>
                          <span class="lv-pill">${c.internalLevelValue.toFixed(1)}</span>
                          ${c.pool === "b15" ? `<span class="pool-pill-b15">B15</span>` : ""}
                        </div>
                        <div class="card-title" title="${escapeHtml(c.title)}">${escapeHtml(c.title)}</div>
                        <div class="card-meta-line">
                          <span>${Math.round(c.bpm || 0)} BPM</span>
                          <span>· Tap ${c.noteSummary.tapPct}% · Slide ${c.noteSummary.slidePct}% · Brk ${c.noteSummary.breakCount}</span>
                        </div>
                      </div>
                    </div>

                    <div class="tr-drill-footer">
                      <div style="font-size:11.5px;font-family:'JetBrains Mono';">
                        <div style="color:var(--text-dim)">${pbStr}</div>
                        <div style="color:var(--blue-hover);font-weight:800;">Mục tiêu: ≥ ${c.goalAch.toFixed(2)}% (${c.goalRank})</div>
                      </div>
                      <button type="button" class="btn-drill-done ${isDone ? "done" : ""}" data-toggledrill="${escapeHtml(c.sheetId)}">
                        ${isDone ? "✓ Đã xong" : "Đánh dấu xong"}
                      </button>
                    </div>
                  </article>
                `;
                  })
                  .join("")
              : `<div class="t-turn-sub">Không có chart gắn tag "${escapeHtml(sel.name)}" trong dải Lv ${st.lvRange[0].toFixed(1)}–${st.lvRange[1].toFixed(1)}.</div>`
          }
        </div>
      </div>
    `
    )
    .join("");

  $("trStagesContainer")
    .querySelectorAll(".tr-drill-card")
    .forEach((card) => {
      card.addEventListener("click", (e) => {
        if (e.target.closest("[data-toggledrill]")) return;
        openChartModal(card.dataset.drillsheet);
      });
    });

  $("trStagesContainer")
    .querySelectorAll("[data-toggledrill]")
    .forEach((btn) => {
      btn.addEventListener("click", (e) => {
        e.stopPropagation();
        const sid = btn.dataset.toggledrill;
        if (state.trainer.doneDrills.has(sid)) state.trainer.doneDrills.delete(sid);
        else state.trainer.doneDrills.add(sid);
        saveTrainerDoneSet(state.trainer.doneDrills);
        renderTrainerView();
      });
    });
}

// ── Chart Detail & Model Benchmark Modals ──────────────────────────────────
async function openChartModal(sheetId) {
  const modal = $("chartModal");
  const body = $("chartModalBody");
  modal.classList.remove("hidden");
  body.innerHTML = `<div style="padding:30px;text-align:center;color:#94a3b8">Đang tải thông tin chart...</div>`;

  try {
    const res = await fetch(`/maimai/api/chart/${encodeURIComponent(sheetId)}`);
    if (!res.ok) throw new Error("Không tìm thấy thông tin chart.");
    const c = await res.json();
    const nc = c.noteCounts || {};

    body.innerHTML = `
      <div class="modal-chart-head">
        <img class="modal-cover" src="${escapeHtml(c.coverUrl)}" alt="${escapeHtml(c.title)}" />
        <div style="min-width:0;flex:1;">
          <div class="card-badges" style="margin-bottom:6px;">
            <span class="diff-pill diff-${escapeHtml(c.difficulty)}">${diffLabel(c.difficulty)}</span>
            <span class="lv-pill">Lv ${c.internalLevelValue.toFixed(1)} (${escapeHtml(c.level)})</span>
            <span class="pill pill-cyan">${escapeHtml(c.type.toUpperCase())}</span>
            ${!c.inParquet ? `<span class="new-pill">COLD-START NEW CHART</span>` : `<span class="pill pill-gold">${c.playCount.toLocaleString()} plays in dataset</span>`}
          </div>
          <h2 style="margin:0 0 4px;font-size:20px;color:var(--text);">${escapeHtml(c.title)}</h2>
          <div style="color:var(--text-dim);font-size:13px;margin-bottom:6px;">${escapeHtml(c.artist)}</div>
          <div style="font-size:12px;color:var(--text-muted);display:flex;gap:12px;flex-wrap:wrap;">
            <span>Version: <strong style="color:var(--text)">${escapeHtml(c.version)}</strong></span>
            <span>BPM: <strong style="color:var(--text)">${Math.round(c.bpm || 0)}</strong></span>
            <span>Designer: <strong style="color:var(--text)">${escapeHtml(c.noteDesigner)}</strong></span>
            <span>Category: <strong style="color:var(--text)">${escapeHtml(c.category)}</strong></span>
          </div>
        </div>
      </div>

      <div class="subsection-label">Cấu trúc Note (Note Counts)</div>
      <div class="modal-note-grid">
        <div class="note-box"><div class="note-box-type">TAP</div><div class="note-box-val">${nc.tap || 0}</div></div>
        <div class="note-box"><div class="note-box-type">HOLD</div><div class="note-box-val">${nc.hold || 0}</div></div>
        <div class="note-box"><div class="note-box-type">SLIDE</div><div class="note-box-val">${nc.slide || 0}</div></div>
        <div class="note-box"><div class="note-box-type">TOUCH</div><div class="note-box-val">${nc.touch || 0}</div></div>
        <div class="note-box"><div class="note-box-type">BREAK</div><div class="note-box-val" style="color:var(--ochre)">${nc.break || 0}</div></div>
        <div class="note-box"><div class="note-box-type">TOTAL</div><div class="note-box-val" style="color:var(--blue-hover)">${nc.total || 0}</div></div>
      </div>

      ${(c.tags || []).length ? `<div class="subsection-label">Pattern &amp; Skillset Tags</div><div class="card-tags" style="margin-bottom:16px;">${c.tags.map((t) => `<span class="tag-chip tag-chip-match">${escapeHtml(t)}</span>`).join("")}</div>` : ""}

      <div class="subsection-label">6 Chart có Skillset tương đồng nhất (Hybrid V2 Space)</div>
      <div class="modal-sim-grid">
        ${(c.similarCharts || [])
          .map(
            (s) => `
          <div class="b50-mini-card" data-simsheet="${escapeHtml(s.sheetId)}" style="cursor:pointer;">
            <img class="b50-mini-cover" src="${escapeHtml(s.coverUrl)}" alt="" />
            <div class="b50-mini-info">
              <div class="b50-mini-title">${escapeHtml(s.title)}</div>
              <div class="b50-mini-sub">
                <span class="diff-pill diff-${escapeHtml(s.difficulty)}">${diffLabel(s.difficulty)}</span>
                <span>${s.internalLevelValue.toFixed(1)}</span>
                <span style="color:var(--sage)">${s.sim}%</span>
              </div>
            </div>
          </div>
        `
          )
          .join("")}
      </div>
    `;

    body.querySelectorAll("[data-simsheet]").forEach((el) => {
      el.addEventListener("click", () => openChartModal(el.dataset.simsheet));
    });
  } catch (e) {
    body.innerHTML = `<div class="alert-error">${escapeHtml(e.message)}</div>`;
  }
}

function openModelModal() {
  const modal = $("modelModal");
  const body = $("modelModalBody");
  modal.classList.remove("hidden");
  const rep = state.meta?.modelReport;
  if (!rep) {
    body.innerHTML = `<p>Chưa tải được thông tin mô hình.</p>`;
    return;
  }
  const v1 = rep.v1Baseline || {},
    v2 = rep.v2Benchmark || {},
    cs = rep.coldStartBridgeMetrics || {};

  body.innerHTML = `
    <h2 style="margin:0 0 6px;font-size:19px;">Kiến trúc &amp; Benchmark Model V2 vs V1</h2>
    <p class="modal-sub">
      Version 2 thay thế MultVAE bằng <strong>Popularity-Damped EASE<sup>R</sup> + TruncatedSVD + Bidirectional Cold-Start Bridge</strong>.
    </p>
    <table class="bench-table">
      <thead><tr><th>Tiêu chí</th><th>Version 1 (MultVAE)</th><th>Version 2 (Hybrid EASE<sup>R</sup>)</th></tr></thead>
      <tbody>
        <tr><td>Số chart hỗ trợ</td><td>~4,981 (chỉ parquet cũ)</td><td class="bench-win">${(rep.catalogCharts || 0).toLocaleString()} (${(rep.coldStartNewCharts || 0).toLocaleString()} chart mới!)</td></tr>
        <tr><td>Định dạng input</td><td>Chỉ legacy <code>__dxrt__</code></td><td class="bench-win">SEGA DX NET + <code>dsht_...</code> + Legacy</td></tr>
        <tr><td>NDCG@10</td><td>${v1["ndcg@10"] ?? "-"}</td><td class="bench-win">${v2["ndcg@10"] ?? "-"}</td></tr>
        <tr><td>NDCG@50 / Recall@50</td><td>${v1["ndcg@50"] ?? "-"} / ${v1["recall@50"] ?? "-"}</td><td class="bench-win">${v2["ndcg@50"] ?? "-"} / ${v2["recall@50"] ?? "-"}</td></tr>
        <tr><td>Cold-Start (747 chart ẩn)</td><td>0%</td><td class="bench-win">Cosine ${cs.mean_cosine ?? "-"} · Top-50 Hit ${((cs.top50_hit || 0) * 100).toFixed(1)}%</td></tr>
      </tbody>
    </table>
  `;
}

// ── Event Wiring ───────────────────────────────────────────────────────────
function bindEvents() {
  // Main Nav
  document.querySelectorAll("#mainNav .nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchMainView(btn.dataset.view));
  });
  document.querySelectorAll("#rouletteSubTabs .subview-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchRouletteSubView(btn.dataset.subview));
  });
  $("btnGoRouletteFromBanner").addEventListener("click", () => switchMainView("roulette"));

  // Upload & Demo
  $("btnDemoHero").addEventListener("click", runDemo);
  $("btnDemoTop").addEventListener("click", () => {
    switchMainView("recommender");
    runDemo();
  });
  $("fileInputHero").addEventListener("change", (e) => handleFileUpload(e.target.files[0]));
  $("fileInputTop").addEventListener("change", (e) => handleFileUpload(e.target.files[0]));

  const dz = $("dropZone");
  ["dragenter", "dragover"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    dz.addEventListener(ev, (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
    })
  );
  dz.addEventListener("drop", (e) => {
    const f = e.dataTransfer?.files?.[0];
    if (f) handleFileUpload(f);
  });

  $("btnTogglePaste").addEventListener("click", () => $("pasteBox").classList.toggle("hidden"));
  $("btnCancelPaste").addEventListener("click", () => $("pasteBox").classList.add("hidden"));
  $("btnSubmitPaste").addEventListener("click", async () => {
    try {
      await applyImportedJson(JSON.parse($("pasteInput").value.trim()));
    } catch (e) {
      showError("JSON không hợp lệ: " + e.message);
    }
  });

  // Recommender Filters
  document.querySelectorAll("#poolTabs .pool-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filters.pool = btn.dataset.pool;
      syncFilterControlsUI();
      runRecommend(false);
    });
  });
  document.querySelectorAll("#modeSegmented .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.filters.mode = btn.dataset.mode;
      syncFilterControlsUI();
      runRecommend(false);
    });
  });
  $("serverSelect").addEventListener("change", (e) => {
    state.filters.server = e.target.value;
    runRecommend(false);
  });

  let lvTimer = null;
  const onLvChange = () => {
    clearTimeout(lvTimer);
    lvTimer = setTimeout(() => {
      state.filters.levelMin = $("lvMin").value;
      state.filters.levelMax = $("lvMax").value;
      runRecommend(false);
    }, 350);
  };
  $("lvMin").addEventListener("input", onLvChange);
  $("lvMax").addEventListener("input", onLvChange);

  let searchTimer = null;
  $("searchInput").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.filters.search = e.target.value;
      runRecommend(false);
    }, 280);
  });

  document.querySelectorAll("#diffChips .dchip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const d = btn.dataset.diff;
      if (state.filters.difficulties.has(d)) state.filters.difficulties.delete(d);
      else state.filters.difficulties.add(d);
      syncFilterControlsUI();
      runRecommend(false);
    });
  });

  $("chkPositiveOnly").addEventListener("change", (e) => {
    state.filters.onlyPositiveDelta = e.target.checked;
    runRecommend(false);
  });
  $("btnToggleTagFilter").addEventListener("click", () =>
    $("tagFilterDrawer").classList.toggle("hidden")
  );
  $("btnResetFilters").addEventListener("click", () => {
    resetFiltersState();
    runRecommend(false);
  });
  $("btnToggleB50").addEventListener("click", () => $("b50Drawer").classList.toggle("hidden"));
  document.querySelectorAll(".dtab").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.b50DrawerTab = btn.dataset.b50tab;
      document.querySelectorAll(".dtab").forEach((b) => b.classList.toggle("active", b === btn));
      if (state.lastResponse) renderB50Drawer(state.lastResponse.b50);
    });
  });

  // ── Roulette Events ──
  document.querySelectorAll("#rCountPills .cpill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#rCountPills .cpill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      $("rCountInput").value = btn.dataset.count;
    });
  });
  document.querySelectorAll("#rLvPresets .lvp-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document
        .querySelectorAll("#rLvPresets .lvp-btn")
        .forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      if (btn.id === "btnLvFromB50") {
        const stats = state.lastResponse?.player?.levelStats;
        if (stats) {
          $("rLvMin").value = Math.max(1, Number((stats.min - 0.3).toFixed(1)));
          $("rLvMax").value = Math.min(15, Number((stats.max + 0.3).toFixed(1)));
        } else {
          $("rLvMin").value = 12.5;
          $("rLvMax").value = 13.8;
        }
      } else {
        $("rLvMin").value = btn.dataset.min;
        $("rLvMax").value = btn.dataset.max;
      }
    });
  });
  document.querySelectorAll("#rDiffChips .dchip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const d = btn.dataset.diff;
      if (state.roulette.difficulties.has(d)) state.roulette.difficulties.delete(d);
      else state.roulette.difficulties.add(d);
      btn.classList.toggle("active", state.roulette.difficulties.has(d));
    });
  });
  document.querySelectorAll("#rTypeSeg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.roulette.chartType = btn.dataset.rtype;
      document
        .querySelectorAll("#rTypeSeg .seg-btn")
        .forEach((b) => b.classList.toggle("active", b === btn));
    });
  });
  $("btnRToggleTags").addEventListener("click", () => $("rTagDrawer").classList.toggle("hidden"));
  $("btnSpinRoulette").addEventListener("click", () => spinRoulette(false));
  $("btnRerollUnlocked").addEventListener("click", () => spinRoulette(true));
  $("btnUnlockAll").addEventListener("click", () => {
    state.roulette.lockedIds.clear();
    renderRouletteTracks();
  });
  $("btnCopyTracklist").addEventListener("click", () => {
    const lines = state.roulette.tracks.map(
      (t, i) =>
        `Track ${i + 1}: ${t.title} [${t.type.toUpperCase()} ${diffLabel(t.difficulty)} ${t.internalLevelValue.toFixed(1)}]`
    );
    copyTextFeedback($("btnCopyTracklist"), lines.join("\n"));
  });

  // ── Dan Simulator Events ──
  $("btnGenerateDan").addEventListener("click", generateDanCourse);
  $("btnDanAiSim").addEventListener("click", () => {
    const data = state.dan.currentCourse;
    if (!data) return;
    state.dan.judges = data.tracks.map((t) => ({
      great: t.aiSim.great,
      good: t.aiSim.good,
      miss: t.aiSim.miss,
    }));
    renderDanStage();
  });
  $("btnDanResetSim").addEventListener("click", () => {
    const data = state.dan.currentCourse;
    if (!data) return;
    state.dan.judges = data.tracks.map(() => ({ great: 0, good: 0, miss: 0 }));
    renderDanStage();
  });
  $("btnDanCopy").addEventListener("click", () => {
    const data = state.dan.currentCourse;
    if (!data) return;
    const header = `[maimai DX Dan] ${data.course.name} | LIFE ${data.course.life} (+${data.course.recovery})`;
    const lines = data.tracks.map(
      (t, i) =>
        `Track ${i + 1}${t.isBoss ? " (BOSS)" : ""}: ${t.title} [${t.type.toUpperCase()} ${diffLabel(t.difficulty)} ${t.internalLevelValue.toFixed(1)}]`
    );
    copyTextFeedback($("btnDanCopy"), [header, ...lines].join("\n"));
  });

  // ── SEGA Modal Events ──
  $("btnOpenSegaTop").addEventListener("click", () => openSegaModal("main"));
  $("btnOpenSegaHero").addEventListener("click", () => openSegaModal("main"));
  $("btnRouletteSyncSega").addEventListener("click", () => openSegaModal("main"));
  $("closeSegaModal").addEventListener("click", () => $("segaModal").classList.add("hidden"));
  $("segaModalBackdrop").addEventListener("click", () => $("segaModal").classList.add("hidden"));

  document.querySelectorAll("#segaAuthTabs .sega-tab").forEach((btn) => {
    btn.addEventListener("click", () => selectSegaTab(btn.dataset.segatab));
  });

  $("segaCredForm").addEventListener("submit", (e) => {
    e.preventDefault();
    submitSegaFetch(
      {
        authMode: "credentials",
        server: $("segaServerCred").value,
        segaId: $("segaIdInput").value,
        password: $("segaPassInput").value,
        aimeIdx: parseInt($("segaAimeIdx").value, 10) || 0,
        syncMode: $("segaSyncModeCred").value,
        fetchAllHistory: $("segaFetchAllCred").checked,
      },
      $("btnSegaCredSubmit")
    );
  });

  $("segaCookieForm").addEventListener("submit", (e) => {
    e.preventDefault();
    submitSegaFetch(
      {
        authMode: "cookie",
        server: $("segaServerCookie").value,
        clal: $("segaClalInput").value,
        userId: $("segaUserIdInput").value,
        rawCookie: $("segaRawCookieInput").value,
        syncMode: $("segaSyncModeCookie").value,
        fetchAllHistory: $("segaFetchAllCookie").checked,
      },
      $("btnSegaCookieSubmit")
    );
  });

  $("btnCopySegaScript").addEventListener("click", () => {
    copyTextFeedback($("btnCopySegaScript"), $("segaScriptBox").value);
  });

  $("btnImportSegaJson").addEventListener("click", async () => {
    try {
      const parsed = JSON.parse($("segaImportedJson").value.trim());
      if (state.segaModalTarget === "tournamentA" || state.segaModalTarget === "tournamentB") {
        const slot =
          state.segaModalTarget === "tournamentA"
            ? state.tournament.playerA
            : state.tournament.playerB;
        slot.b50 = parsed.b50 || parsed;
        slot.history = parsed.allHistory || null;
        slot.label = `Imported · ${slot.b50.length} B50`;
        renderTournamentPlayerCards();
      } else {
        await applyImportedJson(parsed);
      }
      showSegaModalMsg("success", "Đã nhập dữ liệu JSON từ maimai DX NET thành công!");
      setTimeout(() => $("segaModal").classList.add("hidden"), 900);
    } catch (e) {
      showSegaModalMsg("error", "JSON không hợp lệ: " + e.message);
    }
  });

  // ── Tournament Mode 1v1 Events ──
  $("btnTSegaA").addEventListener("click", () => openSegaModal("tournamentA"));
  $("btnTSegaB").addEventListener("click", () => openSegaModal("tournamentB"));
  $("tFileA").addEventListener("change", (e) => handleTourneyFile("A", e.target.files[0]));
  $("tFileB").addEventListener("change", (e) => handleTourneyFile("B", e.target.files[0]));

  $("btnTUseCurrentA").addEventListener("click", async () => {
    if (!state.rawB50) {
      // Load demo cleanly if nothing loaded yet
      const res = await fetch("/maimai/api/demo?topK=5");
      if (res.ok) {
        const d = await res.json();
        state.rawB50 = d.rawB50;
      }
    }
    const pa = state.tournament.playerA;
    pa.b50 = state.rawB50;
    pa.history = state.playedHistory;
    pa.sessionId = state.segaSessionId;
    pa.cacheKey = state.segaCacheKey;
    pa.server = state.segaServer || "intl";
    if (state.segaProfile?.playerName) {
      pa.name = state.segaProfile.playerName;
      $("tNameA").value = pa.name;
    }
    pa.label = pa.sessionId
      ? `SEGA Live · ${(pa.history || pa.b50 || []).length} bài`
      : `B50 · ${(pa.b50 || []).length} chart`;
    renderTournamentPlayerCards();
  });

  $("btnTDemoB").addEventListener("click", async () => {
    const res = await fetch("/maimai/api/demo?topK=5");
    if (!res.ok) return;
    const d = await res.json();
    const pb = state.tournament.playerB;
    pb.b50 = d.rawB50;
    pb.history = null;
    pb.label = `Demo B50 · ${d.rawB50.length} chart`;
    renderTournamentPlayerCards();
  });

  document.querySelectorAll("#tPoolSizeSeg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.tournament.poolSize = parseInt(btn.dataset.psize, 10);
      document
        .querySelectorAll("#tPoolSizeSeg .seg-btn")
        .forEach((b) => b.classList.toggle("active", b === btn));
    });
  });
  document.querySelectorAll("#tBestOfSeg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.tournament.matchFormat = btn.dataset.format;
      document
        .querySelectorAll("#tBestOfSeg .seg-btn")
        .forEach((b) => b.classList.toggle("active", b === btn));
    });
  });
  document.querySelectorAll("#tDiffChips .dchip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const d = btn.dataset.diff;
      if (state.tournament.difficulties.has(d)) state.tournament.difficulties.delete(d);
      else state.tournament.difficulties.add(d);
      btn.classList.toggle("active", state.tournament.difficulties.has(d));
    });
  });
  $("btnTCoinFlip").addEventListener("click", () => {
    const pick = Math.random() < 0.5 ? "A" : "B";
    $("tFirstPlayer").value = pick;
    const name = pick === "A" ? $("tNameA").value || "Player A" : $("tNameB").value || "Player B";
    $("btnTCoinFlip").textContent = `Kết quả: ${name}`;
    setTimeout(() => {
      $("btnTCoinFlip").textContent = "Tung đồng xu";
    }, 2200);
  });
  $("tBlindPool").addEventListener("change", () => renderTournamentDraftAndMatch());
  $("btnGenerateTourney").addEventListener("click", generateTournamentPool);
  $("btnTUndo").addEventListener("click", () => {
    if (state.tournament.draftActions.length > 0) {
      state.tournament.draftActions.pop();
      renderTournamentDraftAndMatch();
    }
  });
  $("btnTResetDraft").addEventListener("click", () => {
    state.tournament.draftActions = [];
    state.tournament.matchScores = {};
    renderTournamentDraftAndMatch();
  });
  document.querySelectorAll("#tScoreRuleSeg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.tournament.scoreRule = btn.dataset.srule;
      document
        .querySelectorAll("#tScoreRuleSeg .seg-btn")
        .forEach((b) => b.classList.toggle("active", b === btn));
      const ds = getTournamentDraftState();
      if (ds?.isComplete) renderTournamentMatchBoard(ds.pickedOrdered);
    });
  });
  $("btnTCheckSega").addEventListener("click", checkTournamentScoresFromSega);

  // ── Skillset Trainer Events ──
  $("btnTrRefresh").addEventListener("click", () => loadTrainerPlan(state.trainer.selectedSkill));
  $("trServer").addEventListener("change", () => loadTrainerPlan(state.trainer.selectedSkill));
  $("trPreferUnplayed").addEventListener("change", () =>
    loadTrainerPlan(state.trainer.selectedSkill)
  );

  // Modals
  $("btnModelInfo").addEventListener("click", openModelModal);
  $("closeChartModal").addEventListener("click", () => $("chartModal").classList.add("hidden"));
  $("chartModalBackdrop").addEventListener("click", () => $("chartModal").classList.add("hidden"));
  $("closeModelModal").addEventListener("click", () => $("modelModal").classList.add("hidden"));
  $("modelModalBackdrop").addEventListener("click", () => $("modelModal").classList.add("hidden"));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      $("chartModal").classList.add("hidden");
      $("modelModal").classList.add("hidden");
      $("segaModal").classList.add("hidden");
    }
  });
}

// Init
bindEvents();
fetchMeta();
