/**
 * RhymeGuard Home — Frontend Application (Vanilla JS, Zero Dependencies)
 *
 * Manages two main surfaces inside the single-page PWA:
 *   1. Kid-facing YouTube UI: safe category feed, filtered search, inline
 *      `youtube-nocookie.com` video player, and filtered "Up Next" queue.
 *   2. PIN-protected Parent Dashboard: live stats, device Wi-Fi setup guide,
 *      Live Filter Tester, rule manager, activity logs, Quiet Hours, and settings.
 */
(() => {
  "use strict";

  // Centralized UI state kept in memory for the current tab session.
  const state = {
    status: null,           // Last payload from GET /api/status
    activeCategory: null,   // Selected safe home-screen category ID
    currentSearch: "",      // Active search query (empty when viewing a category feed)
    pinBuffer: "",          // Digits typed into the Parent PIN keypad modal
    parentAuthed: false,    // Whether the browser currently holds a valid parent session cookie
    allRules: [],           // Cached list of filter rules for client-side search/filtering
    dashSettings: null,     // Last payload from GET /api/parent/settings
    categoriesDraft: [],    // Editable copy of home-screen topic categories
  };

  // Shorthand helper for DOM ID lookups.
  const $ = (id) => document.getElementById(id);

  // =========================================================================
  // Shared Utilities
  // =========================================================================

  /**
   * Escape untrusted strings (video titles, channel names, queries, rule values)
   * before interpolating into innerHTML templates to prevent XSS.
   */
  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  let toastTimer = null;

  /** Briefly display a bottom floating notification pill. */
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  /**
   * Wrapper around `fetch` that sends same-origin cookies (for Parent auth),
   * sets JSON headers, and always returns `{ ok, status, data }`.
   */
  async function api(url, options = {}) {
    const resp = await fetch(url, {
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    let data = {};
    try {
      data = await resp.json();
    } catch (_) {
      data = {};
    }
    return { ok: resp.ok, status: resp.status, data };
  }

  /** Convert a Unix timestamp (seconds) into a relative string like "5m ago". */
  function formatTimeAgo(ts) {
    if (!ts) return "";
    const diff = Math.max(0, Math.floor(Date.now() / 1000) - ts);
    if (diff < 60) return "just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return new Date(ts * 1000).toLocaleDateString();
  }

  // =========================================================================
  // PWA Service Worker Registration
  // =========================================================================

  // Register `/sw.js` so iOS/Android "Add to Home Screen" launches the app shell cleanly.
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    });
  }

  // =========================================================================
  // App Status & Safe Category Chips
  // =========================================================================

  /** Fetch public app status (app name, filter/quiet-hours state, home categories). */
  async function loadStatus() {
    const { ok, data } = await api("/api/status");
    if (!ok) return;
    state.status = data;
    state.parentAuthed = Boolean(data.parent_authenticated);

    const appName = data.app_name || "RhymeGuard";
    $("appTitle").textContent = appName;
    document.title = appName;

    // Show a subtle warning banner if filtering is paused or Quiet Hours are active.
    const banner = $("statusBanner");
    if (!data.filter_enabled) {
      banner.textContent = "Notice: Nursery rhyme filter is currently paused by a parent.";
      banner.classList.remove("hidden");
    } else if (data.quiet_hours_active) {
      banner.textContent = `Quiet hours active (${data.quiet_hours_start} - ${data.quiet_hours_end}). Viewing is paused.`;
      banner.classList.remove("hidden");
    } else {
      banner.classList.add("hidden");
    }

    renderCategories(data.home_categories || []);
  }

  /** Render horizontally scrollable safe topic buttons below the search bar. */
  function renderCategories(categories) {
    const bar = $("categoryBar");
    bar.innerHTML = "";
    categories.forEach((cat, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip";
      btn.textContent = cat.label;
      btn.dataset.catId = cat.id;
      if (
        (state.activeCategory && state.activeCategory === cat.id) ||
        (!state.activeCategory && idx === 0 && !state.currentSearch)
      ) {
        btn.classList.add("active");
      }
      btn.addEventListener("click", () => {
        state.currentSearch = "";
        $("searchInput").value = "";
        $("clearSearchBtn").classList.add("hidden");
        loadFeed(cat.id);
      });
      bar.appendChild(btn);
    });
  }

  /** Update active pill styling to match the currently selected category. */
  function highlightActiveCategory(catId) {
    document.querySelectorAll("#categoryBar .chip").forEach((chip) => {
      chip.classList.toggle("active", chip.dataset.catId === catId);
    });
  }

  // =========================================================================
  // Loading Skeletons & Blocked/Empty State Cards
  // =========================================================================

  /** Toggle animated placeholder cards while waiting for YouTube search results. */
  function showLoading(show) {
    const loader = $("loadingGrid");
    if (!show) {
      loader.classList.add("hidden");
      return;
    }
    loader.innerHTML = "";
    for (let i = 0; i < 8; i++) {
      const card = document.createElement("div");
      card.className = "skeleton-card";
      card.innerHTML = `
        <div class="skeleton skeleton-thumb"></div>
        <div class="skeleton skeleton-line"></div>
        <div class="skeleton skeleton-line short"></div>
      `;
      loader.appendChild(card);
    }
    loader.classList.remove("hidden");
    $("videoGrid").innerHTML = "";
    $("emptyState").classList.add("hidden");
  }

  /** Display a centered friendly notice card (blocked query, Quiet Hours, or offline error). */
  function showStateCard(icon, title, message, showHomeBtn = true) {
    const el = $("emptyState");
    el.innerHTML = `
      <div class="state-icon">${escapeHtml(icon)}</div>
      <h3>${escapeHtml(title)}</h3>
      <p>${escapeHtml(message)}</p>
      ${showHomeBtn ? '<button type="button" class="btn btn-primary" id="stateHomeBtn">Back to Safe Videos</button>' : ""}
    `;
    el.classList.remove("hidden");
    const homeBtn = $("stateHomeBtn");
    if (homeBtn) {
      homeBtn.addEventListener("click", () => {
        state.currentSearch = "";
        $("searchInput").value = "";
        $("clearSearchBtn").classList.add("hidden");
        closeWatchView();
        const firstCat = state.status?.home_categories?.[0]?.id || "";
        loadFeed(firstCat);
      });
    }
  }

  // =========================================================================
  // Filtered Feed & Search Rendering
  // =========================================================================

  /** Render the grid of filtered video cards along with the hidden-count shield badge. */
  function renderVideos(videos, heading, filteredCount) {
    const grid = $("videoGrid");
    grid.innerHTML = "";
    $("emptyState").classList.add("hidden");

    const feedHeader = $("feedHeader");
    if (heading) {
      $("feedHeading").textContent = heading;
      feedHeader.classList.remove("hidden");
    } else {
      feedHeader.classList.add("hidden");
    }

    const badge = $("filteredBadge");
    if (filteredCount > 0) {
      badge.textContent = `${filteredCount} nursery rhyme video${filteredCount === 1 ? "" : "s"} hidden`;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }

    if (!videos || videos.length === 0) {
      showStateCard(
        "🛡️",
        "No matching safe videos",
        "All results were filtered out or no videos matched this search. Try a different topic!"
      );
      return;
    }

    videos.forEach((v) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "video-card";
      const metaParts = [v.views, v.published].filter(Boolean).join(" • ");
      card.innerHTML = `
        <div class="thumb-wrap">
          <img src="${escapeHtml(v.thumbnail)}" alt="" loading="lazy" />
          ${v.duration ? `<span class="duration-badge">${escapeHtml(v.duration)}</span>` : ""}
        </div>
        <div class="card-body">
          <h3 class="card-title">${escapeHtml(v.title)}</h3>
          <div class="card-channel">${escapeHtml(v.channel)}</div>
          ${metaParts ? `<div class="card-meta">${escapeHtml(metaParts)}</div>` : ""}
        </div>
      `;
      card.addEventListener("click", () => openVideo(v.id));
      grid.appendChild(card);
    });
  }

  /** Load a safe home category feed from `/api/feed`. */
  async function loadFeed(categoryId = "") {
    closeWatchView();
    state.activeCategory = categoryId || state.status?.home_categories?.[0]?.id || "";
    highlightActiveCategory(state.activeCategory);
    showLoading(true);

    const qs = state.activeCategory ? `?category=${encodeURIComponent(state.activeCategory)}` : "";
    const { ok, data } = await api(`/api/feed${qs}`);
    showLoading(false);

    if (data.quiet_hours_active) {
      $("feedHeader").classList.add("hidden");
      showStateCard("🌙", "Quiet Hours Active", data.message || "Video watching is paused right now.", false);
      return;
    }

    if (!ok) {
      showStateCard("📡", "Could not load videos", data.error || "Check your home internet connection.");
      return;
    }

    const label = data.category?.label || "Safe Videos";
    renderVideos(data.videos || [], label, data.filtered_count || 0);
  }

  /** Submit a search query to `/api/search` and display safe results or a block card. */
  async function runSearch(query) {
    const trimmed = query.trim();
    if (!trimmed) {
      loadFeed(state.activeCategory);
      return;
    }
    closeWatchView();
    state.currentSearch = trimmed;
    highlightActiveCategory("");
    showLoading(true);

    const { ok, data } = await api(`/api/search?q=${encodeURIComponent(trimmed)}`);
    showLoading(false);

    if (data.quiet_hours_active) {
      $("feedHeader").classList.add("hidden");
      showStateCard("🌙", "Quiet Hours Active", data.message || "Video watching is paused right now.", false);
      return;
    }

    if (data.query_blocked) {
      $("feedHeader").classList.add("hidden");
      showStateCard(
        "🛡️",
        "Nursery Rhymes Are Blocked",
        `This search was blocked by your home filter (${data.reason || "nursery rhyme rule"}). Try searching for science, animals, LEGO, or crafts!`
      );
      return;
    }

    if (!ok) {
      showStateCard("📡", "Search unavailable", data.error || "Unable to reach YouTube right now.");
      return;
    }

    renderVideos(data.videos || [], `Results for "${trimmed}"`, data.filtered_count || 0);
  }

  // =========================================================================
  // Inline Watch View (Gated Video Player + Filtered "Up Next")
  // =========================================================================

  /**
   * Request playback approval from `/api/video/<id>`.
   * The backend re-checks full video tags & descriptions and returns either
   * HTTP 403 (blocked) or an embed URL plus filtered "Up Next" videos.
   */
  async function openVideo(videoId) {
    $("feedSection").classList.add("hidden");
    $("watchSection").classList.remove("hidden");
    $("watchTitle").textContent = "Checking video against home filter...";
    $("watchChannel").textContent = "";
    $("watchStats").textContent = "";
    $("watchDesc").textContent = "";
    $("relatedList").innerHTML = "";
    $("ytPlayer").src = "about:blank";
    window.scrollTo({ top: 0, behavior: "smooth" });

    const { ok, status, data } = await api(`/api/video/${encodeURIComponent(videoId)}`);

    if (status === 403 || data.blocked) {
      closeWatchView();
      $("feedHeader").classList.add("hidden");
      $("videoGrid").innerHTML = "";
      showStateCard(
        "🛡️",
        data.quiet_hours_active ? "Quiet Hours Active" : "Video Blocked by RhymeGuard",
        data.reason || "This video matched a nursery rhyme filter rule."
      );
      return;
    }

    if (!ok) {
      closeWatchView();
      showToast(data.error || "Could not load video");
      return;
    }

    const v = data.video || {};
    $("ytPlayer").src = data.embed_url;
    $("watchTitle").textContent = v.title || "";
    $("watchChannel").textContent = v.channel || "";
    $("watchStats").textContent = [v.views, v.duration].filter(Boolean).join(" • ");
    $("watchDesc").textContent = v.description || "";

    const pill = $("relatedFilteredPill");
    if (data.related_filtered_count > 0) {
      pill.textContent = `${data.related_filtered_count} filtered`;
      pill.classList.remove("hidden");
    } else {
      pill.classList.add("hidden");
    }

    // Render safe "Up Next" sidebar / mobile list.
    const relList = $("relatedList");
    relList.innerHTML = "";
    (data.related || []).forEach((item) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "related-card";
      card.innerHTML = `
        <div class="related-thumb">
          <img src="${escapeHtml(item.thumbnail)}" alt="" loading="lazy" />
          ${item.duration ? `<span class="duration-badge">${escapeHtml(item.duration)}</span>` : ""}
        </div>
        <div class="related-info">
          <div class="related-title">${escapeHtml(item.title)}</div>
          <div class="related-ch">${escapeHtml(item.channel)}</div>
          <div class="related-ch">${escapeHtml(item.views || "")}</div>
        </div>
      `;
      card.addEventListener("click", () => openVideo(item.id));
      relList.appendChild(card);
    });
  }

  /** Stop video playback by resetting the iframe and return to the video grid. */
  function closeWatchView() {
    $("ytPlayer").src = "about:blank";
    $("watchSection").classList.add("hidden");
    $("feedSection").classList.remove("hidden");
  }

  // =========================================================================
  // Parent PIN Keypad Modal
  // =========================================================================

  /** Render visual PIN entry dots corresponding to `state.pinBuffer.length`. */
  function renderPinDots() {
    const container = $("pinDots");
    container.innerHTML = "";
    const count = Math.max(4, state.pinBuffer.length);
    for (let i = 0; i < count; i++) {
      const dot = document.createElement("span");
      dot.className = "pin-dot" + (i < state.pinBuffer.length ? " filled" : "");
      container.appendChild(dot);
    }
  }

  /** Open the PIN keypad modal (or jump straight to the dashboard if already authenticated). */
  function openPinModal() {
    if (state.parentAuthed) {
      openDashboard();
      return;
    }
    state.pinBuffer = "";
    $("pinError").classList.add("hidden");
    $("pinHint").textContent = state.status?.pin_is_default
      ? "Enter Parent PIN (default is 1234)."
      : "Enter your Parent PIN to manage nursery rhyme filters.";
    renderPinDots();
    $("pinModal").classList.remove("hidden");
  }

  function closePinModal() {
    $("pinModal").classList.add("hidden");
    state.pinBuffer = "";
  }

  /** Authenticate with POST /api/parent/login and open the Parent Dashboard on success. */
  async function submitPin() {
    if (state.pinBuffer.length < 4) {
      $("pinError").textContent = "Enter at least 4 digits.";
      $("pinError").classList.remove("hidden");
      return;
    }
    const { ok, data } = await api("/api/parent/login", {
      method: "POST",
      body: JSON.stringify({ pin: state.pinBuffer }),
    });
    if (!ok) {
      $("pinError").textContent = data.error || "Incorrect PIN";
      $("pinError").classList.remove("hidden");
      state.pinBuffer = "";
      renderPinDots();
      return;
    }
    state.parentAuthed = true;
    closePinModal();
    openDashboard();
  }

  // =========================================================================
  // Parent Dashboard Overlay (Overview, Rules, Activity Log, Settings)
  // =========================================================================

  async function openDashboard() {
    $("parentDashboard").classList.remove("hidden");
    document.body.style.overflow = "hidden";
    await loadDashboardOverview();
  }

  /** Close the dashboard and refresh the kid-facing feed so rule changes apply right away. */
  function closeDashboard() {
    $("parentDashboard").classList.add("hidden");
    document.body.style.overflow = "";
    loadStatus().then(() => {
      if (state.currentSearch) {
        runSearch(state.currentSearch);
      } else {
        loadFeed(state.activeCategory);
      }
    });
  }

  /** Switch between dashboard tabs and fetch fresh data for the active tab. */
  function switchDashTab(tabName) {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("hidden", p.id !== `tab-${tabName}`);
    });
    if (tabName === "overview") loadDashboardOverview();
    if (tabName === "rules") loadRules();
    if (tabName === "logs") loadLogs();
    if (tabName === "settings") loadSettingsTab();
  }

  /** Load Overview stats, quick filter toggles, and home Wi-Fi connection URLs. */
  async function loadDashboardOverview() {
    const { ok, status, data } = await api("/api/parent/dashboard");
    if (status === 401) {
      state.parentAuthed = false;
      closeDashboard();
      openPinModal();
      return;
    }
    if (!ok) return;

    state.dashSettings = data.settings;
    const stats = data.stats || {};
    $("statBlockedToday").textContent = stats.blocked_today ?? 0;
    $("statTotalBlocked").textContent = stats.total_blocked ?? 0;
    $("statWatchedToday").textContent = stats.watched_today ?? 0;
    $("statActiveRules").textContent = stats.active_rules ?? 0;

    $("defaultPinAlert").classList.toggle("hidden", !data.settings.pin_is_default);

    const badge = $("dashFilterBadge");
    if (data.settings.filter_enabled) {
      badge.textContent = `Filter Active (${data.settings.strictness})`;
      badge.classList.remove("paused");
    } else {
      badge.textContent = "Filter Paused";
      badge.classList.add("paused");
    }

    $("quickFilterToggle").checked = Boolean(data.settings.filter_enabled);
    document.querySelectorAll("#strictnessGroup button").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.level === data.settings.strictness);
    });

    // Show LAN IP and `.local` addresses for connecting phones & tablets.
    const net = data.network || {};
    $("lanPrimaryUrl").textContent = net.primary_url || window.location.origin;
    const pillsWrap = $("allLanUrls");
    pillsWrap.innerHTML = "";
    (net.urls || []).forEach((u) => {
      const span = document.createElement("span");
      span.className = "url-pill";
      span.textContent = u;
      pillsWrap.appendChild(span);
    });

    const reasonsWrap = $("topReasonsList");
    const reasons = stats.top_reasons || [];
    if (!reasons.length) {
      reasonsWrap.innerHTML = '<span class="muted">No blocked activity recorded yet.</span>';
    } else {
      reasonsWrap.innerHTML = "";
      reasons.forEach((r) => {
        const row = document.createElement("div");
        row.className = "reason-row";
        row.innerHTML = `<span>${escapeHtml(r.reason)}</span><strong>${r.count}</strong>`;
        reasonsWrap.appendChild(row);
      });
    }
  }

  // ---- Filter Rules Tab ----

  async function loadRules() {
    const { ok, data } = await api("/api/parent/rules");
    if (!ok) return;
    state.allRules = data.rules || [];
    renderRulesList();
  }

  /** Filter and render rules in memory based on the type dropdown and search box. */
  function renderRulesList() {
    const typeFilter = $("ruleFilterType").value;
    const searchQ = $("ruleSearchInput").value.trim().toLowerCase();

    const filtered = state.allRules.filter((r) => {
      if (typeFilter !== "all" && r.rule_type !== typeFilter) return false;
      if (searchQ && !r.value.toLowerCase().includes(searchQ)) return false;
      return true;
    });

    $("rulesCount").textContent = filtered.length;
    const container = $("rulesList");
    container.innerHTML = "";

    const labels = {
      block_channel: "Block Channel",
      block_keyword: "Block Keyword",
      allow_channel: "Allow Channel",
      allow_video: "Allow Video",
    };

    if (!filtered.length) {
      container.innerHTML = '<p class="muted">No rules match this filter.</p>';
      return;
    }

    filtered.forEach((rule) => {
      const row = document.createElement("div");
      row.className = "rule-row";
      row.innerHTML = `
        <div class="rule-left">
          <span class="rule-badge badge-${escapeHtml(rule.rule_type)}">${escapeHtml(labels[rule.rule_type] || rule.rule_type)}</span>
          <strong>${escapeHtml(rule.value)}</strong>
          ${rule.is_builtin ? '<span class="rule-badge badge-builtin">Preset</span>' : ""}
        </div>
        <div class="rule-actions">
          <input type="checkbox" class="toggle-switch" ${rule.enabled ? "checked" : ""} aria-label="Toggle rule" />
          <button type="button" class="btn btn-danger btn-sm">Delete</button>
        </div>
      `;

      // Toggle rule enabled/disabled via PATCH /api/parent/rules/<id>.
      const toggle = row.querySelector("input[type='checkbox']");
      toggle.addEventListener("change", async () => {
        const res = await api(`/api/parent/rules/${rule.id}`, {
          method: "PATCH",
          body: JSON.stringify({ enabled: toggle.checked }),
        });
        if (res.ok) {
          rule.enabled = toggle.checked;
          showToast(toggle.checked ? "Rule enabled" : "Rule disabled");
        }
      });

      // Permanently remove a rule via DELETE /api/parent/rules/<id>.
      const delBtn = row.querySelector("button");
      delBtn.addEventListener("click", async () => {
        const res = await api(`/api/parent/rules/${rule.id}`, { method: "DELETE" });
        if (res.ok) {
          state.allRules = state.allRules.filter((x) => x.id !== rule.id);
          renderRulesList();
          showToast("Rule removed");
        }
      });

      container.appendChild(row);
    });
  }

  // ---- Activity Log Tab ----

  /** Fetch and render recent blocked attempts and watched videos with quick actions. */
  async function loadLogs() {
    const action = $("logActionFilter").value;
    const qs = action ? `?limit=120&action=${encodeURIComponent(action)}` : "?limit=120";
    const { ok, data } = await api(`/api/parent/logs${qs}`);
    if (!ok) return;

    const list = $("logsList");
    list.innerHTML = "";
    const logs = data.logs || [];
    if (!logs.length) {
      list.innerHTML = '<p class="muted">No activity logged yet.</p>';
      return;
    }

    const actionLabels = {
      blocked_video: "Blocked Video",
      blocked_search: "Blocked Search",
      blocked_result: "Filtered Result",
      watched: "Watched",
    };

    logs.forEach((entry) => {
      const row = document.createElement("div");
      row.className = "log-row";
      const isBlocked = entry.action.startsWith("blocked_");
      const badgeClass = isBlocked ? "badge-block_channel" : "badge-allow_video";
      const heading =
        entry.title || (entry.query ? `Search: "${entry.query}"` : entry.video_id || "Activity");
      const meta = [
        entry.channel ? `Channel: ${entry.channel}` : "",
        entry.reason ? `Reason: ${entry.reason}` : "",
        entry.client_ip ? `Device: ${entry.client_ip}` : "",
        formatTimeAgo(entry.created_at),
      ]
        .filter(Boolean)
        .join(" • ");

      row.innerHTML = `
        <div class="log-info">
          <span class="rule-badge ${badgeClass}">${escapeHtml(actionLabels[entry.action] || entry.action)}</span>
          <div class="log-title">${escapeHtml(heading)}</div>
          <div class="log-meta">${escapeHtml(meta)}</div>
        </div>
        <div class="rule-actions"></div>
      `;

      // Provide one-tap moderation buttons directly inside the log list.
      const actionsDiv = row.querySelector(".rule-actions");
      if (!isBlocked && entry.channel) {
        const blockBtn = document.createElement("button");
        blockBtn.type = "button";
        blockBtn.className = "btn btn-danger btn-sm";
        blockBtn.textContent = "Block Channel";
        blockBtn.addEventListener("click", async () => {
          const r = await api("/api/parent/quick-block", {
            method: "POST",
            body: JSON.stringify({ rule_type: "block_channel", value: entry.channel }),
          });
          if (r.ok) showToast(`Blocked channel: ${entry.channel}`);
        });
        actionsDiv.appendChild(blockBtn);
      } else if (isBlocked && entry.video_id) {
        const allowBtn = document.createElement("button");
        allowBtn.type = "button";
        allowBtn.className = "btn btn-secondary btn-sm";
        allowBtn.textContent = "Allow Video";
        allowBtn.addEventListener("click", async () => {
          const r = await api("/api/parent/quick-block", {
            method: "POST",
            body: JSON.stringify({ rule_type: "allow_video", value: entry.video_id }),
          });
          if (r.ok) showToast("Added video to allowlist");
        });
        actionsDiv.appendChild(allowBtn);
      }

      list.appendChild(row);
    });
  }

  // ---- Settings Tab ----

  /** Populate settings inputs and the home-category list editor. */
  async function loadSettingsTab() {
    const { ok, data } = await api("/api/parent/settings");
    if (!ok) return;
    const s = data.settings;
    state.dashSettings = s;
    state.categoriesDraft = JSON.parse(JSON.stringify(s.home_categories || []));

    $("setAppName").value = s.app_name || "RhymeGuard Tube";
    $("setBlockQueries").checked = Boolean(s.block_search_queries);
    $("setQuietEnabled").checked = Boolean(s.quiet_hours_enabled);
    $("setQuietStart").value = s.quiet_hours_start || "20:00";
    $("setQuietEnd").value = s.quiet_hours_end || "07:00";
    $("setApiKey").value = "";
    $("apiKeyStatus").textContent = s.has_youtube_api_key
      ? "A custom YouTube Data API v3 key is saved. Enter a new value to replace it."
      : "Using built-in zero-API-key mode (no YouTube API key required).";

    renderCategoriesEditor();
  }

  function renderCategoriesEditor() {
    const wrap = $("categoriesEditor");
    wrap.innerHTML = "";
    state.categoriesDraft.forEach((cat, idx) => {
      const row = document.createElement("div");
      row.className = "cat-row";
      row.innerHTML = `
        <div>
          <strong>${escapeHtml(cat.label)}</strong>
          <div class="muted">${escapeHtml(cat.query)}</div>
        </div>
        <button type="button" class="btn btn-danger btn-sm">Remove</button>
      `;
      row.querySelector("button").addEventListener("click", async () => {
        if (state.categoriesDraft.length <= 1) {
          showToast("Keep at least one home category");
          return;
        }
        state.categoriesDraft.splice(idx, 1);
        await saveCategoriesDraft();
      });
      wrap.appendChild(row);
    });
  }

  async function saveCategoriesDraft() {
    const res = await api("/api/parent/settings", {
      method: "PUT",
      body: JSON.stringify({ home_categories: state.categoriesDraft }),
    });
    if (res.ok) {
      state.categoriesDraft = res.data.settings.home_categories;
      renderCategoriesEditor();
      showToast("Home categories updated");
    }
  }

  // =========================================================================
  // Event Binding & Bootstrap
  // =========================================================================

  /** Attach all DOM event listeners once during app initialization. */
  function bindEvents() {
    // Brand logo resets to the first safe home category.
    $("brandBtn").addEventListener("click", () => {
      state.currentSearch = "";
      $("searchInput").value = "";
      $("clearSearchBtn").classList.add("hidden");
      const firstCat = state.status?.home_categories?.[0]?.id || "";
      loadFeed(firstCat);
    });

    $("searchInput").addEventListener("input", (e) => {
      $("clearSearchBtn").classList.toggle("hidden", !e.target.value);
    });

    $("clearSearchBtn").addEventListener("click", () => {
      $("searchInput").value = "";
      $("clearSearchBtn").classList.add("hidden");
      state.currentSearch = "";
      loadFeed(state.activeCategory);
    });

    $("searchForm").addEventListener("submit", (e) => {
      e.preventDefault();
      runSearch($("searchInput").value);
    });

    $("backToFeedBtn").addEventListener("click", () => closeWatchView());

    // Parent PIN modal triggers and touch keypad handling.
    $("parentBtn").addEventListener("click", openPinModal);
    $("closePinModal").addEventListener("click", closePinModal);
    $("pinModal").addEventListener("click", (e) => {
      if (e.target === $("pinModal")) closePinModal();
    });

    $("pinKeypad").addEventListener("click", (e) => {
      const btn = e.target.closest("button");
      if (!btn) return;
      if (btn.dataset.digit !== undefined && state.pinBuffer.length < 8) {
        state.pinBuffer += btn.dataset.digit;
      } else if (btn.dataset.action === "back") {
        state.pinBuffer = state.pinBuffer.slice(0, -1);
      } else if (btn.dataset.action === "clear") {
        state.pinBuffer = "";
      }
      $("pinError").classList.add("hidden");
      renderPinDots();
    });

    $("pinSubmitBtn").addEventListener("click", submitPin);

    // Allow typing the PIN on physical keyboards (desktop / iPad keyboard).
    window.addEventListener("keydown", (e) => {
      if ($("pinModal").classList.contains("hidden")) return;
      if (/^\d$/.test(e.key) && state.pinBuffer.length < 8) {
        state.pinBuffer += e.key;
        renderPinDots();
      } else if (e.key === "Backspace") {
        state.pinBuffer = state.pinBuffer.slice(0, -1);
        renderPinDots();
      } else if (e.key === "Enter") {
        submitPin();
      } else if (e.key === "Escape") {
        closePinModal();
      }
    });

    // Parent Dashboard navigation & quick toggles.
    $("exitDashboardBtn").addEventListener("click", closeDashboard);
    $("logoutParentBtn").addEventListener("click", async () => {
      await api("/api/parent/logout", { method: "POST" });
      state.parentAuthed = false;
      closeDashboard();
      showToast("Parent Dashboard locked");
    });

    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchDashTab(btn.dataset.tab));
    });

    $("quickFilterToggle").addEventListener("change", async (e) => {
      const res = await api("/api/parent/settings", {
        method: "PUT",
        body: JSON.stringify({ filter_enabled: e.target.checked }),
      });
      if (res.ok) {
        showToast(e.target.checked ? "Nursery rhyme filter enabled" : "Filter paused");
        loadDashboardOverview();
      }
    });

    $("strictnessGroup").addEventListener("click", async (e) => {
      const btn = e.target.closest("button[data-level]");
      if (!btn) return;
      const res = await api("/api/parent/settings", {
        method: "PUT",
        body: JSON.stringify({ strictness: btn.dataset.level }),
      });
      if (res.ok) {
        showToast(`Strictness set to ${btn.dataset.level}`);
        loadDashboardOverview();
      }
    });

    $("copyUrlBtn").addEventListener("click", async () => {
      const url = $("lanPrimaryUrl").textContent;
      try {
        await navigator.clipboard.writeText(url);
        showToast("Copied home Wi-Fi URL!");
      } catch (_) {
        showToast(url);
      }
    });

    // Live Filter Tester form.
    $("testFilterForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const params = new URLSearchParams();
      if ($("testUrlInput").value.trim()) params.set("url", $("testUrlInput").value.trim());
      if ($("testTitleInput").value.trim()) params.set("title", $("testTitleInput").value.trim());
      if ($("testChannelInput").value.trim()) params.set("channel", $("testChannelInput").value.trim());

      const box = $("testResultBox");
      box.className = "test-result";
      box.textContent = "Testing...";
      box.classList.remove("hidden");

      const { ok, data } = await api(`/api/parent/test-filter?${params.toString()}`);
      if (!ok) {
        box.className = "test-result blocked";
        box.textContent = data.error || "Test failed";
        return;
      }
      box.className = "test-result " + (data.blocked ? "blocked" : "allowed");
      const vidTitle = data.tested_video?.title || "(no title)";
      const vidCh = data.tested_video?.channel ? ` — ${data.tested_video.channel}` : "";
      box.innerHTML = `
        <strong>${data.blocked ? "BLOCKED" : "ALLOWED"}</strong>: ${escapeHtml(vidTitle)}${escapeHtml(vidCh)}<br/>
        <span>${escapeHtml(data.reason)}</span>
      `;
    });

    // Custom rule creation & filtering.
    $("addRuleForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const rule_type = $("newRuleType").value;
      const value = $("newRuleValue").value.trim();
      if (!value) return;
      const { ok, data } = await api("/api/parent/rules", {
        method: "POST",
        body: JSON.stringify({ rule_type, value }),
      });
      if (!ok) {
        showToast(data.error || "Could not add rule");
        return;
      }
      $("newRuleValue").value = "";
      showToast("Rule added");
      loadRules();
    });

    $("ruleFilterType").addEventListener("change", renderRulesList);
    $("ruleSearchInput").addEventListener("input", renderRulesList);

    $("resetRulesBtn").addEventListener("click", async () => {
      if (!confirm("Restore all built-in nursery rhyme channel and keyword presets?")) return;
      const res = await api("/api/parent/rules/reset-defaults", { method: "POST" });
      if (res.ok) {
        showToast("Built-in presets restored");
        loadRules();
      }
    });

    // Activity Log controls.
    $("logActionFilter").addEventListener("change", loadLogs);
    $("refreshLogsBtn").addEventListener("click", loadLogs);
    $("clearLogsBtn").addEventListener("click", async () => {
      if (!confirm("Clear all activity logs?")) return;
      const res = await api("/api/parent/logs", { method: "DELETE" });
      if (res.ok) {
        showToast("Activity log cleared");
        loadLogs();
      }
    });

    // Settings, categories, and PIN change forms.
    $("settingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        app_name: $("setAppName").value.trim() || "RhymeGuard Tube",
        block_search_queries: $("setBlockQueries").checked,
        quiet_hours_enabled: $("setQuietEnabled").checked,
        quiet_hours_start: $("setQuietStart").value || "20:00",
        quiet_hours_end: $("setQuietEnd").value || "07:00",
      };
      const apiKey = $("setApiKey").value.trim();
      if (apiKey) payload.youtube_api_key = apiKey;

      const { ok, data } = await api("/api/parent/settings", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      if (ok) {
        showToast("Settings saved");
        loadSettingsTab();
      } else {
        showToast(data.error || "Could not save settings");
      }
    });

    $("addCategoryForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const label = $("newCatLabel").value.trim();
      const query = $("newCatQuery").value.trim();
      if (!label || !query) return;
      state.categoriesDraft.push({ label, query });
      $("newCatLabel").value = "";
      $("newCatQuery").value = "";
      await saveCategoriesDraft();
    });

    $("changePinForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const current_pin = $("currentPinInput").value.trim();
      const new_pin = $("newPinInput").value.trim();
      const { ok, data } = await api("/api/parent/change-pin", {
        method: "POST",
        body: JSON.stringify({ current_pin, new_pin }),
      });
      if (!ok) {
        showToast(data.error || "Could not change PIN");
        return;
      }
      $("currentPinInput").value = "";
      $("newPinInput").value = "";
      showToast("Parent PIN updated!");
    });
  }

  /** Entry point: wire listeners, load server status, and populate the first safe feed. */
  async function init() {
    bindEvents();
    await loadStatus();
    await loadFeed();
  }

  init();
})();
