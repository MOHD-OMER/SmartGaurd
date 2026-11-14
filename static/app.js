// Live pictures, auto-refreshing panels, confirm dialogs, toasts. No dependencies.
(() => {
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const REFRESH_MS = 3000, FRAME_MS = 250, RETRY_MS = 2000;

  async function get(url) {
    const res = await fetch(url, { credentials: "same-origin" });
    if (res.status === 401) { location.href = "/login"; throw new Error("signed out"); }
    if (!res.ok) throw new Error(res.status);
    return res;
  }

  // ----- clock -----
  const clock = document.querySelector("[data-clock]");
  if (clock) {
    const tick = () => {
      const d = new Date();
      const day = d.toLocaleDateString("en-GB", { weekday: "short", day: "2-digit", month: "short" }).toUpperCase();
      clock.textContent = `${day} · ${d.toLocaleTimeString("en-GB")}`;
    };
    tick();
    setInterval(tick, 1000);
  }

  // ----- panels that re-render themselves from the server -----
  const panels = $$("[data-refresh]");
  async function refreshPanels() {
    if (document.hidden) return;
    for (const el of panels) {
      try {
        const html = await (await get(el.dataset.refresh)).text();
        if (html !== el.dataset.last) { el.innerHTML = html; el.dataset.last = html; }
      } catch (e) { /* keep showing the last good content */ }
    }
  }
  if (panels.length) setInterval(refreshPanels, REFRESH_MS);

  // ----- live camera pictures: load the next frame only after the last one arrived -----
  for (const img of $$("img[data-frame]")) {
    const tile = img.closest("[data-cam-id]");
    const next = (delay) => setTimeout(() => {
      if (document.hidden || tile.dataset.state !== "live") return next(RETRY_MS);   // no picture to fetch
      img.src = `${img.dataset.frame}?t=${Date.now()}`;
    }, delay);
    img.addEventListener("load", () => next(FRAME_MS));
    img.addEventListener("error", () => next(RETRY_MS));
    next(FRAME_MS);
  }

  // ----- camera status: tiles and the sidebar summary -----
  const camTiles = $$("[data-cam-id]");
  const summary = document.querySelector("[data-cams-summary]");
  const summaryDot = document.querySelector("[data-cams-dot]");
  async function refreshCameras() {
    if (document.hidden) return;
    let cams;
    try { cams = await (await get("/api/cameras")).json(); } catch (e) { return; }
    const online = cams.filter((c) => c.online).length;
    if (summary) {
      summary.textContent = cams.length ? `${online}/${cams.length} cameras online` : "No cameras yet";
      summaryDot.className = "dot " + (!cams.length ? "" : online === cams.length ? "dot-ok" : online ? "dot-warn" : "dot-bad");
    }
    for (const tile of camTiles) {
      const c = cams.find((x) => String(x.id) === tile.dataset.camId);
      const state = !c || !c.running ? "offline" : c.online ? "live" : "starting";
      tile.dataset.state = state;
      tile.querySelector("[data-cam-label]").textContent = state === "live" ? "LIVE" : state === "starting" ? "RECONNECTING" : "OFFLINE";
      tile.querySelector("[data-cam-dot]").className = "dot " + (state === "live" ? "dot-ok dot-pulse" : state === "starting" ? "dot-warn" : "dot-bad");
      tile.querySelector("[data-cam-msg]").textContent = state === "starting" ? "Reconnecting" : "No signal";
      tile.querySelector("[data-cam-fps]").textContent = c ? Math.round(c.fps) : 0;
    }
  }
  if (summary) { refreshCameras(); setInterval(refreshCameras, REFRESH_MS); }

  // ----- confirm dialog for destructive forms -----
  const dialog = document.getElementById("confirm");
  if (dialog) {
    let pending = null;
    document.addEventListener("submit", (e) => {
      const form = e.target;
      if (!form.dataset.confirm || form.dataset.confirmed) return;
      e.preventDefault();
      pending = form;
      dialog.querySelector("[data-confirm-title]").textContent = form.dataset.confirmTitle || "Are you sure?";
      dialog.querySelector("[data-confirm-text]").textContent = form.dataset.confirm;
      dialog.querySelector("[data-confirm-ok]").textContent = form.dataset.confirmOk || "Confirm";
      dialog.showModal();
      dialog.querySelector("[data-confirm-cancel]").focus();
    });
    dialog.querySelector("[data-confirm-cancel]").addEventListener("click", () => dialog.close());
    dialog.querySelector("[data-confirm-ok]").addEventListener("click", () => {
      dialog.close();
      if (pending) { pending.dataset.confirmed = "1"; pending.submit(); }
    });
  }

  // ----- toasts -----
  for (const toast of $$("[data-toast]")) {
    const close = () => toast.remove();
    toast.querySelector("button").addEventListener("click", close);
    if (!("sticky" in toast.dataset)) setTimeout(close, 7000);
  }
  if (location.search.includes("ok=") || location.search.includes("err=")) {   // don't replay the message on reload
    const url = new URL(location.href);
    url.searchParams.delete("ok");
    url.searchParams.delete("err");
    history.replaceState(null, "", url);
  }

  // ----- photo pickers: count, previews, drag and drop -----
  for (const drop of $$("[data-drop]")) {
    const input = drop.querySelector("input[type=file]");
    const status = drop.querySelector("[data-drop-status]");
    const thumbs = drop.parentElement.querySelector("[data-thumbs]");
    const show = () => {
      const files = [...input.files];
      if (!files.length) return;
      status.textContent = `${files.length} photo${files.length === 1 ? "" : "s"} selected. Click to change.`;
      thumbs.replaceChildren(...files.slice(0, 10).map((f) => {
        const img = new Image();
        img.src = URL.createObjectURL(f);
        img.alt = f.name;
        img.onload = () => URL.revokeObjectURL(img.src);
        return img;
      }));
    };
    input.addEventListener("change", show);
    for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("over"); });
    for (const type of ["dragleave", "drop"]) drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.remove("over"); });
    drop.addEventListener("drop", (e) => { input.files = e.dataTransfer.files; show(); });
  }

  // ----- chart tooltips -----
  const hits = $$("[data-tip]");
  if (hits.length) {
    const tip = Object.assign(document.createElement("div"), { className: "tip", hidden: true });
    document.body.append(tip);
    const place = (el) => {
      const r = el.getBoundingClientRect();
      tip.textContent = el.dataset.tip;
      tip.hidden = false;
      const w = tip.offsetWidth;
      tip.style.left = `${Math.min(Math.max(8, r.left + r.width / 2 - w / 2), innerWidth - w - 8)}px`;
      tip.style.top = `${Math.max(8, r.top - tip.offsetHeight - 6)}px`;
    };
    for (const el of hits) {
      el.addEventListener("mouseenter", () => place(el));
      el.addEventListener("focus", () => place(el));
      el.addEventListener("mouseleave", () => { tip.hidden = true; });
      el.addEventListener("blur", () => { tip.hidden = true; });
    }
  }

  // ----- mobile menu, search-on-type -----
  const side = document.getElementById("side");
  document.querySelector("[data-menu]")?.addEventListener("click", (e) => { e.stopPropagation(); side.classList.toggle("open"); });
  document.addEventListener("click", (e) => { if (side?.classList.contains("open") && !side.contains(e.target)) side.classList.remove("open"); });
})();
