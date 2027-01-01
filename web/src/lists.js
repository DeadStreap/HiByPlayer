import { $ } from "./dom.js";
import { store } from "./state.js";
import { createVirtualList, registerVirtualList, scheduleVirtualTick, setMarkPlayingHook } from "./virtual-list.js";

export function markPlaying() {
  for (const b of /** @type {NodeListOf<HTMLElement>} */ (document.querySelectorAll(".row[data-uuid]:not(.qmain)"))) {
    const on = !!store.state.uuid && b.dataset.uuid === store.state.uuid;
    b.classList.toggle("playing", on);
    const idx = /** @type {HTMLElement} */ (b.querySelector(".idx"));
    if (on) {
      if (!idx.querySelector(".bars")) {
        idx.innerHTML = '<span class="bars"><i></i><i></i><i></i></span>';
        idx.style.width = "auto";
        idx.style.paddingRight = "2px";
      }
    } else if (idx.querySelector(".bars")) {
      idx.innerHTML = b.dataset.index || "";
      idx.style.width = "";
      idx.style.paddingRight = "";
    }
  }
}
setMarkPlayingHook(markPlaying);
export const rowsVirtual = registerVirtualList(createVirtualList($("rows")));
export const qpanelVirtual = registerVirtualList(
  createVirtualList($("qpanel-rows"), {
    getScroller: () => $("qpanel-body"),
  }),
);
document.querySelector(".content").addEventListener("scroll", scheduleVirtualTick, { passive: true });
$("qpanel-body").addEventListener("scroll", scheduleVirtualTick, { passive: true });
window.addEventListener("resize", scheduleVirtualTick);
