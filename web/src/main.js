import { control } from "./api.js";
import { resetCatalog } from "./catalog.js";
import { errText, paintStatus, stopScan, updateScan } from "./connect.js";
import { HOME_VIEW, MODES } from "./constants.js";
import { closeContextMenu, isContextMenuOpen } from "./context-menu.js";
import { initCoverRevision, refreshCovers, searchCoverCache, syncCoverRevision } from "./covers.js";
import { $ } from "./dom.js";
import { loadFavourites, resetFavourites, toggleFavouriteUuid, updateFavButton } from "./favorites.js";
import { formatBadge, volText } from "./format.js";
import { closeHelp, helpDialogOpen, initHelp, openHelp } from "./help.js";
import { closeHomeTune, homeTuneDialogOpen, refreshHomeIfActive, renderHomePlayState } from "./home.js";
import { markPlaying } from "./lists.js";
import {
  activeNav,
  buildNav,
  canNavBack,
  canNavForward,
  navBack,
  navForward,
  openNav,
  openSettingsView,
  stack,
  updateNavHistoryButtons,
} from "./navigation.js";
import { closeOnboarding, maybeShowOnboarding, onboardingDialogOpen, onboardNext, onboardPrev } from "./onboarding.js";
import { setOverlay, toggleOverlay, trapOverlayFocus } from "./overlay.js";
import { closeOverlayPops, initOverlayUI, isOverlayPopOpen, syncOverlayAnimation } from "./overlay-menu.js";
import { currentPlayMode, setPlayMode, syncProgress, tick, updateCover } from "./player.js";
import {
  closeQueuePanel,
  queueMode,
  queuePanelIsOpen,
  resyncState,
  syncQueueState,
  toggleQueuePanel,
  trapQueuePanelFocus,
} from "./queue.js";
import { closeSearch, focusSearchInput, searchIsOpen, trapSearchFocus } from "./search.js";
import { closeSidebar } from "./sidebar.js";
import { store } from "./state.js";
import { toast } from "./toast.js";
import { applyPrefs } from "./ui-prefs.js";
import { displayVolume, MUTE_BTNS, setFill, setVolLabels, stepVolume, toggleMute, volumeInputs } from "./volume.js";

/* ======================================================= оркестратор UI
   Собирает доменные модули: подписка на SSE-store, отрисовка снимка моста,
   горячие клавиши и запуск приложения. */

let lastPlayError = null,
  playErrorTimer = 0,
  playErrorPending = null;

