// Everything works without this file. It only avoids full page loads and adds a few keys.
"use strict";
(() => {
  const form = document.getElementById("search");
  if (!form) return;
  document.documentElement.classList.add("js");
  const wide = matchMedia("(min-width: 1100px)");
  const phone = matchMedia("(max-width: 720px)");
  const filters = form.querySelector(".filters");
  const pane = document.getElementById("pane");
  if (phone.matches) filters.open = false;
  phone.addEventListener("change", () => { filters.open = !phone.matches; });

  // ---- results ----
  let openId = null; // the job in the side panel
  function mark() {
    for (const row of document.querySelectorAll(".job")) {
      row.classList.toggle("on", row.querySelector("a.open").dataset.id === openId);
    }
  }
  let pending = null;
  async function show(url, push) {
    pending?.abort();
    const mine = (pending = new AbortController());
    const old = document.getElementById("results");
    old.setAttribute("aria-busy", "true");
    try {
      const reply = await fetch(url, { signal: mine.signal });
      if (!reply.ok) throw new Error(reply.status);
      const page = new DOMParser().parseFromString(await reply.text(), "text/html");
      old.replaceWith(document.adoptNode(page.getElementById("results")));
      document.title = page.title;
      mark();
      if (push) history.pushState(null, "", url);
      if (wide.matches) document.querySelector("main").scrollTop = 0;
    } catch (error) {
      if (error.name !== "AbortError") location.href = url; // let the server show the problem
    }
  }
  function apply() {
    const query = new URLSearchParams();
    for (const [key, value] of new FormData(form)) if (value.trim()) query.append(key, value);
    show("/?" + query, true);
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (phone.matches) filters.open = false;
    apply();
  });
  form.addEventListener("change", (event) => {
    if (event.target.name && event.target.id !== "q") apply();
  });
  addEventListener("popstate", () => location.reload());

  // ---- find inside the long lists ----
  for (const box of form.querySelectorAll(".find")) {
    box.hidden = false;
    const rows = [...box.parentElement.querySelectorAll(".check")];
    box.addEventListener("input", () => {
      const text = box.value.trim().toLowerCase();
      for (const row of rows) {
        row.hidden = !row.textContent.toLowerCase().includes(text) && !row.firstElementChild.checked;
      }
    });
    box.addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
  }

  // ---- side panel on wide screens; elsewhere the link opens the job page ----
  async function read(link, focus) {
    const reply = await fetch(link.getAttribute("href") + "?pane=true").catch(() => null);
    if (!reply?.ok) { location.href = link.href; return; }
    pane.innerHTML = await reply.text(); // our own template: every job value is escaped by the server
    pane.scrollTop = 0;
    openId = link.getAttribute("href").split("/").pop();
    mark();
    if (focus) pane.querySelector("h1").focus();
  }
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a.open, .copies a");
    if (!link || !wide.matches || event.button || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (link.matches(".copies a") && !pane.contains(link)) return;
    event.preventDefault();
    read(link, event.detail === 0); // detail 0: opened with the keyboard, so move the focus along
  });
  document.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const typing = event.target.matches("input:not([type=checkbox]), select");
    if (event.key === "/" && !typing) {
      event.preventDefault();
      document.getElementById("q").select();
    } else if (event.key === "Escape" && pane.contains(event.target)) {
      document.querySelector(".job.on a.open")?.focus();
    } else if ((event.key === "ArrowDown" || event.key === "ArrowUp") && event.target.matches("a.open")) {
      const links = [...document.querySelectorAll("a.open")];
      const next = links[links.indexOf(event.target) + (event.key === "ArrowDown" ? 1 : -1)];
      if (next) { event.preventDefault(); next.focus(); }
    }
  });
})();
