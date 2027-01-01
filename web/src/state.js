import { createSseStore } from "./store.js";

/* Единственный экземпляр SSE-store на всё приложение. */
export const store = createSseStore();