function render(s, prev = {}) {
  const linked = !!s.connected;
  paintStatus(linked, !!s.connecting);
  $("conn-err").textContent = !linked && !s.connecting && s.error ? errText(s.error) : "";
  $("connect-view").hidden = linked;
  $("library-view").hidden = !linked;
  if (s.host && !$("host").value) $("host").value = s.host;
  if (linked && !prev.connected) {
    resetCatalog();
    searchCoverCache.clear();
  }
  if (linked && !prev.connected && !stack.length) openNav(activeNav);
  if (linked !== !!prev.connected) updateNavHistoryButtons();
  if (linked && !prev.connected) setTimeout(maybeShowOnboarding, 260);
  if (!linked) resetFavourites();

  const m = s.meta || {};
  const title = m.title || (linked ? "Ничего не играет" : "Не подключено");
  $("np-title").textContent = title;
  $("np-artist").textContent = [m.artist, m.album].filter(Boolean).join(" - ");
  const titleBtn = $("ov-title");
  titleBtn.textContent = title;
  const canOpen = linked && !!(m.title && (m.album || m.artist));
  titleBtn.dataset.clickable = canOpen ? "true" : "false";
  titleBtn.title = canOpen ? "Перейти к альбому или артисту" : "";
  const artist = m.artist || "",
    subtitle = artist || m.album || "";
  const artistBtn = $("ov-artist");
  artistBtn.textContent = subtitle;
  artistBtn.hidden = !subtitle;
  artistBtn.dataset.clickable = artist ? "true" : "false";
  artistBtn.title = artist ? `Перейти к дискографии: ${artist}` : "";

  const playing = s.play_state === 1;
  for (const id of ["btn-play", "ov-play"]) {
    $(id)
      .querySelector("use")
      .setAttribute("href", playing ? "#i-pause" : "#i-play");
    $(id).setAttribute("aria-label", playing ? "Пауза" : "Играть");
  }
  /* Клик по обложке в развёрнутом плеере перезапрашивает её с плеера -
     только пока играет трек. В покое кнопка остаётся просто обложкой. */
  const ovCover = $("ov-cover");
  const canRefreshCover = linked && !!s.uuid && playing;
  ovCover.dataset.clickable = canRefreshCover ? "true" : "false";
  ovCover.title = canRefreshCover ? "Обновить обложку с плеера" : "";
  ovCover.setAttribute("aria-label", canRefreshCover ? "Обновить обложку с плеера" : "Обложка");
  // Пока очередь активна, её режимы (включая «Вперемешку») принадлежат
  // очереди; R1 в это время принудительно в «подряд». Вне очереди кнопка
  // показывает и меняет режим самого плеера.
  const modeId = s.queue?.owner ? queueMode(s.queue) : s.play_mode || 1;
  const mode = MODES[modeId] || MODES[1];
  for (const id of ["btn-mode", "ov-mode"]) {
    $(id).querySelector("use").setAttribute("href", `#${mode[1]}`);
    $(id).setAttribute("aria-label", `Режим: ${mode[0]}`);
    $(id).title = s.queue?.owner ? `Режим очереди: ${mode[0]}` : `Режим плеера: ${mode[0]}`;
  }

  const d = s.device || {};
  const vmax = d.max_volume || 100;
  const volShown = displayVolume(s.volume);
  for (const v of volumeInputs()) {
    v.max = vmax;
    if (volShown != null && document.activeElement !== v) {
      v.value = volShown;
      setFill(v);
    }
    v.setAttribute("aria-valuetext", volText(v.value, vmax));
  }
  const activeVol = volumeInputs().find((v) => v === document.activeElement);
  setVolLabels(activeVol ? +activeVol.value : volShown, vmax);

  syncProgress(s, prev);
  if (typeof s.covers_version === "number" && prev.covers_version === undefined) initCoverRevision(s.covers_version);
  else if (typeof s.covers_version === "number" && s.covers_version !== prev.covers_version)
    syncCoverRevision(s.covers_version);
  const coverChanged = s.cover_version !== prev.cover_version || s.uuid !== prev.uuid || linked !== prev.connected;
  if (coverChanged) refreshCovers();
  if (coverChanged || (m.album || "") !== (prev.meta?.album || "") || (m.title || "") !== (prev.meta?.title || ""))
    updateCover();
  const clearPlayError = () => {
    clearTimeout(playErrorTimer);
    playErrorTimer = 0;
    playErrorPending = null;
  };
  if (s.uuid !== prev.uuid || linked !== prev.connected) {
    lastPlayError = null;
    clearPlayError();
  }
  const errCode = Number(s.play_error);
  if (s.play_error == null || s.play_error === "" || !Number.isFinite(errCode) || errCode <= 0) {
    lastPlayError = null;
    clearPlayError();
  } else if (linked && s.play_error !== lastPlayError) {
    lastPlayError = s.play_error;
    // Плеер при смене трека может прислать код ошибки, хотя следующий трек
    // уже играет. Показываем уведомление, только если воспроизведение так и
    // не пошло (трек не сменился и плеер не в состоянии «играет»).
    clearPlayError();
    const atUuid = s.uuid,
      pending = s.play_error;
    playErrorPending = pending;
    playErrorTimer = setTimeout(() => {
      if (playErrorPending !== pending) return;
      playErrorPending = null;
      playErrorTimer = 0;
      const cur = store.state || {};
      if (!cur.connected || cur.play_error !== pending) return;
      if (cur.play_state === 1 || cur.uuid !== atUuid) return;
      toast(`Ошибка воспроизведения (код ${pending})`);
    }, 2000);
  }

  const fmtBadge = formatBadge(m);
  $("ov-format").textContent = fmtBadge;
  for (const k of ["btn-prev", "btn-play", "btn-next", "btn-mode"]) $(k).disabled = !linked;
  for (const k of [
    "ov-prev",
    "ov-play",
    "ov-next",
    "ov-mode",
    "seek",
    "np-timeline",
    "vol",
    "ov-seek",
    "ov-vol",
    ...MUTE_BTNS,
  ])
    $(k).disabled = !linked;
  if (s.uuid !== prev.uuid) markPlaying();
  const qState = s.queue || { items: null, pos: -1, owner: false, count: 0, version: -1 };
  const activeView = stack[stack.length - 1];
  syncQueueState(qState, activeView, linked !== prev.connected);
  updateFavButton();
  if (linked && (!prev.connected || s.uuid !== prev.uuid)) loadFavourites();
  if (activeView && activeView.view === HOME_VIEW) {
    renderHomePlayState();
    if (linked) {
      if (!prev.connected) refreshHomeIfActive(0);
      else if (s.uuid !== prev.uuid) refreshHomeIfActive(1400);
    }
  }
  updateScan();
  syncOverlayAnimation();
  tick();
}

