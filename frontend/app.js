(() => {
  "use strict";

  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  if (tg) {
    tg.ready();
    tg.expand();
    try {
      tg.setHeaderColor("#070b14");
      tg.setBackgroundColor("#070b14");
    } catch (_) {}
  }

  const state = {
    config: null,
    token: null,
    user: null,
    me: null,
    courses: [],
    currentCourse: null,
    currentLectures: [],
    lectureFilter: "all",
    adminTab: "content",
    hlsInstance: null,
    activeLecture: null,
    watermarkTimer: null,
    tokenTimer: null,
    progressTimer: null,
    tokenExpiresAt: 0,
    playerOpen: false,
    shieldActive: false,
  };

  // ---------------- Utilities ----------------

  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function fmtTime(sec) {
    sec = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    if (h > 0) return `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function fmtDate(epoch) {
    if (!epoch) return "Lifetime";
    return new Date(epoch * 1000).toLocaleString();
  }

  let toastTimer = null;
  function showToast(msg, ms = 3200) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), ms);
  }

  async function api(path, options = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
    if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
    const res = await fetch(path, Object.assign({}, options, { headers }));
    let data = {};
    try {
      data = await res.json();
    } catch (_) {}
    if (!res.ok) {
      const err = new Error(data.detail || `Request failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function haptic(type = "light") {
    try {
      if (tg && tg.HapticFeedback) tg.HapticFeedback.impactOccurred(type);
    } catch (_) {}
  }

  // ---------------- Global Anti-Piracy Deterrents ----------------

  document.addEventListener("contextmenu", (e) => {
    if (e.target.tagName !== "INPUT" && e.target.tagName !== "TEXTAREA") {
      e.preventDefault();
    }
  });

  document.addEventListener("dragstart", (e) => e.preventDefault());

  document.addEventListener("keydown", (e) => {
    const k = (e.key || "").toLowerCase();
    const ctrlOrMeta = e.ctrlKey || e.metaKey;
    if (
      k === "f12" ||
      (ctrlOrMeta && ["s", "u", "p"].includes(k)) ||
      (ctrlOrMeta && e.shiftKey && ["i", "j", "c"].includes(k))
    ) {
      e.preventDefault();
      if (state.playerOpen) {
        triggerBlurShield("Restricted shortcut detected. Event logged.", "shortcut_attempt");
      } else {
        showToast("Protected portal: shortcut disabled.");
      }
    }
    if (k === "printscreen" && state.playerOpen) {
      triggerBlurShield("Screenshot key detected. Playback paused & logged.", "printscreen_attempt");
    }
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden && state.playerOpen) {
      triggerBlurShield("App/Tab switched away. Playback paused for security.", "tab_hidden");
    }
  });

  window.addEventListener("blur", () => {
    if (state.playerOpen && state.activeLecture && state.activeLecture.mode !== "bunny_embed") {
      triggerBlurShield("Window focus lost. Possible screen capture paused.", "window_blur");
    }
  });

  function reportSecurityEvent(eventName, details = {}) {
    if (!state.token) return;
    api("/api/security/event", {
      method: "POST",
      body: JSON.stringify({
        event: eventName,
        lecture_id: state.activeLecture ? state.activeLecture.id : null,
        details,
      }),
    }).catch(() => {});
  }

  // ---------------- Boot & Auth ----------------

  async function init() {
    try {
      state.config = await api("/api/config");
    } catch (err) {
      $("authStatus").textContent = "Server se connect nahi ho saka. FastAPI backend run karein.";
      return;
    }

    const initData = tg && tg.initData ? tg.initData : "";
    if (initData) {
      $("authStatus").textContent = "Verifying Telegram HMAC signature...";
      try {
        const res = await api("/api/auth/telegram", {
          method: "POST",
          body: JSON.stringify({ init_data: initData }),
        });
        onLoginSuccess(res);
        return;
      } catch (err) {
        $("authStatus").textContent = `Auth Failed: ${err.message}`;
        $("authActions").classList.remove("hidden");
        return;
      }
    }

    // Outside Telegram WebApp
    if (state.config.demo_mode) {
      $("authStatus").textContent = "Local preview mode enabled. Telegram se bahar test karne ke liye Demo Preview start karein.";
      $("authActions").classList.remove("hidden");
      $("demoLoginBtn").classList.remove("hidden");
      $("demoLoginBtn").onclick = async () => {
        try {
          const res = await api("/api/auth/demo", { method: "POST" });
          onLoginSuccess(res);
        } catch (err) {
          showToast(err.message);
        }
      };
    } else {
      $("authStatus").textContent = "Ye app sirf Telegram ke andar khulta hai (verified initData required).";
      $("authActions").classList.remove("hidden");
      if (state.config.bot_username) {
        const link = $("openBotLink");
        link.href = `https://t.me/${state.config.bot_username}`;
        link.classList.remove("hidden");
      }
    }
  }

  async function onLoginSuccess(res) {
    state.token = res.token;
    state.user = res.user;
    $("authScreen").classList.add("hidden");
    $("appShell").classList.remove("hidden");
    $("userPillText").textContent = `ID: ${res.user.user_id}`;
    $("welcomeHeading").textContent = `Namaste, ${res.user.first_name || "Student"}`;
    if (res.user.demo) {
      $("headerSubtitle").textContent = "Demo Mode • Protection Active";
    }
    if (res.user.is_admin) {
      $("adminNavBtn").classList.remove("hidden");
    }

    bindUI();
    await refreshStudentData();
  }

  async function refreshStudentData() {
    try {
      const [me, courseResp] = await Promise.all([api("/api/me"), api("/api/courses")]);
      state.me = me;
      state.courses = courseResp.courses || [];
      $("statCourseCount").textContent = String(state.courses.length);
      const anyUnlocked = state.courses.some((c) => c.has_access);
      $("statAccessLabel").textContent = me.is_admin
        ? "Admin"
        : anyUnlocked
        ? "Active"
        : "Locked";
      renderCourses();
      renderSecurityView();
    } catch (err) {
      showToast(err.message);
      if (err.status === 401) {
        setTimeout(() => location.reload(), 1200);
      }
    }
  }

  // ---------------- Navigation ----------------

  function bindUI() {
    document.querySelectorAll(".bottom-nav .nav-item").forEach((btn) => {
      btn.onclick = () => {
        haptic("light");
        switchNav(btn.dataset.nav);
      };
    });

    $("courseSearch").oninput = () => renderCourses();
    $("backToCoursesBtn").onclick = () => showView("viewCourses");

    $("lectureFilterTabs").querySelectorAll(".tab-pill").forEach((btn) => {
      btn.onclick = () => {
        $("lectureFilterTabs").querySelectorAll(".tab-pill").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.lectureFilter = btn.dataset.filter;
        renderLectures();
      };
    });

    $("adminSubtabs").querySelectorAll(".tab-pill").forEach((btn) => {
      btn.onclick = () => {
        $("adminSubtabs").querySelectorAll(".tab-pill").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.adminTab = btn.dataset.tab;
        loadAdminTab();
      };
    });

    $("closePlayerBtn").onclick = closePlayer;
    $("resumeShieldBtn").onclick = () => {
      state.shieldActive = false;
      $("blurShield").classList.add("hidden");
      const v = $("secureVideo");
      if (!v.classList.contains("hidden")) {
        v.play().catch(() => {});
      }
    };

    bindPlayerControls();

    if (tg && tg.BackButton) {
      tg.BackButton.onClick(() => {
        if (state.playerOpen) {
          closePlayer();
        } else if (!$("viewCourseDetail").classList.contains("hidden")) {
          showView("viewCourses");
        }
      });
    }
  }

  function showView(viewId) {
    document.querySelectorAll(".view").forEach((v) => v.classList.add("hidden"));
    $(viewId).classList.remove("hidden");
    if (tg && tg.BackButton) {
      if (viewId === "viewCourseDetail" || state.playerOpen) tg.BackButton.show();
      else tg.BackButton.hide();
    }
  }

  function switchNav(nav) {
    document.querySelectorAll(".bottom-nav .nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.nav === nav);
    });
    if (nav === "courses") showView("viewCourses");
    if (nav === "security") {
      renderSecurityView();
      showView("viewSecurity");
    }
    if (nav === "admin" && state.user && state.user.is_admin) {
      showView("viewAdmin");
      loadAdminStats();
      loadAdminTab();
    }
  }

  // ---------------- Courses & Lectures ----------------

  function renderCourses() {
    const q = ($("courseSearch").value || "").trim().toLowerCase();
    const list = state.courses.filter(
      (c) =>
        !q ||
        c.title.toLowerCase().includes(q) ||
        (c.subject_tag || "").toLowerCase().includes(q) ||
        (c.description || "").toLowerCase().includes(q)
    );
    const container = $("coursesList");
    if (!list.length) {
      container.innerHTML = `<div class="empty-state">Koi batch nahi mila.</div>`;
      return;
    }

    container.innerHTML = list
      .map(
        (c) => `
      <article class="course-card" data-course-id="${c.id}">
        <div class="course-top">
          <span class="chip chip-tag">${escapeHtml(c.subject_tag || "Batch")}</span>
          <span class="chip ${c.has_access ? "chip-ok" : "chip-lock"}">
            ${c.has_access ? "✓ Unlocked" : "🔒 Locked"}
          </span>
        </div>
        <h3>${escapeHtml(c.title)}</h3>
        <p>${escapeHtml(c.description || "")}</p>
        <div class="course-meta">
          <span>🎬 ${c.video_count || 0} Videos &nbsp;•&nbsp; 📄 ${c.pdf_count || 0} PDFs</span>
          <span>${c.badge ? escapeHtml(c.badge) : "Protected →"}</span>
        </div>
      </article>`
      )
      .join("");

    container.querySelectorAll(".course-card").forEach((card) => {
      card.onclick = () => openCourse(Number(card.dataset.courseId));
    });
  }

  async function openCourse(courseId) {
    haptic("light");
    try {
      const data = await api(`/api/courses/${courseId}`);
      state.currentCourse = data;
      state.currentLectures = data.lectures || [];
      $("courseDetailHeader").innerHTML = `
        <span class="chip ${data.has_access ? "chip-ok" : "chip-lock"}">
          ${data.has_access ? "✓ Full Access Active" : "🔒 Join Channel / Batch Required"}
        </span>
        <h2>${escapeHtml(data.course.title)}</h2>
        <p>${escapeHtml(data.course.description || "")}</p>
      `;
      state.lectureFilter = "all";
      $("lectureFilterTabs").querySelectorAll(".tab-pill").forEach((b) => {
        b.classList.toggle("active", b.dataset.filter === "all");
      });
      renderLectures();
      showView("viewCourseDetail");
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderLectures() {
    const container = $("chaptersContainer");
    const filtered = state.currentLectures.filter(
      (l) => state.lectureFilter === "all" || l.kind === state.lectureFilter
    );
    if (!filtered.length) {
      container.innerHTML = `<div class="empty-state">Is filter me koi lecture nahi hai.</div>`;
      return;
    }

    const grouped = new Map();
    for (const lec of filtered) {
      const key = lec.chapter || "Lectures";
      if (!grouped.has(key)) grouped.set(key, []);
      grouped.get(key).push(lec);
    }

    let html = "";
    for (const [chapter, lecs] of grouped.entries()) {
      html += `<div class="chapter-block"><div class="chapter-title">${escapeHtml(chapter)}</div>`;
      for (const l of lecs) {
        const meta = [];
        if (l.kind === "video" && l.duration_seconds) meta.push(fmtTime(l.duration_seconds));
        if (l.source_type === "telegram_message" || l.source_type === "pdf_telegram") meta.push("TG Protected");
        else if (l.source_type === "bunny_stream") meta.push("DRM/Signed");
        else meta.push("Signed Proxy");
        if (l.is_free_preview) meta.push("Free Preview");
        const statusIcon = l.locked ? "🔒" : l.completed ? "✅" : "▶";
        html += `
          <div class="lecture-row ${l.locked ? "locked" : ""}" data-lec-id="${l.id}">
            <div class="lec-icon ${l.kind === "pdf" ? "pdf" : ""}">${l.kind === "pdf" ? "📄" : "🎬"}</div>
            <div class="lec-info">
              <div class="lec-title">${escapeHtml(l.title)}</div>
              <div class="lec-sub">${escapeHtml(meta.join(" • "))}</div>
            </div>
            <div class="lec-status">${statusIcon}</div>
          </div>`;
      }
      html += `</div>`;
    }
    container.innerHTML = html;

    container.querySelectorAll(".lecture-row").forEach((row) => {
      row.onclick = () => launchLecture(Number(row.dataset.lecId));
    });
  }

  // ---------------- Protected Player ----------------

  async function launchLecture(lectureId) {
    haptic("medium");
    try {
      const data = await api(`/api/lectures/${lectureId}/access`, { method: "POST" });
      if (data.mode === "telegram_sent") {
        showToast(data.message || "Protected lecture aapke Telegram bot chat me bhej diya gaya hai!", 4800);
        return;
      }
      openPlayer(data);
    } catch (err) {
      showToast(err.message, 4200);
    }
  }

  function setupWatermarks(text) {
    const floatEl = $("watermarkFloat");
    const gridEl = $("watermarkGrid");
    gridEl.innerHTML = Array.from({ length: 24 }, () => `<span>${escapeHtml(text)}</span>`).join("");

    const move = () => {
      const nowStr = new Date().toLocaleTimeString();
      floatEl.textContent = `${text}  •  ${nowStr}`;
      const top = 10 + Math.random() * 68;
      const left = 6 + Math.random() * 58;
      floatEl.style.top = `${top}%`;
      floatEl.style.left = `${left}%`;
    };
    move();
    clearInterval(state.watermarkTimer);
    state.watermarkTimer = setInterval(move, 3500);
  }

  function startTokenCountdown(expiresIn) {
    state.tokenExpiresAt = Date.now() + expiresIn * 1000;
    const update = () => {
      const left = Math.max(0, Math.floor((state.tokenExpiresAt - Date.now()) / 1000));
      $("tokenTimer").textContent = left > 0 ? `Token: ${fmtTime(left)}` : "Token Expired";
    };
    update();
    clearInterval(state.tokenTimer);
    state.tokenTimer = setInterval(update, 1000);
  }

  function openPlayer(data) {
    state.playerOpen = true;
    state.shieldActive = false;
    state.activeLecture = { id: data.lecture.id, mode: data.mode, title: data.lecture.title };
    $("playerModal").classList.remove("hidden");
    $("blurShield").classList.add("hidden");
    $("playerTitle").textContent = data.lecture.title;
    $("playerDescription").textContent = data.lecture.description || "";
    setupWatermarks(data.watermark || `ID:${state.user.user_id}`);
    startTokenCountdown(data.expires_in || 180);

    const video = $("secureVideo");
    const iframe = $("secureIframe");
    const controls = $("customControls");
    const loader = $("playerLoader");
    video.classList.add("hidden");
    iframe.classList.add("hidden");
    controls.classList.add("hidden");
    if (loader) loader.classList.add("hidden");
    $("timeCurrent").textContent = "0:00";
    $("timeTotal").textContent = data.lecture.duration_seconds ? fmtTime(data.lecture.duration_seconds) : "0:00";
    $("seekSlider").value = "0";

    if (state.hlsInstance) {
      state.hlsInstance.destroy();
      state.hlsInstance = null;
    }

    if (data.mode === "bunny_embed") {
      iframe.src = data.embed_url;
      iframe.classList.remove("hidden");
    } else if (data.mode === "pdf_url") {
      iframe.src = `${data.stream_url}#toolbar=0&navpanes=0&scrollbar=1`;
      iframe.classList.remove("hidden");
    } else if (data.mode === "hls_url") {
      video.classList.remove("hidden");
      controls.classList.remove("hidden");
      if (window.Hls && window.Hls.isSupported()) {
        const hls = new window.Hls({ enableWorker: true, lowLatencyMode: false });
        hls.loadSource(data.stream_url);
        hls.attachMedia(video);
        hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
          video.play().catch(() => {});
        });
        hls.on(window.Hls.Events.ERROR, (_, errData) => {
          if (errData.fatal) {
            showToast("Stream error ya token expire ho gaya. Lecture dobara kholein.");
          }
        });
        state.hlsInstance = hls;
      } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
        video.src = data.stream_url;
        video.play().catch(() => {});
      } else {
        showToast("Aapka browser HLS video support nahi karta.");
      }
      startProgressSync(data.lecture.id, video);
    } else if (data.mode === "mp4_url") {
      video.classList.remove("hidden");
      controls.classList.remove("hidden");
      if (loader) {
        $("playerLoaderText").textContent = "Loading protected lecture...";
        loader.classList.remove("hidden");
      }
      video.src = data.stream_url;
      video.load();
      video.play().catch(() => {});
      startProgressSync(data.lecture.id, video);
    }

    if (tg && tg.BackButton) tg.BackButton.show();
  }

  function triggerBlurShield(reason, eventName) {
    if (!state.playerOpen || state.shieldActive) return;
    state.shieldActive = true;
    const video = $("secureVideo");
    if (!video.classList.contains("hidden")) {
      video.pause();
    }
    $("blurReason").textContent = reason;
    $("blurShield").classList.remove("hidden");
    reportSecurityEvent(eventName, { reason });
  }

  function startProgressSync(lectureId, video) {
    clearInterval(state.progressTimer);
    state.progressTimer = setInterval(() => {
      if (!state.playerOpen || video.paused || !video.duration) return;
      api(`/api/lectures/${lectureId}/progress`, {
        method: "POST",
        body: JSON.stringify({
          position_seconds: Math.floor(video.currentTime || 0),
          duration_seconds: Math.floor(video.duration || 0),
          completed: video.currentTime / video.duration > 0.85,
        }),
      }).catch(() => {});
    }, 10000);
  }

  function closePlayer() {
    state.playerOpen = false;
    state.shieldActive = false;
    clearInterval(state.watermarkTimer);
    clearInterval(state.tokenTimer);
    clearInterval(state.progressTimer);

    const video = $("secureVideo");
    const iframe = $("secureIframe");
    video.pause();
    video.removeAttribute("src");
    video.load();
    iframe.src = "about:blank";
    if (state.hlsInstance) {
      state.hlsInstance.destroy();
      state.hlsInstance = null;
    }

    $("playerModal").classList.add("hidden");
    if (state.activeLecture && state.currentCourse) {
      openCourse(state.currentCourse.course.id);
    }
    state.activeLecture = null;
    if (tg && tg.BackButton && $("viewCourseDetail").classList.contains("hidden")) {
      tg.BackButton.hide();
    }
  }

  function bindPlayerControls() {
    const video = $("secureVideo");
    const seek = $("seekSlider");

    video.addEventListener("play", () => { $("btnPlayPause").textContent = "❚❚"; });
    video.addEventListener("pause", () => { $("btnPlayPause").textContent = "▶"; });
    video.addEventListener("loadedmetadata", () => {
      if (video.duration && isFinite(video.duration)) {
        $("timeTotal").textContent = fmtTime(video.duration);
      }
    });
    video.addEventListener("waiting", () => {
      if (!state.playerOpen || video.classList.contains("hidden")) return;
      $("playerLoaderText").textContent = "Buffering stream...";
      $("playerLoader").classList.remove("hidden");
    });
    video.addEventListener("canplay", () => {
      $("playerLoader").classList.add("hidden");
    });
    video.addEventListener("playing", () => {
      $("playerLoader").classList.add("hidden");
    });
    video.addEventListener("error", () => {
      if (!state.playerOpen || video.classList.contains("hidden")) return;
      const errCode = video.error ? video.error.code : 0;
      const msg =
        errCode === 4
          ? "Video format/codec supported nahi hai ya stream load nahi hua."
          : "Stream load error. Dobara try karein.";
      $("playerLoaderText").textContent = msg;
      $("playerLoader").classList.remove("hidden");
      showToast(msg);
    });
    video.addEventListener("timeupdate", () => {
      if (!video.duration) return;
      seek.value = String((video.currentTime / video.duration) * 100);
      $("timeCurrent").textContent = fmtTime(video.currentTime);
      $("timeTotal").textContent = fmtTime(video.duration);
    });
    video.addEventListener("ended", () => {
      if (state.activeLecture) {
        api(`/api/lectures/${state.activeLecture.id}/progress`, {
          method: "POST",
          body: JSON.stringify({
            position_seconds: Math.floor(video.duration || 0),
            duration_seconds: Math.floor(video.duration || 0),
            completed: true,
          }),
        }).catch(() => {});
      }
    });

    $("btnPlayPause").onclick = () => {
      if (video.paused) video.play().catch(() => {});
      else video.pause();
    };
    $("btnRewind").onclick = () => { video.currentTime = Math.max(0, video.currentTime - 10); };
    $("btnForward").onclick = () => { video.currentTime = Math.min(video.duration || 0, video.currentTime + 10); };
    $("btnMute").onclick = () => {
      video.muted = !video.muted;
      $("btnMute").textContent = video.muted ? "🔇" : "🔊";
    };
    $("speedSelect").onchange = (e) => {
      video.playbackRate = Number(e.target.value) || 1;
    };
    seek.oninput = () => {
      if (video.duration) video.currentTime = (Number(seek.value) / 100) * video.duration;
    };
    $("btnFullscreen").onclick = () => {
      const stage = $("playerStage");
      if (!document.fullscreenElement) {
        if (stage.requestFullscreen) stage.requestFullscreen().catch(() => {});
      } else {
        document.exitFullscreen().catch(() => {});
      }
    };
  }

  // ---------------- Security View ----------------

  function renderSecurityView() {
    if (!state.me) return;
    const ch = state.me.channel || {};
    $("securityCard").innerHTML = `
      <h3>Your Account</h3>
      <div class="kv-row"><span>Telegram ID</span><strong>${escapeHtml(state.me.user_id)}</strong></div>
      <div class="kv-row"><span>Username</span><strong>${escapeHtml(state.me.username ? "@" + state.me.username : "—")}</strong></div>
      <div class="kv-row"><span>Channel Membership</span><strong>${ch.configured ? (ch.is_member ? "✓ Joined" : "✗ Not Joined") : "DB Mode / Not Set"}</strong></div>
      <div class="kv-row"><span>Active Enrollments</span><strong>${(state.me.enrollments || []).length}</strong></div>
      <div class="kv-row"><span>Single-Device Lock</span><strong>${state.me.security.single_session ? "Enabled" : "Off"}</strong></div>
      <div class="kv-row"><span>Stream Token TTL</span><strong>${state.me.security.playback_ttl_seconds}s</strong></div>
    `;
  }

  // ---------------- Admin Panel ----------------

  async function loadAdminStats() {
    try {
      const s = await api("/api/admin/stats");
      $("adminStatsGrid").innerHTML = `
        <div class="admin-stat-card"><strong>${s.total_users}</strong><span>Users</span></div>
        <div class="admin-stat-card"><strong>${s.active_enrollments}</strong><span>Enrollments</span></div>
        <div class="admin-stat-card"><strong>${s.total_courses}</strong><span>Batches</span></div>
        <div class="admin-stat-card"><strong>${s.total_lectures}</strong><span>Lectures</span></div>
        <div class="admin-stat-card"><strong>${s.banned_users}</strong><span>Banned</span></div>
        <div class="admin-stat-card"><strong style="color:${s.security_alerts_24h ? "#fca5a5" : "#6ee7b7"}">${s.security_alerts_24h}</strong><span>Alerts (24h)</span></div>
      `;
    } catch (err) {
      showToast(err.message);
    }
  }

  async function loadAdminTab() {
    const body = $("adminTabContent");
    body.innerHTML = `<div class="empty-state">Loading...</div>`;
    try {
      if (state.adminTab === "content") await renderAdminContent(body);
      if (state.adminTab === "access") await renderAdminAccess(body);
      if (state.adminTab === "invites") renderAdminInvites(body);
      if (state.adminTab === "logs") await renderAdminLogs(body);
    } catch (err) {
      body.innerHTML = `<div class="empty-state">${escapeHtml(err.message)}</div>`;
    }
  }

  async function renderAdminContent(body) {
    const data = await api("/api/admin/courses");
    const courses = data.courses || [];
    const courseOptions = courses
      .map((c) => `<option value="${c.id}">#${c.id} — ${escapeHtml(c.title)}</option>`)
      .join("");

    body.innerHTML = `
      <div class="info-card">
        <h3>+ Create New Batch</h3>
        <form id="createCourseForm" class="form-grid">
          <div class="form-field"><label>Batch Title</label><input name="title" required placeholder="e.g. UPSC Polity Batch 2026" /></div>
          <div class="form-row-2">
            <div class="form-field"><label>Subject Tag</label><input name="subject_tag" value="General" /></div>
            <div class="form-field"><label>Badge</label><input name="badge" placeholder="PREMIUM" /></div>
          </div>
          <div class="form-field"><label>Description</label><textarea name="description" rows="2" placeholder="Batch details..."></textarea></div>
          <label class="checkbox-row"><input type="checkbox" name="requires_channel" checked /> Require Private Channel / Enrollment</label>
          <button class="btn btn-primary" type="submit">Create Batch</button>
        </form>
      </div>

      <div class="info-card">
        <h3>+ Add Protected Lecture / PDF</h3>
        <form id="createLectureForm" class="form-grid">
          <div class="form-field"><label>Batch</label><select name="course_id" required>${courseOptions}</select></div>
          <div class="form-row-2">
            <div class="form-field"><label>Chapter</label><input name="chapter" value="Chapter 1" /></div>
            <div class="form-field"><label>Type</label>
              <select name="kind"><option value="video">Video</option><option value="pdf">PDF</option></select>
            </div>
          </div>
          <div class="form-field"><label>Lecture Title</label><input name="title" required placeholder="01. Introduction" /></div>
          <div class="form-row-2">
            <div class="form-field"><label>Source Type</label>
              <select name="source_type">
                <option value="hls_url">HLS URL (.m3u8 Proxy)</option>
                <option value="mp4_url">MP4 URL (Proxy)</option>
                <option value="bunny_stream">Bunny Stream Video ID</option>
                <option value="telegram_message">TG Storage Channel Msg ID</option>
                <option value="pdf_url">PDF URL (Proxy)</option>
                <option value="pdf_telegram">TG Storage PDF Msg ID</option>
              </select>
            </div>
            <div class="form-field"><label>Duration (sec)</label><input name="duration_seconds" type="number" min="0" value="0" /></div>
          </div>
          <div class="form-field"><label>Source URL / Video ID / TG Message ID</label><input name="source_ref" required placeholder="https://... or Bunny ID or 42" /></div>
          <label class="checkbox-row"><input type="checkbox" name="is_free_preview" /> Free Preview Lecture</label>
          <button class="btn btn-primary" type="submit">Add Lecture</button>
        </form>
      </div>

      <div class="info-card">
        <h3>Existing Batches &amp; Lectures</h3>
        ${courses.length ? courses.map((c) => `
          <div style="margin-bottom:14px;">
            <div class="list-row">
              <div><strong>#${c.id} ${escapeHtml(c.title)}</strong><small>${(c.lectures || []).length} items</small></div>
              <button class="btn btn-danger btn-sm" data-del-course="${c.id}">Delete</button>
            </div>
            ${(c.lectures || []).map((l) => `
              <div class="list-row" style="padding-left:14px;">
                <div>${l.kind === "pdf" ? "📄" : "🎬"} ${escapeHtml(l.title)}<small>${escapeHtml(l.source_type)}</small></div>
                <button class="btn btn-outline btn-sm" data-del-lec="${l.id}">✕</button>
              </div>`).join("")}
          </div>`).join("") : `<div class="empty-state">No courses yet.</div>`}
      </div>
    `;

    $("createCourseForm").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      await api("/api/admin/courses", {
        method: "POST",
        body: JSON.stringify({
          title: fd.get("title"),
          subject_tag: fd.get("subject_tag"),
          badge: fd.get("badge"),
          description: fd.get("description"),
          requires_channel: fd.get("requires_channel") === "on",
        }),
      });
      showToast("Batch created!");
      loadAdminStats();
      loadAdminTab();
      refreshStudentData();
    };

    $("createLectureForm").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await api("/api/admin/lectures", {
          method: "POST",
          body: JSON.stringify({
            course_id: Number(fd.get("course_id")),
            chapter: fd.get("chapter"),
            title: fd.get("title"),
            kind: fd.get("kind"),
            source_type: fd.get("source_type"),
            source_ref: fd.get("source_ref"),
            duration_seconds: Number(fd.get("duration_seconds") || 0),
            is_free_preview: fd.get("is_free_preview") === "on",
          }),
        });
        showToast("Lecture added!");
        loadAdminStats();
        loadAdminTab();
        refreshStudentData();
      } catch (err) {
        showToast(err.message);
      }
    };

    body.querySelectorAll("[data-del-course]").forEach((btn) => {
      btn.onclick = async () => {
        if (!confirm("Delete this batch and all its lectures?")) return;
        await api(`/api/admin/courses/${btn.dataset.delCourse}`, { method: "DELETE" });
        loadAdminStats();
        loadAdminTab();
        refreshStudentData();
      };
    });
    body.querySelectorAll("[data-del-lec]").forEach((btn) => {
      btn.onclick = async () => {
        await api(`/api/admin/lectures/${btn.dataset.delLec}`, { method: "DELETE" });
        loadAdminStats();
        loadAdminTab();
      };
    });
  }

  async function renderAdminAccess(body) {
    const [coursesResp, enrResp] = await Promise.all([
      api("/api/admin/courses"),
      api("/api/admin/enrollments"),
    ]);
    const courses = coursesResp.courses || [];
    const enrollments = enrResp.enrollments || [];
    const opts = courses.map((c) => `<option value="${c.id}">#${c.id} — ${escapeHtml(c.title)}</option>`).join("");

    body.innerHTML = `
      <div class="info-card">
        <h3>Grant Batch Access</h3>
        <form id="grantForm" class="form-grid">
          <div class="form-row-2">
            <div class="form-field"><label>Telegram User ID</label><input name="user_id" type="number" required placeholder="123456789" /></div>
            <div class="form-field"><label>Validity (Days)</label><input name="days_valid" type="number" min="1" value="30" /></div>
          </div>
          <div class="form-field"><label>Batch</label><select name="course_id" required>${opts}</select></div>
          <div class="form-field"><label>Note</label><input name="note" placeholder="Payment ref / UPI ID" /></div>
          <button class="btn btn-primary" type="submit">Grant Access</button>
        </form>
      </div>

      <div class="info-card">
        <h3>⛔ Ban / Unban Leaker</h3>
        <form id="banForm" class="form-grid">
          <div class="form-field"><label>Telegram User ID</label><input name="user_id" type="number" required placeholder="123456789" /></div>
          <div class="form-field"><label>Reason</label><input name="reason" value="Lecture piracy / link sharing" /></div>
          <div class="form-row-2">
            <button class="btn btn-danger" type="submit">Ban User</button>
            <button class="btn btn-outline" type="button" id="unbanBtn">Unban User</button>
          </div>
        </form>
      </div>

      <div class="info-card">
        <h3>Active Enrollments</h3>
        ${enrollments.length ? enrollments.map((e) => `
          <div class="list-row">
            <div>
              <strong>${escapeHtml(e.user_id)} ${e.username ? "(@" + escapeHtml(e.username) + ")" : ""}</strong>
              <small>${escapeHtml(e.course_title)} • Exp: ${escapeHtml(fmtDate(e.expires_at))}</small>
            </div>
            <button class="btn btn-danger btn-sm" data-rev-u="${e.user_id}" data-rev-c="${e.course_id}">Revoke</button>
          </div>`).join("") : `<div class="empty-state">No enrollments yet.</div>`}
      </div>
    `;

    $("grantForm").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        await api("/api/admin/enrollments", {
          method: "POST",
          body: JSON.stringify({
            user_id: Number(fd.get("user_id")),
            course_id: Number(fd.get("course_id")),
            days_valid: Number(fd.get("days_valid") || 30),
            note: fd.get("note") || "",
          }),
        });
        showToast("Access granted!");
        loadAdminStats();
        loadAdminTab();
      } catch (err) {
        showToast(err.message);
      }
    };

    $("banForm").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        const res = await api(`/api/admin/users/${Number(fd.get("user_id"))}/ban`, {
          method: "POST",
          body: JSON.stringify({ reason: fd.get("reason") || "Policy violation", ban_in_channel: true }),
        });
        showToast(res.channel_banned ? "User DB + Channel dono se ban!" : "User DB se ban!");
        loadAdminStats();
        loadAdminTab();
      } catch (err) {
        showToast(err.message);
      }
    };

    $("unbanBtn").onclick = async () => {
      const uid = Number($("banForm").elements.user_id.value);
      if (!uid) return showToast("User ID daalein.");
      await api(`/api/admin/users/${uid}/unban`, { method: "POST" });
      showToast("User unbanned.");
      loadAdminStats();
    };

    body.querySelectorAll("[data-rev-u]").forEach((btn) => {
      btn.onclick = async () => {
        await api(`/api/admin/enrollments/${btn.dataset.revU}/${btn.dataset.revC}`, { method: "DELETE" });
        showToast("Access revoked!");
        loadAdminStats();
        loadAdminTab();
      };
    });
  }

  function renderAdminInvites(body) {
    body.innerHTML = `
      <div class="info-card">
        <h3>🔐 Generate Protected Channel Invite Link</h3>
        <form id="inviteForm" class="form-grid">
          <div class="form-row-2">
            <div class="form-field"><label>Expire (Hours)</label><input name="expire_hours" type="number" min="1" value="24" /></div>
            <div class="form-field"><label>Member Limit (if no approval)</label><input name="member_limit" type="number" min="1" value="1" /></div>
          </div>
          <label class="checkbox-row"><input type="checkbox" name="creates_join_request" checked /> Require Bot Approval (Best anti-sharing!)</label>
          <button class="btn btn-primary" type="submit">Generate Link</button>
        </form>
        <div id="inviteResult" class="auth-status hidden" style="margin-top:12px;word-break:break-all;"></div>
      </div>
    `;

    $("inviteForm").onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      try {
        const res = await api("/api/admin/invite-link", {
          method: "POST",
          body: JSON.stringify({
            creates_join_request: fd.get("creates_join_request") === "on",
            member_limit: Number(fd.get("member_limit") || 1),
            expire_hours: Number(fd.get("expire_hours") || 24),
          }),
        });
        const box = $("inviteResult");
        box.classList.remove("hidden");
        box.textContent = res.invite_link;
        if (navigator.clipboard) navigator.clipboard.writeText(res.invite_link).catch(() => {});
        showToast("Invite link generated & copied!");
      } catch (err) {
        showToast(err.message, 4200);
      }
    };
  }

  async function renderAdminLogs(body) {
    const data = await api("/api/admin/audit-logs?limit=100");
    const logs = data.logs || [];
    if (!logs.length) {
      body.innerHTML = `<div class="empty-state">No audit logs yet.</div>`;
      return;
    }
    const alertEvents = new Set(["security_alert", "session_mismatch", "ip_mismatch", "auth_failed", "rate_limited", "user_banned"]);
    body.innerHTML = logs
      .map(
        (l) => `
      <div class="log-item">
        <div class="log-top">
          <span class="chip ${alertEvents.has(l.event_type) ? "chip-danger" : "chip-tag"}">${escapeHtml(l.event_type)}</span>
          <span style="color:#94a3b8;font-size:10px;">${escapeHtml(fmtDate(l.created_at))}</span>
        </div>
        <div class="log-meta">
          User: <strong>${escapeHtml(l.user_id || "—")}</strong> ${l.username ? `(@${escapeHtml(l.username)})` : ""}
          ${l.lecture_title ? ` • Lecture: ${escapeHtml(l.lecture_title)}` : ""}
          ${l.ip_addr ? ` • IP: ${escapeHtml(l.ip_addr)}` : ""}
        </div>
        ${l.details && l.details !== "{}" ? `<div class="log-meta">${escapeHtml(l.details)}</div>` : ""}
      </div>`
      )
      .join("");
  }

  init();
})();
