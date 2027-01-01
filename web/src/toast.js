import { $ } from "./dom.js";

let toastTimer;
function setToastShown(t, shown) {
  t.style.opacity = shown ? 1 : 0;
  t.style.transform = `translateX(-50%) translateY(${shown ? 0 : 8}px)`;
}
export function hideToast() {
  clearTimeout(toastTimer);
  const t = $("toast");
  if (t) setToastShown(t, false);
}
export function toast(msg, action) {
  const t = $("toast");
  t.replaceChildren();
  const span = document.createElement("span");
  span.textContent = msg;
  t.append(span);
  if (action?.label && typeof action.onAction === "function") {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "toast-action";
    b.textContent = action.label;
    b.onclick = (e) => {
      e.stopPropagation();
      hideToast();
      action.onAction();
    };
    t.append(b);
  }
  setToastShown(t, true);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(
    () => {
      setToastShown(t, false);
    },
    action ? 6500 : 3200,
  );
}