/* ======================================================= события моста */
store.onBridgeChange((up, wasDown) => {
  if (up) {
    paintStatus(!!store.state.connected, !!store.state.connecting);
    updateScan();
    if (wasDown) {
      toast("Связь с приложением восстановлена");
      resyncState();
    }
  } else {
    stopScan();
    paintStatus(!!store.state.connected, !!store.state.connecting);
  }
});
store.subscribe(render);
function listen() {
  store.connect();
}

function isTypingTarget(t) {
  if (!t?.tagName) return false;
  if (t.isContentEditable) return true;
  if (t.tagName === "INPUT") {
    const type = (t.type || "text").toLowerCase();
    return !/^(range|checkbox|radio|button|submit|reset|file|color)$/.test(type);
  }
  return /^(TEXTAREA|SELECT|OPTION)$/.test(t.tagName);
}
function isButtonTarget(t) {
  if (!t || typeof t.closest !== "function") return false;
  return !!t.closest('button, a[href], [role="button"], [role="menuitem"], summary');
}
function isArrowControl(t) {
  if (isTypingTarget(t)) return true;
  if (!t || typeof t.closest !== "function") return false;
  if (t.tagName === "INPUT" && (t.type || "").toLowerCase() === "range") return true;
  return !!t.closest(
    '[role="slider"], [role="menu"], [role="menuitem"], ' +
      '[role="listbox"], [role="option"], [role="tablist"], [role="tab"], [contenteditable="true"]',
  );
}

