/**
 * RhymeGuard Home — YouTube-Style iPhone & iPad PWA Frontend (Vanilla JS)
 *
 * Manages:
 *   1. Authentic YouTube UI: Home feed, Explore Safe Topics, Watch History,
 *      expandable mobile search, collapsible iPad/Desktop sidebar, iPhone
 *      bottom tab bar, inline `youtube-nocookie.com` player, and filtered
 *      "Up Next" queue.
 *   2. iOS Home Screen polish: detects iPhone/iPad Safari outside standalone
 *      mode to show a dismissible "Add to Home Screen" guide banner.
 *   3. PIN-protected Parent Dashboard: live stats, device Wi-Fi setup guide,
 *      Live Filter Tester, rule manager, activity logs, Quiet Hours, settings.
 */
(() => {
  "use strict";

  // Centralized UI state for the current tab session.
  const state = {
    status: null,           // Last payload from GET /api/status
    activeNav: "home",      // home | explore | history
    activeCategory: null,   // Selected safe home-screen category ID
    currentSearch: "",      // Active search query (empty when browsing a feed)
    pinBuffer: "",          // Digits typed into the Parent PIN keypad modal
    parentAuthed: false,    // Whether browser holds a valid parent session cookie
    allRules: [],           // Cached list of filter rules for client-side filtering
    dashSettings: null,     // Last payload from GET /api/parent/settings
    categoriesDraft: [],    // Editable copy of home-screen topic categories
  };

  // Color palette for deterministic YouTube-style channel avatars and topic tiles.
  const AVATAR_COLORS = [
    "#d93025", "#1a73e8", "#188038", "#e37400",
    "#8e24aa", "#00897b", "#c2185b", "#3949ab",
  ];

  const TOPIC_GRADIENTS = [
    "linear-gradient(135deg, #1d4ed8, #3b82f6)",
    "linear-gradient(135deg, #15803d, #22c55e)",
    "linear-gradient(135deg, #b45309, #f59e0b)",
    "linear-gradient(135deg, #b91c1c, #ef4444)",
    "linear-gradient(135deg, #7e22ce, #a855f7)",
    "linear-gradient(135deg, #0f766e, #14b8a6)",
    "linear-gradient(135deg, #be185d, #ec4899)",
    "linear-gradient(135deg, #4338ca, #6366f1)",
  ];

  const $ = (id) => document.getElementById(id);

  // =========================================================================
  // Shared Utilities
  // =========================================================================

  /** Escape untrusted strings before interpolating into innerHTML templates. */
  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  /** Pick a deterministic avatar background color and 1-2 character initials from a channel name. */
  function channelAvatarStyle(name) {
    const clean = (name || "YT").trim();
    let hash = 0;
    for (let i = 0; i < clean.length; i++) {
      hash = (hash * 31 + clean.charCodeAt(i)) | 0;
    }
    const color = AVATAR_COLORS[Math.abs(hash) % AVATAR_COLORS.length];
    const parts = clean.split(/\s+/).filter(Boolean);
    const initials =
      parts.length >= 2
        ? (parts[0][0] + parts[1][0]).toUpperCase()
        : clean.slice(0, 2).toUpperCase();
    return { color, initials };
  }

  let toastTimer = null;
  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 2800);
  }

  /** Same-origin JSON fetch helper returning `{ ok, status, data }`. */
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

  /** Format Unix seconds as a concise relative time string ("5m ago"). */
  function formatTimeAgo(ts) {
    if (!ts) return "";
    const diff = Math.max(0, Math.floor(Date.now() / 1000) - ts);
    if (diff < 60) return "just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return new Date(ts * 1000).toLocaleDateString();
  }

  // =========================================================================
  // PWA Service Worker & iOS "Add to Home Screen" Guide
  // =========================================================================

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    });
  }

  /**
   * Show a one-time install banner on iPhone/iPad Safari when opened in a
   * regular browser tab (not yet added to the Home Screen).
   */
  function maybeShowIosInstallBanner() {
    const ua = window.navigator.userAgent || "";
    const isIos =
      /iPad|iPhone|iPod/.test(ua) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const isStandalone =
      window.navigator.standalone === true ||
      window.matchMedia("(display-mode: standalone)").matches;
    const dismissed = localStorage.getItem("rg_ios_install_dismissed") === "1";

    if (isIos && !isStandalone && !dismissed) {
      $("iosInstallBanner").classList.remove("hidden");
    }
  }

  // =========================================================================
  // Navigation Helpers (iPad Sidebar + iPhone Bottom Tab Bar)
  // =========================================================================

  /** Highlight the active top-level section across both sidebar and bottom bar. */
  function setActiveNav(navName) {
    state.activeNav = navName;
    document.querySelectorAll("[data-nav]").forEach((el) => {
      el.classList.toggle("active", el.dataset.nav === navName);
    });
    // Close iPad overlay sidebar after choosing a destination.
    document.body.classList.remove("sidebar-expanded-tablet");
  }

  /** Show exactly one primary content section (`feed`, `topics`, or `watch`). */
  function showSection(sectionName) {
    $("feedSection").classList.toggle("hidden", sectionName !== "feed");
    $("topicsSection").classList.toggle("hidden", sectionName !== "topics");
    $("watchSection").classList.toggle("hidden", sectionName !== "watch");
    // Hide top category chip bar while watching a video or browsing Explore tiles.
    $("categoryBar").classList.toggle("hidden", sectionName !== "feed" || state.activeNav === "history");
    if (sectionName !== "watch") {
      $("ytPlayer").src = "about:blank";
    }
  }

  // =========================================================================
  // Status, Category Chips & Sidebar Topics
  // =========================================================================

  /** Fetch public status, active filter mode, and customizable home categories. */
  async function loadStatus() {
    const { ok, data } = await api("/api/status");
    if (!ok) return;
    state.status = data;
    state.parentAuthed = Boolean(data.parent_authenticated);

    const appName = data.app_name || "RhymeGuard";
    $("appTitle").textContent = appName;
    document.title = appName;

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

    const categories = data.home_categories || [];
    renderCategories(categories);
    renderSidebarCategories(categories);
    renderTopicsGrid(categories);
  }

  /** Render YouTube-style category pills along the top of the Home feed. */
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
        setActiveNav("home");
        loadFeed(cat.id);
      });
      bar.appendChild(btn);
    });
  }

  /** Populate the Safe Topics shortcut list inside the iPad/Desktop left sidebar. */
  function renderSidebarCategories(categories) {
    const wrap = $("sidebarCategories");
    wrap.innerHTML = "";
    categories.forEach((cat) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "sidebar-item";
      btn.dataset.catId = cat.id;
      btn.innerHTML = `
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="3.2" fill="currentColor" stroke="none" />
        </svg>
        <span>${escapeHtml(cat.label)}</span>
      `;
      btn.addEventListener("click", () => {
        state.currentSearch = "";
        $("searchInput").value = "";
        $("clearSearchBtn").classList.add("hidden");
        setActiveNav("home");
        loadFeed(cat.id);
      });
      wrap.appendChild(btn);
    });
  }

  /** Render colorful tappable topic tiles for the Explore view. */
  function renderTopicsGrid(categories) {
    const grid = $("topicsGrid");
    grid.innerHTML = "";
    categories.forEach((cat, idx) => {
      const tile = document.createElement("button");
      tile.type = "button";
      tile.className = "topic-tile";
      tile.style.background = TOPIC_GRADIENTS[idx % TOPIC_GRADIENTS.length];
      tile.innerHTML = `
        <span>${escapeHtml(cat.label)}</span>
        <span class="topic-tile-sub">Tap to browse safe videos &rarr;</span>
      `;
      tile.addEventListener("click", () => {
        state.currentSearch = "";
        $("searchInput").value = "";
        setActiveNav("home");
        loadFeed(cat.id);
      });
      grid.appendChild(tile);
    });
  }

  function highlightActiveCategory(catId) {
    document.querySelectorAll("#categoryBar .chip").forEach((chip) => {
      chip.classList.toggle("active", chip.dataset.catId === catId);
    });
    document.querySelectorAll("#sidebarCategories .sidebar-item").forEach((item) => {
      item.classList.toggle("active", item.dataset.catId === catId);
    });
  }

  // =========================================================================
  // Loading Skeletons & State Cards
  // =========================================================================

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
        <div class="skeleton-meta-row">
          <div class="skeleton skeleton-avatar"></div>
          <div class="skeleton-lines">
            <div class="skeleton skeleton-line"></div>
            <div class="skeleton skeleton-line short"></div>
          </div>
        </div>
      `;
      loader.appendChild(card);
    }
    loader.classList.remove("hidden");
    $("videoGrid").innerHTML = "";
    $("emptyState").classList.add("hidden");
  }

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
        setActiveNav("home");
        const firstCat = state.status?.home_categories?.[0]?.id || "";
        loadFeed(firstCat);
      });
    }
  }

  // =========================================================================
  // Authentic YouTube Feed, Search & Watch History
  // =========================================================================

  /** Render YouTube-style video cards with channel avatars, durations, and metadata. */
  function renderVideos(videos, heading, filteredCount, emptyTitle, emptyMessage) {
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
        emptyTitle || "No matching safe videos",
        emptyMessage || "All results were filtered out or no videos matched this search. Try a different topic!"
      );
      return;
    }

    videos.forEach((v) => {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "video-card";
      const av = channelAvatarStyle(v.channel);
      const secondaryParts = [
        v.views,
        v.published || (v.watched_at ? `Watched ${formatTimeAgo(v.watched_at)}` : ""),
      ].filter(Boolean);

      card.innerHTML = `
        <div class="thumb-wrap">
          <img src="${escapeHtml(v.thumbnail)}" alt="" loading="lazy" />
          ${v.duration ? `<span class="duration-badge">${escapeHtml(v.duration)}</span>` : ""}
        </div>
        <div class="card-row">
          <div class="channel-avatar" style="background:${av.color}">${escapeHtml(av.initials)}</div>
          <div class="card-body">
            <h3 class="card-title">${escapeHtml(v.title)}</h3>
            <div class="card-channel">${escapeHtml(v.channel)}</div>
            ${secondaryParts.length ? `<div class="card-meta">${escapeHtml(secondaryParts.join(" • "))}</div>` : ""}
          </div>
        </div>
      `;
      card.addEventListener("click", () => openVideo(v.id));
      grid.appendChild(card);
    });
  }

  /** Fetch and render a safe Home category feed from `/api/feed`. */
  async function loadFeed(categoryId = "") {
    showSection("feed");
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

    const label = data.category?.label || "Home";
    renderVideos(data.videos || [], label, data.filtered_count || 0);
  }

  /** Fetch and render recently watched safe videos for the History tab. */
  async function loadHistory() {
    setActiveNav("history");
    showSection("feed");
    highlightActiveCategory("");
    showLoading(true);

    const { ok, data } = await api("/api/history");
    showLoading(false);

    if (data.quiet_hours_active) {
      $("feedHeader").classList.add("hidden");
      showStateCard("🌙", "Quiet Hours Active", data.message || "Video watching is paused right now.", false);
      return;
    }

    if (!ok) {
      showStateCard("📡", "Could not load watch history", data.error || "Try again in a moment.");
      return;
    }

    renderVideos(
      data.videos || [],
      "Watch History",
      data.filtered_count || 0,
      "No watch history yet",
      "Safe videos watched on your home network will appear here."
    );
  }

  /** Submit a search query to `/api/search` and render filtered results or a block card. */
  async function runSearch(query) {
    const trimmed = query.trim();
    $("ytHeader").classList.remove("mobile-search-active");
    if (!trimmed) {
      setActiveNav("home");
      loadFeed(state.activeCategory);
      return;
    }
    setActiveNav("home");
    showSection("feed");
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
  // Inline Watch View (Sticky Mobile Player + Filtered "Up Next")
  // =========================================================================

  /** Verify video against the filter via `/api/video/<id>` and load the player + Up Next. */
  async function openVideo(videoId) {
    showSection("watch");
    $("watchTitle").textContent = "Checking video against home filter...";
    $("watchChannel").textContent = "";
    $("watchStats").textContent = "";
    $("watchAvatar").textContent = "";
    $("watchDesc").textContent = "";
    $("watchDesc").classList.add("clamped");
    $("toggleDescBtn").classList.add("hidden");
    $("relatedList").innerHTML = "";
    $("ytPlayer").src = "about:blank";
    window.scrollTo({ top: 0, behavior: "smooth" });

    const { ok, status, data } = await api(`/api/video/${encodeURIComponent(videoId)}`);

    if (status === 403 || data.blocked) {
      showSection("feed");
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
      showSection("feed");
      showToast(data.error || "Could not load video");
      return;
    }

    const v = data.video || {};
    const av = channelAvatarStyle(v.channel);
    $("ytPlayer").src = data.embed_url;
    $("watchTitle").textContent = v.title || "";
    $("watchChannel").textContent = v.channel || "";
    $("watchStats").textContent = [v.views, v.duration].filter(Boolean).join(" • ");
    $("watchAvatar").textContent = av.initials;
    $("watchAvatar").style.background = av.color;

    const descText = (v.description || "").trim();
    $("watchDescBox").classList.toggle("hidden", !descText);
    $("watchDesc").textContent = descText;
    if (descText.length > 160) {
      $("toggleDescBtn").textContent = "...more";
      $("toggleDescBtn").classList.remove("hidden");
    }

    const pill = $("relatedFilteredPill");
    if (data.related_filtered_count > 0) {
      pill.textContent = `${data.related_filtered_count} filtered`;
      pill.classList.remove("hidden");
    } else {
      pill.classList.add("hidden");
    }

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

  function closeWatchView() {
    showSection(state.activeNav === "explore" ? "topics" : "feed");
  }

  // =========================================================================
  // Parent PIN Keypad Modal
  // =========================================================================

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
  // Parent Dashboard Overlay
  // =========================================================================

  async function openDashboard() {
    $("parentDashboard").classList.remove("hidden");
    document.body.style.overflow = "hidden";
    await loadDashboardOverview();
  }

  function closeDashboard() {
    $("parentDashboard").classList.add("hidden");
    document.body.style.overflow = "";
    loadStatus().then(() => {
      if (state.activeNav === "history") {
        loadHistory();
      } else if (state.activeNav === "explore") {
        showSection("topics");
      } else if (state.currentSearch) {
        runSearch(state.currentSearch);
      } else {
        loadFeed(state.activeCategory);
      }
    });
  }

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
  // Event Binding & App Bootstrap
  // =========================================================================

  function bindEvents() {
    // Sidebar collapse/expand button (iPad & Desktop).
    $("sidebarToggleBtn").addEventListener("click", () => {
      if (window.innerWidth <= 1024 && window.innerWidth >= 768) {
        document.body.classList.toggle("sidebar-expanded-tablet");
      } else {
        document.body.classList.toggle("sidebar-collapsed");
      }
    });

    // Brand logo returns to Home feed.
    $("brandBtn").addEventListener("click", () => {
      state.currentSearch = "";
      $("searchInput").value = "";
      $("clearSearchBtn").classList.add("hidden");
      setActiveNav("home");
      const firstCat = state.status?.home_categories?.[0]?.id || "";
      loadFeed(firstCat);
    });

    // Mobile expandable search bar triggers.
    $("mobileSearchOpenBtn").addEventListener("click", () => {
      $("ytHeader").classList.add("mobile-search-active");
      $("searchInput").focus();
    });
    $("mobileSearchBackBtn").addEventListener("click", () => {
      $("ytHeader").classList.remove("mobile-search-active");
    });

    $("searchInput").addEventListener("input", (e) => {
      $("clearSearchBtn").classList.toggle("hidden", !e.target.value);
    });

    $("clearSearchBtn").addEventListener("click", () => {
      $("searchInput").value = "";
      $("clearSearchBtn").classList.add("hidden");
      state.currentSearch = "";
      setActiveNav("home");
      loadFeed(state.activeCategory);
    });

    $("searchForm").addEventListener("submit", (e) => {
      e.preventDefault();
      runSearch($("searchInput").value);
    });

    // Shared navigation handlers for both iPad sidebar and iPhone bottom tab bar.
    document.querySelectorAll("[data-nav]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const dest = btn.dataset.nav;
        if (dest === "home") {
          state.currentSearch = "";
          $("searchInput").value = "";
          setActiveNav("home");
          loadFeed(state.activeCategory || state.status?.home_categories?.[0]?.id || "");
        } else if (dest === "explore") {
          setActiveNav("explore");
          showSection("topics");
          window.scrollTo({ top: 0, behavior: "smooth" });
        } else if (dest === "history") {
          loadHistory();
        }
      });
    });

    // Watch view back button & expandable description box.
    $("backToFeedBtn").addEventListener("click", () => closeWatchView());
    $("toggleDescBtn").addEventListener("click", () => {
      const desc = $("watchDesc");
      const expanded = !desc.classList.toggle("clamped");
      $("toggleDescBtn").textContent = expanded ? "Show less" : "...more";
    });

    // iOS Add to Home Screen banner dismiss.
    $("dismissIosBannerBtn").addEventListener("click", () => {
      localStorage.setItem("rg_ios_install_dismissed", "1");
      $("iosInstallBanner").classList.add("hidden");
    });

    // Parent access triggers (header, sidebar, and iPhone bottom bar).
    $("parentBtn").addEventListener("click", openPinModal);
    $("sidebarParentBtn").addEventListener("click", openPinModal);
    $("bottomParentBtn").addEventListener("click", openPinModal);

    // PIN modal controls & keypad.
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

    // Parent Dashboard controls.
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

  /** Bootstrap: wire DOM events, show iOS install tip if applicable, and load Home feed. */
  async function init() {
    bindEvents();
    maybeShowIosInstallBanner();
    await loadStatus();
    await loadFeed();
  }

  init();
})();
