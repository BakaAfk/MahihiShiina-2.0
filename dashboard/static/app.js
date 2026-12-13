(() => {
  const state = {
    data: null,
    dailyMetric: "messages",
    dailyRange: 14,
    memberFilter: "all",
    memberSort: "messages",
    searchQuery: "",
    showSyncChannels: false,
    pollTimer: null,
    pollMs: 30000,
  };

  const els = {
    heroBanner: document.getElementById("heroBanner"),
    serverIcon: document.getElementById("serverIcon"),
    botLiveDot: document.getElementById("botLiveDot"),
    serverName: document.getElementById("serverName"),
    serverDesc: document.getElementById("serverDesc"),
    boostBadge: document.getElementById("boostBadge"),
    metaChips: document.getElementById("metaChips"),
    botStatusText: document.getElementById("botStatusText"),
    lastUpdated: document.getElementById("lastUpdated"),
    refreshBtn: document.getElementById("refreshBtn"),
    noticeBanner: document.getElementById("noticeBanner"),
    syncCard: document.getElementById("syncCard"),
    syncTitle: document.getElementById("syncTitle"),
    syncStatusPill: document.getElementById("syncStatusPill"),
    syncPercentText: document.getElementById("syncPercentText"),
    syncChannelsToggle: document.getElementById("syncChannelsToggle"),
    syncBarFill: document.getElementById("syncBarFill"),
    syncMetrics: document.getElementById("syncMetrics"),
    syncChannelsWrap: document.getElementById("syncChannelsWrap"),
    syncChannelsList: document.getElementById("syncChannelsList"),
    autoRefreshLabel: document.getElementById("autoRefreshLabel"),
    tabMemberCount: document.getElementById("tabMemberCount"),
    kpiHumans: document.getElementById("kpiHumans"),
    kpiBots: document.getElementById("kpiBots"),
    kpiOnline: document.getElementById("kpiOnline"),
    kpiPresenceSub: document.getElementById("kpiPresenceSub"),
    kpiMessages: document.getElementById("kpiMessages"),
    kpiMessagesToday: document.getElementById("kpiMessagesToday"),
    kpiVoice: document.getElementById("kpiVoice"),
    kpiVoiceNow: document.getElementById("kpiVoiceNow"),
    kpiAvgTenure: document.getElementById("kpiAvgTenure"),
    kpiServerAge: document.getElementById("kpiServerAge"),
    kpiActiveToday: document.getElementById("kpiActiveToday"),
    kpiAfkCount: document.getElementById("kpiAfkCount"),
    presenceLegend: document.getElementById("presenceLegend"),
    presenceBar: document.getElementById("presenceBar"),
    trackingSinceNote: document.getElementById("trackingSinceNote"),
    dailyChartTitle: document.getElementById("dailyChartTitle"),
    dailyHighlights: document.getElementById("dailyHighlights"),
    dailyChartWrap: document.getElementById("dailyChartWrap"),
    hourlyChartWrap: document.getElementById("hourlyChartWrap"),
    peakHourBadge: document.getElementById("peakHourBadge"),
    peakWeekdayBadge: document.getElementById("peakWeekdayBadge"),
    weekdayDistList: document.getElementById("weekdayDistList"),
    serverEmojiGrid: document.getElementById("serverEmojiGrid"),
    serverContentList: document.getElementById("serverContentList"),
    chronotypeDistList: document.getElementById("chronotypeDistList"),
    liveVoiceList: document.getElementById("liveVoiceList"),
    quickChatters: document.getElementById("quickChatters"),
    quickVeterans: document.getElementById("quickVeterans"),
    memberSearch: document.getElementById("memberSearch"),
    memberFilters: document.getElementById("memberFilters"),
    memberSort: document.getElementById("memberSort"),
    memberResultCount: document.getElementById("memberResultCount"),
    membersTableBody: document.getElementById("membersTableBody"),
    lbChatters: document.getElementById("lbChatters"),
    lbVeterans: document.getElementById("lbVeterans"),
    lbVoice: document.getElementById("lbVoice"),
    lbNightOwls: document.getElementById("lbNightOwls"),
    lbMedia: document.getElementById("lbMedia"),
    lbReplies: document.getElementById("lbReplies"),
    lbStreaks: document.getElementById("lbStreaks"),
    lbBestDays: document.getElementById("lbBestDays"),
    lbEmojiUsers: document.getElementById("lbEmojiUsers"),
    lbPairs: document.getElementById("lbPairs"),
    lbReactions: document.getElementById("lbReactions"),
    lbMentioned: document.getElementById("lbMentioned"),
    lbWriters: document.getElementById("lbWriters"),
    topDomainsList: document.getElementById("topDomainsList"),
    topCommandsList: document.getElementById("topCommandsList"),
    topVoiceChannelsList: document.getElementById("topVoiceChannelsList"),
    karutaRecordsGrid: document.getElementById("karutaRecordsGrid"),
    lbTruong: document.getElementById("lbTruong"),
    lbRichest: document.getElementById("lbRichest"),
    lbCasinoWinners: document.getElementById("lbCasinoWinners"),
    ecoBoardSub: document.getElementById("ecoBoardSub"),
    topChannelsList: document.getElementById("topChannelsList"),
    rolesDistList: document.getElementById("rolesDistList"),
    memberModal: document.getElementById("memberModal"),
    memberModalBody: document.getElementById("memberModalBody"),
    modalCloseBtn: document.getElementById("modalCloseBtn"),
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtNumber(n) {
    return Number(n || 0).toLocaleString("vi-VN");
  }

  function fmtVoice(seconds) {
    const s = Math.max(0, Number(seconds || 0));
    const hrs = Math.floor(s / 3600);
    const mins = Math.floor((s % 3600) / 60);
    if (hrs > 0) return `${hrs}h ${mins}m`;
    if (mins > 0) return `${mins} phút`;
    return s > 0 ? `${s}s` : "0 phút";
  }

  function fmtUptime(seconds) {
    const s = Math.max(0, Number(seconds || 0));
    const d = Math.floor(s / 86400);
    const h = Math.floor((s % 86400) / 3600);
    const m = Math.floor((s % 3600) / 60);
    if (d > 0) return `${d}d ${h}h`;
    if (h > 0) return `${h}h ${m}m`;
    return `${m}m`;
  }

  function statusColor(status) {
    return {
      online: "#6ba884",
      idle: "#d8a85e",
      dnd: "#ce7878",
      offline: "#9aa5b1",
    }[status] || "#9aa5b1";
  }

  function statusLabel(status) {
    return {
      online: "Trực tuyến",
      idle: "Chờ (Idle)",
      dnd: "Không làm phiền",
      offline: "Ngoại tuyến",
    }[status] || "Ngoại tuyến";
  }

  function tenureBadge(days) {
    if (days >= 730) return "Hạng: Huyền thoại (2+ năm)";
    if (days >= 365) return "Hạng: Cựu chiến binh (1+ năm)";
    if (days >= 180) return "Hạng: Thành viên gắn bó (6+ tháng)";
    if (days >= 30) return "Hạng: Thành viên quen thuộc";
    return "Hạng: Thành viên mới";
  }

  function fallbackAvatar(name) {
    const initial = esc((name || "?").trim().charAt(0).toUpperCase());
    return `data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='64' height='64'><rect width='100%' height='100%' fill='%237aa7ce'/><text x='50%' y='54%' dominant-baseline='middle' text-anchor='middle' fill='white' font-size='28' font-family='sans-serif'>${initial}</text></svg>`;
  }

  function safeImg(url, name) {
    if (url && (url.startsWith("https://cdn.discordapp.com/") || url.startsWith("https://media.discordapp.net/"))) {
      return esc(url);
    }
    return fallbackAvatar(name);
  }

  function renderDailyChart(seriesAll, metric, rangeKey, monthlySeries) {
    const wrap = els.dailyChartWrap;
    const isMonthly = rangeKey === "monthly";
    const rangeNum = isMonthly ? 24 : Number(rangeKey || 14);
    const series = isMonthly ? (monthlySeries || []) : (seriesAll || []).slice(-rangeNum);
    if (els.dailyChartTitle) {
      els.dailyChartTitle.textContent = isMonthly
        ? "Hoạt động theo tháng (Toàn lịch sử)"
        : `Hoạt động theo ngày (${rangeNum} ngày gần nhất)`;
    }
    if (!series.length) {
      wrap.innerHTML = `<div class="chart-empty">Chưa có dữ liệu hoạt động.</div>`;
      return;
    }

    const values = series.map((d) => Number(d[metric] || 0));
    const maxVal = Math.max(...values, 1);
    const w = 560;
    const h = 210;
    const padL = 36;
    const padR = 14;
    const padT = 18;
    const padB = 28;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;

    const points = series.map((d, i) => {
      const x = padL + (series.length === 1 ? plotW / 2 : (i / (series.length - 1)) * plotW);
      const val = Number(d[metric] || 0);
      const y = padT + plotH - (val / maxVal) * plotH;
      return { x, y, val, label: d.label, day: d.day };
    });

    const linePath = points.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
    const areaPath = `${linePath} L${points[points.length - 1].x.toFixed(1)},${(padT + plotH).toFixed(1)} L${points[0].x.toFixed(1)},${(padT + plotH).toFixed(1)} Z`;

    const gridLines = [0, 0.5, 1]
      .map((ratio) => {
        const y = padT + plotH - ratio * plotH;
        const val = Math.round(maxVal * ratio);
        return `
          <line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="#dfd4c3" stroke-dasharray="3 4" />
          <text x="${padL - 8}" y="${y + 4}" text-anchor="end" fill="#7c8a96" font-size="10">${val}</text>
        `;
      })
      .join("");

    const labelStep = isMonthly
      ? Math.max(1, Math.ceil(series.length / 6))
      : rangeNum <= 14 ? 3 : rangeNum <= 30 ? 6 : 18;
    const dotRadius = isMonthly ? 3.5 : rangeNum <= 14 ? 4 : rangeNum <= 30 ? 3 : 2.2;
    const dots = points
      .map((p, idx) => {
        const showLabel = idx === 0 || idx === points.length - 1 || idx % labelStep === 0;
        const unit = metric === "messages" ? "tin nhắn" : "người hoạt động";
        return `
          <g>
            <circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${dotRadius}" fill="#5e8fb8" stroke="#fbf8f3" stroke-width="1.5">
              <title>${esc(p.day)}: ${fmtNumber(p.val)} ${unit}</title>
            </circle>
            ${showLabel ? `<text x="${p.x.toFixed(1)}" y="${h - 8}" text-anchor="middle" fill="#7c8a96" font-size="10">${esc(p.label)}</text>` : ""}
          </g>
        `;
      })
      .join("");

    wrap.innerHTML = `
      <svg class="chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
        ${gridLines}
        <path d="${areaPath}" fill="rgba(122, 167, 206, 0.24)" />
        <path d="${linePath}" fill="none" stroke="#5e8fb8" stroke-width="2.4" stroke-linejoin="round" />
        ${dots}
      </svg>
    `;
  }

  function renderPairsList(container, pairs) {
    if (!pairs || !pairs.length) {
      container.innerHTML = `<div class="empty-state">Chưa có dữ liệu cặp đôi tương tác.</div>`;
      return;
    }
    container.innerHTML = pairs
      .map((p, idx) => {
        const rank = idx + 1;
        const posClass = rank <= 3 ? `top-${rank}` : "";
        return `
          <div class="rank-item">
            <span class="rank-pos ${posClass}">#${rank}</span>
            <span class="pair-avatars">
              <img class="avatar-sm" src="${safeImg(p.avatar_a, p.name_a)}" alt="${esc(p.name_a)}" loading="lazy" />
              <img class="avatar-sm" src="${safeImg(p.avatar_b, p.name_b)}" alt="${esc(p.name_b)}" loading="lazy" />
            </span>
            <div class="rank-info">
              <div class="rank-name">${esc(p.name_a)} & ${esc(p.name_b)}</div>
              <div class="rank-sub">Reply: ${fmtNumber(p.replies)} • Mention: ${fmtNumber(p.mentions)}</div>
            </div>
            <span class="rank-metric">${fmtNumber(p.total)} lượt</span>
          </div>
        `;
      })
      .join("");
  }

  function safeEmojiImg(url) {
    if (url && url.startsWith("https://cdn.discordapp.com/emojis/")) {
      return esc(url);
    }
    return "";
  }

  function renderServerEmojis(emojis) {
    if (!emojis || !emojis.length) {
      els.serverEmojiGrid.innerHTML = `<div class="empty-state" style="grid-column:1/-1;">Chưa có dữ liệu sử dụng emoji.</div>`;
      return;
    }

    els.serverEmojiGrid.innerHTML = emojis
      .map((em, idx) => {
        const imgSrc = safeEmojiImg(em.url);
        const visual = imgSrc
          ? `<img class="emoji-img" src="${imgSrc}" alt="${esc(em.name)}" loading="lazy" />`
          : `<span class="emoji-glyph">${esc(em.name)}</span>`;
        const label = em.is_custom ? `:${em.name}:` : "Unicode";
        return `
          <div class="emoji-card" title="#${idx + 1} • ${esc(label)}: ${fmtNumber(em.count)} lần">
            ${visual}
            <div class="emoji-info">
              <div class="emoji-name">${esc(label)}</div>
              <div class="emoji-count">${fmtNumber(em.count)} lần</div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderHourlyChart(hourly) {
    const wrap = els.hourlyChartWrap;
    if (!hourly || !hourly.length) {
      wrap.innerHTML = `<div class="chart-empty">Chưa có dữ liệu phân bố theo giờ.</div>`;
      return;
    }

    const maxVal = Math.max(...hourly.map((d) => Number(d.messages || 0)), 1);
    const peak = hourly.reduce((best, cur) => (cur.messages > best.messages ? cur : best), hourly[0]);
    els.peakHourBadge.textContent =
      peak && peak.messages > 0 ? `Giờ cao điểm: ${peak.label} (${fmtNumber(peak.messages)} tin)` : "Chưa có giờ cao điểm";

    const w = 560;
    const h = 210;
    const padL = 28;
    const padR = 10;
    const padT = 18;
    const padB = 28;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const barSlot = plotW / 24;
    const barW = Math.max(8, barSlot - 5);

    const bars = hourly
      .map((d, i) => {
        const val = Number(d.messages || 0);
        const bh = Math.max(val > 0 ? 4 : 2, (val / maxVal) * plotH);
        const x = padL + i * barSlot + (barSlot - barW) / 2;
        const y = padT + plotH - bh;
        const isPeak = peak && d.hour === peak.hour && val > 0;
        const fill = isPeak ? "#4f80aa" : val > 0 ? "#8cb4d8" : "#e5dccd";
        const showLabel = i % 3 === 0 || i === 23;
        return `
          <g>
            <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="4" fill="${fill}">
              <title>${esc(d.label)}: ${fmtNumber(val)} tin nhắn</title>
            </rect>
            ${showLabel ? `<text x="${(x + barW / 2).toFixed(1)}" y="${h - 8}" text-anchor="middle" fill="#7c8a96" font-size="10">${esc(d.label)}</text>` : ""}
          </g>
        `;
      })
      .join("");

    wrap.innerHTML = `<svg class="chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${bars}</svg>`;
  }

  function renderRankList(container, items, metricFormatter, subFormatter, emptyText) {
    if (!items || !items.length) {
      container.innerHTML = `<div class="empty-state">${esc(emptyText)}</div>`;
      return;
    }

    container.innerHTML = items
      .map((item, idx) => {
        const rank = idx + 1;
        const posClass = rank <= 3 ? `top-${rank}` : "";
        return `
          <div class="rank-item">
            <span class="rank-pos ${posClass}">#${rank}</span>
            <img class="avatar-sm" src="${safeImg(item.avatar, item.name)}" alt="${esc(item.name)}" loading="lazy" />
            <div class="rank-info">
              <div class="rank-name">${esc(item.name)}</div>
              <div class="rank-sub">${esc(subFormatter(item))}</div>
            </div>
            <span class="rank-metric">${esc(metricFormatter(item))}</span>
          </div>
        `;
      })
      .join("");
  }

  function renderBarList(container, items, labelFn, valueFn, maxFn, colorFn, emptyText) {
    if (!items || !items.length) {
      container.innerHTML = `<div class="empty-state">${esc(emptyText)}</div>`;
      return;
    }
    const maxVal = Math.max(...items.map(maxFn), 1);
    container.innerHTML = items
      .map((item) => {
        const pct = Math.max(4, Math.round((maxFn(item) / maxVal) * 100));
        const styleFill = colorFn ? `background-color:${esc(colorFn(item))};` : "";
        return `
          <div class="bar-row">
            <div class="bar-row-head">
              <span>${esc(labelFn(item))}</span>
              <strong>${esc(valueFn(item))}</strong>
            </div>
            <div class="bar-track">
              <div class="bar-fill" style="width:${pct}%;${styleFill}"></div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  function renderLiveVoice(rooms) {
    if (!rooms || !rooms.length) {
      els.liveVoiceList.innerHTML = `<div class="empty-state">Hiện chưa có ai trong kênh voice.</div>`;
      return;
    }

    els.liveVoiceList.innerHTML = rooms
      .map((room) => {
        const chips = room.members
          .map(
            (m) => `
            <span class="voice-chip">
              <img src="${safeImg(m.avatar, m.name)}" alt="${esc(m.name)}" />
              <span>${esc(m.name)}${m.streaming ? " [Live]" : ""}${m.muted ? " [Muted]" : ""}</span>
            </span>`
          )
          .join("");
        return `
          <div class="voice-room">
            <div class="voice-room-head">
              <span>${esc(room.name)}</span>
              <span class="badge-soft">${room.count} người</span>
            </div>
            <div class="voice-members">${chips}</div>
          </div>
        `;
      })
      .join("");
  }

  function renderKaruta(records) {
    if (!records || !records.length) {
      els.karutaRecordsGrid.innerHTML = `<div class="empty-state">Chưa có kỷ lục Karuta nào được lưu.</div>`;
      return;
    }

    els.karutaRecordsGrid.innerHTML = records
      .map(
        (r) => `
        <div class="karuta-card">
          <div class="karuta-label">${esc(r.label)}</div>
          <div class="karuta-val">${esc(r.value)}${esc(r.unit || "")}</div>
          ${r.cardcode ? `<div class="cell-sub">Card: <code>${esc(r.cardcode)}</code></div>` : ""}
          <div class="karuta-holder">
            <img src="${safeImg(r.holder_avatar, r.holder_name)}" alt="${esc(r.holder_name)}" />
            <span>${esc(r.holder_name)}</span>
          </div>
        </div>`
      )
      .join("");
  }

  function renderMembersTable() {
    if (!state.data || !state.data.members) return;
    const q = state.searchQuery.trim().toLowerCase();

    let list = state.data.members.filter((m) => {
      if (state.memberFilter === "online" && m.status === "offline") return false;
      if (state.memberFilter === "voice" && !m.in_voice) return false;
      if (state.memberFilter === "afk" && !m.is_afk) return false;
      if (state.memberFilter === "booster" && !m.is_booster) return false;
      if (q) {
        const hay = `${m.name} ${m.username} ${m.top_role}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    const statusOrder = { online: 0, idle: 1, dnd: 2, offline: 3 };
    list = [...list].sort((a, b) => {
      switch (state.memberSort) {
        case "days_desc":
          return b.days_in_server - a.days_in_server;
        case "days_asc":
          return a.days_in_server - b.days_in_server;
        case "voice":
          return b.voice_seconds - a.voice_seconds || b.messages - a.messages;
        case "messages_7d":
          return b.messages_7d - a.messages_7d || b.messages - a.messages;
        case "streak":
          return (b.longest_streak || 0) - (a.longest_streak || 0) || b.active_days - a.active_days;
        case "emojis":
          return (b.total_emojis_used || 0) - (a.total_emojis_used || 0) || b.messages - a.messages;
        case "reactions":
          return (b.reactions_received || 0) - (a.reactions_received || 0) || b.messages - a.messages;
        case "mentioned":
          return (b.mentioned_count || 0) - (a.mentioned_count || 0) || b.messages - a.messages;
        case "avg_words":
          return (b.avg_words_per_msg || 0) - (a.avg_words_per_msg || 0) || b.messages - a.messages;
        case "media":
          return (b.media_total || 0) - (a.media_total || 0) || b.messages - a.messages;
        case "night":
          return (b.night_messages || 0) - (a.night_messages || 0) || b.messages - a.messages;
        case "online":
          return (statusOrder[a.status] ?? 9) - (statusOrder[b.status] ?? 9) || b.messages - a.messages;
        case "messages":
        default:
          return b.messages - a.messages || b.days_in_server - a.days_in_server;
      }
    });

    els.memberResultCount.textContent = `Hiển thị ${fmtNumber(list.length)} / ${fmtNumber(state.data.members.length)} thành viên`;

    if (!list.length) {
      els.membersTableBody.innerHTML = `<tr><td colspan="7"><div class="empty-state">Không tìm thấy thành viên phù hợp bộ lọc.</div></td></tr>`;
      return;
    }

    els.membersTableBody.innerHTML = list
      .map((m, idx) => {
        const badge = m.dashboard_badge && m.dashboard_badge.label
          ? `<span class="mini-tag custom-web-badge" style="background-color:${esc(m.dashboard_badge.color || "#7aa7ce")};color:#fff;">${esc(m.dashboard_badge.label)}</span>`
          : "";
        const realmTag = m.cultivation && m.cultivation.realm_name
          ? `<span class="mini-tag realm-tag" style="border:1px solid ${esc(m.cultivation.realm_color || "#9CA3AF")};color:${esc(m.cultivation.realm_color || "#9CA3AF")};background:rgba(15,23,42,0.55);">${esc(m.cultivation.realm_badge || "")} ${esc(m.cultivation.realm_name)}</span>`
          : "";
        const tags = [
          badge,
          realmTag,
          m.is_afk ? `<span class="mini-tag tag-afk">AFK</span>` : "",
          m.in_voice ? `<span class="mini-tag tag-vc">Voice</span>` : "",
          m.is_booster ? `<span class="mini-tag tag-boost">Boost</span>` : "",
        ].join("");

        const peakStr = m.peak_hour !== null && m.peak_hour !== undefined ? `${String(m.peak_hour).padStart(2, "0")}h` : "--";
        const chronoShort = (m.chronotype || "Chưa xác định").split(" (")[0];

        return `
          <tr data-member-idx="${idx}">
            <td>
              <div class="member-cell">
                <div class="avatar-status-wrap">
                  <img class="avatar-sm" src="${safeImg(m.avatar, m.name)}" alt="${esc(m.name)}" loading="lazy" />
                  <span class="avatar-status-dot" style="background-color:${statusColor(m.status)}" title="${esc(statusLabel(m.status))}"></span>
                </div>
                <div>
                  <div class="member-name-line">${esc(m.name)} ${tags}</div>
                  <div class="member-handle">@${esc(m.username)}</div>
                </div>
              </div>
            </td>
            <td>
              <span class="role-pill">
                <span class="role-dot" style="background-color:${esc(m.role_color)}"></span>
                ${esc(m.top_role)}
              </span>
            </td>
            <td>
              <div class="cell-strong">${fmtNumber(m.days_in_server)} ngày</div>
              <div class="cell-sub">Vào: ${esc(m.joined_at || "Không rõ")}</div>
            </td>
            <td>
              <div class="cell-strong">${fmtNumber(m.messages)}</div>
              <div class="cell-sub">7 ngày qua: +${fmtNumber(m.messages_7d)}</div>
            </td>
            <td>
              <div class="cell-strong">${esc(peakStr)}</div>
              <div class="cell-sub">${esc(chronoShort)}</div>
            </td>
            <td>
              <div class="cell-strong">${esc(fmtVoice(m.voice_seconds))}</div>
            </td>
            <td>
              <div class="cell-strong">${fmtNumber(m.active_days)} ngày</div>
              <div class="cell-sub">${m.last_active_date ? `Gần nhất: ${esc(m.last_active_date)}` : "Chưa ghi nhận"}</div>
            </td>
          </tr>
        `;
      })
      .join("");

    els.membersTableBody.querySelectorAll("tr[data-member-idx]").forEach((row) => {
      row.addEventListener("click", () => {
        const member = list[Number(row.dataset.memberIdx)];
        if (member) openMemberModal(member);
      });
    });
  }

  function buildMiniDailySvg(daily14d) {
    const arr = Array.isArray(daily14d) && daily14d.length ? daily14d : [];
    if (!arr.length) {
      return `<div class="cell-sub">Chưa có dữ liệu 14 ngày gần nhất.</div>`;
    }
    const maxVal = Math.max(...arr.map((d) => Number(d.messages || 0)), 1);
    const w = 480;
    const h = 104;
    const padL = 8;
    const padR = 8;
    const padT = 8;
    const padB = 22;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const slot = plotW / arr.length;
    const barW = Math.max(12, slot - 6);

    const bars = arr
      .map((d, idx) => {
        const val = Number(d.messages || 0);
        const bh = Math.max(val > 0 ? 4 : 2, (val / maxVal) * plotH);
        const x = padL + idx * slot + (slot - barW) / 2;
        const y = padT + plotH - bh;
        const fill = val > 0 ? "#7aa7ce" : "#e5dccd";
        const showLabel = idx === 0 || idx === arr.length - 1 || idx % 3 === 0;
        return `
          <g>
            <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${fill}">
              <title>${esc(d.day)}: ${fmtNumber(val)} tin nhắn</title>
            </rect>
            ${showLabel ? `<text x="${(x + barW / 2).toFixed(1)}" y="${h - 6}" text-anchor="middle" fill="#7c8a96" font-size="9.5">${esc(d.label)}</text>` : ""}
          </g>
        `;
      })
      .join("");

    return `<svg class="mini-chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${bars}</svg>`;
  }

  function buildMiniHourlySvg(hourly, peakHour) {
    const arr = Array.isArray(hourly) && hourly.length === 24 ? hourly : new Array(24).fill(0);
    const maxVal = Math.max(...arr, 1);
    const w = 480;
    const h = 108;
    const padL = 8;
    const padR = 8;
    const padT = 8;
    const padB = 22;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;
    const slot = plotW / 24;
    const barW = Math.max(8, slot - 4);

    const bars = arr
      .map((val, hour) => {
        const bh = Math.max(val > 0 ? 4 : 2, (val / maxVal) * plotH);
        const x = padL + hour * slot + (slot - barW) / 2;
        const y = padT + plotH - bh;
        const isPeak = peakHour === hour && val > 0;
        const fill = isPeak ? "#4f80aa" : val > 0 ? "#8cb4d8" : "#e5dccd";
        const showLabel = hour % 4 === 0 || hour === 23;
        const lbl = `${String(hour).padStart(2, "0")}h`;
        return `
          <g>
            <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="${fill}">
              <title>${lbl}: ${fmtNumber(val)} tin nhắn</title>
            </rect>
            ${showLabel ? `<text x="${(x + barW / 2).toFixed(1)}" y="${h - 6}" text-anchor="middle" fill="#7c8a96" font-size="9.5">${lbl}</text>` : ""}
          </g>
        `;
      })
      .join("");

    return `<svg class="mini-chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${bars}</svg>`;
  }

  function openMemberModal(m) {
    const c = m.content || {};
    const peakLabel = m.peak_hour !== null && m.peak_hour !== undefined ? `${String(m.peak_hour).padStart(2, "0")}h` : "--";
    const contentCards = [
      { label: "Tin chữ", val: c.text_only || 0 },
      { label: "Hình ảnh", val: c.images || 0 },
      { label: "Video", val: c.videos || 0 },
      { label: "Sticker", val: c.stickers || 0 },
      { label: "Liên kết", val: c.links || 0 },
      { label: "Trả lời", val: c.replies || 0 },
      { label: "Tệp khác", val: c.files || 0 },
      { label: "Voice msg", val: c.voice_msgs || 0 },
    ]
      .map(
        (item) => `
        <div class="content-mini-item">
          <div class="content-mini-label">${esc(item.label)}</div>
          <div class="content-mini-val">${fmtNumber(item.val)}</div>
        </div>`
      )
      .join("");

    const bestDayText = m.best_day
      ? `${m.best_day.day} (${fmtNumber(m.best_day.messages)} tin)`
      : "Chưa có";
    const userEmojisHtml = (m.top_emojis || []).length
      ? `<div class="modal-emoji-row">${(m.top_emojis || [])
          .map((em) => {
            const src = safeEmojiImg(em.url);
            const icon = src
              ? `<img src="${src}" alt="${esc(em.name)}" />`
              : `<span>${esc(em.name)}</span>`;
            const lbl = em.is_custom ? `:${esc(em.name)}:` : "";
            return `<span class="modal-emoji-chip">${icon}<span>${lbl} ${fmtNumber(em.count)}</span></span>`;
          })
          .join("")}</div>`
      : `<div class="cell-sub">Chưa ghi nhận emoji.</div>`;

    els.memberModalBody.innerHTML = `
      <div class="modal-head">
        <img class="modal-avatar" src="${safeImg(m.avatar, m.name)}" alt="${esc(m.name)}" />
        <div>
          <h3 id="modalMemberName">${esc(m.name)}</h3>
          <div class="member-handle">@${esc(m.username)} • ${esc(statusLabel(m.status))}</div>
          <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
            <span class="role-pill">
              <span class="role-dot" style="background-color:${esc(m.role_color)}"></span>
              ${esc(m.top_role)}
            </span>
            ${m.dashboard_badge && m.dashboard_badge.label ? `<span class="mini-tag custom-web-badge" style="background-color:${esc(m.dashboard_badge.color || "#7aa7ce")};color:#fff;">${esc(m.dashboard_badge.label)}</span>` : ""}
            ${m.cultivation && m.cultivation.realm_name ? `<span class="mini-tag realm-tag" style="border:1px solid ${esc(m.cultivation.realm_color || "#9CA3AF")};color:${esc(m.cultivation.realm_color || "#9CA3AF")};">${esc(m.cultivation.realm_badge || "")} ${esc(m.cultivation.realm_name)} (${fmtNumber(m.cultivation.exp || 0)} Tu Vi)</span>` : ""}
          </div>
        </div>
      </div>

      ${m.cultivation && Array.isArray(m.cultivation.innate) && m.cultivation.innate.length ? `
        <div class="destiny-pill-row">
          ${m.cultivation.innate.map((d) => `<span class="destiny-pill rarity-${esc(d.rarity || "green")}" title="${esc(d.summary || "")}">${esc(d.name)}</span>`).join("")}
        </div>
      ` : ""}

      <div style="display:flex;gap:8px;flex-wrap:wrap;">
        <span class="badge-soft">${esc(tenureBadge(m.days_in_server))}</span>
        <span class="badge-soft">${esc(m.chronotype || "Chưa xác định")}</span>
        ${m.favorite_channel ? `<span class="badge-soft">Kênh ruột: #${esc(m.favorite_channel)}</span>` : ""}
        ${m.top_partner_name ? `<span class="badge-soft">Tương tác nhiều nhất: ${esc(m.top_partner_name)} (${fmtNumber(m.top_partner_count)})</span>` : ""}
      </div>

      <div class="modal-stats-grid">
        <div class="modal-stat">
          <div class="modal-stat-label">Số ngày vào server</div>
          <div class="modal-stat-val">${fmtNumber(m.days_in_server)} ngày</div>
          <div class="cell-sub">Tham gia: ${esc(m.joined_at || "N/A")}</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Chuỗi ngày & Kỷ lục</div>
          <div class="modal-stat-val">Streak: ${fmtNumber(m.longest_streak || 0)} ngày</div>
          <div class="cell-sub">Hiện tại: ${fmtNumber(m.current_streak || 0)} • Kỷ lục: ${esc(bestDayText)}</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Tổng tin nhắn & Độ dài</div>
          <div class="modal-stat-val">${fmtNumber(m.messages)} tin</div>
          <div class="cell-sub">TB: ${Number(m.avg_words_per_msg || 0).toFixed(1)} từ/tin • Tổng: ${fmtNumber(c.word_count || 0)} từ</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Voice & Stream</div>
          <div class="modal-stat-val">${esc(fmtVoice(m.voice_seconds))}</div>
          <div class="cell-sub">Stream: ${esc(fmtVoice(m.voice_stream_seconds || 0))} • ${fmtNumber(m.active_days)} ngày hoạt động</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Reaction & Bị Tag</div>
          <div class="modal-stat-val">${fmtNumber(m.reactions_received || 0)} nhận</div>
          <div class="cell-sub">Thả: ${fmtNumber(m.reactions_given || 0)} • Bị tag: ${fmtNumber(m.mentioned_count || 0)} lần</div>
        </div>
        <div class="modal-stat">
          <div class="modal-stat-label">Lệnh bot & Chỉnh sửa</div>
          <div class="modal-stat-val">${fmtNumber(c.commands_used || 0)} lệnh</div>
          <div class="cell-sub">Sửa: ${fmtNumber(c.edits_count || 0)} • Xóa: ${fmtNumber(c.deletes_count || 0)} • Dài nhất: ${fmtNumber(c.max_msg_chars || 0)} ký tự</div>
        </div>
      </div>

      <div class="modal-section">
        <div class="modal-section-title">
          <span>Hoạt động 14 ngày gần nhất</span>
          <span class="cell-sub">Kỷ lục ngày: ${esc(bestDayText)}</span>
        </div>
        ${buildMiniDailySvg(m.daily_14d)}
      </div>

      <div class="modal-section">
        <div class="modal-section-title">
          <span>Khung giờ hoạt động (00h – 23h)</span>
          <span class="cell-sub">Cao điểm: ${esc(peakLabel)}</span>
        </div>
        ${buildMiniHourlySvg(m.hourly, m.peak_hour)}
      </div>

      <div class="modal-section">
        <div class="modal-section-title">
          <span>Emoji dùng nhiều nhất</span>
          <span class="cell-sub">Tổng: ${fmtNumber(m.total_emojis_used || 0)} lần</span>
        </div>
        ${userEmojisHtml}
      </div>

      <div class="modal-section">
        <div class="modal-section-title">
          <span>Loại nội dung đã gửi</span>
          <span class="cell-sub">Tag/Mention: ${fmtNumber(c.mentions || 0)} lần</span>
        </div>
        <div class="content-mini-grid">${contentCards}</div>
      </div>
    `;
    els.memberModal.hidden = false;
  }

  function renderSyncPanel(bf) {
    if (!bf || (!bf.running && !bf.paused && !bf.tracked_channels)) {
      els.syncCard.hidden = true;
      return;
    }

    els.syncCard.hidden = false;
    const tracked = Number(bf.tracked_channels || 0);
    const completed = Number(bf.completed_channels || 0);
    const pct = tracked > 0 ? Math.min(100, Number(bf.percent ?? ((completed / tracked) * 100))) : 0;

    els.syncStatusPill.classList.remove("done", "paused");
    els.syncBarFill.classList.remove("done");

    if (bf.paused) {
      els.syncStatusPill.textContent = "Đang tạm dừng";
      els.syncStatusPill.classList.add("paused");
    } else if (bf.running) {
      els.syncStatusPill.textContent = "Đang quét";
    } else if (bf.completed_all) {
      els.syncStatusPill.textContent = "Đã hoàn tất";
      els.syncStatusPill.classList.add("done");
      els.syncBarFill.classList.add("done");
    } else {
      els.syncStatusPill.textContent = "Chưa hoàn tất";
      els.syncStatusPill.classList.add("paused");
    }

    els.syncPercentText.textContent = `${pct.toFixed(1)}% (${completed}/${tracked} kênh/thread)`;
    els.syncBarFill.style.width = `${pct}%`;

    const curChannelText = bf.running
      ? `#${bf.current_channel || "..."} (${fmtNumber(bf.current_channel_scanned)} tin)`
      : bf.completed_all
        ? "Tất cả kênh đã đồng bộ"
        : bf.note || "Đang chờ tiếp tục";

    const cursorText = bf.running
      ? (bf.current_cursor_date ? `Đang tới ${bf.current_cursor_date}` : "Đang khởi tạo...")
      : (bf.earliest_message_date ? `Từ ${bf.earliest_message_date}` : "Chưa có dữ liệu");

    const speedText = bf.running
      ? `~${Number(bf.msgs_per_sec || 0).toFixed(1)} tin/s • ${fmtUptime(bf.elapsed_seconds)}`
      : (bf.paused ? "Đã tạm dừng" : "Chế độ theo dõi live");

    els.syncMetrics.innerHTML = `
      <div class="sync-metric-box">
        <div class="sync-metric-label">Kênh đang xử lý</div>
        <div class="sync-metric-val" title="${esc(curChannelText)}">${esc(curChannelText)}</div>
      </div>
      <div class="sync-metric-box">
        <div class="sync-metric-label">Mốc thời gian</div>
        <div class="sync-metric-val">${esc(cursorText)}</div>
      </div>
      <div class="sync-metric-box">
        <div class="sync-metric-label">Tổng tin nhắn đã quét</div>
        <div class="sync-metric-val">${fmtNumber(bf.scanned_messages)} tin</div>
      </div>
      <div class="sync-metric-box">
        <div class="sync-metric-label">Tốc độ & Thời gian</div>
        <div class="sync-metric-val">${esc(speedText)}</div>
      </div>
    `;

    const channels = bf.channels || [];
    els.syncChannelsToggle.textContent = state.showSyncChannels
      ? `Ẩn danh sách (${channels.length})`
      : `Chi tiết kênh (${channels.length})`;
    els.syncChannelsWrap.hidden = !state.showSyncChannels;

    if (state.showSyncChannels) {
      if (!channels.length) {
        els.syncChannelsList.innerHTML = `<div class="empty-state">Chưa có danh sách kênh.</div>`;
      } else {
        els.syncChannelsList.innerHTML = channels
          .map((ch) => {
            const isCurrent = bf.running && bf.current_channel_id && String(ch.channel_id) === String(bf.current_channel_id);
            const countVal = isCurrent ? Math.max(ch.messages_scanned, Number(bf.current_channel_scanned || 0)) : ch.messages_scanned;
            const badgeClass = ch.completed ? "done" : isCurrent ? "scanning" : "";
            const badgeText = ch.completed ? "Xong" : isCurrent ? "Đang quét" : "Chờ";
            return `
              <div class="sync-ch-item ${isCurrent ? "active" : ""}">
                <span class="sync-ch-name" title="#${esc(ch.name)}">#${esc(ch.name)}</span>
                <span class="sync-ch-meta">
                  <span>${fmtNumber(countVal)}</span>
                  <span class="sync-ch-badge ${badgeClass}">${badgeText}</span>
                </span>
              </div>
            `;
          })
          .join("");
      }
    }
  }

  function scheduleNextPoll(isRunning) {
    const desiredMs = isRunning ? 5000 : 30000;
    if (state.pollTimer && state.pollMs === desiredMs) return;
    if (state.pollTimer) clearInterval(state.pollTimer);
    state.pollMs = desiredMs;
    state.pollTimer = setInterval(fetchStats, desiredMs);
    if (els.autoRefreshLabel) {
      els.autoRefreshLabel.textContent = isRunning
        ? "Đang tự động cập nhật tiến trình mỗi 5 giây"
        : "Tự động làm mới mỗi 30 giây";
    }
  }

  function renderAll(data) {
    state.data = data;
    const nowTime = new Date().toLocaleTimeString("vi-VN");
    els.lastUpdated.textContent = `Cập nhật: ${nowTime}`;

    const bot = data.bot || {};
    els.botLiveDot.classList.toggle("offline", !bot.ready);
    els.botStatusText.textContent = bot.ready
      ? `${bot.name} Online • ${bot.latency_ms}ms • Up ${fmtUptime(bot.uptime_seconds)}`
      : "Bot đang khởi động...";

    if (!data.ready || !data.server) {
      els.noticeBanner.hidden = false;
      els.noticeBanner.textContent = "Bot đang kết nối tới Discord Gateway. Dữ liệu server sẽ xuất hiện trong giây lát...";
      return;
    }

    const s = data.server;
    const bf = s.backfill || {};
    els.noticeBanner.hidden = true;
    renderSyncPanel(bf);
    scheduleNextPoll(Boolean(bf.running));

    document.title = `${s.name} — Server Dashboard`;
    els.serverName.textContent = s.name;
    els.serverDesc.textContent = s.description;
    els.serverIcon.src = safeImg(s.icon, s.name);

    if (s.banner && s.banner.startsWith("https://cdn.discordapp.com/")) {
      els.heroBanner.style.backgroundImage = `url("${s.banner}")`;
    }

    if (s.boost_count > 0 || s.boost_tier > 0) {
      els.boostBadge.hidden = false;
      els.boostBadge.textContent = `Boost Lv.${s.boost_tier} (${s.boost_count})`;
    } else {
      els.boostBadge.hidden = true;
    }

    els.metaChips.innerHTML = [
      `Thành lập ${esc(s.created_at)} (${fmtNumber(s.age_days)} ngày)`,
      `${s.text_channels ?? s.public_text_channels} kênh chat`,
      `${s.voice_channels ?? s.public_voice_channels} kênh voice`,
      `${s.emoji_count} emojis`,
    ]
      .map((t) => `<span class="chip">${t}</span>`)
      .join("");

    els.tabMemberCount.textContent = fmtNumber(s.human_count);

    // KPIs
    els.kpiHumans.textContent = fmtNumber(s.human_count);
    const totalChannels = (s.text_channels ?? s.public_text_channels) + (s.voice_channels ?? s.public_voice_channels);
    els.kpiBots.textContent = `${s.bot_count} bot • ${totalChannels} kênh`;

    els.kpiOnline.textContent = fmtNumber(s.online_now);
    els.kpiPresenceSub.textContent = `Online ${s.presence.online} • Idle ${s.presence.idle} • DND ${s.presence.dnd}`;

    els.kpiMessages.textContent = fmtNumber(s.total_messages);
    els.kpiMessagesToday.textContent = `Hôm nay: +${fmtNumber(s.messages_today)} tin nhắn`;

    els.kpiVoice.textContent = fmtVoice(s.total_voice_seconds);
    els.kpiVoiceNow.textContent = `Đang trong voice: ${s.in_voice_now} người`;

    els.kpiAvgTenure.textContent = `${fmtNumber(s.avg_tenure_days)} ngày`;
    els.kpiServerAge.textContent = `Tuổi server: ${fmtNumber(s.age_days)} ngày`;

    els.kpiActiveToday.textContent = `${fmtNumber(s.active_today)} người`;
    els.kpiAfkCount.textContent = `Đang AFK: ${s.afk_count} thành viên`;

    // Presence bar
    const totalHumans = Math.max(s.human_count, 1);
    const segs = [
      { key: "online", label: "Trực tuyến", count: s.presence.online, color: "#6ba884", dot: "dot-online" },
      { key: "idle", label: "Chờ", count: s.presence.idle, color: "#d8a85e", dot: "dot-idle" },
      { key: "dnd", label: "Bận (DND)", count: s.presence.dnd, color: "#ce7878", dot: "dot-dnd" },
      { key: "offline", label: "Ngoại tuyến", count: s.presence.offline, color: "#9aa5b1", dot: "dot-offline" },
    ];
    els.presenceLegend.innerHTML = segs
      .map((g) => `<span class="legend-item"><span class="dot ${g.dot}"></span>${g.label}: <strong>${g.count}</strong></span>`)
      .join("");
    els.presenceBar.innerHTML = segs
      .filter((g) => g.count > 0)
      .map(
        (g) =>
          `<div class="presence-seg" style="width:${(g.count / totalHumans) * 100}%;background-color:${g.color}" title="${g.label}: ${g.count}"></div>`
      )
      .join("");

    // Tracking since note
    if (bf.earliest_message_date) {
      els.trackingSinceNote.textContent = `Tổng hợp lịch sử tin nhắn từ ${bf.earliest_message_date} tới nay (GMT+7)`;
    } else if (s.tracking_started_at) {
      const startDate = s.tracking_started_at.slice(0, 10);
      els.trackingSinceNote.textContent = `Dữ liệu ghi nhận từ ${startDate} (GMT+7)`;
    }

    // Daily Highlights + Charts
    const dailyChips = [];
    if (s.peak_day) {
      dailyChips.push(`Ngày kỷ lục: ${esc(s.peak_day.day)} (${fmtNumber(s.peak_day.messages)} tin)`);
    }
    if (s.avg_daily_messages > 0) {
      dailyChips.push(`Trung bình: ${fmtNumber(Math.round(s.avg_daily_messages))} tin/ngày`);
    }
    if (s.active_days_total > 0) {
      dailyChips.push(`Tổng ngày hoạt động: ${fmtNumber(s.active_days_total)} ngày`);
    }
    if (s.total_words > 0) {
      dailyChips.push(`Tổng từ: ${fmtNumber(s.total_words)} (TB ${Number(s.avg_words_per_msg || 0).toFixed(1)} từ/tin)`);
    }
    if (s.total_reactions > 0) {
      dailyChips.push(`Tổng reaction: ${fmtNumber(s.total_reactions)}`);
    }
    if ((s.joins_30d || 0) > 0 || (s.leaves_30d || 0) > 0) {
      dailyChips.push(`30N qua: +${s.joins_30d} vào / -${s.leaves_30d} rời`);
    }
    els.dailyHighlights.innerHTML = dailyChips.map((t) => `<span class="chip">${t}</span>`).join("");

    renderDailyChart(data.charts.daily_90d || data.charts.daily, state.dailyMetric, state.dailyRange, data.charts.monthly);
    renderHourlyChart(data.charts.hourly);

    // Weekday distribution
    const weekdays = data.charts.weekdays || [];
    const peakWd = weekdays.reduce((best, cur) => (cur.messages > (best ? best.messages : -1) ? cur : best), null);
    els.peakWeekdayBadge.textContent =
      peakWd && peakWd.messages > 0 ? `Sôi nổi nhất: ${peakWd.label}` : "Chưa có dữ liệu";
    renderBarList(
      els.weekdayDistList,
      weekdays.filter((w) => w.messages > 0),
      (w) => w.label,
      (w) => `${fmtNumber(w.messages)} tin`,
      (w) => w.messages,
      (w) => (peakWd && w.day_index === peakWd.day_index ? "#4f80aa" : "#8cb4d8"),
      "Chưa có dữ liệu theo thứ trong tuần."
    );

    // Server Top Emojis
    renderServerEmojis(data.charts.top_emojis || []);

    // Server Content Breakdown & Chronotype Distribution
    const contentData = data.charts.content || {};
    const contentItems = [
      { label: "Tin nhắn chữ", count: contentData.text_only || 0, color: "#7aa7ce" },
      { label: "Hình ảnh", count: contentData.images || 0, color: "#6ba884" },
      { label: "Trả lời (Reply)", count: contentData.replies || 0, color: "#8cb4d8" },
      { label: "Liên kết (Link)", count: contentData.links || 0, color: "#9b93c9" },
      { label: "Sticker", count: contentData.stickers || 0, color: "#d8a85e" },
      { label: "Video", count: contentData.videos || 0, color: "#5e8fb8" },
      { label: "Tệp đính kèm khác", count: contentData.files || 0, color: "#9aa5b1" },
      { label: "Tin nhắn thoại", count: contentData.voice_msgs || 0, color: "#c484a0" },
    ].filter((x) => x.count > 0);
    renderBarList(
      els.serverContentList,
      contentItems,
      (x) => x.label,
      (x) => fmtNumber(x.count),
      (x) => x.count,
      (x) => x.color,
      "Chưa có dữ liệu phân loại nội dung."
    );

    const chronoItems = (data.charts.chronotypes || []).filter((x) => x.count > 0);
    const chronoColors = {
      "Cú đêm (00h-04h)": "#5e8fb8",
      "Dậy sớm (05h-08h)": "#d8a85e",
      "Ban ngày (09h-17h)": "#6ba884",
      "Buổi tối (18h-23h)": "#7aa7ce",
    };
    renderBarList(
      els.chronotypeDistList,
      chronoItems,
      (x) => x.label,
      (x) => `${fmtNumber(x.count)} thành viên`,
      (x) => x.count,
      (x) => chronoColors[x.label] || "#7aa7ce",
      "Chưa có dữ liệu khung giờ thành viên."
    );

    // Overview lists
    renderLiveVoice(data.voice_live);
    renderRankList(
      els.quickChatters,
      (data.leaderboards.chatters || []).slice(0, 5),
      (m) => `${fmtNumber(m.messages)} tin`,
      (m) => `7 ngày qua: +${fmtNumber(m.messages_7d)} • ${fmtNumber(m.days_in_server)} ngày ở server`,
      "Chưa có dữ liệu tin nhắn."
    );
    renderRankList(
      els.quickVeterans,
      (data.leaderboards.veterans || []).slice(0, 5),
      (m) => `${fmtNumber(m.days_in_server)} ngày`,
      (m) => `Tham gia từ ${m.joined_at || "N/A"}`,
      "Chưa có dữ liệu thành viên."
    );

    // Members Table
    renderMembersTable();

    // Leaderboards Tab
    renderRankList(
      els.lbChatters,
      data.leaderboards.chatters || [],
      (m) => `${fmtNumber(m.messages)} tin`,
      (m) => `${m.active_days} ngày hoạt động • ${m.top_role}`,
      "Chưa có dữ liệu tin nhắn."
    );
    renderRankList(
      els.lbVeterans,
      data.leaderboards.veterans || [],
      (m) => `${fmtNumber(m.days_in_server)} ngày`,
      (m) => `Vào server: ${m.joined_at || "N/A"}`,
      "Chưa có dữ liệu thành viên."
    );
    renderRankList(
      els.lbVoice,
      data.leaderboards.voice || [],
      (m) => fmtVoice(m.voice_seconds),
      (m) => `${m.top_role} • ${fmtNumber(m.messages)} tin nhắn`,
      "Chưa có dữ liệu thời gian voice."
    );

    renderRankList(
      els.lbNightOwls,
      data.leaderboards.night_owls || [],
      (m) => `${fmtNumber(m.night_messages)} tin`,
      (m) => `Cao điểm: ${m.peak_hour !== null && m.peak_hour !== undefined ? String(m.peak_hour).padStart(2, "0") + "h" : "--"} • ${m.top_role}`,
      "Chưa có dữ liệu khung giờ khuya (00h–04h)."
    );

    renderRankList(
      els.lbMedia,
      data.leaderboards.media || [],
      (m) => `${fmtNumber(m.media_total)} media`,
      (m) => `Ảnh: ${fmtNumber((m.content || {}).images || 0)} • Video: ${fmtNumber((m.content || {}).videos || 0)}`,
      "Chưa có dữ liệu hình ảnh / video."
    );

    renderRankList(
      els.lbReplies,
      data.leaderboards.replies || [],
      (m) => `${fmtNumber((m.content || {}).replies || 0)} reply`,
      (m) => `Mention: ${fmtNumber((m.content || {}).mentions || 0)} • Sticker: ${fmtNumber((m.content || {}).stickers || 0)}`,
      "Chưa có dữ liệu lượt trả lời."
    );

    renderRankList(
      els.lbStreaks,
      data.leaderboards.streaks || [],
      (m) => `${fmtNumber(m.longest_streak)} ngày`,
      (m) => `Hiện tại: ${fmtNumber(m.current_streak || 0)} ngày • Tổng: ${fmtNumber(m.active_days)} ngày hoạt động`,
      "Chưa có dữ liệu chuỗi ngày liên tiếp."
    );

    renderRankList(
      els.lbBestDays,
      data.leaderboards.best_days || [],
      (m) => `${fmtNumber((m.best_day || {}).messages || 0)} tin`,
      (m) => `Ngày kỷ lục: ${(m.best_day || {}).day || "N/A"} • ${m.top_role}`,
      "Chưa có dữ liệu kỷ lục ngày."
    );

    renderRankList(
      els.lbEmojiUsers,
      data.leaderboards.emoji_users || [],
      (m) => `${fmtNumber(m.total_emojis_used)} lần`,
      (m) => {
        const top = (m.top_emojis || [])[0];
        if (!top) return m.top_role;
        const lbl = top.is_custom ? `:${top.name}:` : top.name;
        return `Hay dùng nhất: ${lbl} (${fmtNumber(top.count)})`;
      },
      "Chưa có dữ liệu sử dụng emoji."
    );

    renderPairsList(els.lbPairs, data.leaderboards.pairs || []);

    renderRankList(
      els.lbReactions,
      data.leaderboards.reactions || [],
      (m) => `${fmtNumber(m.reactions_received)} react`,
      (m) => `Đã thả: ${fmtNumber(m.reactions_given || 0)} • Kỷ lục 1 tin: ${fmtNumber((m.content || {}).max_msg_reactions || 0)}`,
      "Chưa có dữ liệu reaction."
    );

    renderRankList(
      els.lbMentioned,
      data.leaderboards.mentioned || [],
      (m) => `${fmtNumber(m.mentioned_count)} lần`,
      (m) => m.top_partner_name ? `Hay nói chuyện với: ${m.top_partner_name}` : m.top_role,
      "Chưa có dữ liệu lượt nhắc tên."
    );

    renderRankList(
      els.lbWriters,
      data.leaderboards.writers || [],
      (m) => `${Number(m.avg_words_per_msg || 0).toFixed(1)} từ/tin`,
      (m) => `Tổng: ${fmtNumber((m.content || {}).word_count || 0)} từ • Dài nhất: ${fmtNumber((m.content || {}).max_msg_chars || 0)} ký tự`,
      "Cần ít nhất 20 tin nhắn để xếp hạng độ dài."
    );

    renderBarList(
      els.topDomainsList,
      data.charts.top_domains || [],
      (d) => d.domain,
      (d) => `${fmtNumber(d.count)} link`,
      (d) => d.count,
      null,
      "Chưa có dữ liệu tên miền chia sẻ."
    );

    renderBarList(
      els.topCommandsList,
      data.charts.top_commands || [],
      (c) => `/${c.command}`,
      (c) => `${fmtNumber(c.count)} lần`,
      (c) => c.count,
      () => "#6ba884",
      "Chưa ghi nhận lượt gọi lệnh slash."
    );

    renderBarList(
      els.topVoiceChannelsList,
      data.charts.top_voice_channels || [],
      (v) => `Voice: ${v.channel_name}`,
      (v) => fmtVoice(v.voice_seconds),
      (v) => v.voice_seconds,
      () => "#9b93c9",
      "Chưa có dữ liệu phòng voice."
    );

    renderKaruta(data.leaderboards.karuta || []);

    const ecoSym = (data.economy && data.economy.currency_symbol) || "SC";
    if (els.ecoBoardSub && data.economy) {
      els.ecoBoardSub.textContent = `Tổng cung: ${fmtNumber(data.economy.total_supply)} ${ecoSym} • ${fmtNumber(data.economy.total_games)} ván Casino`;
    }
    if (els.lbRichest) {
      renderRankList(
        els.lbRichest,
        data.leaderboards.richest || [],
        (item) => `${fmtNumber(item.net_worth)} ${ecoSym}`,
        (item) => `Ví: ${fmtNumber(item.balance)} • Ngân hàng: ${fmtNumber(item.bank)}`,
        "Chưa có dữ liệu Economy."
      );
    }
    if (els.lbCasinoWinners) {
      renderRankList(
        els.lbCasinoWinners,
        data.leaderboards.casino_winners || [],
        (item) => `${item.casino_net >= 0 ? "+" : ""}${fmtNumber(item.casino_net)} ${ecoSym}`,
        (item) => `${fmtNumber(item.games_played)} ván • Tỉ lệ thắng ${Number(item.win_rate || 0).toFixed(1)}%`,
        "Chưa có dữ liệu Casino."
      );
    }

    renderRankList(
      els.lbTruong,
      data.leaderboards.truong || [],
      (item) => `${fmtNumber(item.count)} lần`,
      () => "Thành tích Yêu Trường",
      "Chưa có dữ liệu bảng xếp hạng Yêu Trường."
    );

    renderBarList(
      els.topChannelsList,
      data.leaderboards.channels || [],
      (c) => `#${c.channel_name}`,
      (c) => `${fmtNumber(c.message_count)} tin`,
      (c) => c.message_count,
      null,
      "Chưa có dữ liệu kênh."
    );

    renderBarList(
      els.rolesDistList,
      data.roles || [],
      (r) => r.name,
      (r) => `${fmtNumber(r.count)} người`,
      (r) => r.count,
      (r) => r.color,
      "Chưa có dữ liệu phân bố role."
    );
  }

  async function fetchStats() {
    els.refreshBtn.classList.add("loading");
    try {
      const resp = await fetch("/api/stats", { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const payload = await resp.json();
      renderAll(payload);
    } catch (err) {
      els.noticeBanner.hidden = false;
      els.noticeBanner.textContent = `Không thể tải dữ liệu từ dashboard API (${err.message}). Sẽ tự thử lại...`;
    } finally {
      els.refreshBtn.classList.remove("loading");
    }
  }

  // Tab Switching
  document.querySelectorAll(".tab-btn[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn[data-tab]").forEach((b) => {
        b.classList.toggle("active", b === btn);
        b.setAttribute("aria-selected", String(b === btn));
      });
      document.querySelectorAll(".tab-panel").forEach((panel) => {
        panel.classList.toggle("active", panel.id === `tab-${btn.dataset.tab}`);
      });
    });
  });

  // Chart Metric & Range Toggles
  document.querySelectorAll("#dailyMetricControl .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#dailyMetricControl .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      state.dailyMetric = btn.dataset.metric;
      if (state.data) {
        renderDailyChart(state.data.charts.daily_90d || state.data.charts.daily, state.dailyMetric, state.dailyRange, state.data.charts.monthly);
      }
    });
  });

  document.querySelectorAll("#dailyRangeControl .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#dailyRangeControl .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      state.dailyRange = btn.dataset.range === "monthly" ? "monthly" : Number(btn.dataset.range || 14);
      if (state.data) {
        renderDailyChart(state.data.charts.daily_90d || state.data.charts.daily, state.dailyMetric, state.dailyRange, state.data.charts.monthly);
      }
    });
  });

  // Member Filters, Search, Sort
  els.memberSearch.addEventListener("input", (e) => {
    state.searchQuery = e.target.value;
    renderMembersTable();
  });

  els.memberFilters.querySelectorAll(".filter-pill").forEach((pill) => {
    pill.addEventListener("click", () => {
      els.memberFilters.querySelectorAll(".filter-pill").forEach((p) => p.classList.toggle("active", p === pill));
      state.memberFilter = pill.dataset.filter;
      renderMembersTable();
    });
  });

  els.memberSort.addEventListener("change", (e) => {
    state.memberSort = e.target.value;
    renderMembersTable();
  });

  els.refreshBtn.addEventListener("click", fetchStats);
  els.syncChannelsToggle.addEventListener("click", () => {
    state.showSyncChannels = !state.showSyncChannels;
    if (state.data && state.data.server) {
      renderSyncPanel(state.data.server.backfill || {});
    }
  });

  // Modal Close
  els.modalCloseBtn.addEventListener("click", () => {
    els.memberModal.hidden = true;
  });
  els.memberModal.addEventListener("click", (e) => {
    if (e.target === els.memberModal) els.memberModal.hidden = true;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") els.memberModal.hidden = true;
  });

  // Boot & Auto-refresh
  fetchStats();
  scheduleNextPoll(false);
})();