document.addEventListener("keydown", (e) => {
  if (e.defaultPrevented || e.isComposing) return;
  const keyName = e.key || "";
  const key = e.code || (keyName === " " ? "Space" : keyName);
  const dialogOpen = helpDialogOpen();
  const onboardOpen = onboardingDialogOpen();
  const tuneOpen = homeTuneDialogOpen();
  const helpKey = keyName === "?" || (e.shiftKey && (keyName === "/" || key === "Slash"));
  if (keyName === "Escape" || key === "Escape") {
    if (isContextMenuOpen()) {
      e.preventDefault();
      closeContextMenu(true);
      return;
    }
    if (onboardOpen) {
      e.preventDefault();
      closeOnboarding();
      return;
    }
    if (tuneOpen) {
      e.preventDefault();
      closeHomeTune();
      return;
    }
    if (dialogOpen) {
      e.preventDefault();
      closeHelp();
      return;
    }
    if (searchIsOpen()) {
      e.preventDefault();
      closeSearch(true);
      return;
    }
    if (queuePanelIsOpen()) {
      e.preventDefault();
      closeQueuePanel(true);
      return;
    }
    if (isOverlayPopOpen()) {
      e.preventDefault();
      closeOverlayPops();
      return;
    }
    if ($("sidebar").classList.contains("open")) {
      e.preventDefault();
      closeSidebar(true);
      return;
    }
    if (!$("overlay").hidden) {
      e.preventDefault();
      setOverlay(false);
    }
    return;
  }
  if (onboardOpen) {
    if (key === "ArrowRight") {
      e.preventDefault();
      onboardNext();
    } else if (key === "ArrowLeft") {
      e.preventDefault();
      onboardPrev();
    }
    return;
  }
  if (tuneOpen) return;
  if (dialogOpen) {
    if (helpKey) {
      e.preventDefault();
      closeHelp();
    }
    return;
  }
  if (searchIsOpen()) {
    if (keyName === "Tab") trapSearchFocus(e);
    return;
  }
  if (queuePanelIsOpen()) {
    if (keyName === "Tab") trapQueuePanelFocus(e);
    else if (key === "KeyQ" && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      toggleQueuePanel();
    }
    return;
  }
  if (keyName === "Tab" && !$("overlay").hidden) {
    trapOverlayFocus(e);
    return;
  }
  const t = e.target;
  if (isTypingTarget(t)) return;
  if (helpKey) {
    if (isContextMenuOpen()) return;
    e.preventDefault();
    openHelp();
    return;
  }
  if (e.ctrlKey || e.metaKey) {
    if (e.altKey) return;
    if (key === "KeyF") {
      e.preventDefault();
      closeSidebar(false);
      focusSearchInput();
    } else if (key === "KeyP") {
      e.preventDefault();
      if (store.state.connected) control("toggle");
    } else if (key === "Comma") {
      e.preventDefault();
      openSettingsView();
    } else if (key === "ArrowRight") {
      e.preventDefault();
      if (store.state.connected) control("next");
    } else if (key === "ArrowLeft") {
      e.preventDefault();
      if (store.state.connected) control("prev");
    }
    return;
  }
  if (e.altKey) {
    if (key === "ArrowLeft" && canNavBack()) {
      e.preventDefault();
      navBack();
    } else if (key === "ArrowRight" && canNavForward()) {
      e.preventDefault();
      navForward();
    }
    return;
  }
  if (isContextMenuOpen()) return; // меню само обрабатывает свои клавиши
  if (key === "Space") {
    if (isButtonTarget(t)) return; // не мешаем родному клику кнопок/ссылок
    e.preventDefault();
    control("toggle");
  } else if (key === "ArrowRight" || key === "ArrowLeft" || key === "ArrowUp" || key === "ArrowDown") {
    if (isArrowControl(t)) return;
    if (key === "ArrowRight" || key === "ArrowLeft") {
      if (e.shiftKey) {
        if (!store.state.connected) return;
        e.preventDefault();
        control(key === "ArrowRight" ? "next" : "prev");
        return;
      }
      if (!store.state.meta?.duration) return;
      e.preventDefault();
      const delta = key === "ArrowRight" ? 10000 : -10000;
      control("seek", Math.max(0, Math.min(+store.state.meta.duration, (store.state.progress || 0) + delta)));
    } else {
      if (!store.state.connected) return;
      e.preventDefault();
      stepVolume(key === "ArrowUp" ? 2 : -2);
    }
  } else if (!e.shiftKey) {
    /* латинские клавиши по физическому коду: работают и в русской раскладке */
    if (key === "KeyF") {
      if (!store.state.connected && $("overlay").hidden) return;
      e.preventDefault();
      toggleOverlay();
    } else if (key === "KeyQ") {
      if ($("library-view").hidden && $("overlay").hidden) return;
      e.preventDefault();
      toggleQueuePanel();
    } else if (key === "KeyM" && store.state.connected) {
      e.preventDefault();
      toggleMute();
    } else if (key === "KeyL" && store.state.connected) {
      e.preventDefault();
      if (store.state.uuid) toggleFavouriteUuid(store.state.uuid);
    } else if (key === "KeyS" && store.state.connected) {
      e.preventDefault();
      setPlayMode(currentPlayMode() === 4 ? 1 : 4);
    } else if (key === "KeyR" && store.state.connected) {
      e.preventDefault();
      const cur = currentPlayMode();
      setPlayMode(cur === 2 ? 3 : cur === 3 ? 1 : 2);
    } else if (key === "BracketLeft" && store.state.connected) {
      e.preventDefault();
      control("prev");
    } else if (key === "BracketRight" && store.state.connected) {
      e.preventDefault();
      control("next");
    }
  }
});

/* ======================================================= старт */
initHelp();
initOverlayUI();
applyPrefs();
buildNav();
updateNavHistoryButtons();
listen();
resyncState();
