// Run /signin's own inline <script> in node with a stubbed window.Auth and
// report which card state it shows and whether the inplayLABS note is
// visible, for tests/test_partner_resume.py.
//
// Usage: node signin_state.js <path/to/signin.html> [search]
//        (stdin: the signed-in Firebase user as JSON {uid, email}, or null)
//
// The page script runs unmodified in a vm context (fake DOM in fakedom.js).
// window.Auth is already present, so the page's loadAuth() resolves at once
// and init() reads the stub user.
"use strict";

const fs = require("fs");
const path = require("path");
const vm = require("vm");
const { El, pageScript, declaredElements } = require(path.join(__dirname, "fakedom.js"));

const html = fs.readFileSync(process.argv[2], "utf8");
const user = JSON.parse(fs.readFileSync(0, "utf8"));
const declared = declaredElements(html);

// fakedom.js seeds the `hidden` ATTRIBUTE; /signin toggles a `hidden` CLASS,
// so seed each declared element's className from its markup too.
for (const m of html.matchAll(/<(\w+)([^>]*?)\sid="([^"]+)"([^>]*)>/g)) {
    const cls = (" " + m[2] + " " + m[4]).match(/\sclass="([^"]*)"/);
    const el = declared.get(m[3]);
    if (el && cls) el.className = cls[1];
}

const location = {
    search: process.argv[3] || "",
    origin: "https://sportsbookscienceanalytics.com",
    hostname: "sportsbookscienceanalytics.com",
    href: "",
    replace(u) { this.replaced = u; },
};
const document = {
    getElementById: (id) => declared.get(id) || null,
    createElement: (tag) => new El(tag),
    querySelector: () => null,
    querySelectorAll: () => [],
    head: { appendChild() {} },
    get cookie() { return ""; },
    set cookie(v) { /* the silent-mode state clear; not under test */ },
};
const Auth = {
    ready: async () => {},
    user: () => (user ? Object.assign({ getIdToken: async () => "id-token" }, user) : null),
    signIn: async () => {},
    signOut: async () => {},
};

const ctx = {
    document,
    location,
    URL,
    URLSearchParams,
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
    setTimeout,
    Promise,
    console,
    Auth,
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(pageScript(html), ctx);

setTimeout(() => {
    const hiddenClass = (id) => declared.get(id).classList.contains("hidden");
    process.stdout.write(JSON.stringify({
        shown: ["state-loading", "state-signedout", "state-signedin"].filter((id) => !hiddenClass(id)),
        partner_note_visible: !hiddenClass("partner-switch"),
        replaced: location.replaced || null,
    }));
}, 20);
