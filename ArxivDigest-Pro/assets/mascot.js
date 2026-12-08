(() => {
  const byId = id => document.getElementById(id);
  const dock = byId("petDock");
  const shell = byId("petShell");
  const menu = byId("petMenu");
  const eyes = byId("petEyesTrack");
  const dialog = byId("adpAnnouncements");
  const announcementList = byId("adpAnnouncementList");
  const announcementStatus = byId("adpAnnouncementStatus");
  const markAll = byId("adpMarkAnnouncements");
  const badge = byId("petBadge");
  const overlay = byId("splashOverlay");
  const skip = byId("adpSplashSkip");
  let splashTimer;
  let splashFocus;
  let announcementRequest = 0;
  let drag;
  let lastTap = 0;
  let peekTimer;

  function hideSplash() {
    clearTimeout(splashTimer);
    overlay.classList.add("gone");
    if (overlay.contains(document.activeElement)) splashFocus?.focus();
  }

  function playSplash(focusSkip = false) {
    const stage = overlay.querySelector(".splash-stage");
    stage.replaceWith(stage.cloneNode(true));
    overlay.classList.remove("gone");
    clearTimeout(splashTimer);
    if (focusSkip) {
      splashFocus = document.activeElement;
      skip.focus();
    }
    splashTimer = setTimeout(hideSplash, matchMedia("(prefers-reduced-motion: reduce)").matches ? 650 : 1950);
  }

  shell.addEventListener("keydown", event => {
    if (event.key === "Escape" && !menu.hidden) setMenu(false);
  });
  overlay.addEventListener("click", hideSplash);
  overlay.addEventListener("keydown", event => {
    if (event.key === "Escape") hideSplash();
  });
  try {
    if (!sessionStorage.getItem("adp_mascot_intro_seen")) {
      sessionStorage.setItem("adp_mascot_intro_seen", "1");
      playSplash();
    }
  } catch {
    playSplash();
  }

  function positionPet(x, y) {
    dock.style.left = Math.max(8, Math.min(innerWidth - dock.offsetWidth - 8, x)) + "px";
    dock.style.top = Math.max(16, Math.min(innerHeight - dock.offsetHeight - 24, y)) + "px";
    dock.style.right = "auto";
    dock.style.bottom = "auto";
  }

  function alignMenu() {
    const rect = dock.getBoundingClientRect();
    dock.classList.toggle("side-left", rect.left + rect.width / 2 < innerWidth / 2);
    dock.classList.toggle("open-down", rect.top < innerHeight / 2);
  }

  function setMenu(open) {
    clearTimeout(peekTimer);
    alignMenu();
    dock.classList.toggle("menu-open", open);
    dock.classList.remove("peek-left", "peek-right");
    shell.setAttribute("aria-expanded", String(open));
    menu.hidden = !open;
  }

  function snapToEdge() {
    const rect = dock.getBoundingClientRect();
    const left = rect.left + rect.width / 2 < innerWidth / 2;
    positionPet(left ? 10 : innerWidth - dock.offsetWidth - 10, rect.top);
    alignMenu();
    clearTimeout(peekTimer);
    peekTimer = setTimeout(() => {
      if (menu.hidden && !drag && document.activeElement !== shell) {
        dock.classList.add(left ? "peek-left" : "peek-right");
      }
    }, 3200);
  }

  shell.addEventListener("pointerdown", event => {
    if (event.button !== 0 || drag) return;
    clearTimeout(peekTimer);
    dock.classList.remove("peek-left", "peek-right");
    const rect = dock.getBoundingClientRect();
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY, left: rect.left, top: rect.top, moved: false };
    shell.setPointerCapture(event.pointerId);
  });

  shell.addEventListener("pointermove", event => {
    if (!drag || drag.id !== event.pointerId) return;
    const x = event.clientX - drag.x;
    const y = event.clientY - drag.y;
    if (!drag.moved && Math.abs(x) + Math.abs(y) <= 6) return;
    drag.moved = true;
    setMenu(false);
    dock.classList.add("dragging");
    positionPet(drag.left + x, drag.top + y);
  });

  function finishDrag(event, cancelled) {
    if (!drag || drag.id !== event.pointerId) return;
    const moved = drag.moved;
    drag = null;
    dock.classList.remove("dragging");
    if (moved) {
      lastTap = 0;
      snapToEdge();
      return;
    }
    if (cancelled) return;
    const now = performance.now();
    if (lastTap && now - lastTap < 300) {
      setMenu(false);
      byId("btnSettings").click();
      lastTap = 0;
    } else {
      lastTap = now;
      setMenu(menu.hidden);
    }
  }

  shell.addEventListener("pointerup", event => finishDrag(event, false));
  shell.addEventListener("pointercancel", event => finishDrag(event, true));
  shell.addEventListener("lostpointercapture", event => finishDrag(event, true));
  shell.addEventListener("click", event => {
    if (event.detail === 0) setMenu(menu.hidden);
  });

  window.addEventListener("pointermove", event => {
    if (event.pointerType !== "mouse") return;
    const rect = dock.getBoundingClientRect();
    const x = Math.max(-5, Math.min(5, (event.clientX - rect.left - rect.width / 2) / 70));
    const y = Math.max(-4, Math.min(4, (event.clientY - rect.top - rect.height / 2) / 70));
    eyes.setAttribute("transform", `translate(${x.toFixed(1)}, ${y.toFixed(1)})`);
  });
  window.addEventListener("resize", () => {
    dock.classList.remove("peek-left", "peek-right");
    if (dock.style.left) snapToEdge();
    else alignMenu();
  });
  document.addEventListener("pointerdown", event => {
    if (!menu.hidden && !dock.contains(event.target)) setMenu(false);
  });
  dock.addEventListener("keydown", event => {
    if (event.key === "Escape" && !menu.hidden) {
      setMenu(false);
      shell.focus();
    }
  });

  function textElement(tag, text, className) {
    const element = document.createElement(tag);
    element.textContent = text;
    if (className) element.className = className;
    return element;
  }

  function releaseLink(url) {
    const link = textElement("a", "查看发布页", "ann-btn");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
  }

  function renderAnnouncements(feed) {
    badge.textContent = feed.unread_count || "";
    dock.classList.toggle("state-alert", feed.unread_count > 0);
    byId("pmAnnLabel").textContent = feed.unread_count ? `更新公告（${feed.unread_count} 条未读）` : "更新公告";
    announcementStatus.textContent = feed.has_update
      ? `当前 v${feed.current_version} · 新版本 v${feed.latest_version}`
      : `当前 v${feed.current_version}`;
    markAll.disabled = !feed.unread_count;
    announcementList.replaceChildren();
    if (feed.has_update && feed.download_url) announcementList.append(releaseLink(feed.download_url));
    for (const item of feed.announcements) {
      const card = textElement("article", "", item.read ? "ann-item" : "ann-item unread");
      card.append(textElement("h3", item.title), textElement("p", item.date), textElement("p", item.summary));
      if (item.highlights.length) {
        const list = document.createElement("ul");
        for (const line of item.highlights) list.append(textElement("li", line));
        card.append(list);
      }
      if (item.download_url && item.download_url !== feed.download_url) card.append(releaseLink(item.download_url));
      if (!item.read) {
        const button = textElement("button", "标为已读", "ann-btn");
        button.type = "button";
        button.addEventListener("click", () => loadAnnouncements({ id: item.id }));
        card.append(button);
      }
      announcementList.append(card);
    }
    if (!feed.announcements.length) announcementList.append(textElement("p", "暂无公告"));
  }

  async function loadAnnouncements(mark) {
    const request = ++announcementRequest;
    try {
      const response = await fetch(mark ? "/api/announcements/read" : "/api/announcements", mark ? {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(mark)
      } : { cache: "no-store" });
      if (!response.ok) throw new Error(String(response.status));
      const feed = await response.json();
      if (request === announcementRequest) renderAnnouncements(feed);
    } catch (error) {
      if (request !== announcementRequest) return;
      announcementStatus.textContent = error.message === "401" ? "请登录后查看公告" : "公告加载失败，请重试";
    }
  }

  function showAnnouncements() {
    if (!dialog.open) dialog.showModal();
    loadAnnouncements();
  }
  byId("adpOpenAnnouncements")?.addEventListener("click", showAnnouncements);
  byId("adpRefreshAnnouncements").addEventListener("click", () => loadAnnouncements());
  markAll.addEventListener("click", () => loadAnnouncements({ all: true }));
  menu.addEventListener("click", event => {
    const action = event.target.closest("[data-act]")?.dataset.act;
    if (!action) return;
    setMenu(false);
    if (action === "announcements") showAnnouncements();
    else if (action === "splash") playSplash(true);
    else document.dispatchEvent(new CustomEvent("adp:pet-open", { detail: action }));
  });

  alignMenu();
  document.addEventListener("click", event => {
    if (event.target.closest("#btnLogin, #authSubmit")) setTimeout(() => loadAnnouncements(), 1200);
  });
  loadAnnouncements();
  window.addEventListener("focus", () => loadAnnouncements());
  setInterval(() => { if (!document.hidden) loadAnnouncements(); }, 60000);
})();
