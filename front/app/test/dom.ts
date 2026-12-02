import { JSDOM } from "jsdom";

// React / antd の描画に必要な DOM グローバルを、テスト実行前に用意する。
const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
});
const { window } = dom;
const globals = globalThis as unknown as Record<string, any>;

globals.window = window;
globals.document = window.document;
globals.HTMLElement = window.HTMLElement;
globals.HTMLInputElement = window.HTMLInputElement;
globals.Element = window.Element;
globals.Node = window.Node;
globals.Event = window.Event;
globals.KeyboardEvent = window.KeyboardEvent;
globals.MouseEvent = window.MouseEvent;
globals.getComputedStyle = window.getComputedStyle.bind(window);
globals.requestAnimationFrame = (callback: (time: number) => void) =>
  setTimeout(() => callback(Date.now()), 0);
globals.cancelAnimationFrame = (id: number) => clearTimeout(id);
globals.IS_REACT_ACT_ENVIRONMENT = true;

// SVGElement など、antd が参照する残りの DOM クラスを window から補う。
for (const key of Object.getOwnPropertyNames(window)) {
  if (key in globalThis) continue;
  try {
    globals[key] = (window as unknown as Record<string, any>)[key];
  } catch {
    // 取得できないプロパティは無視する。
  }
}

// Node の globalThis.navigator は読み取り専用なので defineProperty で差し替える。
Object.defineProperty(globalThis, "navigator", {
  value: window.navigator,
  configurable: true,
});

const matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent() {
    return false;
  },
});
globals.matchMedia = matchMedia;
(window as unknown as Record<string, unknown>).matchMedia = matchMedia;

// antd の Table / Drawer が参照する ResizeObserver を最小限用意する。
globals.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
};
