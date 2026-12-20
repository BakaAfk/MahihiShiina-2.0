(() => {
  const state = {
    csrfToken: "",
    user: null,
    meta: { text_channels: [], voice_channels: [], roles: [], members: [] },
    config: null,
    dirtyPatch: {},
    logs: {
      category: "all",
      level: "all",
      source: "all",
      channel_id: "all",
      search: "",
      date_from: "",
      date_to: "",
      page: 1,
      page_size: 40,
      items: [],
      total_pages: 1,
      timer: null,
    },
    autoReply: {
      enabled: true,
      default_cooldown_sec: 5,
      ignored_channel_ids: [],
      rules: [],
      search: "",
    },
    activeTab: "config",
  };

  const FEATURE_LABELS = {
    economy: "Hệ thống Economy (Activity Rewards & Ví)",
    cultivation: "Tu Luyện & Khí Vận (/khivan)",
    stories: "Hệ thống Câu Chuyện ORV & Chòm Sao (/story)",
    pets: "Hệ thống Linh Thú Đồng Hành (/pet)",
    casino_pve: "Casino PvE (Blackjack, Slots, Tài Xỉu, Mines...)",
    casino_pvp: "Casino PvP (/tok, Duel, Russian Roulette, Tài Xỉu Pot)",
    pve_tower: "Trấn Yêu Tháp (PvE RPG & Hung Thú)",
    logging_db: "Lưu Audit Logs vào SQLite (logs.db)",
    logging_discord: "Gửi Embed Logs lên kênh Discord",
    member_counter: "Kênh tự động đếm Online/Offline/Idle/DND",
    poketwo_ping: "Tự động ping Role khi Poketwo Spawn",
    hex_decode: "Tự động giải mã chuỗi Hex",
    karuta_filter: "Ghi nhận kỷ lục Karuta tự động",
    truong_filter: "Bộ đếm từ khóa 'chửi trường'",
    wispbyte_reminder: "Nhắc check-in Wispbyte chu kỳ 14 ngày",
    auto_reply: "Bot tự động trả lời theo hành động (Auto-Reply)",
  };

  const AR_ACTION_LABELS = {
    message: "Gửi tin nhắn",
    reaction: "Thả Reaction",
    member_join: "Vào Server",
    voice_join: "Vào kênh Voice",
  };

  const AR_MATCH_LABELS = {
    contains: "Chứa",
    exact: "Chính xác",
    word: "Nguyên từ",
    starts_with: "Bắt đầu",
    ends_with: "Kết thúc",
    regex: "Regex",
  };

  const AR_REPLY_LABELS = {
    reply: "Reply",
    send: "Gửi kênh",
    react: "Thả Emoji",
    dm: "Nhắn DM",
  };

  const GAME_LABELS = {
    blackjack: "Blackjack (/bj)",
    slots: "Slots Machine (/slots)",
    taixiu: "Tài Xỉu Live 24/7 PvE & PvP (/taixiu)",
    coinflip: "Coinflip (/cf)",
    dice: "Xí ngầu (/dice)",
    mines: "Mines 4x4 (/mines)",
    tok: "Tower of Karma (/tok)",
    duel: "PvP Duel 1v1 (/duel)",
    russian_roulette: "Russian Roulette (/rr)",
  };

  const LOG_CAT_LABELS = {
    message: "Tin nhắn (Sửa / Xóa / Bulk)",
    member: "Thành viên (Join / Leave / Role / Nick / Avatar)",
    moderation: "Moderation (Ban / Kick / Mute / Clear / Timeout)",
    voice: "Voice (Join / Leave / Move / Server Mute)",
    server: "Cấu trúc Server (Channel / Role)",
    economy: "Economy & Casino (Thắng lớn / Pay / Shop / Admin)",
    config: "Cấu hình & Đăng nhập Admin",
    system: "Hệ thống & Lỗi Bot",
  };

  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtNum(n) {
    return Number(n || 0).toLocaleString("vi-VN");
  }

  function fmtVnTime(ts) {
    if (!ts) return "-";
    try {
      return new Date(Number(ts) * 1000).toLocaleString("vi-VN", {
        timeZone: "Asia/Ho_Chi_Minh",
        hour12: false,
      });
    } catch {
      return String(ts);
    }
  }

  function showToast(msg, type = "info") {
    const el = document.createElement("div");
    el.className = `toast ${type === "success" ? "toast-success" : type === "error" ? "toast-error" : ""}`;
    el.textContent = msg;
    $("toastContainer").appendChild(el);
    setTimeout(() => el.remove(), 3500);
  }

  async function apiFetch(url, options = {}) {
    const headers = Object.assign({ Accept: "application/json" }, options.headers || {});
    if (options.body && typeof options.body === "object" && !(options.body instanceof FormData)) {
      headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(options.body);
    }
    if (options.method && options.method !== "GET" && state.csrfToken) {
      headers["X-CSRF-Token"] = state.csrfToken;
    }
    const resp = await fetch(url, { credentials: "same-origin", ...options, headers });
    const data = await resp.json().catch(() => ({}));
    if (resp.status === 401 && url !== "/api/admin/auth/otp") {
      showLoginView("Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.");
      throw new Error(data.error || "Unauthorized");
    }
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  function getNested(obj, path) {
    return path.split(".").reduce((acc, part) => (acc && acc[part] !== undefined ? acc[part] : undefined), obj);
  }

  // --- Auth & Boot ---

  function showLoginView(errMsg = "") {
    $("adminApp").hidden = true;
    $("loginView").hidden = false;
    if (state.logs.timer) {
      clearInterval(state.logs.timer);
      state.logs.timer = null;
    }
    const errBox = $("loginError");
    if (errMsg) {
      errBox.textContent = errMsg;
      errBox.hidden = false;
    } else {
      errBox.hidden = true;
    }
  }

  async function boot() {
    const params = new URLSearchParams(window.location.search);
    const errCode = params.get("error");
    const errMap = {
      invalid_magic: "Magic Link không hợp lệ hoặc đã hết hạn / đã được sử dụng.",
      forbidden: "Tài khoản Discord của bạn không có quyền Admin trên server này.",
      oauth_disabled: "Discord OAuth2 chưa được cấu hình trên server. Hãy dùng mã OTP / Magic Link qua /admin login.",
      oauth_state: "Lỗi xác thực OAuth2 state. Vui lòng thử lại.",
      oauth_failed: "Không thể hoàn tất đăng nhập Discord OAuth2.",
    };

    try {
      const me = await apiFetch("/api/admin/me");
      if (me.server_name) {
        $("loginServerName").textContent = me.server_name;
        $("adminServerName").textContent = `${me.server_name} — Admin`;
      }
      if (me.server_icon) {
        $("adminServerIcon").src = me.server_icon;
        $("adminServerIcon").hidden = false;
      }
      $("oauthSection").hidden = !me.oauth_enabled;

      if (!me.authenticated) {
        showLoginView(errMap[errCode] || "");
        return;
      }

      if (errCode) {
        window.history.replaceState({}, "", "/admin");
      }

      state.csrfToken = me.csrf_token || "";
      state.user = me.user;
      renderUserHeader();
      $("loginView").hidden = true;
      $("adminApp").hidden = false;

      await loadAllAdminData();
    } catch (err) {
      showLoginView(`Không thể kết nối máy chủ: ${err.message}`);
    }
  }

  function renderUserHeader() {
    const u = state.user;
    if (!u) return;
    $("adminUserName").textContent = u.display_name || u.username;
    $("adminAuthMethod").textContent = (u.auth_method || "otp").toUpperCase();
    $("adminRoleBadge").textContent = u.is_owner ? "Bot Owner" : "Server Admin";
    $("adminWelcome").textContent = `Xin chào ${u.display_name} • Phiên hết hạn lúc ${fmtVnTime(u.expires_at)}`;
    if (u.avatar_url) {
      $("adminUserAvatar").src = u.avatar_url;
      $("adminUserAvatar").hidden = false;
    }
  }

  async function loadAllAdminData() {
    const [meta, cfgRes] = await Promise.all([
      apiFetch("/api/admin/discord-meta"),
      apiFetch("/api/admin/config"),
    ]);
    state.meta = meta;
    state.config = cfgRes.config;
    state.dirtyPatch = {};
    renderDynamicPickers();
    populateConfigForm();
    populateLogChannelFilter();
    populateEconomySelectors();
    populateAutoReplySelectors();
    await Promise.all([loadLogs(true), loadEconomyOverview(), loadAutoReplies()]);
    startLogsAutoRefresh();
  }

  // --- Config UI ---

  function populateChannelSelect(selectEl, kind) {
    const allowNone = kind.endsWith("_opt");
    const isVoice = kind.startsWith("voice_");
    const list = isVoice ? state.meta.voice_channels : state.meta.text_channels;
    const opts = [];
    if (allowNone) {
      opts.push('<option value="0">(Dùng mặc định / Tắt riêng)</option>');
    } else {
      opts.push('<option value="0">-- Chưa chọn --</option>');
    }
    for (const ch of list) {
      opts.push(`<option value="${esc(ch.id)}">#${esc(ch.name)} (${esc(ch.category)})</option>`);
    }
    selectEl.innerHTML = opts.join("");
  }

  function populateRoleSelect(selectEl) {
    const opts = ['<option value="0">-- Chưa chọn --</option>'];
    for (const r of state.meta.roles) {
      opts.push(`<option value="${esc(r.id)}">@${esc(r.name)}</option>`);
    }
    selectEl.innerHTML = opts.join("");
  }

  function renderDynamicPickers() {
    document.querySelectorAll(".cfg-field").forEach((el) => {
      const kind = el.dataset.kind;
      if (kind === "text_channel" || kind === "text_channel_opt" || kind === "voice_channel") {
        populateChannelSelect(el, kind);
      } else if (kind === "role") {
        populateRoleSelect(el);
      }
    });

    // Feature Flags
    $("featureFlagsList").innerHTML = Object.entries(FEATURE_LABELS)
      .map(
        ([key, label]) => `
        <label class="switch-row">
          <span>${esc(label)}</span>
          <input type="checkbox" class="cfg-field" data-path="FEATURE_FLAGS.${esc(key)}" data-kind="bool" />
        </label>`
      )
      .join("");

    // Casino Games
    $("casinoGamesList").innerHTML = Object.entries(GAME_LABELS)
      .map(
        ([key, label]) => `
        <label class="switch-row">
          <span>${esc(label)}</span>
          <input type="checkbox" class="cfg-field" data-path="CASINO_CONFIG.games.${esc(key)}" data-kind="bool" />
        </label>`
      )
      .join("");

    // Log Categories
    $("logCategoriesList").innerHTML = Object.entries(LOG_CAT_LABELS)
      .map(
        ([key, label]) => `
        <label class="switch-row">
          <span>${esc(label)}</span>
          <input type="checkbox" class="cfg-field" data-path="LOGGING_CONFIG.categories.${esc(key)}" data-kind="bool" />
        </label>`
      )
      .join("");

    // Admin Roles Multi-Picker
    const roles = state.meta.roles.filter((r) => !r.managed);
    $("adminRolesPicker").innerHTML = roles.length
      ? roles
          .map(
            (r) => `
          <label class="role-chip-check">
            <input type="checkbox" class="admin-role-cb" value="${esc(r.id)}" />
            <span>@${esc(r.name)}</span>
          </label>`
          )
          .join("")
      : '<span class="muted">Không có role tùy chỉnh nào.</span>';

    // Multi-channel pickers (Casino allowed, Economy command allowed/blocked, Economy activity ignored, Logging ignored)
    const allChannels = [
      ...state.meta.text_channels.map((c) => ({ id: c.id, label: `#${c.name}` })),
      ...state.meta.voice_channels.map((c) => ({ id: c.id, label: `[VC] ${c.name}` })),
    ];
    const channelPickers = [
      { elId: "casinoChannelsPicker", path: "CASINO_CONFIG.allowed_channel_ids", list: state.meta.text_channels.map((c) => ({ id: c.id, label: `#${c.name}` })) },
      { elId: "ecoAllowedChannelsPicker", path: "ECONOMY_CONFIG.allowed_channel_ids", list: allChannels },
      { elId: "ecoBlockedChannelsPicker", path: "ECONOMY_CONFIG.blocked_channel_ids", list: allChannels },
      { elId: "ecoIgnoredChannelsPicker", path: "ECONOMY_CONFIG.ignored_channel_ids", list: allChannels },
      { elId: "pveAllowedChannelsPicker", path: "PVE_CONFIG.allowed_channel_ids", list: allChannels },
      { elId: "logIgnoredChannelsPicker", path: "LOGGING_CONFIG.ignored_channel_ids", list: allChannels },
    ];
    for (const picker of channelPickers) {
      const container = $(picker.elId);
      if (!container) continue;
      const knownIds = new Set(picker.list.map((ch) => String(ch.id)));
      const configuredIds = (getNested(state.config, picker.path) || []).map(String);
      const mergedList = [...picker.list];
      for (const extraId of configuredIds) {
        if (extraId && !knownIds.has(extraId)) {
          knownIds.add(extraId);
          mergedList.push({ id: extraId, label: `ID: ${extraId}` });
        }
      }
      container.innerHTML = mergedList.length
        ? mergedList
            .map(
              (ch) => `
            <label class="role-chip-check">
              <input type="checkbox" class="channel-list-cb" data-path="${esc(picker.path)}" value="${esc(ch.id)}" />
              <span>${esc(ch.label)}</span>
            </label>`
            )
            .join("")
        : '<span class="muted">Không có kênh nào.</span>';
    }

    bindConfigChangeListeners();
  }

  function populateConfigForm() {
    if (!state.config) return;
    document.querySelectorAll(".cfg-field").forEach((el) => {
      const path = el.dataset.path;
      const kind = el.dataset.kind;
      const val = getNested(state.config, path);
      if (kind === "bool") {
        el.checked = Boolean(val);
      } else if (kind === "str_list") {
        el.value = Array.isArray(val) ? val.join("\n") : "";
      } else if (kind === "text_channel" || kind === "text_channel_opt" || kind === "voice_channel" || kind === "role") {
        const strVal = String(val || "0");
        if (strVal !== "0" && !Array.from(el.options).some((o) => o.value === strVal)) {
          const opt = document.createElement("option");
          opt.value = strVal;
          opt.textContent = `ID: ${strVal} (Không thấy trong server)`;
          el.appendChild(opt);
        }
        el.value = strVal;
      } else {
        el.value = val !== undefined && val !== null ? String(val) : "";
      }
    });

    const adminRoleSet = new Set((state.config.ADMIN_ROLE_IDS || []).map(String));
    document.querySelectorAll(".admin-role-cb").forEach((cb) => {
      cb.checked = adminRoleSet.has(cb.value);
    });

    const channelSets = {
      "CASINO_CONFIG.allowed_channel_ids": new Set((getNested(state.config, "CASINO_CONFIG.allowed_channel_ids") || []).map(String)),
      "ECONOMY_CONFIG.allowed_channel_ids": new Set((getNested(state.config, "ECONOMY_CONFIG.allowed_channel_ids") || []).map(String)),
      "ECONOMY_CONFIG.blocked_channel_ids": new Set((getNested(state.config, "ECONOMY_CONFIG.blocked_channel_ids") || []).map(String)),
      "ECONOMY_CONFIG.ignored_channel_ids": new Set((getNested(state.config, "ECONOMY_CONFIG.ignored_channel_ids") || []).map(String)),
      "PVE_CONFIG.allowed_channel_ids": new Set((getNested(state.config, "PVE_CONFIG.allowed_channel_ids") || []).map(String)),
      "LOGGING_CONFIG.ignored_channel_ids": new Set((getNested(state.config, "LOGGING_CONFIG.ignored_channel_ids") || []).map(String)),
    };
    document.querySelectorAll(".channel-list-cb").forEach((cb) => {
      const set = channelSets[cb.dataset.path];
      cb.checked = set ? set.has(cb.value) : false;
    });

    updateSaveBar();
  }

  function readFieldValue(el) {
    const kind = el.dataset.kind;
    if (kind === "bool") return Boolean(el.checked);
    if (kind === "int") return Number.parseInt(el.value, 10);
    if (kind === "float") return Number.parseFloat(el.value);
    if (kind === "str_list") {
      return el.value
        .split("\n")
        .map((s) => s.trim())
        .filter(Boolean);
    }
    if (kind === "text_channel" || kind === "text_channel_opt" || kind === "voice_channel" || kind === "role") {
      // Keep 64-bit Discord Snowflake IDs as strings so JS never loses precision
      return String(el.value || "0");
    }
    return el.value.trim();
  }

  function bindConfigChangeListeners() {
    document.querySelectorAll(".cfg-field").forEach((el) => {
      if (el.dataset.bound === "1") return;
      el.dataset.bound = "1";
      const evt = el.type === "checkbox" || el.tagName === "SELECT" ? "change" : "input";
      el.addEventListener(evt, () => {
        state.dirtyPatch[el.dataset.path] = readFieldValue(el);
        updateSaveBar();
      });
    });

    document.querySelectorAll(".admin-role-cb").forEach((cb) => {
      if (cb.dataset.bound === "1") return;
      cb.dataset.bound = "1";
      cb.addEventListener("change", () => {
        const selected = Array.from(document.querySelectorAll(".admin-role-cb:checked")).map((c) => String(c.value));
        state.dirtyPatch["ADMIN_ROLE_IDS"] = selected;
        updateSaveBar();
      });
    });

    const oppositeEcoChannelPaths = {
      "ECONOMY_CONFIG.allowed_channel_ids": "ECONOMY_CONFIG.blocked_channel_ids",
      "ECONOMY_CONFIG.blocked_channel_ids": "ECONOMY_CONFIG.allowed_channel_ids",
    };

    document.querySelectorAll(".channel-list-cb").forEach((cb) => {
      if (cb.dataset.bound === "1") return;
      cb.dataset.bound = "1";
      cb.addEventListener("change", () => {
        const path = cb.dataset.path;
        const oppPath = oppositeEcoChannelPaths[path];
        if (cb.checked && oppPath) {
          let oppChanged = false;
          document
            .querySelectorAll(`.channel-list-cb[data-path="${CSS.escape(oppPath)}"]`)
            .forEach((other) => {
              if (other.value === cb.value && other.checked) {
                other.checked = false;
                oppChanged = true;
              }
            });
          if (oppChanged) {
            state.dirtyPatch[oppPath] = Array.from(
              document.querySelectorAll(`.channel-list-cb[data-path="${CSS.escape(oppPath)}"]:checked`)
            ).map((c) => String(c.value));
          }
        }
        const selected = Array.from(
          document.querySelectorAll(`.channel-list-cb[data-path="${CSS.escape(path)}"]:checked`)
        ).map((c) => String(c.value));
        state.dirtyPatch[path] = selected;
        updateSaveBar();
      });
    });
  }

  function updateSaveBar() {
    const count = Object.keys(state.dirtyPatch).length;
    $("saveBar").hidden = count === 0;
    $("dirtyCountText").textContent = `Bạn có ${count} thiết lập đã thay đổi chưa lưu.`;
  }

  async function saveConfig() {
    const keys = Object.keys(state.dirtyPatch);
    if (!keys.length) return;
    $("saveConfigBtn").disabled = true;
    try {
      const res = await apiFetch("/api/admin/config", {
        method: "PUT",
        body: state.dirtyPatch,
      });
      state.config = res.config;
      state.dirtyPatch = {};
      populateConfigForm();
      showToast(`Đã lưu thành công ${res.changes_count} thay đổi cấu hình!`, "success");
      loadLogs(true);
      loadAutoReplies();
    } catch (err) {
      showToast(`Lỗi lưu cấu hình: ${err.message}`, "error");
    } finally {
      $("saveConfigBtn").disabled = false;
    }
  }

  async function resetConfigSection() {
    const section = $("resetSectionSelect").value;
    if (!window.confirm(`Bạn chắc chắn muốn khôi phục mặc định nhóm "${section}"?`)) return;
    try {
      const res = await apiFetch("/api/admin/config/reset", {
        method: "POST",
        body: { section },
      });
      state.config = res.config;
      state.dirtyPatch = {};
      populateConfigForm();
      showToast(`Đã reset nhóm cấu hình ${section}.`, "success");
      loadLogs(true);
      loadAutoReplies();
    } catch (err) {
      showToast(`Lỗi reset: ${err.message}`, "error");
    }
  }

  // --- Logs & Audit ---

  function populateLogChannelFilter() {
    const sel = $("logChannelSelect");
    const opts = ['<option value="all">Mọi kênh</option>'];
    for (const ch of state.meta.text_channels) {
      opts.push(`<option value="${esc(ch.id)}">#${esc(ch.name)}</option>`);
    }
    for (const vc of state.meta.voice_channels) {
      opts.push(`<option value="${esc(vc.id)}">[VC] ${esc(vc.name)}</option>`);
    }
    sel.innerHTML = opts.join("");
  }

  function buildLogQueryParams(includePage = true) {
    const p = new URLSearchParams();
    if (state.logs.category !== "all") p.set("category", state.logs.category);
    if (state.logs.level !== "all") p.set("level", state.logs.level);
    if (state.logs.source !== "all") p.set("source", state.logs.source);
    if (state.logs.channel_id !== "all") p.set("channel_id", state.logs.channel_id);
    if (state.logs.search) p.set("search", state.logs.search);
    if (state.logs.date_from) p.set("date_from", state.logs.date_from);
    if (state.logs.date_to) p.set("date_to", state.logs.date_to);
    if (includePage) {
      p.set("page", String(state.logs.page));
      p.set("page_size", String(state.logs.page_size));
    }
    return p;
  }

  async function loadLogs(includeStats = false) {
    try {
      const params = buildLogQueryParams(true);
      const calls = [apiFetch(`/api/admin/logs?${params.toString()}`)];
      if (includeStats) calls.push(apiFetch("/api/admin/logs/stats?hours=24"));
      const [logRes, statsRes] = await Promise.all(calls);

      state.logs.items = logRes.items || [];
      state.logs.total_pages = logRes.total_pages || 1;
      renderLogsTable(logRes);
      if (statsRes) renderLogStats(statsRes);
    } catch (err) {
      showToast(`Lỗi tải logs: ${err.message}`, "error");
    }
  }

  function renderLogStats(s) {
    $("logKpi24h").textContent = fmtNum(s.total_window);
    $("logKpiTotal").textContent = `Tổng lưu trữ: ${fmtNum(s.total_all)} bản ghi`;
    $("logKpiMod").textContent = fmtNum(s.by_category?.moderation || 0);
    const warns = s.by_level?.warn || 0;
    const errs = s.by_level?.error || 0;
    $("logKpiWarnErr").textContent = fmtNum(warns + errs);
    $("logKpiErrSub").textContent = `Errors: ${fmtNum(errs)} • Warnings: ${fmtNum(warns)}`;
    $("logKpiAudit").textContent = fmtNum((s.by_category?.config || 0) + (s.by_category?.economy || 0));
  }

  function levelBadge(lvl) {
    if (lvl === "error") return '<span class="pill pill-red">ERROR</span>';
    if (lvl === "warn") return '<span class="pill pill-amber">WARN</span>';
    return '<span class="pill pill-green">INFO</span>';
  }

  function renderLogsTable(res) {
    const tbody = $("logsTableBody");
    const items = res.items || [];
    if (!items.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty-cell">Không tìm thấy bản ghi log phù hợp bộ lọc.</td></tr>';
    } else {
      tbody.innerHTML = items
        .map((item, idx) => {
          const actor = item.actor_name || item.actor_id || "-";
          const target = item.target_name || item.target_id ? ` → ${item.target_name || item.target_id}` : "";
          const ch = item.channel_name ? `#${item.channel_name}` : item.channel_id || "-";
          return `
            <tr class="clickable-row" data-log-idx="${idx}">
              <td style="white-space:nowrap;">${esc(fmtVnTime(item.created_at))}</td>
              <td><span class="pill pill-blue">${esc(item.category)}</span></td>
              <td>${levelBadge(item.level)}</td>
              <td><strong>${esc(actor)}</strong>${esc(target)}<div class="muted">${esc(item.source)}</div></td>
              <td>${esc(ch)}</td>
              <td><strong>${esc(item.title)}</strong><div class="muted">${esc(item.summary)}</div></td>
            </tr>`;
        })
        .join("");

      tbody.querySelectorAll(".clickable-row").forEach((tr) => {
        tr.addEventListener("click", () => {
          const idx = Number(tr.dataset.logIdx);
          openLogModal(state.logs.items[idx]);
        });
      });
    }

    $("logsPageInfo").textContent = `Trang ${res.page} / ${res.total_pages} (Tổng ${fmtNum(res.total)} bản ghi)`;
    $("logsPrevBtn").disabled = res.page <= 1;
    $("logsNextBtn").disabled = res.page >= res.total_pages;
  }

  function openLogModal(item) {
    if (!item) return;
    $("logModalTitle").textContent = `[#${item.id}] ${item.title}`;
    const d = item.details || {};
    let diffHtml = "";
    if (d.before !== undefined && d.after !== undefined) {
      diffHtml = `
        <div class="diff-box">
          <div class="diff-col"><strong>Trước</strong><div>${esc(typeof d.before === "object" ? JSON.stringify(d.before, null, 2) : d.before)}</div></div>
          <div class="diff-col"><strong>Sau</strong><div>${esc(typeof d.after === "object" ? JSON.stringify(d.after, null, 2) : d.after)}</div></div>
        </div>`;
    }
    const jumpHtml = d.jump_url
      ? `<div><a href="${esc(d.jump_url)}" target="_blank" rel="noopener noreferrer" class="link-subtle">Mở vị trí tin nhắn trên Discord ↗</a></div>`
      : "";

    $("logModalBody").innerHTML = `
      <div><strong>Thời gian:</strong> ${esc(fmtVnTime(item.created_at))} • <strong>Danh mục:</strong> ${esc(item.category)} (${esc(item.action)}) • <strong>Mức:</strong> ${esc(item.level)}</div>
      <div><strong>Thực hiện bởi:</strong> ${esc(item.actor_name || "-")} (${esc(item.actor_id || "-")}) • <strong>Đối tượng:</strong> ${esc(item.target_name || "-")} (${esc(item.target_id || "-")})</div>
      <div><strong>Kênh:</strong> ${esc(item.channel_name || "-")} (${esc(item.channel_id || "-")}) • <strong>Nguồn:</strong> ${esc(item.source)}</div>
      <div><strong>Tóm tắt:</strong> ${esc(item.summary)}</div>
      ${jumpHtml}
      ${diffHtml}
      <div><strong>Chi tiết JSON:</strong></div>
      <pre class="json-pre">${esc(JSON.stringify(item.details || {}, null, 2))}</pre>
    `;
    $("logModal").hidden = false;
  }

  function startLogsAutoRefresh() {
    if (state.logs.timer) clearInterval(state.logs.timer);
    state.logs.timer = setInterval(() => {
      if (state.activeTab === "logs" && $("logsAutoRefresh").checked && $("logModal").hidden) {
        loadLogs(true);
      }
    }, 15000);
  }

  // --- Economy & Shop ---

  function populateEconomySelectors() {
    const mSel = $("ecoMemberSelect");
    mSel.innerHTML =
      '<option value="">-- Chọn từ danh sách server --</option>' +
      state.meta.members.map((m) => `<option value="${esc(m.id)}">${esc(m.name)} (@${esc(m.username)})</option>`).join("");

    const rSel = $("shopRoleSelect");
    rSel.innerHTML =
      '<option value="">-- Chọn Role --</option>' +
      state.meta.roles
        .filter((r) => !r.managed)
        .map((r) => `<option value="${esc(r.id)}">@${esc(r.name)}</option>`)
        .join("");
  }

  async function loadEconomyOverview() {
    try {
      const data = await apiFetch("/api/admin/economy/overview");
      const s = data.summary || {};
      const sym = s.currency_symbol || "SC";
      $("ecoKpiSupply").textContent = `${fmtNum(s.total_supply)} ${sym}`;
      $("ecoKpiSplit").textContent = `Ví: ${fmtNum(s.total_wallet)} • Ngân hàng: ${fmtNum(s.total_bank)}`;
      $("ecoKpiWallets").textContent = fmtNum(s.wallet_count);
      $("ecoKpiActivity").textContent = `Từ Activity: ${fmtNum(s.total_activity_earned)} ${sym}`;
      $("ecoKpiGames").textContent = fmtNum(s.total_games);
      $("ecoKpiGames24h").textContent = `24h qua: ${fmtNum(s.matches_24h)} ván`;
      $("ecoKpiShop").textContent = fmtNum(s.shop_item_count);

      // Shop Table (inline editable name, description, price, stock, max_per_user)
      const items = data.shop_items || [];
      $("shopTableBody").innerHTML = items.length
        ? items
            .map(
              (it) => `
            <tr data-shop-row="${it.id}">
              <td>#${it.id}</td>
              <td>
                <input type="text" class="input-text shop-edit-name" value="${esc(it.name)}" maxlength="80" style="width:100%; min-width:170px; padding:5px 8px; margin-bottom:4px; font-weight:600;">
                <input type="text" class="input-text shop-edit-desc" value="${esc(it.description || "")}" maxlength="300" placeholder="Mô tả vật phẩm..." style="width:100%; min-width:170px; padding:4px 8px; font-size:12px; opacity:0.88;">
              </td>
              <td><span class="pill ${it.item_type === "role" ? "pill-blue" : "pill-gray"}">${esc(it.item_type)}</span></td>
              <td>
                <div style="display:flex; align-items:center; gap:6px;">
                  <input type="number" class="input-text shop-edit-price" min="1" value="${it.price}" style="width:110px; padding:5px 8px; font-weight:600;">
                  <span class="muted">${esc(sym)}</span>
                </div>
              </td>
              <td>
                <div style="display:flex; align-items:center; gap:6px; flex-wrap:nowrap;">
                  <input type="number" class="input-text shop-edit-stock" min="-1" value="${it.stock}" title="Kho (-1 = vô hạn)" style="width:70px; padding:5px 6px;">
                  <span class="muted">/</span>
                  <input type="number" class="input-text shop-edit-max" min="1" max="99" value="${it.max_per_user || 1}" title="Tối đa mỗi người" style="width:58px; padding:5px 6px;">
                </div>
              </td>
              <td>
                <div style="display:flex; gap:6px; flex-wrap:nowrap;">
                  <button type="button" class="btn btn-primary btn-sm shop-save-btn" data-id="${it.id}">Lưu</button>
                  <button type="button" class="btn btn-danger-soft btn-sm shop-del-btn" data-id="${it.id}">Xóa</button>
                </div>
              </td>
            </tr>`
            )
            .join("")
        : '<tr><td colspan="6" class="empty-cell">Cửa hàng chưa có vật phẩm nào.</td></tr>';

      document.querySelectorAll(".shop-save-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.id;
          const row = btn.closest("tr");
          if (!row) return;
          const payload = {
            name: row.querySelector(".shop-edit-name").value.trim(),
            description: row.querySelector(".shop-edit-desc").value.trim(),
            price: Number.parseInt(row.querySelector(".shop-edit-price").value || "0", 10),
            stock: Number.parseInt(row.querySelector(".shop-edit-stock").value || "-1", 10),
            max_per_user: Number.parseInt(row.querySelector(".shop-edit-max").value || "1", 10),
          };
          if (!payload.name || Number.isNaN(payload.price) || payload.price < 1) {
            showToast("Tên vật phẩm không được trống và giá phải >= 1.", "error");
            return;
          }
          btn.disabled = true;
          try {
            const res = await apiFetch(`/api/admin/economy/shop/${id}`, {
              method: "PATCH",
              body: payload,
            });
            showToast(`Đã lưu #${id} (${res.item.name} — ${fmtNum(res.item.price)} ${sym})!`, "success");
            loadEconomyOverview();
          } catch (err) {
            showToast(`Lỗi lưu Shop: ${err.message}`, "error");
          } finally {
            btn.disabled = false;
          }
        });
      });

      document.querySelectorAll("#shopTableBody input").forEach((inp) => {
        inp.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            const row = inp.closest("tr");
            const saveBtn = row && row.querySelector(".shop-save-btn");
            if (saveBtn) saveBtn.click();
          }
        });
      });

      document.querySelectorAll(".shop-del-btn").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const id = btn.dataset.id;
          if (!window.confirm(`Xóa vật phẩm #${id} khỏi cửa hàng?`)) return;
          try {
            await apiFetch(`/api/admin/economy/shop/${id}`, { method: "DELETE" });
            showToast(`Đã xóa vật phẩm #${id}.`, "success");
            loadEconomyOverview();
          } catch (err) {
            showToast(err.message, "error");
          }
        });
      });

      // Top Richest
      const top = data.top_wallets || [];
      $("ecoTopBody").innerHTML = top.length
        ? top
            .map((w, idx) => {
              const net = w.casino_net || 0;
              const cls = net >= 0 ? "text-success" : "text-danger";
              return `
              <tr>
                <td>#${idx + 1}</td>
                <td><strong>${esc(w.display_name)}</strong><div class="muted">${esc(w.user_id)}</div></td>
                <td>${fmtNum(w.balance)}</td>
                <td>${fmtNum(w.bank)}</td>
                <td><strong>${fmtNum(w.net_worth)}</strong></td>
                <td class="${cls}">${net >= 0 ? "+" : ""}${fmtNum(net)}</td>
              </tr>`;
            })
            .join("")
        : '<tr><td colspan="6" class="empty-cell">Chưa có dữ liệu ví.</td></tr>';

      // Recent TX
      const txs = data.recent_transactions || [];
      $("ecoTxBody").innerHTML = txs.length
        ? txs
            .map((tx) => {
              const cls = tx.delta >= 0 ? "text-success" : "text-danger";
              return `
              <tr>
                <td style="white-space:nowrap;">${esc(fmtVnTime(tx.created_at))}</td>
                <td>${esc(tx.display_name)}</td>
                <td><code>${esc(tx.source)}</code> <span class="muted">${esc(tx.tx_type)}</span></td>
                <td class="${cls}"><strong>${tx.delta >= 0 ? "+" : ""}${fmtNum(tx.delta)}</strong></td>
                <td>${fmtNum(tx.balance_after)}</td>
              </tr>`;
            })
            .join("")
        : '<tr><td colspan="5" class="empty-cell">Chưa có giao dịch.</td></tr>';
    } catch (err) {
      showToast(`Lỗi tải Economy: ${err.message}`, "error");
    }
  }

  // --- Auto-Reply & Admin Say ---

  function populateAutoReplySelectors() {
    const saySel = $("sayChannelSelect");
    if (saySel) {
      const opts = ['<option value="">-- Chọn kênh văn bản --</option>'];
      for (const ch of state.meta.text_channels) {
        opts.push(`<option value="${esc(ch.id)}">#${esc(ch.name)} (${esc(ch.category)})</option>`);
      }
      saySel.innerHTML = opts.join("");
    }

    const allChannels = [
      ...state.meta.text_channels.map((c) => ({ id: String(c.id), label: `#${c.name}` })),
      ...state.meta.voice_channels.map((c) => ({ id: String(c.id), label: `[VC] ${c.name}` })),
    ];

    const renderChannelChecks = (elId, cls) => {
      const el = $(elId);
      if (!el) return;
      el.innerHTML = allChannels.length
        ? allChannels
            .map(
              (ch) => `
            <label class="role-chip-check">
              <input type="checkbox" class="${cls}" value="${esc(ch.id)}" />
              <span>${esc(ch.label)}</span>
            </label>`
            )
            .join("")
        : '<span class="muted">Không có kênh nào.</span>';
    };
    renderChannelChecks("arGlobalIgnoredChannels", "ar-global-ignored-cb");
    renderChannelChecks("arRuleChannelsPicker", "ar-rule-ch-cb");

    const rolesEl = $("arRuleRolesPicker");
    if (rolesEl) {
      const roles = state.meta.roles.filter((r) => !r.managed);
      rolesEl.innerHTML = roles.length
        ? roles
            .map(
              (r) => `
            <label class="role-chip-check">
              <input type="checkbox" class="ar-rule-role-cb" value="${esc(r.id)}" />
              <span>@${esc(r.name)}</span>
            </label>`
            )
            .join("")
        : '<span class="muted">Không có role tùy chỉnh nào.</span>';
    }

    const memSel = $("arMemberQuickAdd");
    if (memSel) {
      memSel.innerHTML =
        '<option value="">-- Chọn để thêm User ID --</option>' +
        state.meta.members
          .map((m) => `<option value="${esc(m.id)}">${esc(m.name)} (@${esc(m.username)})</option>`)
          .join("");
    }
  }

  function updateAutoReplyFormVisibility() {
    const action = $("arActionType").value;
    const replyModeEl = $("arReplyMode");
    const isMsg = action === "message";
    const isReact = action === "reaction";

    $("arMatchModeField").hidden = !isMsg;
    $("arTriggerField").hidden = !isMsg && !isReact;
    $("arCaseWrap").hidden = !isMsg && !isReact;
    $("arAccentWrap").hidden = !isMsg;

    if (isMsg) {
      $("arTriggerLabel").textContent = "Từ khóa / Cụm từ kích hoạt";
      $("arTriggerInput").placeholder = "VD: implement chưa b";
      $("arTriggerInput").required = true;
    } else if (isReact) {
      $("arTriggerLabel").textContent = "Emoji kích hoạt (để trống = mọi reaction)";
      $("arTriggerInput").placeholder = "VD: 😂 hoặc tên custom emoji";
      $("arTriggerInput").required = false;
    } else {
      $("arTriggerInput").required = false;
    }

    const disableReplyReact = action === "member_join" || action === "voice_join";
    Array.from(replyModeEl.options).forEach((opt) => {
      if (opt.value === "reply" || opt.value === "react") {
        opt.disabled = disableReplyReact;
      }
    });
    if (disableReplyReact && (replyModeEl.value === "reply" || replyModeEl.value === "react")) {
      replyModeEl.value = "send";
    }
    $("arMentionWrap").hidden = replyModeEl.value !== "reply";
  }

  function resetAutoReplyForm() {
    $("arEditingId").value = "";
    $("arFormTitle").textContent = "Thêm quy tắc Tự động trả lời";
    $("arSubmitBtn").textContent = "Thêm quy tắc";
    $("arCancelEditBtn").hidden = true;
    $("arNameInput").value = "";
    $("arActionType").value = "message";
    $("arMatchMode").value = "contains";
    $("arTriggerInput").value = "";
    $("arReplyMode").value = "reply";
    $("arResponseInput").value = "";
    $("arCooldownInput").value = String(state.autoReply.default_cooldown_sec ?? 5);
    $("arChanceInput").value = "100";
    $("arEnabledInput").checked = true;
    $("arMentionAuthor").checked = true;
    $("arCaseSensitive").checked = false;
    $("arIgnoreAccents").checked = false;
    $("arUserIdsInput").value = "";
    $("arMemberQuickAdd").value = "";
    document.querySelectorAll(".ar-rule-ch-cb, .ar-rule-role-cb").forEach((cb) => {
      cb.checked = false;
    });
    updateAutoReplyFormVisibility();
  }

  function fillAutoReplyFormForEdit(rule) {
    if (!rule) return;
    $("arEditingId").value = rule.id;
    $("arFormTitle").textContent = `Chỉnh sửa quy tắc (${rule.id})`;
    $("arSubmitBtn").textContent = "Lưu thay đổi";
    $("arCancelEditBtn").hidden = false;

    $("arNameInput").value = rule.name || "";
    $("arActionType").value = rule.action_type || "message";
    $("arMatchMode").value = rule.match_mode || "contains";
    $("arTriggerInput").value = rule.trigger || "";
    $("arReplyMode").value = rule.reply_mode || "reply";
    $("arResponseInput").value = rule.response || "";
    $("arCooldownInput").value = String(rule.cooldown_sec ?? 5);
    $("arChanceInput").value = String(rule.chance_pct ?? 100);
    $("arEnabledInput").checked = Boolean(rule.enabled);
    $("arMentionAuthor").checked = rule.mention_author !== false;
    $("arCaseSensitive").checked = Boolean(rule.case_sensitive);
    $("arIgnoreAccents").checked = Boolean(rule.ignore_accents);
    $("arUserIdsInput").value = (rule.user_ids || []).join(", ");

    const chSet = new Set((rule.channel_ids || []).map(String));
    document.querySelectorAll(".ar-rule-ch-cb").forEach((cb) => {
      cb.checked = chSet.has(cb.value);
    });
    const roleSet = new Set((rule.role_ids || []).map(String));
    document.querySelectorAll(".ar-rule-role-cb").forEach((cb) => {
      cb.checked = roleSet.has(cb.value);
    });

    updateAutoReplyFormVisibility();
    const formCard = $("arRuleForm").closest(".panel-card");
    if (formCard) formCard.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function renderAutoReplyGlobalControls() {
    $("arGlobalEnabled").checked = Boolean(state.autoReply.enabled);
    $("arDefaultCooldown").value = String(state.autoReply.default_cooldown_sec ?? 5);
    const ignSet = new Set((state.autoReply.ignored_channel_ids || []).map(String));
    document.querySelectorAll(".ar-global-ignored-cb").forEach((cb) => {
      cb.checked = ignSet.has(cb.value);
    });
  }

  function renderAutoReplyTable() {
    const tbody = $("arRulesTableBody");
    const allRules = state.autoReply.rules || [];
    const activeCount = allRules.filter((r) => r.enabled).length;
    $("arCountBadge").textContent = `${activeCount}/${allRules.length} đang bật`;

    const q = (state.autoReply.search || "").toLowerCase();
    const filtered = q
      ? allRules.filter(
          (r) =>
            (r.name || "").toLowerCase().includes(q) ||
            (r.trigger || "").toLowerCase().includes(q) ||
            (r.response || "").toLowerCase().includes(q) ||
            (r.id || "").toLowerCase().includes(q)
        )
      : allRules;

    if (!filtered.length) {
      tbody.innerHTML =
        '<tr><td colspan="5" class="empty-cell">Chưa có quy tắc Auto-Reply nào phù hợp.</td></tr>';
      return;
    }

    const chNameMap = new Map([
      ...state.meta.text_channels.map((c) => [String(c.id), `#${c.name}`]),
      ...state.meta.voice_channels.map((c) => [String(c.id), `[VC] ${c.name}`]),
    ]);
    const roleNameMap = new Map(state.meta.roles.map((r) => [String(r.id), `@${r.name}`]));

    tbody.innerHTML = filtered
      .map((r) => {
        const actLabel = AR_ACTION_LABELS[r.action_type] || r.action_type;
        const matchLabel = r.action_type === "message" ? ` • ${AR_MATCH_LABELS[r.match_mode] || r.match_mode}` : "";
        const replyLabel = AR_REPLY_LABELS[r.reply_mode] || r.reply_mode;

        const flags = [];
        if (r.action_type === "message" && r.ignore_accents) flags.push("Bỏ dấu");
        if (r.case_sensitive) flags.push("Phân biệt HOA/thường");
        if (r.reply_mode === "reply" && !r.mention_author) flags.push("Không ping");

        const scopeParts = [];
        if (r.channel_ids && r.channel_ids.length) {
          const names = r.channel_ids.slice(0, 3).map((id) => chNameMap.get(String(id)) || id);
          scopeParts.push(`Kênh: ${names.join(", ")}${r.channel_ids.length > 3 ? ` +${r.channel_ids.length - 3}` : ""}`);
        }
        if (r.user_ids && r.user_ids.length) {
          scopeParts.push(`User: ${r.user_ids.length} người`);
        }
        if (r.role_ids && r.role_ids.length) {
          const rNames = r.role_ids.slice(0, 2).map((id) => roleNameMap.get(String(id)) || id);
          scopeParts.push(`Role: ${rNames.join(", ")}${r.role_ids.length > 2 ? ` +${r.role_ids.length - 2}` : ""}`);
        }
        const scopeHtml = scopeParts.length ? scopeParts.map(esc).join("<br>") : '<span class="muted">Toàn server</span>';

        const triggerHtml =
          r.action_type === "message" || r.action_type === "reaction"
            ? `<div style="margin-bottom:4px;"><span class="muted">Khi:</span> <span class="ar-code-preview">${esc(r.trigger || "(Mọi reaction)")}</span></div>`
            : `<div style="margin-bottom:4px;"><span class="muted">Khi:</span> <span class="pill pill-gray">${esc(actLabel)}</span></div>`;

        return `
          <tr class="${r.enabled ? "" : "ar-row-disabled"}">
            <td>
              <input type="checkbox" class="ar-toggle-cb" data-id="${esc(r.id)}" ${r.enabled ? "checked" : ""} style="width:18px;height:18px;accent-color:var(--primary);cursor:pointer;" />
            </td>
            <td>
              <strong>${esc(r.name || r.id)}</strong>
              <div style="margin-top:4px; display:flex; gap:4px; flex-wrap:wrap;">
                <span class="pill pill-blue">${esc(actLabel + matchLabel)}</span>
                <span class="pill pill-green">${esc(replyLabel)}</span>
              </div>
              ${flags.length ? `<div class="muted" style="font-size:0.78rem;margin-top:4px;">${esc(flags.join(" • "))}</div>` : ""}
            </td>
            <td>
              ${triggerHtml}
              <div><span class="muted">Trả lời:</span> <span class="ar-code-preview">${esc(r.response)}</span></div>
            </td>
            <td>
              <div>${scopeHtml}</div>
              <div class="muted" style="font-size:0.78rem;margin-top:4px;">CD: ${r.cooldown_sec}s • Tỉ lệ: ${r.chance_pct}%</div>
            </td>
            <td>
              <div style="display:flex; gap:6px; flex-wrap:nowrap;">
                <button type="button" class="btn btn-secondary btn-sm ar-edit-btn" data-id="${esc(r.id)}">Sửa</button>
                <button type="button" class="btn btn-danger-soft btn-sm ar-del-btn" data-id="${esc(r.id)}">Xóa</button>
              </div>
            </td>
          </tr>`;
      })
      .join("");

    tbody.querySelectorAll(".ar-toggle-cb").forEach((cb) => {
      cb.addEventListener("change", async () => {
        const id = cb.dataset.id;
        cb.disabled = true;
        try {
          const res = await apiFetch(`/api/admin/auto-replies/${encodeURIComponent(id)}`, {
            method: "PATCH",
            body: { enabled: cb.checked },
          });
          applyAutoReplySnapshot(res);
          showToast(cb.checked ? `Đã bật quy tắc ${id}.` : `Đã tắt quy tắc ${id}.`, "success");
        } catch (err) {
          cb.checked = !cb.checked;
          showToast(`Lỗi cập nhật: ${err.message}`, "error");
        } finally {
          cb.disabled = false;
        }
      });
    });

    tbody.querySelectorAll(".ar-edit-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const rule = state.autoReply.rules.find((r) => r.id === btn.dataset.id);
        fillAutoReplyFormForEdit(rule);
      });
    });

    tbody.querySelectorAll(".ar-del-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        if (!window.confirm(`Xóa quy tắc Auto-Reply "${id}"?`)) return;
        try {
          const res = await apiFetch(`/api/admin/auto-replies/${encodeURIComponent(id)}`, {
            method: "DELETE",
          });
          if ($("arEditingId").value === id) resetAutoReplyForm();
          applyAutoReplySnapshot(res);
          showToast(`Đã xóa quy tắc ${id}.`, "success");
        } catch (err) {
          showToast(`Lỗi xóa quy tắc: ${err.message}`, "error");
        }
      });
    });
  }

  function applyAutoReplySnapshot(data) {
    state.autoReply.enabled = Boolean(data.enabled);
    state.autoReply.default_cooldown_sec = Number(data.default_cooldown_sec ?? 5);
    state.autoReply.ignored_channel_ids = (data.ignored_channel_ids || []).map(String);
    state.autoReply.rules = data.rules || [];

    if (state.config) {
      if (state.config.FEATURE_FLAGS) {
        state.config.FEATURE_FLAGS.auto_reply = state.autoReply.enabled;
      }
      if (state.config.AUTO_REPLY_CONFIG) {
        state.config.AUTO_REPLY_CONFIG.default_cooldown_sec = state.autoReply.default_cooldown_sec;
        state.config.AUTO_REPLY_CONFIG.ignored_channel_ids = [...state.autoReply.ignored_channel_ids];
        state.config.AUTO_REPLY_CONFIG.rules = state.autoReply.rules;
      }
      const flagEl = document.querySelector('.cfg-field[data-path="FEATURE_FLAGS.auto_reply"]');
      if (flagEl) flagEl.checked = state.autoReply.enabled;
    }

    renderAutoReplyGlobalControls();
    renderAutoReplyTable();
  }

  async function loadAutoReplies() {
    try {
      const data = await apiFetch("/api/admin/auto-replies");
      applyAutoReplySnapshot(data);
      if (!$("arEditingId").value) {
        updateAutoReplyFormVisibility();
      }
    } catch (err) {
      showToast(`Lỗi tải Auto-Reply: ${err.message}`, "error");
    }
  }

  // --- Event Bindings ---

  $("otpForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const code = $("otpInput").value.trim();
    $("otpSubmitBtn").disabled = true;
    $("loginError").hidden = true;
    try {
      await apiFetch("/api/admin/auth/otp", { method: "POST", body: { code } });
      $("otpInput").value = "";
      await boot();
    } catch (err) {
      $("loginError").textContent = err.message;
      $("loginError").hidden = false;
    } finally {
      $("otpSubmitBtn").disabled = false;
    }
  });

  $("logoutBtn").addEventListener("click", async () => {
    try {
      await apiFetch("/api/admin/logout", { method: "POST" });
    } catch {}
    state.csrfToken = "";
    state.user = null;
    showLoginView();
    showToast("Đã đăng xuất an toàn.", "success");
  });

  document.querySelectorAll(".tab-btn[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      state.activeTab = tab;
      document.querySelectorAll(".tab-btn[data-tab]").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
      if (tab === "logs") loadLogs(true);
      if (tab === "economy") loadEconomyOverview();
      if (tab === "autoreply") loadAutoReplies();
    });
  });

  $("saveConfigBtn").addEventListener("click", saveConfig);
  $("discardConfigBtn").addEventListener("click", () => {
    state.dirtyPatch = {};
    populateConfigForm();
    showToast("Đã hủy các thay đổi chưa lưu.");
  });
  $("resetConfigBtn").addEventListener("click", resetConfigSection);

  // Logs filters
  $("logCategoryPills").querySelectorAll(".filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      state.logs.category = pill.dataset.cat;
      state.logs.page = 1;
      $("logCategoryPills").querySelectorAll(".filter-pill").forEach((p) => p.classList.toggle("active", p === pill));
      loadLogs(false);
    });
  });

  let searchDebounce = null;
  $("logSearchInput").addEventListener("input", () => {
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(() => {
      state.logs.search = $("logSearchInput").value.trim();
      state.logs.page = 1;
      loadLogs(false);
    }, 300);
  });

  ["logLevelSelect", "logSourceSelect", "logChannelSelect", "logDateFrom", "logDateTo"].forEach((id) => {
    $(id).addEventListener("change", () => {
      state.logs.level = $("logLevelSelect").value;
      state.logs.source = $("logSourceSelect").value;
      state.logs.channel_id = $("logChannelSelect").value;
      state.logs.date_from = $("logDateFrom").value;
      state.logs.date_to = $("logDateTo").value;
      state.logs.page = 1;
      loadLogs(false);
    });
  });

  $("logsRefreshBtn").addEventListener("click", () => loadLogs(true));
  $("logsPrevBtn").addEventListener("click", () => {
    if (state.logs.page > 1) {
      state.logs.page -= 1;
      loadLogs(false);
    }
  });
  $("logsNextBtn").addEventListener("click", () => {
    if (state.logs.page < state.logs.total_pages) {
      state.logs.page += 1;
      loadLogs(false);
    }
  });

  $("exportJsonBtn").addEventListener("click", () => {
    const p = buildLogQueryParams(false);
    p.set("format", "json");
    window.location.href = `/api/admin/logs/export?${p.toString()}`;
  });
  $("exportCsvBtn").addEventListener("click", () => {
    const p = buildLogQueryParams(false);
    p.set("format", "csv");
    window.location.href = `/api/admin/logs/export?${p.toString()}`;
  });

  $("logModalClose").addEventListener("click", () => {
    $("logModal").hidden = true;
  });
  $("logModal").addEventListener("click", (e) => {
    if (e.target === $("logModal")) $("logModal").hidden = true;
  });

  // Economy forms
  $("ecoMemberSelect").addEventListener("change", () => {
    if ($("ecoMemberSelect").value) $("ecoUserIdInput").value = $("ecoMemberSelect").value;
  });

  $("ecoAdjustForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const user_id = $("ecoUserIdInput").value.trim() || $("ecoMemberSelect").value;
    const action = $("ecoActionSelect").value;
    const amount = Number.parseInt($("ecoAmountInput").value || "0", 10);
    const reason = $("ecoReasonInput").value.trim();
    if (!user_id) {
      showToast("Vui lòng chọn thành viên hoặc nhập User ID.", "error");
      return;
    }
    try {
      await apiFetch("/api/admin/economy/adjust", {
        method: "POST",
        body: { user_id, action, amount, reason },
      });
      showToast("Đã cập nhật số dư thành viên!", "success");
      $("ecoReasonInput").value = "";
      loadEconomyOverview();
    } catch (err) {
      showToast(`Lỗi điều chỉnh: ${err.message}`, "error");
    }
  });

  $("seedShopBtn").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/admin/economy/shop/seed", { method: "POST" });
      showToast(
        res.added_count > 0
          ? `Đã thêm ${res.added_count} vật phẩm mặc định vào Shop!`
          : "Toàn bộ vật phẩm mặc định đã có sẵn trong Shop.",
        "success"
      );
      loadEconomyOverview();
    } catch (err) {
      showToast(`Lỗi đồng bộ Shop: ${err.message}`, "error");
    }
  });

  $("shopTypeSelect").addEventListener("change", () => {
    $("shopRoleField").hidden = $("shopTypeSelect").value !== "role";
  });

  $("shopRoleSelect").addEventListener("change", () => {
    const opt = $("shopRoleSelect").selectedOptions[0];
    if (opt && opt.value && !$("shopNameInput").value.trim()) {
      $("shopNameInput").value = `Role ${opt.textContent.replace(/^@/, "")}`;
    }
  });

  $("shopCreateForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const item_type = $("shopTypeSelect").value;
    const payload = {
      item_type,
      role_id: item_type === "role" ? $("shopRoleSelect").value : null,
      name: $("shopNameInput").value.trim(),
      price: Number.parseInt($("shopPriceInput").value || "0", 10),
      stock: Number.parseInt($("shopStockInput").value || "-1", 10),
      max_per_user: Number.parseInt($("shopMaxInput").value || "1", 10),
      description: $("shopDescInput").value.trim(),
    };
    try {
      await apiFetch("/api/admin/economy/shop", { method: "POST", body: payload });
      showToast("Đã thêm vật phẩm vào Shop!", "success");
      $("shopNameInput").value = "";
      $("shopDescInput").value = "";
      loadEconomyOverview();
    } catch (err) {
      showToast(`Lỗi thêm Shop: ${err.message}`, "error");
    }
  });

  // Auto-Reply & Admin Say event bindings
  $("arActionType").addEventListener("change", updateAutoReplyFormVisibility);
  $("arReplyMode").addEventListener("change", updateAutoReplyFormVisibility);
  $("arCancelEditBtn").addEventListener("click", resetAutoReplyForm);
  $("arResetFormBtn").addEventListener("click", resetAutoReplyForm);

  $("arMemberQuickAdd").addEventListener("change", () => {
    const uid = $("arMemberQuickAdd").value;
    if (!uid) return;
    const existing = $("arUserIdsInput")
      .value.split(/[\s,;]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (!existing.includes(uid)) {
      existing.push(uid);
      $("arUserIdsInput").value = existing.join(", ");
    }
    $("arMemberQuickAdd").value = "";
  });

  $("arSearchInput").addEventListener("input", () => {
    state.autoReply.search = $("arSearchInput").value.trim();
    renderAutoReplyTable();
  });

  $("arSaveGlobalBtn").addEventListener("click", async () => {
    const enabled = $("arGlobalEnabled").checked;
    const defaultCd = Number.parseInt($("arDefaultCooldown").value || "5", 10);
    const ignored = Array.from(document.querySelectorAll(".ar-global-ignored-cb:checked")).map((c) => String(c.value));
    $("arSaveGlobalBtn").disabled = true;
    try {
      const res = await apiFetch("/api/admin/config", {
        method: "PUT",
        body: {
          "FEATURE_FLAGS.auto_reply": enabled,
          "AUTO_REPLY_CONFIG.default_cooldown_sec": defaultCd,
          "AUTO_REPLY_CONFIG.ignored_channel_ids": ignored,
        },
      });
      state.config = res.config;
      await loadAutoReplies();
      showToast("Đã lưu cài đặt chung Auto-Reply!", "success");
    } catch (err) {
      showToast(`Lỗi lưu cài đặt Auto-Reply: ${err.message}`, "error");
    } finally {
      $("arSaveGlobalBtn").disabled = false;
    }
  });

  $("arRuleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const editingId = $("arEditingId").value.trim();
    const payload = {
      name: $("arNameInput").value.trim(),
      action_type: $("arActionType").value,
      match_mode: $("arMatchMode").value,
      trigger: $("arTriggerInput").value.trim(),
      reply_mode: $("arReplyMode").value,
      response: $("arResponseInput").value.trim(),
      cooldown_sec: Number.parseInt($("arCooldownInput").value || "0", 10),
      chance_pct: Number.parseInt($("arChanceInput").value || "100", 10),
      enabled: $("arEnabledInput").checked,
      mention_author: $("arMentionAuthor").checked,
      case_sensitive: $("arCaseSensitive").checked,
      ignore_accents: $("arIgnoreAccents").checked,
      channel_ids: Array.from(document.querySelectorAll(".ar-rule-ch-cb:checked")).map((c) => String(c.value)),
      user_ids: $("arUserIdsInput")
        .value.split(/[\s,;]+/)
        .map((s) => s.trim())
        .filter(Boolean),
      role_ids: Array.from(document.querySelectorAll(".ar-rule-role-cb:checked")).map((c) => String(c.value)),
    };

    $("arSubmitBtn").disabled = true;
    try {
      const res = editingId
        ? await apiFetch(`/api/admin/auto-replies/${encodeURIComponent(editingId)}`, {
            method: "PATCH",
            body: payload,
          })
        : await apiFetch("/api/admin/auto-replies", {
            method: "POST",
            body: payload,
          });
      applyAutoReplySnapshot(res);
      resetAutoReplyForm();
      showToast(editingId ? `Đã cập nhật quy tắc ${editingId}!` : "Đã thêm quy tắc Auto-Reply mới!", "success");
    } catch (err) {
      showToast(`Lỗi lưu quy tắc: ${err.message}`, "error");
    } finally {
      $("arSubmitBtn").disabled = false;
    }
  });

  $("adminSayForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const channel_id = $("sayChannelSelect").value;
    const message = $("sayMessageInput").value.trim();
    const reply_to = $("sayReplyToInput").value.trim();
    const allow_mentions = $("sayAllowMentions").checked;
    if (!channel_id && !reply_to) {
      showToast("Vui lòng chọn kênh muốn gửi tin nhắn.", "error");
      return;
    }
    if (!message) {
      showToast("Nội dung tin nhắn không được để trống.", "error");
      return;
    }

    $("saySubmitBtn").disabled = true;
    try {
      await apiFetch("/api/admin/say", {
        method: "POST",
        body: { channel_id, message, reply_to, allow_mentions },
      });
      $("sayMessageInput").value = "";
      $("sayReplyToInput").value = "";
      $("sayAllowMentions").checked = false;
      showToast("Bot đã gửi tin nhắn thành công!", "success");
    } catch (err) {
      showToast(`Lỗi gửi tin nhắn: ${err.message}`, "error");
    } finally {
      $("saySubmitBtn").disabled = false;
    }
  });

  boot();
})();
