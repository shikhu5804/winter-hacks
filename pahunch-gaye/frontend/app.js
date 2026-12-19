(() => {
  "use strict";

  const POLL_INTERVAL_MS = 5000;
  const MODE_ICONS = {
    cab: "🚕",
    auto: "🛺",
    bike: "🏍️",
    walk: "🚶",
    other: "🚗",
  };

  const state = {
    squadCode: "",
    memberId: "",
    name: "",
    activeTripId: "",
    selectedMode: "cab",
    latestData: null,
    pollTimer: null,
    countdownTimer: null,
    isRefreshing: false,
    celebrationDismissed: false,
    previewMode: false,
    previewStore: null,
  };

  // --- Safe localStorage helpers ---
  function lsGet(key) {
    try {
      return window.localStorage.getItem(key) || "";
    } catch {
      return "";
    }
  }

  function lsSet(key, value) {
    if (state.previewMode) return;
    try {
      window.localStorage.setItem(key, value);
    } catch {
      // Ignore storage errors in private browsing or restricted contexts.
    }
  }

  function lsRemove(key) {
    try {
      window.localStorage.removeItem(key);
    } catch {
      // Ignore storage errors.
    }
  }

  // --- DOM references ---
  const el = {
    modePill: document.getElementById("mode-pill"),
    themeToggleBtn: document.getElementById("theme-toggle-btn"),
    leaveSquadBtn: document.getElementById("leave-squad-btn"),
    configBanner: document.getElementById("config-banner"),
    enablePreviewBtn: document.getElementById("enable-preview-btn"),
    alertBanner: document.getElementById("alert-banner"),
    alertBannerText: document.getElementById("alert-banner-text"),
    toast: document.getElementById("toast"),
    toastText: document.getElementById("toast-text"),
    toastCloseBtn: document.getElementById("toast-close-btn"),
    homeScreen: document.getElementById("home-screen"),
    squadScreen: document.getElementById("squad-screen"),
    createSquadForm: document.getElementById("create-squad-form"),
    createSquadName: document.getElementById("create-squad-name"),
    createMemberName: document.getElementById("create-member-name"),
    createCountryCode: document.getElementById("create-country-code"),
    createEmergencyContact: document.getElementById("create-emergency-contact"),
    createEmergencyConsent: document.getElementById("create-emergency-consent"),
    createSquadSubmit: document.getElementById("create-squad-submit"),
    joinSquadForm: document.getElementById("join-squad-form"),
    joinSquadCode: document.getElementById("join-squad-code"),
    joinMemberName: document.getElementById("join-member-name"),
    joinCountryCode: document.getElementById("join-country-code"),
    joinEmergencyContact: document.getElementById("join-emergency-contact"),
    joinEmergencyConsent: document.getElementById("join-emergency-consent"),
    joinSquadSubmit: document.getElementById("join-squad-submit"),
    squadNameHeading: document.getElementById("squad-name-heading"),
    currentMemberName: document.getElementById("current-member-name"),
    squadCodeDisplay: document.getElementById("squad-code-display"),
    copyCodeBtn: document.getElementById("copy-code-btn"),
    activeTripSection: document.getElementById("active-trip-section"),
    overduePrompt: document.getElementById("overdue-prompt"),
    myTripSummary: document.getElementById("my-trip-summary"),
    myTripCountdown: document.getElementById("my-trip-countdown"),
    markSafeBtn: document.getElementById("mark-safe-btn"),
    extendTripBtn: document.getElementById("extend-trip-btn"),
    startTripSection: document.getElementById("start-trip-section"),
    notTravellingBtn: document.getElementById("not-travelling-btn"),
    startTripForm: document.getElementById("start-trip-form"),
    tripEtaMinutes: document.getElementById("trip-eta-minutes"),
    tripDemoMode: document.getElementById("trip-demo-mode"),
    startTripSubmit: document.getElementById("start-trip-submit"),
    squadProgressText: document.getElementById("squad-progress-text"),
    membersList: document.getElementById("members-list"),
    pollStatus: document.getElementById("poll-status"),
    tripsEmpty: document.getElementById("trips-empty"),
    tripsList: document.getElementById("trips-list"),
    celebrationOverlay: document.getElementById("celebration-overlay"),
    dismissCelebrationBtn: document.getElementById("dismiss-celebration-btn"),
  };

  // --- API & Offline Preview Client ---
  function getApiBaseUrl() {
    const raw = typeof window.API_BASE_URL === "string" ? window.API_BASE_URL.trim() : "";
    return raw.replace(/\/+$/, "");
  }

  function isApiConfigured() {
    const url = getApiBaseUrl();
    return Boolean(url && url !== "PASTE_API_URL_HERE" && /^https?:\/\//i.test(url));
  }

  let toastTimer = null;

  function showToast(message, kind = "error") {
    if (toastTimer) {
      clearTimeout(toastTimer);
      toastTimer = null;
    }
    el.toastText.textContent = message;
    el.toast.className = `toast ${kind === "success" ? "toast-success" : "toast-error"}`;
    el.toast.classList.remove("hidden");
    if (kind === "success") {
      toastTimer = setTimeout(hideToast, 4000);
    }
  }

  function hideToast() {
    if (toastTimer) {
      clearTimeout(toastTimer);
      toastTimer = null;
    }
    el.toast.classList.add("hidden");
  }

  async function apiRequest(path, options = {}) {
    if (state.previewMode) {
      return handlePreviewRequest(path, options);
    }
    if (!isApiConfigured()) {
      throw new Error("Backend API URL is not configured in config.js.");
    }

    const res = await fetch(`${getApiBaseUrl()}${path}`, {
      method: options.method || "GET",
      headers: { "Content-Type": "application/json" },
      body: options.body ? JSON.stringify(options.body) : undefined,
    });

    let data = {};
    try {
      data = await res.json();
    } catch {
      data = {};
    }

    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    return data;
  }

  // Clearly labelled local UI preview simulation (only used when user opts in while API URL is unset).
  function handlePreviewRequest(path, options) {
    const now = Math.floor(Date.now() / 1000);
    if (!state.previewStore) {
      state.previewStore = { squads: {}, trips: {} };
    }
    const body = options.body || {};

    if (path === "/squads" && options.method === "POST") {
      const code = "DEMO26";
      const memberId = `preview-${Date.now()}`;
      state.previewStore.squads[code] = {
        squadCode: code,
        squadName: String(body.squadName || "").trim(),
        createdAt: now,
        members: [{ memberId, name: String(body.name || "").trim(), notTravelling: false }],
      };
      return { squadCode: code, memberId };
    }

    const joinMatch = path.match(/^\/squads\/([^/]+)\/join$/);
    if (joinMatch && options.method === "POST") {
      const code = joinMatch[1].toUpperCase();
      const squad = state.previewStore.squads[code];
      if (!squad) throw new Error("Squad not found in Offline UI Preview (create a squad first).");
      const memberId = `preview-${Date.now()}`;
      squad.members.push({ memberId, name: String(body.name || "").trim(), notTravelling: false });
      return { memberId };
    }

    const notTravelMatch = path.match(/^\/squads\/([^/]+)\/not-travelling$/);
    if (notTravelMatch && options.method === "POST") {
      const code = notTravelMatch[1].toUpperCase();
      const squad = state.previewStore.squads[code];
      if (!squad) throw new Error("Squad not found");
      const member = squad.members.find((m) => m.memberId === body.memberId);
      if (!member) throw new Error("Invalid memberId for this squad");
      const hasActive = Object.values(state.previewStore.trips).some(
        (t) => t.squadCode === code && t.memberId === member.memberId && t.status === "ON_THE_WAY"
      );
      if (hasActive) throw new Error("Cannot mark not travelling while an active trip is in progress");
      member.notTravelling = true;
      return { ok: true };
    }

    const createTripMatch = path.match(/^\/squads\/([^/]+)\/trips$/);
    if (createTripMatch && options.method === "POST") {
      const code = createTripMatch[1].toUpperCase();
      const squad = state.previewStore.squads[code];
      if (!squad) throw new Error("Squad not found");
      const member = squad.members.find((m) => m.memberId === body.memberId);
      if (!member) throw new Error("Invalid memberId for this squad");
      const hasActive = Object.values(state.previewStore.trips).some(
        (t) => t.squadCode === code && t.memberId === member.memberId && t.status === "ON_THE_WAY"
      );
      if (hasActive) throw new Error("You already have an active trip");
      const tripId = `trip-${Date.now()}`;
      const etaMinutes = Number(body.etaMinutes) || 15;
      member.notTravelling = false;
      state.previewStore.trips[tripId] = {
        tripId,
        squadCode: code,
        memberId: member.memberId,
        memberName: member.name,
        mode: body.mode || "cab",
        createdAt: now,
        startedAt: now,
        etaAt: now + etaMinutes * 60,
        plannedMinutes: etaMinutes,
        demo: Boolean(body.demo),
        status: "ON_THE_WAY",
        alertLevel: 0,
        events: [],
      };
      return { tripId };
    }

    const safeMatch = path.match(/^\/trips\/([^/]+)\/safe$/);
    if (safeMatch && options.method === "POST") {
      const trip = state.previewStore.trips[safeMatch[1]];
      if (!trip) throw new Error("Trip not found");
      if (trip.memberId !== body.memberId) throw new Error("Only the trip owner can mark it safe");
      trip.status = "SAFE";
      trip.safeAt = now;
      return { ok: true };
    }

    const extendMatch = path.match(/^\/trips\/([^/]+)\/extend$/);
    if (extendMatch && options.method === "POST") {
      const trip = state.previewStore.trips[extendMatch[1]];
      if (!trip) throw new Error("Trip not found");
      if (trip.memberId !== body.memberId) throw new Error("Only the trip owner can extend it");
      trip.etaAt += (Number(body.extraMinutes) || 10) * 60;
      trip.alertLevel = 0;
      return { ok: true, etaAt: trip.etaAt };
    }

    const getSquadMatch = path.match(/^\/squads\/([^/]+)$/);
    if (getSquadMatch) {
      const code = getSquadMatch[1].toUpperCase();
      const squad = state.previewStore.squads[code];
      if (!squad) throw new Error("Squad not found");
      const trips = Object.values(state.previewStore.trips)
        .filter((t) => t.squadCode === code)
        .sort((a, b) => b.createdAt - a.createdAt);
      const safeIds = new Set(trips.filter((t) => t.status === "SAFE").map((t) => t.memberId));
      const hasActive = trips.some((t) => t.status === "ON_THE_WAY");
      const allSafe =
        squad.members.length > 0 &&
        !hasActive &&
        squad.members.every((m) => m.notTravelling || safeIds.has(m.memberId));
      return {
        squad: {
          squadCode: squad.squadCode,
          squadName: squad.squadName,
          createdAt: squad.createdAt,
          members: squad.members.map((m) => ({ name: m.name, notTravelling: m.notTravelling })),
        },
        trips: trips.map(({ memberId: _omit, ...rest }) => rest),
        allSafe,
      };
    }

    throw new Error("Unsupported preview route");
  }

  function buildEmergencyPhone(countryCode, rawNumber) {
    const trimmed = String(rawNumber || "").trim();
    if (!trimmed) return { phone: "", error: "" };

    const compact = trimmed.replace(/[\s\-()]+/g, "");
    if (compact.startsWith("+")) {
      if (!/^\+[1-9]\d{6,14}$/.test(compact)) {
        return { phone: "", error: "Enter a valid phone number (7–15 digits)." };
      }
      return { phone: compact, error: "" };
    }

    if (!/^\d+$/.test(compact)) {
      return { phone: "", error: "Phone number must contain digits only." };
    }
    if (countryCode === "+91" && compact.length !== 10) {
      return { phone: "", error: "Enter a valid 10-digit Indian phone number." };
    }
    if (compact.length < 7 || compact.length > 15) {
      return { phone: "", error: "Phone number must be 7 to 15 digits." };
    }
    return { phone: `${countryCode}${compact}`, error: "" };
  }

  // --- Formatting helpers ---
  function formatCountdown(etaAtSeconds) {
    const diff = etaAtSeconds - Math.floor(Date.now() / 1000);
    const abs = Math.abs(diff);
    const mins = Math.floor(abs / 60);
    const secs = abs % 60;
    const padded = `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    return diff >= 0 ? `${padded} left` : `+${padded} overdue`;
  }

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function setBusy(button, busy, busyLabel, idleLabel) {
    button.disabled = busy;
    button.textContent = busy ? busyLabel : idleLabel;
  }

  // --- Screen & Polling Management ---
  function stopTimers() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.countdownTimer) {
      clearInterval(state.countdownTimer);
      state.countdownTimer = null;
    }
  }

  function showHomeScreen() {
    stopTimers();
    state.latestData = null;
    el.squadScreen.classList.add("hidden");
    el.homeScreen.classList.remove("hidden");
    el.leaveSquadBtn.classList.add("hidden");
    el.alertBanner.classList.add("hidden");
    el.celebrationOverlay.classList.add("hidden");
  }

  function showSquadScreen() {
    el.homeScreen.classList.add("hidden");
    el.squadScreen.classList.remove("hidden");
    el.leaveSquadBtn.classList.remove("hidden");
    el.squadCodeDisplay.textContent = state.squadCode;
    el.currentMemberName.textContent = state.name;

    stopTimers();
    refreshSquad();
    state.pollTimer = setInterval(refreshSquad, POLL_INTERVAL_MS);
    state.countdownTimer = setInterval(updateCountdowns, 1000);
  }

  function setPollStatus(label, syncing = false) {
    clearChildren(el.pollStatus);
    if (syncing) {
      const icon = document.createElement("span");
      icon.className = "snow-loader";
      icon.setAttribute("aria-hidden", "true");
      icon.textContent = "❄";
      el.pollStatus.appendChild(icon);
    }
    el.pollStatus.appendChild(document.createTextNode(label));
  }

  async function refreshSquad() {
    if (!state.squadCode || state.isRefreshing) return;
    state.isRefreshing = true;
    setPollStatus("Syncing…", true);
    try {
      const data = await apiRequest(`/squads/${encodeURIComponent(state.squadCode)}`);
      state.latestData = data;
      setPollStatus(
        state.previewMode ? "Offline Preview • updated just now" : "Live • updated just now",
        false
      );
      renderSquadDashboard(data);
    } catch (err) {
      setPollStatus("Sync paused", false);
      showToast(err.message || "Could not refresh squad.");
    } finally {
      state.isRefreshing = false;
    }
  }

  function findMyActiveTrip(trips) {
    if (state.activeTripId) {
      const byId = trips.find((t) => t.tripId === state.activeTripId && t.status === "ON_THE_WAY");
      if (byId) return byId;
    }
    return trips.find((t) => t.memberName === state.name && t.status === "ON_THE_WAY") || null;
  }

  function renderSquadDashboard(data) {
    const { squad, trips, allSafe } = data;
    el.squadNameHeading.textContent = squad.squadName;
    el.squadCodeDisplay.textContent = squad.squadCode;

    // Alert banner for any trip at level >= 1 (amber for level 1, red for level >= 2)
    const escalatedHigh = trips.filter((t) => t.status === "ON_THE_WAY" && Number(t.alertLevel) >= 2);
    const escalatedNudge = trips.filter((t) => t.status === "ON_THE_WAY" && Number(t.alertLevel) === 1);
    if (escalatedHigh.length > 0) {
      const names = escalatedHigh.map((t) => t.memberName).join(", ");
      el.alertBanner.className = "banner banner-danger";
      el.alertBannerText.textContent = `${names} has not checked in past ETA. Please reach out.`;
      el.alertBanner.classList.remove("hidden");
    } else if (escalatedNudge.length > 0) {
      const names = escalatedNudge.map((t) => t.memberName).join(", ");
      el.alertBanner.className = "banner banner-warn";
      el.alertBannerText.textContent = `Check-in nudge sent — ${names} is past ETA and hasn’t confirmed arrival yet.`;
      el.alertBanner.classList.remove("hidden");
    } else {
      el.alertBanner.classList.add("hidden");
    }

    // Active trip vs Start trip form
    const myTrip = findMyActiveTrip(trips);
    if (myTrip) {
      state.activeTripId = myTrip.tripId;
      lsSet("pg_activeTripId", myTrip.tripId);
      el.activeTripSection.classList.remove("hidden");
      el.startTripSection.classList.add("hidden");
      const icon = MODE_ICONS[myTrip.mode] || MODE_ICONS.other;
      el.myTripSummary.textContent = `${icon} ${myTrip.mode.toUpperCase()} • ${myTrip.plannedMinutes} min ETA`;
      updateCountdowns();
    } else {
      state.activeTripId = "";
      lsRemove("pg_activeTripId");
      el.activeTripSection.classList.add("hidden");
      el.startTripSection.classList.remove("hidden");

      const me = squad.members.find((m) => m.name === state.name);
      const alreadyNotTravelling = Boolean(me && me.notTravelling);
      el.notTravellingBtn.disabled = alreadyNotTravelling;
      el.notTravellingBtn.textContent = alreadyNotTravelling
        ? "Marked Not Travelling"
        : "Not travelling tonight";
    }

    // Render members list
    clearChildren(el.membersList);
    el.squadProgressText.textContent = `${squad.members.length} member${squad.members.length === 1 ? "" : "s"}`;

    for (const member of squad.members) {
      const li = document.createElement("li");
      li.className = "member-row";

      const nameSpan = document.createElement("span");
      nameSpan.textContent = member.name;

      const statusPill = document.createElement("span");
      const memberTrips = trips.filter((t) => t.memberName === member.name);
      const active = memberTrips.find((t) => t.status === "ON_THE_WAY");
      const safe = memberTrips.find((t) => t.status === "SAFE");

      if (active) {
        statusPill.className = "pill pill-travel";
        statusPill.textContent = "On the way";
      } else if (safe) {
        statusPill.className = "pill pill-safe";
        statusPill.textContent = "Safe";
      } else if (member.notTravelling) {
        statusPill.className = "pill pill-neutral";
        statusPill.textContent = "Not travelling";
      } else {
        statusPill.className = "pill pill-neutral";
        statusPill.textContent = "Not started";
      }

      li.appendChild(nameSpan);
      li.appendChild(statusPill);
      el.membersList.appendChild(li);
    }

    // Render trips list
    clearChildren(el.tripsList);
    if (trips.length === 0) {
      el.tripsEmpty.classList.remove("hidden");
    } else {
      el.tripsEmpty.classList.add("hidden");
      for (const trip of trips) {
        const card = document.createElement("article");
        const lvl = Number(trip.alertLevel || 0);
        const levelClass = trip.status === "ON_THE_WAY" && lvl >= 1 ? ` level-${Math.min(lvl, 3)}` : "";
        card.className = `trip-card${levelClass}`;

        const top = document.createElement("div");
        top.className = "trip-card-top";

        const title = document.createElement("strong");
        const icon = MODE_ICONS[trip.mode] || MODE_ICONS.other;
        title.textContent = `${icon} ${trip.memberName}`;

        const badge = document.createElement("span");
        badge.className = `pill ${trip.status === "SAFE" ? "pill-safe" : "pill-travel"}`;
        badge.textContent = trip.status === "SAFE" ? "Safe ✅" : "On the way";

        top.appendChild(title);
        top.appendChild(badge);
        card.appendChild(top);

        const meta = document.createElement("div");
        meta.className = "trip-card-meta";

        const modeText = document.createElement("span");
        modeText.textContent = `${trip.mode.toUpperCase()} • ${trip.plannedMinutes} min`;

        const etaText = document.createElement("span");
        etaText.className = "trip-countdown";
        if (trip.status === "SAFE") {
          etaText.textContent = "Confirmed safe";
        } else {
          etaText.dataset.etaAt = String(trip.etaAt);
          etaText.textContent = formatCountdown(trip.etaAt);
        }

        meta.appendChild(modeText);
        meta.appendChild(etaText);
        card.appendChild(meta);

        const events = Array.isArray(trip.events) ? trip.events : [];
        if (events.length > 0) {
          const latestEvent = events[events.length - 1];
          const msg = document.createElement("div");
          msg.className = "trip-event-msg";
          msg.textContent = `${latestEvent.kind || "ALERT"}: ${latestEvent.message || ""}`;
          card.appendChild(msg);
        }

        el.tripsList.appendChild(card);
      }
    }

    // Celebration overlay only when backend confirms allSafe === true
    if (allSafe) {
      if (!state.celebrationDismissed) {
        el.celebrationOverlay.classList.remove("hidden");
      }
    } else {
      state.celebrationDismissed = false;
      el.celebrationOverlay.classList.add("hidden");
    }
  }

  function updateCountdowns() {
    if (!state.latestData) return;
    const now = Math.floor(Date.now() / 1000);
    const myTrip = findMyActiveTrip(state.latestData.trips || []);
    if (myTrip) {
      el.myTripCountdown.textContent = formatCountdown(myTrip.etaAt);
      if (now > myTrip.etaAt) {
        el.overduePrompt.classList.remove("hidden");
      } else {
        el.overduePrompt.classList.add("hidden");
      }
    }

    const nodes = el.tripsList.querySelectorAll(".trip-countdown[data-eta-at]");
    for (const node of nodes) {
      const etaAt = Number(node.dataset.etaAt);
      if (etaAt) {
        node.textContent = formatCountdown(etaAt);
      }
    }
  }

  // --- Event Handlers ---
  el.enablePreviewBtn.addEventListener("click", () => {
    if (isApiConfigured()) return;
    state.previewMode = true;
    el.configBanner.classList.add("hidden");
    el.modePill.classList.remove("hidden");
    showToast("Offline UI Preview enabled (simulated locally, not connected to AWS).", "success");
  });

  el.createSquadForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    hideToast();
    const squadName = el.createSquadName.value.trim();
    const name = el.createMemberName.value.trim();
    const phoneCheck = buildEmergencyPhone(
      el.createCountryCode.value,
      el.createEmergencyContact.value
    );
    if (phoneCheck.error) {
      showToast(phoneCheck.error);
      return;
    }
    const emergencyContact = phoneCheck.phone;
    const emergencyConsent = el.createEmergencyConsent.checked;

    if (!squadName || !name) {
      showToast("Please enter both a squad name and your name.");
      return;
    }

    setBusy(el.createSquadSubmit, true, "Creating…", "Create Squad");
    try {
      const res = await apiRequest("/squads", {
        method: "POST",
        body: { squadName, name, emergencyContact, emergencyConsent },
      });
      state.squadCode = res.squadCode;
      state.memberId = res.memberId;
      state.name = name;
      lsSet("pg_squadCode", res.squadCode);
      lsSet("pg_memberId", res.memberId);
      lsSet("pg_name", name);
      showSquadScreen();
      showToast(`Squad ${res.squadCode} created! Share the code with friends.`, "success");
    } catch (err) {
      showToast(err.message || "Could not create squad.");
    } finally {
      setBusy(el.createSquadSubmit, false, "Creating…", "Create Squad");
    }
  });

  el.joinSquadForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    hideToast();
    const code = el.joinSquadCode.value.trim().toUpperCase();
    const name = el.joinMemberName.value.trim();
    const phoneCheck = buildEmergencyPhone(
      el.joinCountryCode.value,
      el.joinEmergencyContact.value
    );
    if (phoneCheck.error) {
      showToast(phoneCheck.error);
      return;
    }
    const emergencyContact = phoneCheck.phone;
    const emergencyConsent = el.joinEmergencyConsent.checked;

    if (!code || !name) {
      showToast("Please enter the squad code and your name.");
      return;
    }

    setBusy(el.joinSquadSubmit, true, "Joining…", "Join Squad");
    try {
      const res = await apiRequest(`/squads/${encodeURIComponent(code)}/join`, {
        method: "POST",
        body: { name, emergencyContact, emergencyConsent },
      });
      state.squadCode = code;
      state.memberId = res.memberId;
      state.name = name;
      lsSet("pg_squadCode", code);
      lsSet("pg_memberId", res.memberId);
      lsSet("pg_name", name);
      showSquadScreen();
      showToast(`Joined squad ${code}!`, "success");
    } catch (err) {
      showToast(err.message || "Could not join squad.");
    } finally {
      setBusy(el.joinSquadSubmit, false, "Joining…", "Join Squad");
    }
  });

  el.leaveSquadBtn.addEventListener("click", () => {
    lsRemove("pg_squadCode");
    lsRemove("pg_memberId");
    lsRemove("pg_name");
    lsRemove("pg_activeTripId");
    state.squadCode = "";
    state.memberId = "";
    state.name = "";
    state.activeTripId = "";
    hideToast();
    showHomeScreen();
  });

  el.copyCodeBtn.addEventListener("click", async () => {
    if (!state.squadCode) return;
    try {
      await navigator.clipboard.writeText(state.squadCode);
      showToast(`Copied code ${state.squadCode}!`, "success");
    } catch {
      showToast(`Share this code: ${state.squadCode}`, "success");
    }
  });

  document.querySelectorAll(".mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".mode-btn").forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");
      state.selectedMode = btn.dataset.mode || "cab";
    });
  });

  document.querySelectorAll(".chip[data-eta]").forEach((chip) => {
    chip.addEventListener("click", () => {
      el.tripEtaMinutes.value = chip.dataset.eta || "25";
    });
  });

  el.startTripForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    hideToast();
    const etaMinutes = Number.parseInt(el.tripEtaMinutes.value, 10);
    if (!Number.isInteger(etaMinutes) || etaMinutes < 1 || etaMinutes > 720) {
      showToast("ETA must be between 1 and 720 minutes.");
      return;
    }

    setBusy(el.startTripSubmit, true, "Starting…", "Start Check-in Timer");
    try {
      const res = await apiRequest(`/squads/${encodeURIComponent(state.squadCode)}/trips`, {
        method: "POST",
        body: {
          memberId: state.memberId,
          mode: state.selectedMode,
          etaMinutes,
          demo: el.tripDemoMode.checked,
        },
      });
      state.activeTripId = res.tripId;
      lsSet("pg_activeTripId", res.tripId);
      await refreshSquad();
      showToast("Journey started. Have a safe trip!", "success");
    } catch (err) {
      showToast(err.message || "Could not start journey.");
    } finally {
      setBusy(el.startTripSubmit, false, "Starting…", "Start Check-in Timer");
    }
  });

  el.notTravellingBtn.addEventListener("click", async () => {
    hideToast();
    el.notTravellingBtn.disabled = true;
    try {
      await apiRequest(`/squads/${encodeURIComponent(state.squadCode)}/not-travelling`, {
        method: "POST",
        body: { memberId: state.memberId },
      });
      await refreshSquad();
      showToast("Marked as not travelling tonight.", "success");
    } catch (err) {
      el.notTravellingBtn.disabled = false;
      showToast(err.message || "Could not update status.");
    }
  });

  el.markSafeBtn.addEventListener("click", async () => {
    if (!state.activeTripId) return;
    hideToast();
    setBusy(el.markSafeBtn, true, "Confirming…", "I’m Safe ✅");
    try {
      await apiRequest(`/trips/${encodeURIComponent(state.activeTripId)}/safe`, {
        method: "POST",
        body: { memberId: state.memberId },
      });
      state.activeTripId = "";
      lsRemove("pg_activeTripId");
      await refreshSquad();
      showToast("Glad you’re home safe!", "success");
    } catch (err) {
      showToast(err.message || "Could not confirm safe arrival.");
    } finally {
      setBusy(el.markSafeBtn, false, "Confirming…", "I’m Safe ✅");
    }
  });

  el.extendTripBtn.addEventListener("click", async () => {
    if (!state.activeTripId) return;
    hideToast();
    setBusy(el.extendTripBtn, true, "Updating…", "Running late (+10 min)");
    try {
      await apiRequest(`/trips/${encodeURIComponent(state.activeTripId)}/extend`, {
        method: "POST",
        body: { memberId: state.memberId, extraMinutes: 10 },
      });
      await refreshSquad();
      showToast("ETA extended by 10 minutes.", "success");
    } catch (err) {
      showToast(err.message || "Could not extend ETA.");
    } finally {
      setBusy(el.extendTripBtn, false, "Updating…", "Running late (+10 min)");
    }
  });

  el.dismissCelebrationBtn.addEventListener("click", () => {
    state.celebrationDismissed = true;
    el.celebrationOverlay.classList.add("hidden");
  });

  function initSnowfall() {
    const layer = document.getElementById("snow-layer");
    if (!layer) return;
    if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      return;
    }

    const glyphs = ["❄", "❅", "❆"];
    const count = window.innerWidth < 640 ? 16 : 28;
    const fragment = document.createDocumentFragment();

    for (let i = 0; i < count; i += 1) {
      const flake = document.createElement("span");
      flake.className = "snowflake";
      flake.textContent = glyphs[i % glyphs.length];
      const size = (16 + (i % 5) * 3.5).toFixed(1);
      const left = ((i * 37) % 98).toFixed(1);
      const duration = (12 + (i % 6) * 2.4).toFixed(1);
      const delay = (-1 * ((i * 1.7) % 16)).toFixed(1);
      const drift = ((i % 2 === 0 ? 1 : -1) * (14 + (i % 4) * 6)).toFixed(0);
      const rot = `${(i % 2 === 0 ? 1 : -1) * (140 + (i % 3) * 60)}deg`;
      const opacity = (0.28 + (i % 4) * 0.1).toFixed(2);

      flake.style.fontSize = `${size}px`;
      flake.style.left = `${left}%`;
      flake.style.opacity = opacity;
      flake.style.setProperty("--duration", `${duration}s`);
      flake.style.setProperty("--delay", `${delay}s`);
      flake.style.setProperty("--drift", `${drift}px`);
      flake.style.setProperty("--rot", rot);
      fragment.appendChild(flake);
    }

    layer.appendChild(fragment);
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    if (el.themeToggleBtn) {
      el.themeToggleBtn.textContent = theme === "light" ? "🌙 Dark" : "☀️ Light";
    }
  }

  function initTheme() {
    const saved = lsGet("pg_theme");
    const preferred =
      saved === "light" || saved === "dark"
        ? saved
        : window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches
          ? "light"
          : "dark";
    applyTheme(preferred);

    if (el.themeToggleBtn) {
      el.themeToggleBtn.addEventListener("click", () => {
        const current = document.documentElement.getAttribute("data-theme") || "dark";
        const next = current === "dark" ? "light" : "dark";
        applyTheme(next);
        try {
          window.localStorage.setItem("pg_theme", next);
        } catch {
          // Ignore storage errors.
        }
      });
    }
  }

  if (el.toastCloseBtn) {
    el.toastCloseBtn.addEventListener("click", hideToast);
  }

  // --- Boot ---
  function init() {
    initTheme();
    initSnowfall();
    if (!isApiConfigured()) {
      el.configBanner.classList.remove("hidden");
    }

    const savedCode = lsGet("pg_squadCode");
    const savedMemberId = lsGet("pg_memberId");
    const savedName = lsGet("pg_name");
    const savedTripId = lsGet("pg_activeTripId");

    if (savedCode && savedMemberId && savedName && isApiConfigured()) {
      state.squadCode = savedCode;
      state.memberId = savedMemberId;
      state.name = savedName;
      state.activeTripId = savedTripId;
      showSquadScreen();
    } else {
      showHomeScreen();
    }
  }

  init();
})();
