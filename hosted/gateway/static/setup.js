// The setup page's list of file names a mail draft may carry (spec 031, G8).
//
// The page runs this only when that list is on it. Each change is one JSON
// POST to /setup/mail-files on this origin, so the gateway's CSRF pair (JSON
// and this host's Origin) guards it like every other POST. A name is the
// person's own text: it is only ever set as textContent or an attribute
// value, never parsed as HTML.
(() => {
  "use strict";
  const list = document.getElementById("mail-files");
  const form = document.getElementById("mail-file-add");
  const input = document.getElementById("mail-file-name");
  const status = document.getElementById("mail-files-status");
  if (!list || !form || !input || !status) return;
  const path = list.dataset.path;
  const empty = "No file names yet.";

  function draw(names) {
    list.replaceChildren(...(names.length ? names.map(item) : [placeholder()]));
  }

  function placeholder() {
    const li = document.createElement("li");
    li.className = "empty";
    li.textContent = empty;
    return li;
  }

  function item(name) {
    const li = document.createElement("li");
    li.dataset.file = name;
    const label = document.createElement("span");
    label.className = "file";
    label.textContent = name;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.dataset.slot = "button";
    remove.className = "secondary";
    remove.dataset.remove = name;
    remove.textContent = "Remove";
    li.append(label, remove);
    return li;
  }

  async function change(action, name) {
    status.textContent = "";
    let answer = null;
    try {
      const reply = await fetch(path, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action, name }),
      });
      answer = await reply.json();
    } catch (error) {
      status.textContent = "Waku could not be reached. Try again.";
      return false;
    }
    if (answer && answer.ok) {
      draw(answer.names);
      return true;
    }
    status.textContent = (answer && (answer.message || answer.error)) ||
      "That change was refused.";
    return false;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const name = input.value.trim();
    if (!name) return;
    if (await change("add", name)) {
      input.value = "";
      status.textContent = `${name} can be attached now.`;
    }
  });

  list.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-remove]");
    if (button) change("remove", button.dataset.remove);
  });
})();
