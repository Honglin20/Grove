// Loads the dashboard the way the browser does (the vendored libraries, then the page's parts in name order)
// over a stand-in for the page they run in, so that a test can call the parts' functions.
//
// The stand-in is deliberately small: an element remembers its attributes and says it is nowhere on screen.
// What needs a real page (the layout, sanitising by DOMPurify, clicking) is covered by the browser tests in
// ``tests/test_ui_layout_dom.py`` and ``tests/test_web_injection.py``.
"use strict";

import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const STATIC = path.resolve(import.meta.dirname, "..", "..", "src", "grove", "web", "static");
const PART = path.sep + "vendor" + path.sep;

class StubElement {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.attributes = {};
    this.children = [];
    this.style = { setProperty() {} };
    this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientWidth = 1200;
    this.hidden = false;
    this.value = "";
    this.textContent = "";
  }
  getAttribute(name) {
    return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null;
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
  removeAttribute(name) {
    delete this.attributes[name];
  }
  hasAttribute(name) {
    return Object.hasOwn(this.attributes, name);
  }
  appendChild(child) {
    this.children.push(child);
    return child;
  }
  remove() {}
  querySelector() {
    return null;
  }
  querySelectorAll() {
    return [];
  }
  closest() {
    return null;
  }
  contains() {
    return false;
  }
  addEventListener() {}
  removeEventListener() {}
  getBoundingClientRect() {
    return { left: 0, top: 0, right: 0, bottom: 0, width: 0, height: 0 };
  }
  getAnimations() {
    return [];
  }
  scrollIntoView() {}
  select() {}
  focus() {}
}

function storage() {
  const map = new Map();
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => void map.set(key, String(value)),
    removeItem: (key) => void map.delete(key),
  };
}

function scriptsIn(dir) {
  return fs
    .readdirSync(dir)
    .filter((name) => name.endsWith(".js"))
    .sort()
    .map((name) => path.join(dir, name));
}

const SCRIPTS = [...scriptsIn(path.join(STATIC, "vendor")), ...scriptsIn(path.join(STATIC, "js"))];

/**
 * The page with its parts loaded. ``hash`` is the address it starts from; ``archive`` is the data of the
 * offline single-file page (``null`` for the page that talks to a server).
 */
function loadPage({ hash = "", archive = null } = {}) {
  const listeners = {};
  const document = new StubElement("document");
  Object.assign(document, {
    readyState: "complete",
    hidden: false,
    title: "",
    documentElement: new StubElement("html"),
    body: new StubElement("body"),
    getElementById: (id) => (archive !== null && id === "grove-archive-data" ? { textContent: JSON.stringify(archive) } : null),
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => new StubElement(tag),
    addEventListener(type, fn) {
      (listeners[type] ||= []).push(fn);
    },
    removeEventListener() {},
  });
  // What the page's parts find around them
  const page = {
    document,
    innerWidth: 1440,
    innerHeight: 900,
    location: { hash, href: `http://grove.test/${hash}` },
    history: {
      // As in a browser: the address changes, and no ``hashchange`` follows
      replaceState(_state, _title, url) {
        page.location.hash = String(url).startsWith("#") ? url : page.location.hash;
      },
      back() {},
      pushState() {},
    },
    localStorage: storage(),
    sessionStorage: storage(),
    matchMedia: () => ({ matches: false }),
    addEventListener() {},
    setTimeout(fn, ms) {
      // A timer asked for at once runs a tick later, as what a part asks for after the page is drawn does;
      // one asked for later never runs: nothing in these tests waits for it
      if (!ms) setTimeout(fn, 0);
      return 0;
    },
    clearTimeout() {},
    // A frame comes at once here: the page is on screen as soon as it is drawn
    requestAnimationFrame(fn) {
      fn();
      return 0;
    },
    setInterval: () => 0,
    clearInterval() {},
    // What only a browser has; the parts check for them before they use them
    CSS: { escape: (text) => String(text).replace(/[^a-zA-Z0-9_-]/g, (c) => `\\${c}`) },
    navigator: {},
    console,
    URLSearchParams,
    // The reads give up on a server that does not answer (``03-data.js``); a test's stand-in for ``fetch``
    // may honour the signal or ignore it
    AbortController,
    Element: StubElement,
    HTMLElement: StubElement,
    HTMLInputElement: class HTMLInputElement extends StubElement {},
    MouseEvent: class MouseEvent {},
    Blob: class Blob {},
    // Stands in for DOMPurify, which is not loaded here
    DOMPurify: { sanitize: (html) => html },
  };
  // Inside the context this same object is what the parts call ``window``
  page.window = page;
  page.self = page;
  vm.createContext(page);
  for (const file of SCRIPTS) {
    const name = path.basename(file);
    // DOMPurify needs a real document: it is left out and lets everything through here, which shows what the
    // parts themselves keep out. The page's own start-up (90-boot.js) asks a server for data.
    if (file.includes(PART) && /purify/.test(name)) continue;
    if (name === "90-boot.js") continue;
    vm.runInContext(fs.readFileSync(file, "utf8"), page, { filename: name });
  }
  return { page, G: page.Grove, document, listeners };
}

export { loadPage, STATIC, SCRIPTS };
